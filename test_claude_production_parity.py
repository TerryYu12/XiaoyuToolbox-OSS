import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import stats_api

try:
    import _xy_native
    native_parse = _xy_native.parse_claude_native_file_guarded
except (ImportError, AttributeError):
    _xy_native = native_parse = None


def message(i, usage=None, timestamp="2026-12-13T15:59:18.004Z"):
    return {
        "type": "assistant", "timestamp": timestamp, "uuid": f"uuid-{i}",
        "sessionId": f"session-{i % 4}", "entrypoint": "claude-desktop" if i % 2 else "",
        "version": "999.0.0-local" if i % 3 == 0 else "2.1.0",
        "message": {"id": f"msg-{i}" if i % 2 else "", "model": "Claude-中文",
                    "usage": {"input_tokens": 2, "output_tokens": 3,
                              "cache_read_input_tokens": i, "cache_creation_input_tokens": 1}
                    if usage is None else usage},
    }


def write_rows(path, rows):
    with path.open("wb") as out:
        for row in rows:
            line = row if isinstance(row, bytes) else json.dumps(row, ensure_ascii=False).encode()
            out.write(line + b"\n")


class TestClaudeRustParity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "会话.jsonl"

    def python_rows(self, path):
        with patch.dict(sys.modules, {"_xy_native": None}):
            return stats_api._claude_native_parse(path)

    def test_unavailable_extension_and_empty_file(self):
        write_rows(self.path, [message(4), message(0, {}), {"type": "user"}])
        expected = self.python_rows(self.path)
        self.assertEqual(len(expected), 1)
        self.assertEqual(stats_api._claude_native_parse(self.path), expected)
        self.assertEqual(stats_api._claude_native_parse(self.root / "missing.jsonl"), [])
        write_rows(self.path, [])
        self.assertEqual(stats_api._claude_native_parse(self.path), [])

    @unittest.skipIf(native_parse is None, "native Claude extension not built")
    def test_fast_path_timestamp_metadata_and_order(self):
        special = [
            message(301, {"input_tokens": 0}, "no timestamp"),
            message(304, {"output_tokens": -2}, "2026-12-13T23:59:59+08:00"),
        ]
        write_rows(self.path, [message(i) for i in range(128)] + special)
        expected = self.python_rows(self.path)
        self.assertEqual(len(expected), 129)
        self.assertIsNotNone(native_parse(str(self.path)))
        with patch.object(_xy_native, "parse_claude_native_file_guarded", wraps=native_parse) as hook:
            self.assertEqual(stats_api._claude_native_parse(self.path), expected)
            hook.assert_called_once_with(str(self.path))

    @unittest.skipIf(native_parse is None, "native Claude extension not built")
    def test_declines_entire_mixed_file_and_preserves_python_values(self):
        for atypical in ("002", "-2", "malformed", 2**65, 1.25, True, []):
            with self.subTest(value=atypical):
                write_rows(self.path, [message(1), message(2, {"input_tokens": atypical}), message(3)])
                self.assertIsNone(native_parse(str(self.path)))
                self.assertEqual(stats_api._claude_native_parse(self.path), self.python_rows(self.path))
        for atypical_line in (
            b'{"type":"assistant", "message":{"usage":{"input_tokens":',
            b'{"type":"assistant", "type":"assistant", "message":{"usage":{}}}',
            b'\xef\xbb\xbf' + json.dumps(message(2)).encode(),
            json.dumps(message(2, timestamp="2026-11-01T01:30:00")).encode(),
            json.dumps(message(2, timestamp="1969-12-31T23:59:59.4Z")).encode(),
            json.dumps(message(2, timestamp="bad timestamp")).encode(),
        ):
            write_rows(self.path, [message(1), atypical_line, message(3)])
            self.assertIsNone(native_parse(str(self.path)))
            self.assertEqual(stats_api._claude_native_parse(self.path), self.python_rows(self.path))

    @unittest.skipIf(native_parse is None, "native Claude extension not built")
    def test_extension_exception_reverts_to_python(self):
        write_rows(self.path, [message(1), message(2)])
        expected = self.python_rows(self.path)
        with patch.object(_xy_native, "parse_claude_native_file_guarded", side_effect=RuntimeError):
            self.assertEqual(stats_api._claude_native_parse(self.path), expected)

    @unittest.skipIf(native_parse is None, "native Claude extension not built")
    def test_production_scan_dedup_cache_append_delete(self):
        first = self.root / "a.jsonl"
        second = self.root / "b.jsonl"

        def trajectory():
            write_rows(first, [message(1), message(2)])
            write_rows(second, [message(2), message(3)])
            first_run = stats_api._claude_native_scan()
            second_run = stats_api._claude_native_scan()
            with second.open("ab") as out:
                out.write(json.dumps(message(4)).encode() + b"\n")
            after_append = stats_api._claude_native_scan()
            first.unlink()
            after_delete = stats_api._claude_native_scan()
            return [first_run, second_run, after_append, after_delete]

        # This patches the real scanner's root and cache; never accesses a user log.
        with patch.object(stats_api.os.path, "expanduser", return_value=str(self.root)):
            with patch.object(stats_api, "_CLAUDE_NATIVE_CACHE", {"rows": None, "files": {}}):
                with patch.dict(sys.modules, {"_xy_native": None}):
                    expected = trajectory()
            with patch.object(stats_api, "_CLAUDE_NATIVE_CACHE", {"rows": None, "files": {}}):
                self.assertEqual(trajectory(), expected)
        self.assertEqual([len(batch) for batch in expected], [3, 3, 4, 3])


if __name__ == "__main__":
    unittest.main()
