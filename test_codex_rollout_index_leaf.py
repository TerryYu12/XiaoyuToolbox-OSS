"""Offline rollout-index contracts; the upstream mock consumers are excluded."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import codex_rollout_index as index


class RolloutIndexTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sessions = self.root / "sessions"
        self.archived = self.root / "archived"
        self.day = self.sessions / "2026" / "12" / "11"
        self.day.mkdir(parents=True)
        self.archived.mkdir()
        index.invalidate_cache()
        self.addCleanup(index.invalidate_cache)

    def write(self, path, payload=b"test"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return str(path)

    def backend(self):
        native = getattr(index._xy_native, "codex_rollout_entries", None)
        if native is None:
            self.skipTest("no newer Rust extension")
        return native

    def test_native_and_python_same_paths_order_mtime_and_size(self):
        native = self.backend()
        approved = {
            self.write(self.day / "rollout-汉字.jsonl"),
            self.write(self.day / "rollout-.jsonl", b"a longer sample"),
            self.write(self.sessions / "odd" / "non-date" / "layout" / "rollout-extra.jsonl"),
            self.write(self.archived / "rollout-archive.jsonl"),
        }
        upper = self.write(self.day / "ROLLOUT-case.JSONL")
        if os.name == "nt":
            approved.add(upper)
        weird_stat = self.day / "rollout-.jsonl"
        os.utime(weird_stat, ns=(1_770_000_000_831_292_100, 1_770_000_000_831_292_100))
        self.write(self.day / ".rollout-hidden.jsonl")
        self.write(self.sessions / ".hidden" / "12" / "11" / "rollout-hidden.jsonl")
        self.write(self.day / "too" / "deep" / "rollout-too-deep.jsonl")
        self.write(self.archived / "nested" / "rollout-not-direct.jsonl")
        self.write(self.day / "rollout-.jsonl.backup")
        for archived in (str(self.archived), ""):
            with self.subTest(archived=bool(archived)):
                args = str(self.sessions), archived
                py_result = index._scan_rollouts_python(*args, include_archived=bool(archived))
                self.assertEqual(native(*args), py_result)
                expected = approved if archived else {p for p in approved if str(self.sessions) in p}
                self.assertEqual({row[0] for row in py_result}, expected)
                with patch.object(index, "_scan_rollouts_python", side_effect=AssertionError("unexpected fallback")):
                    self.assertEqual(index.list_rollout_entries(*args, ttl=0), py_result)
        self.assertEqual(native(str(self.root / "missing"), ""), [])

    def test_late_fallback_and_older_extension(self):
        self.write(self.day / "rollout-a.jsonl")
        args = str(self.sessions), str(self.archived)
        expected = index._scan_rollouts_python(*args, include_archived=True)
        for ext in (None, SimpleNamespace(), SimpleNamespace(codex_rollout_entries=lambda *_: None)):
            with self.subTest(ext=ext), patch.object(index, "_xy_native", ext):
                self.assertEqual(index.list_rollout_entries(*args, ttl=0), expected)
        # Noncanonical spelling stays with Python's pathname semantics.
        spelling = str(self.sessions) + os.sep
        with patch.object(index, "_xy_native", SimpleNamespace(codex_rollout_entries=lambda *_: self.fail("should fall back"))):
            self.assertEqual(index.list_rollout_entries(spelling, ttl=0), expected)

    def test_symlinks_followed_and_dangling_skipped(self):
        native = self.backend()
        target = self.root / "external"
        actual = Path(self.write(target / "rollout-real.jsonl"))
        folder = self.sessions / "2026" / "12" / "linked-directory"
        try:
            (self.day / "rollout-alias.jsonl").symlink_to(actual)
            (self.day / "rollout-dangling.jsonl").symlink_to(self.root / "missing")
            folder.symlink_to(target, target_is_directory=True)
        except OSError as e:
            self.skipTest(f"symlink creation unavailable: {e}")
        expected = index._scan_rollouts_python(str(self.sessions), None, False)
        self.assertEqual(native(str(self.sessions), ""), expected)
        self.assertEqual({Path(p).name for p, _, _ in expected}, {"rollout-real.jsonl", "rollout-alias.jsonl"})


    def test_standalone_ttl_invalidation_and_safe_detached_results(self):
        active = self.write(self.day / "rollout-active.jsonl")
        archived = self.write(self.archived / "rollout-archive.jsonl")
        sessions, archive = str(self.sessions), str(self.archived)
        with patch.object(index.time, "time", return_value=100.0) as now:
            first = index.list_rollout_entries(sessions, archive)
            self.assertCountEqual([row[0] for row in first], [active, archived])
            first.clear()
            second = self.write(self.day / "rollout-new.jsonl")
            self.assertCountEqual(index.list_rollout_paths(sessions, archive), [active, archived])
            self.assertCountEqual(
                index.list_rollout_paths(sessions, archive, include_archived=False),
                [active, second],
            )
            index.invalidate_cache()
            self.assertCountEqual(index.list_rollout_paths(sessions, archive), [active, archived, second])
            third = self.write(self.day / "rollout-after-ttl.jsonl")
            now.return_value = 105.0
            self.assertCountEqual(index.list_rollout_paths(sessions, archive), [active, archived, second, third])

    def test_include_zst_parity_and_stem_dedup(self):
        native = self.backend()
        same_plain = self.write(self.day / "rollout-same.jsonl")
        same_zst = self.write(self.day / "rollout-same.jsonl.zst")
        only_zst = self.write(self.day / "rollout-only.jsonl.zst")
        arch_zst = self.write(self.archived / "rollout-arch.jsonl.zst")
        sessions, archive = str(self.sessions), str(self.archived)

        py_plain = index._scan_rollouts_python(sessions, archive, True, include_zst=False)
        self.assertEqual({r[0] for r in py_plain}, {same_plain})
        self.assertEqual(native(sessions, archive, False), py_plain)

        py_zst = index._scan_rollouts_python(sessions, archive, True, include_zst=True)
        self.assertEqual({r[0] for r in py_zst}, {same_plain, only_zst, arch_zst})
        self.assertNotIn(same_zst, {r[0] for r in py_zst})
        self.assertEqual(native(sessions, archive, True), py_zst)

        # Legacy 2-arg native extension falls back cleanly on include_zst=True
        with patch.object(index, "_xy_native", SimpleNamespace(codex_rollout_entries=lambda s, a: [(s, 0.0, 0)])):
            res = index.list_rollout_entries(sessions, archive, include_zst=True, ttl=0)
            self.assertEqual(res, py_zst)
