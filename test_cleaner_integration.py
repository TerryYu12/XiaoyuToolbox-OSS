# -*- coding: utf-8 -*-
"""磁盘清理模块与 stats_server 集成测试。"""
import os
import sys
import unittest
import tempfile
import shutil
import time

from diskcleaner import api as cleaner_api
from diskcleaner.scanner import targeted_scan, scan
from diskcleaner.analyzer import analyze, summarize
from diskcleaner.cleaner import clean, is_protected, is_project_protected, _in_runtime_tree
from diskcleaner import rules, perm, winapp2, protection


class TestCleanerIntegration(unittest.TestCase):

    def test_api_dispatch_namespace(self):
        # 验证 /api/cleaner/* 命名空间路由分发
        handled, code, payload = cleaner_api.dispatch("GET", "/api/cleaner/drives", {})
        self.assertTrue(handled)
        self.assertEqual(code, 200)
        self.assertIn("drives", payload)
        self.assertIn("is_admin", payload)
        self.assertIn("has_winapp2", payload)

        handled, code, payload = cleaner_api.dispatch("GET", "/api/cleaner/status", {})
        self.assertTrue(handled)
        self.assertEqual(code, 200)
        self.assertIn("scanning", payload)
        self.assertIn("roots", payload)

        handled, code, payload = cleaner_api.dispatch("GET", "/api/cleaner/rules", {})
        self.assertTrue(handled)
        self.assertEqual(code, 200)
        self.assertGreaterEqual(payload["count"], 40)

        handled, code, payload = cleaner_api.dispatch("GET", "/api/cleaner/winapp2_info", {})
        self.assertTrue(handled)
        self.assertEqual(code, 200)
        self.assertIn("exists", payload)

    def test_self_protection_runtime_tokens(self):
        # 验证 onefile 运行时解压目录与工具箱保护
        self.assertTrue(rules.in_protected_zone(r"C:\Users\test\AppData\Local\Temp\_MEI123456\test.pyd"))
        self.assertTrue(rules.in_protected_zone(r"C:\Users\test\AppData\Local\Temp\pyinstaller-abc\test.exe"))
        self.assertTrue(_in_runtime_tree(r"C:\Users\test\AppData\Local\Temp\_MEI123456"))
        self.assertTrue(_in_runtime_tree(r"C:\Users\test\AppData\Local\Temp\xiaoyutoolbox_tmp"))
        self.assertTrue(is_protected("C:/Windows/System32"))
        self.assertTrue(is_protected("C:/Program Files"))

    def test_sandbox_scan_and_clean_dryrun(self):
        # 在临时目录中构建沙箱文件
        temp_dir = tempfile.mkdtemp(prefix="xy_cleaner_test_")
        try:
            pycache_dir = os.path.join(temp_dir, "proj", "__pycache__")
            os.makedirs(pycache_dir, exist_ok=True)
            dummy_file = os.path.join(pycache_dir, "test.pyc")
            with open(dummy_file, "wb") as f:
                f.write(b"x" * 2048)

            # 扫描与分析
            res = scan(temp_dir)
            self.assertGreaterEqual(res.nfiles, 1)

            cands = analyze(res, include_files=True)
            self.assertGreaterEqual(len(cands), 1)
            cand_paths = [c.path for c in cands]
            self.assertTrue(any("test.pyc" in p or "__pycache__" in p for p in cand_paths))

            # 标记选中（cleaner 默认全不勾选安全策略）
            for c in cands:
                c.selected = True

            # Dry-run 清理
            report = clean(cands, dry_run=True, use_trash=False)
            self.assertTrue(report.dry_run)
            self.assertGreaterEqual(report.total_freed, 2048)
            # 验证文件仍然存在（dry-run 未真删）
            self.assertTrue(os.path.exists(dummy_file))
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_profiler_and_origin_inspection(self):
        # 验证智能文件夹画像与归属溯源引擎
        from diskcleaner.analyzer import Candidate
        from diskcleaner.profiler import enrich_candidate, enrich_candidates

        # 1. 验证 Gradle 发行版与本地项目关联识别
        cand_gradle = Candidate(
            path=r"C:\Users\11\.gradle\wrapper\dists\gradle-8.14.4-bin",
            size=150 * 1024 * 1024,
            is_dir=True,
            rule_id="gradle-dists",
            title="Gradle 发行版"
        )
        enrich_candidate(cand_gradle)
        self.assertEqual(cand_gradle.owner_app, "Gradle 构建工具")
        self.assertIn("Wrapper", cand_gradle.cache_type)
        self.assertTrue(len(cand_gradle.purpose) > 0)
        self.assertTrue(len(cand_gradle.recreate_cost) > 0)
        # 验证是否成功溯源到 LunarCore 或说明
        self.assertTrue("LunarCore" in cand_gradle.insight or "正被" in cand_gradle.insight or "项目" in cand_gradle.insight)

        # 2. 验证 Chrome 缓存画像
        cand_chrome = Candidate(
            path=r"C:\Users\test\AppData\Local\Google\Chrome\User Data\Default\Cache",
            size=500 * 1024 * 1024,
            is_dir=True,
            rule_id="chrome-cache",
            title="Chrome 缓存"
        )
        enrich_candidate(cand_chrome)
        self.assertEqual(cand_chrome.owner_app, "Google Chrome 浏览器")
        self.assertIn("网页", cand_chrome.cache_type)

        # 3. 验证序列化输出
        d = cand_gradle.to_dict()
        self.assertIn("owner_app", d)
        self.assertIn("cache_type", d)
        self.assertIn("purpose", d)
        self.assertIn("recreate_cost", d)
        self.assertIn("advice", d)
        self.assertIn("insight", d)

    def test_ai_workspace_and_critical_cache_protection(self):
        # 1. AI 工具状态目录前后护栏保持一致
        for p in (
            r"C:\Users\test\.claude\projects\foo\session.jsonl",
            r"C:\Users\test\.gemini\antigravity\brain\x.md",
            r"C:\Users\test\.hermes\state.db",
            r"C:\Users\test\.openclaw\config.json",
            r"C:\Users\test\.ssh\id_ed25519",
        ):
            self.assertTrue(rules.in_protected_zone(p), p)
            self.assertTrue(is_protected(p), p)

        # 2. 关键开发/AI/显卡缓存不再标为 safe（避免一键全选误清）
        for rid in ("uv-cache", "pip-cache", "npm-cache", "nvidia-dxcache", "d3dscache", "py-cache", "pyc-files"):
            self.assertNotEqual(rules.RULES_BY_ID[rid].risk, "safe", rid)
        self.assertGreaterEqual(rules.RULES_BY_ID["user-temp"].min_age_days, 7)

        # 3. .noclean 标记与 AI 工作区核心文件保护
        temp_dir = tempfile.mkdtemp(prefix="xy_noclean_test_")
        orig_local = os.environ.get("LOCALAPPDATA")
        fake_local = tempfile.mkdtemp(prefix="xy_localappdata_")
        try:
            os.environ["LOCALAPPDATA"] = fake_local
            ws_dir = os.path.join(temp_dir, "ai_ws")
            os.makedirs(os.path.join(ws_dir, "__pycache__"), exist_ok=True)
            with open(os.path.join(ws_dir, "AGENTS.md"), "w", encoding="utf-8") as f:
                f.write("# rules")
            with open(os.path.join(ws_dir, "__pycache__", "mod.pyc"), "wb") as f:
                f.write(b"x" * 2048)

            self.assertTrue(is_project_protected(ws_dir)[0])
            self.assertTrue(is_project_protected(os.path.join(ws_dir, "AGENTS.md"))[0])

            # 未放 .noclean 前，工作区内的 __pycache__ 风险至少为 review 且带 AI 工作区标记
            res = scan(temp_dir)
            cands = analyze(res, include_files=True)
            self.assertTrue(any("__pycache__" in c.path for c in cands))
            for c in cands:
                self.assertNotEqual(c.risk, "safe")
                self.assertTrue(c.is_ai_workspace)

            # 放置 .noclean 后，扫描分析整子树剪枝，且 clean() 强制跳过
            with open(os.path.join(ws_dir, ".noclean"), "w", encoding="utf-8") as f:
                f.write("")
            cands_after = analyze(res, include_files=True)
            self.assertEqual(len(cands_after), 0)
            for c in cands:
                c.selected = True
            rep = clean(cands, dry_run=True, use_trash=False)
            self.assertEqual(rep.total_freed, 0)
            self.assertEqual(rep.total_skipped, len(cands))

            # 4. API 白名单增删闭环
            handled, code, payload = cleaner_api.dispatch(
                "POST", "/api/cleaner/protect_path", {"path": ws_dir, "action": "add"}
            )
            self.assertTrue(handled)
            self.assertEqual(code, 200)
            self.assertTrue(payload["ok"])
            self.assertIn(os.path.normpath(ws_dir), protection.get_protected_paths())

            handled, code, payload = cleaner_api.dispatch("GET", "/api/cleaner/protected_paths", {})
            self.assertTrue(handled)
            self.assertEqual(code, 200)
            self.assertIn(os.path.normpath(ws_dir), payload["paths"])

            handled, code, payload = cleaner_api.dispatch(
                "POST", "/api/cleaner/protect_path", {"path": ws_dir, "action": "remove"}
            )
            self.assertTrue(handled)
            self.assertEqual(code, 200)
            self.assertEqual(protection.get_protected_paths(), [])
        finally:
            if orig_local is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = orig_local
            shutil.rmtree(temp_dir, ignore_errors=True)
            shutil.rmtree(fake_local, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

