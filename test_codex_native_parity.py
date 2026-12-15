# -*- coding: utf-8 -*-
"""Codex rollout (.jsonl / .jsonl.zst) Rust 原生解析、磁盘缓存与 Python 回退对拍测试。"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import stats_api

try:
    import _xy_native
except (ImportError, OSError):
    _xy_native = None


class TestCodexRolloutsParity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xy_rust_codex_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build_edge_lines(self) -> list[bytes]:
        return [
            json.dumps({
                "type": "turn_context",
                "payload": {"model": "gpt-6.2-sol"},
            }).encode("utf-8"),
            json.dumps({
                "timestamp": "2026-12-03T13:55:13.2042137Z",
                "payload": {
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 10,
                        },
                        "total_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 10,
                        },
                    }
                },
            }).encode("utf-8"),
            # Duplicate total_token_usage snapshot -> skipped in events/model_usage, still counts reqs
            json.dumps({
                "timestamp": "2026-12-03T13:55:14+08:00",
                "payload": {
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 10,
                        },
                        "total_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 10,
                        },
                    }
                },
            }).encode("utf-8"),
            json.dumps({
                "type": "turn_context",
                "payload": {"model": "gpt-6.2-astra"},
            }).encode("utf-8"),
            json.dumps({
                "timestamp": "2026-12-03T13:56:00.500Z",
                "payload": {
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 30,
                            "cached_input_tokens": 70,
                            "cache_write_input_tokens": 0,
                            "output_tokens": 10,
                        },
                        "total_token_usage": {
                            "input_tokens": 201,
                            "cached_input_tokens": 111,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 21,
                        },
                    }
                },
            }).encode("utf-8"),
            b'{"payload":{"info":{"last_token_usage": {broken',
            b'{"turn_context": \xff\xfe "bad"}',
            json.dumps({
                "timestamp": "2026-12-03T14:00:00Z",
                "payload": {
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 20,
                            "cached_input_tokens": 0,
                            "cache_write_input_tokens": 0,
                            "output_tokens": 5,
                        },
                        "total_token_usage": {
                            "input_tokens": 221,
                            "cached_input_tokens": 111,
                            "cache_write_input_tokens": 5,
                            "output_tokens": 26,
                        },
                    }
                },
            }).encode("utf-8"),
        ]

    def test_synthetic_jsonl_and_multiframe_zst_parity(self):
        import zstandard as zstd

        lines = self._build_edge_lines()
        plain_path = os.path.join(self.tmp, "rollout-edge.jsonl")
        with open(plain_path, "wb") as fh:
            fh.write(b"\n".join(lines) + b"\n")

        zst_path = os.path.join(self.tmp, "rollout-edge.jsonl.zst")
        cctx = zstd.ZstdCompressor(level=3)
        mid = len(lines) // 2
        frame1 = cctx.compress(b"\n".join(lines[:mid]) + b"\n")
        frame2 = cctx.compress(b"\n".join(lines[mid:]) + b"\n")
        with open(zst_path, "wb") as fh:
            fh.write(frame1 + frame2)

        mtime = 1796306400.0
        py_plain = stats_api._codex_parse_file_py(plain_path, mtime)
        py_zst = stats_api._codex_parse_file_py(zst_path, mtime)
        self.assertIsNotNone(py_plain[0])
        self.assertEqual(py_plain, py_zst)

        with patch.object(stats_api, "_XY_NATIVE", None):
            self.assertEqual(stats_api._codex_parse_file(plain_path, mtime), py_plain)
            self.assertEqual(stats_api._codex_parse_file(zst_path, mtime), py_zst)

        missing = os.path.join(self.tmp, "missing.jsonl.zst")
        self.assertEqual(stats_api._codex_parse_file_py(missing, 0.0), (None, [], []))

        if _xy_native is None or not hasattr(_xy_native, "parse_codex_rollout_file"):
            self.skipTest("_xy_native codex_rollouts not available")

        for p in (plain_path, zst_path):
            rust_res = stats_api._codex_parse_file(p, mtime)
            self.assertEqual(rust_res, py_plain, f"Single parity mismatch on {p}")

        batch_res = _xy_native.parse_codex_rollout_batch([(plain_path, mtime), (zst_path, mtime)])
        self.assertEqual(len(batch_res), 2)
        self.assertEqual(batch_res[0], py_plain)
        self.assertEqual(batch_res[1], py_zst)
        self.assertEqual(stats_api._codex_parse_file(missing, 0.0), (None, [], []))

    def test_disk_cache_persistence_and_stem_dedup(self):
        import codex_rollout_index
        import zstandard as zstd

        sessions_dir = os.path.join(self.tmp, "sessions")
        archived_dir = os.path.join(self.tmp, "archived_sessions")
        day_dir = os.path.join(sessions_dir, "2026", "12", "01")
        os.makedirs(day_dir, exist_ok=True)
        os.makedirs(archived_dir, exist_ok=True)

        lines = self._build_edge_lines()
        raw = b"\n".join(lines) + b"\n"
        cctx = zstd.ZstdCompressor(level=3)

        same_plain = os.path.join(day_dir, "rollout-2026-12-01T00-00-00-same.jsonl")
        same_zst = same_plain + ".zst"
        with open(same_plain, "wb") as fh:
            fh.write(raw)
        with open(same_zst, "wb") as fh:
            fh.write(cctx.compress(raw))

        arch_zst = os.path.join(archived_dir, "rollout-2026-12-01T01-00-00-arch.jsonl.zst")
        with open(arch_zst, "wb") as fh:
            fh.write(cctx.compress(raw))

        cache_file = os.path.join(self.tmp, "codex_rollout_cache.json")
        codex_rollout_index.invalidate_cache()
        try:
            with patch.object(stats_api, "CODEX_SESSIONS_DIR", sessions_dir), \
                 patch.object(stats_api, "CODEX_ARCHIVED_DIR", archived_dir), \
                 patch.object(stats_api, "_CODEX_CACHE_FILE", cache_file), \
                 patch.dict(stats_api._CODEX_MEM, {"files": {}, "paths": [], "listed_at": 0.0, "loaded": False}):
                first = stats_api._codex_scan(None)
                self.assertEqual(set(first.keys()), {same_plain, arch_zst})
                self.assertTrue(os.path.isfile(cache_file))

            codex_rollout_index.invalidate_cache()
            with patch.object(stats_api, "CODEX_SESSIONS_DIR", sessions_dir), \
                 patch.object(stats_api, "CODEX_ARCHIVED_DIR", archived_dir), \
                 patch.object(stats_api, "_CODEX_CACHE_FILE", cache_file), \
                 patch.object(stats_api, "_codex_parse_file_py", side_effect=AssertionError("should not re-parse")), \
                 patch.object(stats_api, "_XY_NATIVE", None), \
                 patch.dict(stats_api._CODEX_MEM, {"files": {}, "paths": [], "listed_at": 0.0, "loaded": False}):
                second = stats_api._codex_scan(None)
                self.assertEqual(second, first)
        finally:
            codex_rollout_index.invalidate_cache()

    def test_real_codex_corpus_parity(self):
        if _xy_native is None or not hasattr(_xy_native, "parse_codex_rollout_batch"):
            self.skipTest("_xy_native codex_rollouts not available")
        sessions_dir = Path(os.path.expanduser(r"~\.codex\sessions"))
        archived_dir = Path(os.path.expanduser(r"~\.codex\archived_sessions"))
        if not sessions_dir.is_dir():
            self.skipTest("~/.codex/sessions not present on this machine")

        zst_candidates = list(sessions_dir.rglob("rollout-*.jsonl.zst"))
        if archived_dir.is_dir():
            zst_candidates.extend(archived_dir.glob("rollout-*.jsonl.zst"))
        zst_files = sorted(
            (p for p in zst_candidates if p.stat().st_size > 0),
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        jsonl_files = sorted(
            (p for p in sessions_dir.rglob("rollout-*.jsonl") if p.stat().st_size > 0),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        sample_paths = []
        seen = set()
        for p in zst_files[:5] + sorted(zst_files, key=lambda x: x.stat().st_mtime, reverse=True)[:5] + jsonl_files[:5]:
            sp = str(p)
            if sp not in seen:
                seen.add(sp)
                sample_paths.append((sp, p.stat().st_mtime))
        if not sample_paths:
            self.skipTest("no codex rollout files found")

        batch_rust = _xy_native.parse_codex_rollout_batch(sample_paths)
        self.assertEqual(len(batch_rust), len(sample_paths))
        for (sp, mt), r_rust in zip(sample_paths, batch_rust):
            r_py = stats_api._codex_parse_file_py(sp, mt)
            self.assertEqual(r_rust, r_py, f"Codex parity mismatch on real file: {sp}")


if __name__ == "__main__":
    unittest.main()
