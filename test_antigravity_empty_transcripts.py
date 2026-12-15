"""Antigravity 离线统计：空 transcript 的缓存只在同一文件版本内有效。"""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import stats_api as api


class TestEmptyTranscriptCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.brain = Path(tmp.name)
        self.ledger = {
            "historical": {"calls": 1, "input": 3, "output": 1, "cache_read": 0,
                           "models": {"sample": [1, 3, 1, 0]}},
        }
        scope = patch.multiple(api, ANTIGRAVITY_DB="", ANTIGRAVITY_CLI_DB="",
                               _AG_BRAIN_DIR=str(self.brain), _AG_CLI_BRAIN_DIR="")
        scope.start()
        self.addCleanup(scope.stop)
        # create=True 也允许同一组行为断言对旧版本运行。
        for name, value in (("_AG_EMPTY_TRANSCRIPTS", {}), ("_AG_EMPTY_TRANSCRIPT_LIMIT", 2)):
            p = patch.object(api, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        for name, value in (("_ls_info", (None, None)), ("_ag_load_cache", self.ledger),
                            ("_ag_save_cache", None)):
            p = patch.object(api, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def transcript(self, cid, amount=0):
        path = self.brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.record(amount), encoding="utf-8")
        return path

    @staticmethod
    def record(amount):
        return json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": amount,
                           "model": "sample", "created_at": "2026-12-11T10:00:00Z"}) + "\n"

    def test_repeated_offline_reads_and_append(self):
        path = self.transcript("new")
        with patch("builtins.open", wraps=open) as opened:
            self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
            self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
            self.assertEqual(opened.call_count, 1)
            self.assertNotIn("new", self.ledger)
            with path.open("a", encoding="utf-8") as f:
                f.write(self.record(7))
            for _ in range(2):
                res = api.antigravity_tokens()
                self.assertEqual((res["requests"], res["total_tokens"]), (2, 11))
            self.assertEqual(opened.call_count, 2)

    def test_failed_open_retried_without_a_file_change(self):
        self.transcript("new", 7)
        with patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
        self.assertEqual(api.antigravity_tokens()["total_tokens"], 11)

    def test_same_size_rewrite_with_new_timestamp(self):
        path = self.transcript("new")
        old = path.stat()
        self.assertEqual(api.antigravity_tokens()["requests"], 1)
        path.write_text(self.record(8), encoding="utf-8")
        self.assertEqual(path.stat().st_size, old.st_size)
        # 显式推进 mtime，避免依赖测试机的时钟分辨率。
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 2_000_000_000))
        self.assertEqual(api.antigravity_tokens()["total_tokens"], 12)

    def test_live_usage_is_not_masked_by_offline_empty_cache(self):
        self.transcript("new")
        self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
        steps = {"steps": [{"metadata": {"modelUsage": {"inputTokens": 8},
                                         "generatorModel": "sample",
                                         "createdAt": "2026-12-11T10:00:00Z"}}]}
        with patch.object(api, "_ls_info", return_value=(1, None)), \
             patch.object(api, "_sync_ag_model_map"), \
             patch.object(api, "_ls_call", return_value=steps) as rpc:
            for _ in range(2):
                result = api.antigravity_tokens()
                self.assertTrue(result["live"])
                self.assertEqual((result["requests"], result["total_tokens"]), (2, 12))
            rpc.assert_called_once_with("GetCascadeTrajectorySteps", {"cascadeId": "new"}, timeout=15)

    def test_handle_ctime_may_differ_from_path_ctime(self):
        self.transcript("new")
        real_fstat = os.fstat

        def different_ctime(fd):
            st = real_fstat(fd)
            return SimpleNamespace(st_dev=st.st_dev, st_ino=st.st_ino, st_size=st.st_size,
                                   st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns + 1)

        with patch.object(os, "fstat", side_effect=different_ctime), \
             patch("builtins.open", wraps=open) as opened:
            for _ in range(2):
                self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
            self.assertEqual(opened.call_count, 1)

    def test_handle_from_another_file_does_not_mark_path_as_empty(self):
        self.transcript("new")
        real_fstat = os.fstat

        def different_file(fd):
            st = real_fstat(fd)
            return SimpleNamespace(st_dev=st.st_dev, st_ino=st.st_ino + 1, st_size=st.st_size,
                                   st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns)

        with patch("builtins.open", wraps=open) as opened:
            with patch.object(os, "fstat", side_effect=different_file):
                self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
            self.assertEqual(api.antigravity_tokens()["total_tokens"], 4)
            self.assertEqual(opened.call_count, 2)

    def test_bounded_negative_cache(self):
        for cid in ("a", "b", "c"):
            self.transcript(cid)
        with patch("builtins.open", wraps=open) as opened:
            for cid in ("a", "b", "c", "a"):
                self.assertIsNone(api._ag_agg_from_transcript(cid, "", ""))
            self.assertEqual(opened.call_count, 4)
        self.assertEqual(len(api._AG_EMPTY_TRANSCRIPTS), 2)
