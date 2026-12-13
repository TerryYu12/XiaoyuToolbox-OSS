"""Extracted disk-only fh parity from fb2127d test_rust_native.py.

Synthetic temporary directories only; no production data, no cleaner writes
beyond test fixtures and their teardown.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import _xy_native
except (ImportError, OSError):
    _xy_native = None
from diskcleaner import scanner, spacesniffer
from diskcleaner.rules import Rule


class TestScannerParity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xy_rust_scan_")
        # Build deep nested directory tree (depth > 4 to hit both parallel and iterative paths)
        self.deep = os.path.join(self.tmp, "a", "b", "c", "d", "e", "f")
        os.makedirs(self.deep, exist_ok=True)
        self.empty_dir = os.path.join(self.tmp, "empty_sub")
        os.makedirs(self.empty_dir, exist_ok=True)
        self.files_dir = os.path.join(self.tmp, "logs")
        os.makedirs(self.files_dir, exist_ok=True)

        entries = [
            (os.path.join(self.tmp, "root.bin"), 2048),
            (os.path.join(self.tmp, "tiny.txt"), 128),
            (os.path.join(self.deep, "deep_big.dat"), 4096),
            (os.path.join(self.deep, "deep_small.dat"), 512),
            (os.path.join(self.files_dir, "app1.log"), 3072),
            (os.path.join(self.files_dir, "app2.log"), 3072),
            (os.path.join(self.files_dir, "sub", "nested.log"), 8192),
        ]
        for path, size in entries:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"x" * size)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scan_parity_python_vs_rust(self):
        res_rust = scanner.scan(self.tmp, use_cache=False, collect_min_size=1024)
        with patch.object(scanner, "_NATIVE", None):
            res_py = scanner.scan(self.tmp, use_cache=False, collect_min_size=1024)

        self.assertEqual(res_rust.total_size, res_py.total_size)
        self.assertEqual(res_rust.nfiles, res_py.nfiles)
        self.assertEqual(res_rust.stats, res_py.stats)
        self.assertEqual(res_rust.aggregated, res_py.aggregated)
        self.assertEqual(
            {(p, sz) for p, sz, _ in res_rust.files},
            {(p, sz) for p, sz, _ in res_py.files},
        )

    def test_fast_walk_and_spacesniffer_parity(self):
        bf_rust = []
        r_rust = scanner._fast_walk_dir(self.tmp, collect_min_size=1024, big_files=bf_rust)
        bf_py = []
        with patch.object(scanner, "_NATIVE", None):
            r_py = scanner._fast_walk_dir(self.tmp, collect_min_size=1024, big_files=bf_py)

        self.assertEqual(r_rust[:3], r_py[:3])
        self.assertAlmostEqual(r_rust[3], r_py[3], places=2)
        self.assertEqual({(p, sz) for p, sz, _ in bf_rust}, {(p, sz) for p, sz, _ in bf_py})

        spacesniffer._DIR_STATS_CACHE.clear()
        ss_rust = spacesniffer._fast_dir_stats(self.tmp)
        spacesniffer._DIR_STATS_CACHE.clear()
        with patch.object(spacesniffer, "_NATIVE", None):
            ss_py = spacesniffer._fast_dir_stats(self.tmp)
        self.assertEqual(ss_rust[:3], ss_py[:3])
        self.assertAlmostEqual(ss_rust[3], ss_py[3], places=2)

    def test_top_files_parity(self):
        top_rust = scanner.top_files(self.tmp, n=4, min_size=1024)
        with patch.object(scanner, "_NATIVE", None):
            top_py = scanner.top_files(self.tmp, n=4, min_size=1024)
        self.assertEqual(top_rust, top_py)

    def test_top_files_limits_threshold_and_path_ties(self):
        # Ties cross the parallel/iterative boundary and include non-ASCII paths.
        root = Path(self.tmp) / "top"
        files = []
        for relative, size in (("a/file", 5), ("b/sub/deep/x/y/z", 5),
                               ("甲/同名", 5), ("乙/同名", 5), ("large", 9), ("tiny", 1)):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * size)
            files.append((size, str(path)))
        files.sort(reverse=True)
        for n, threshold in ((0, 0), (1, 5), (3, 5), (4, 5), (80, 5), (80, 10)):
            with self.subTest(n=n, threshold=threshold):
                expected = [item for item in files if item[0] >= threshold][:n]
                self.assertEqual(scanner.top_files(str(root), n, threshold), expected)
                with patch.object(scanner, "_NATIVE", None):
                    self.assertEqual(scanner.top_files(str(root), n, threshold), expected)

    def test_top_files_skips_symlinked_targets(self):
        root = Path(self.tmp) / "top-links"
        root.mkdir()
        local = root / "keep"
        local.write_bytes(b"x")
        outside = Path(self.tmp) / "outside"
        outside.mkdir()
        external = outside / "large"
        external.write_bytes(b"x" * 42)
        try:
            (root / "dir_link").symlink_to(outside, target_is_directory=True)
            (root / "file_link").symlink_to(external)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        self.assertEqual(scanner.top_files(str(root), 80, 0), [(1, str(local))])

    def test_targeted_scan_parity(self):
        # Mix directory recursive target, children_only target, and single file target
        fake_rules = [
            Rule(
                id="r-dir",
                category="logs",
                title="Logs",
                pattern=self.files_dir.replace("\\", "/") + "/**",
                risk="safe",
                match_dir=True,
                list_children_only=True,
            ),
            Rule(
                id="r-deep",
                category="temp",
                title="Deep",
                pattern=os.path.join(self.tmp, "a").replace("\\", "/") + "/**",
                risk="safe",
                match_dir=True,
                list_children_only=False,
            ),
            Rule(
                id="r-file",
                category="temp",
                title="RootFile",
                pattern=os.path.join(self.tmp, "root.bin").replace("\\", "/"),
                risk="safe",
                match_dir=False,
            ),
        ]
        res_rust = scanner.targeted_scan(self.tmp, rules=fake_rules, collect_min_size=1024)
        with patch.object(scanner, "_NATIVE", None):
            res_py = scanner.targeted_scan(self.tmp, rules=fake_rules, collect_min_size=1024)

        self.assertEqual(res_rust.total_size, res_py.total_size)
        self.assertEqual(res_rust.nfiles, res_py.nfiles)
        self.assertEqual(res_rust.ndirs, res_py.ndirs)
        self.assertEqual(res_rust.stats, res_py.stats)
        self.assertEqual(res_rust.aggregated, res_py.aggregated)
        self.assertEqual(
            {(p, sz) for p, sz, _ in res_rust.files},
            {(p, sz) for p, sz, _ in res_py.files},
        )

    @unittest.skipUnless(os.name == "nt", "NTFS junction test is Windows-only")
    def test_windows_junction_not_double_counted(self):
        target = os.path.join(self.tmp, "a")
        junc = os.path.join(self.tmp, "a_junction")
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", junc, target],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.skipTest(f"mklink /J unavailable: {proc.stderr or proc.stdout}")
        try:
            res = scanner.scan(self.tmp, use_cache=False, collect_min_size=1024)
            # Total size must NOT include the target tree twice
            self.assertEqual(res.total_size, 2048 + 128 + 4096 + 512 + 3072 + 3072 + 8192)
            self.assertTrue(any("a_junction" in p for p in res.reparse_skipped))

            # The richer Windows reparse taxonomy stays with os.scandir.
            # Compare the whole tree with the pre-batch extension path;
            # Python 3.11 and 3.12 differ on os.path.isjunction availability.
            from types import SimpleNamespace
            self.assertIsNone(_xy_native.treemap_entries(self.tmp, 0))
            with patch.dict(spacesniffer._CACHE, clear=True), \
                 patch.dict(spacesniffer._DIR_STATS_CACHE, clear=True):
                actual = spacesniffer.get_spacesniffer_tree(self.tmp, min_size=0)
            old_extension = SimpleNamespace(walk_dir_fast=_xy_native.walk_dir_fast)
            with patch.object(spacesniffer, "_NATIVE", old_extension), \
                 patch.dict(spacesniffer._CACHE, clear=True), \
                 patch.dict(spacesniffer._DIR_STATS_CACHE, clear=True):
                self.assertEqual(actual, spacesniffer.get_spacesniffer_tree(self.tmp, min_size=0))
        finally:
            # Remove junction safely without touching target contents
            subprocess.run(["cmd", "/c", "rmdir", junc], capture_output=True)


class TestNativeTreemapParity(unittest.TestCase):
    def test_tree_route_ties_folded_counts_and_fallback(self):
        from types import SimpleNamespace
        from diskcleaner import api

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "工作区"
            root.mkdir()
            for name, size in [
                ("留.txt", 128), ("equal.txt", 128), ("small.txt", 11), ("empty.txt", 0),
                ("a目录/a.log", 128), ("z目录/z.log", 128),
                ("collapsed/a.bin", 7), ("collapsed/sub/b.bin", 5),
                ("project/Cargo.toml", 23), ("project/code.rs", 132),
            ]:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"x" * size if name != "project/Cargo.toml" else b'name = "parity"\n')
            (root / "empty").mkdir()
            if os.name != "nt":
                os.symlink(root / "a目录", root / "dir-link", target_is_directory=True)
                os.symlink(root / "equal.txt", root / "file-link")

            native = spacesniffer._NATIVE
            old_extension = SimpleNamespace(walk_dir_fast=native.walk_dir_fast) if native else None
            for min_size in (0, 128, 129, -1, 2**135):
                body = {"path": str(root), "depth": 2, "min_size": min_size}
                def run(impl):
                    with patch.object(spacesniffer, "_NATIVE", impl), \
                         patch.dict(spacesniffer._CACHE, clear=True), \
                         patch.dict(spacesniffer._DIR_STATS_CACHE, clear=True):
                        first = api.dispatch("POST", "/api/cleaner/spacesniffer/tree", body)
                        second = api.dispatch("POST", "/api/cleaner/spacesniffer/tree", body)
                        self.assertIs(first[2], second[2])
                        return first

                actual = run(native)
                self.assertEqual(actual[:2], (True, 200))
                self.assertEqual(actual, run(None))
                self.assertEqual(actual, run(old_extension))
                self.assertEqual(actual[2]["file_count"], 10)
                self.assertEqual(actual[2]["dir_count"], 6)
                if min_size == 128:
                    children = actual[2]["children"]
                    ties = [x["is_dir"] for x in children if x["size"] == 128]
                    self.assertEqual(ties, [True, True, False, False])
                    misc = children[-1]
                    self.assertEqual((misc["size"], misc["file_count"]), (23, 5))
                    self.assertTrue(children[0]["is_project"])

    @unittest.skipIf(os.name == "nt", "requires POSIX raw filenames")
    def test_raw_path_names_round_trip_to_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = os.fsencode(tmp) + b'/raw-\xff.bin'
            with open(raw, 'wb') as fp:
                fp.write(b"x")
            if _xy_native is not None:
                self.assertIsNone(_xy_native.treemap_entries(tmp, 0))
            with patch.dict(spacesniffer._CACHE, clear=True):
                out = spacesniffer.get_spacesniffer_tree(tmp, min_size=0)
            self.assertEqual(os.fsencode(out["children"][0]["path"]), raw)





class TestPhaseBReadOnlyContracts(unittest.TestCase):
    def test_windows_drive_and_unc_reparse_contract(self):
        # The Windows filesystem branch is simulated, not a real NTFS junction.
        junction = r"D:\样本\课程 Junction"
        symlink = r"\\若干主机\Share\联接入口"
        ordinary = r"D:\样本\正常文件.txt"
        with patch.object(scanner.os.path, "islink", side_effect=lambda p: p == symlink), \
                patch.object(scanner, "_ISJUNCTION", side_effect=lambda p: p == junction):
            self.assertTrue(scanner.is_reparse(junction))
            self.assertTrue(scanner.is_reparse(symlink))
            self.assertFalse(scanner.is_reparse(ordinary))

    def test_disk_scan_status_result_leaves_source_file_contents_untouched(self):
        import copy
        import hashlib
        import time
        from diskcleaner import api, profiler, rules, winapp2

        def forbidden(*args, **kwargs):
            raise AssertionError("test must not invoke clean, recycle, shell, or other write actions")

        def fingerprints(root):
            return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in root.rglob("*") if p.is_file()}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "中文路径 样本"
            root.mkdir()
            seeded = {"正常.txt": b"keep", "是缓存.pyc": b"fixture cache", "零字节.txt": b""}
            for name, data in seeded.items():
                (root / name).write_bytes(data)
            before = fingerprints(root)
            scoped = [rules.Rule("p", "dev", "safe", "fixture", "**/*.pyc",
                                 match_dir=False, allow_in_protected=True)]
            with patch.object(api, "STATE", copy.deepcopy(api.STATE)), \
                    patch.object(api, "ALL_RULES", scoped), \
                    patch.object(api, "clean", side_effect=forbidden), \
                    patch.object(api, "empty_recycle_bin", side_effect=forbidden), \
                    patch.object(api, "reveal_in_explorer", side_effect=forbidden), \
                    patch.object(api, "launch_native_spacesniffer", side_effect=forbidden), \
                    patch.object(profiler, "enrich_candidates"), \
                    patch.object(scanner, "_cache_path", return_value=str(Path(tmp) / "scratch-cache.json")), \
                    patch.object(winapp2, "get_winapp2_rules", return_value=[]):
                self.assertEqual(api.dispatch("POST", "/api/cleaner/scan", {"roots": [str(root)]})[:2], (True, 200))
                end = time.monotonic() + 8
                while time.monotonic() < end:
                    _, _, state = api.dispatch("GET", "/api/cleaner/status", {})
                    self.assertIsNone(state["error"])
                    if state["has_result"] and not state["scanning"]:
                        break
                    time.sleep(0.01)
                else:
                    self.fail("scan did not finish")
                handled, status, result = api.dispatch("GET", "/api/cleaner/result", {})
                self.assertEqual((handled, status), (True, 200))
                self.assertEqual(result["nfiles"], len(seeded))
                self.assertEqual(result["summary"]["total_selected"], 0)
                self.assertEqual(fingerprints(root), before)
