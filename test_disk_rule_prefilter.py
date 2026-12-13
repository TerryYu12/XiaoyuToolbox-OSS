"""Read-only disk file prefilter: candidate parity, policy and optional-extension fallback."""
import copy
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

from diskcleaner import analyzer, api, profiler, rules, scanner, winapp2


NATIVE = scanner._NATIVE
HAS_FILTER = hasattr(NATIVE, "DiskFilePrefilter")


class DiskRulePrefilterTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"SystemDrive": "C:"}))
        self.enterContext(patch.object(rules, "_PROTECTED_RES", []))

    def test_small_batch_old_module_and_pure_python(self):
        rule = rules.Rule("log", "dev", "safe", "logs", "**/*.log")
        rule.compile()
        data = [("x/no.bin", 1023, 0), ("x/no.bin", 1024, 0), ("x/世界.log", 2048, 1)]
        for extension in [None, object(), NATIVE]:
            with self.subTest(ext=extension), patch.object(scanner, "_NATIVE", extension):
                self.assertEqual([r[0] for r in analyzer._possible_files(iter(data), [rule], 1024)],
                                 [data[1][0], data[2][0]])

    def test_factory_failure_stream_replays_each_row_once(self):
        class Broken:
            def __init__(self, _): pass
            def possible(self, paths): raise RuntimeError("failed conversion")
        rule = rules.Rule("rule", "dev", "safe", "C", "**/cache/**")
        rule.compile()
        data = [(f"x/{i}.json", 1024+i, i) for i in range(1137)]
        with patch.object(scanner, "_NATIVE", types.SimpleNamespace(DiskFilePrefilter=Broken)):
            rows = list(analyzer._possible_files(iter(data), [rule], 1024))
        self.assertEqual([r[:3] for r in rows], data)

    def test_wildcard_or_nonstandard_rule_skips_prefilter(self):
        class Custom(rules.Rule): pass
        def fail(_): raise AssertionError("native shortcut used without a literal guarantee")
        data = [(f"x/{i}.bin", 2000, 0) for i in range(520)]
        for rule in [rules.Rule("all", "app", "review", "?", "**/*"),
                     Custom("custom", "app", "review", "x", "**/*.log")]:
            rule.compile()
            with patch.object(scanner, "_NATIVE", types.SimpleNamespace(DiskFilePrefilter=fail)):
                self.assertEqual([r[:3] for r in analyzer._possible_files(iter(data), [rule], 0)], data)

    @unittest.skipUnless(HAS_FILTER, "requires newly built optional Rust extension")
    def test_bytes_unicode_surrogate_and_batch_fallback(self):
        native = NATIVE.DiskFilePrefilter(["缓存", ".log", "ß"])
        self.assertEqual(native.possible(["cache", "a缓存b", "ss", "ß", "aa.log", "a.LOG"]), [1,3,4])
        rule = rules.Rule("x", "app", "safe", "x", "**/*.log")
        rule.compile()
        data = [("x/no.bin", 1024, 0)] * 512 + [("x/\udc80.log", 1024, 0)] * 70
        out = list(analyzer._possible_files(iter(data), [rule], 0))
        self.assertEqual([r[:3] for r in out], data[512:])

    @unittest.skipUnless(HAS_FILTER, "requires newly built optional Rust extension")
    def test_risk_exclusions_privileges_grouping_and_keep_latest(self):
        r = rules.Rule
        rs = [
            r("safe", "dev", "safe", "log", "**/*.log", exclude_patterns=["**/excluded/**"]),
            r("caution", "dev", "caution", "private", "**/sensitive/*.log"),
            r("second", "dev", "caution", "tie", "**/sensitive/*.log"),
            r("admin", "system", "review", "elevated", "**/*.adm", needs_admin=True, allow_in_protected=True),
            r("aged", "dev", "review", "old", "**/*.old", min_age_days=7),
            r("validated", "dev", "review", "checked", "**/*.val", validator=lambda p,d: "accept" in p),
            r("electron-dist-old", "project", "review", "keep two", "**/dist/*.exe", match_dir=False),
        ]
        now = 1720000000.
        root = "c:/users/sample/work"
        names = (["sensitive/dupe.log", "excluded/no.log", "elevate.adm", "yes.old", "recent.old",
                  "accept.val", "reject.val", "dist/one.exe", "dist/two.exe", "dist/three.exe"]
                 + [f"缓存/z{i}.log" for i in range(6)])
        data = [(f"{root}/blank/{i}.bin", 3000, now) for i in range(600)]
        data.extend((f"{root}/{p}", 2048+i, now if p=="recent.old" else now-86400*10+i)
                    for i,p in enumerate(names))
        data.extend([("c:/windows/normal.log", 9000, now), ("c:/windows/guard.adm", 8000, now)])
        res = scanner.ScanResult("c:/", 0, sum(r[1] for r in data), len(data), 1,
                                 files=data, files_complete=True)
        for admin in [False, True]:
            outcomes = []
            for module in [None, NATIVE]:
                locked = {}
                with patch.object(scanner, "_NATIVE", module), patch.object(profiler, "enrich_candidates"), \
                     patch.object(analyzer.time, "time", return_value=now):
                    result = analyzer.analyze(res, rules=rs, admin=admin, locked_stats=locked)
                outcomes.append(([c.to_dict() for c in result], analyzer.summarize(result), locked))
            self.assertEqual(outcomes[0], outcomes[1])
            rows, summary, locked = outcomes[1]
            actual = {p for c in rows for p in ([v[0] for v in c["group_paths"]] if c["is_group"] else [c["path"]])}
            wanted = [v for v in names if v not in ("excluded/no.log", "recent.old", "reject.val",
                                                    "dist/two.exe", "dist/three.exe", "elevate.adm")]
            expected = {f"{root}/{v}" for v in wanted}
            if admin: expected |= {f"{root}/elevate.adm", "c:/windows/guard.adm"}
            self.assertEqual(actual, expected)
            self.assertEqual(locked, {} if admin else {"count":2, "size":8000+2050})
            self.assertEqual([c["rule_id"] for c in rows if c["risk"]=="caution"], ["caution"])
            self.assertTrue(all(not c["selected"] for c in rows))
            self.assertEqual(summary["total_selected"], 0)

    @unittest.skipUnless(HAS_FILTER, "requires newly built optional Rust extension")
    def test_read_only_http_scan_status_and_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"sample"
            root.mkdir()
            for i in range(230):
                suffix = "pyc" if i % 10 == 0 else "txt"
                (root / f"unit-{i}.{suffix}").write_bytes(bytes(2048 + i))
            # Both walks use the same read-only native scanner/order; vary only rule prefilter.
            class OldBuild:
                scan_tree = staticmethod(NATIVE.scan_tree)
            # On Windows the test directory may itself be inside a cleanup rule's scope (Temp).
            scoped = [rules.Rule("pyc", "dev", "safe", "fixture", "**/*.pyc",
                                 match_dir=False, allow_in_protected=True)]
            self.enterContext(patch.object(api, "STATE", copy.deepcopy(api.STATE)))
            self.enterContext(patch.object(api, "ALL_RULES", scoped))
            results = []
            for module in [OldBuild, NATIVE]:
                with patch.object(scanner, "_NATIVE", module), patch.object(profiler,"enrich_candidates"), \
                     patch.object(scanner,"_cache_path", return_value=str(Path(tmp)/"cache.json")), \
                     patch.object(winapp2,"get_winapp2_rules",return_value=[]):
                    handled,status,_ = api.dispatch("POST","/api/cleaner/scan",{"roots":[str(root)]})
                    self.assertEqual((handled,status),(True,200))
                    deadline=time.monotonic()+30
                    while time.monotonic()<deadline:
                        _,_,state=api.dispatch("GET","/api/cleaner/status",{})
                        self.assertIsNone(state["error"])
                        if not state["scanning"] and state["has_result"]: break
                        time.sleep(.01)
                    handled,status,result=api.dispatch("GET","/api/cleaner/result",{})
                    self.assertEqual((handled,status),(True,200))
                    self.assertEqual(result["nfiles"],230)
                    self.assertEqual(result["summary"]["total_selected"],0)
                    self.assertEqual(result["candidates"][0]["group_count"],23)
                    result["elapsed"]=result["drives"][0]["elapsed"]=0 # timing only
                    results.append(result)
            self.assertEqual(results[0],results[1])


if __name__ == "__main__":
    unittest.main()
