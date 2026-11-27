# -*- coding: utf-8 -*-
"""小宇工具箱 · agent_monitor 单元测试。"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import agent_monitor


class TestAgentMonitor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xy_am_")
        self.root = Path(self.tmp.name)
        self.codex_home = self.root / "codex"
        self.agy_home = self.root / "agy"
        self.claude_home = self.root / "claude"
        self.data_dir = self.root / "data"
        for d in (self.codex_home / "sessions", self.agy_home / "brain", self.claude_home / "projects", self.data_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.env = patch.dict(
            os.environ,
            {
                "CODEX_HOME": str(self.codex_home),
                "AGY_CLI_HOME": str(self.agy_home),
                "CLAUDE_HOME": str(self.claude_home),
                "AGENT_MONITOR_HOME": str(self.data_dir),
            },
        )
        self.env.start()
        with agent_monitor._CACHE_LOCK:
            agent_monitor._PARSE_CACHE.clear()
        with agent_monitor._ACCOUNT_LOCK:
            agent_monitor._ACCOUNT_CACHE["ts"] = 0.0
            agent_monitor._ACCOUNT_CACHE["data"] = None

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_worktree_normalization_merges_repo(self):
        p1, wt1, g1 = agent_monitor.normalize_project_and_worktree(r"D:\workspace\demo-repo")
        p2, wt2, g2 = agent_monitor.normalize_project_and_worktree(r"D:\workspace\demo-repo\.claude\worktrees\sec110-constructs")
        self.assertEqual((p1, wt1), ("demo-repo", ""))
        self.assertEqual((p2, wt2), ("demo-repo", "sec110-constructs"))
        self.assertEqual(g1.lower(), g2.lower())

    def test_codex_agy_claude_state_and_cache_clamp(self):
        # 1. Codex rollout with rate_limits
        day_dir = self.codex_home / "sessions" / datetime.now().strftime("%Y/%m/%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        stamp = "2026-11-27T01:00:00Z"
        codex_events = [
            {"type": "session_meta", "payload": {"id": "cx-1", "source": "exec", "cwd": r"D:\workspace\demo-repo\.claude\worktrees\sec111"}},
            {"type": "turn_context", "payload": {"turn_id": "t1", "cwd": r"D:\workspace\demo-repo\.claude\worktrees\sec111", "model": "gpt-6.2-sol", "effort": "xhigh"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1", "item": {"type": "UserMessage", "content": [{"text": "Fix bug"}]}}},
            {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "t1", "item": {"type": "CommandExecution", "command": ["npm", "test"], "exit_code": 0, "aggregated_output": "ok"}}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 600, "output_tokens": 50, "total_tokens": 1050}}, "rate_limits": {"limit_id": "codex", "secondary": {"used_percent": 38.0}}}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "Codex done"}},
        ]
        (day_dir / "rollout-cx-1.jsonl").write_text("\n".join(json.dumps(dict(e, timestamp=stamp)) for e in codex_events), encoding="utf-8")

        # 2. AGY DB + transcript (cache_read > raw input_tokens -> total_in = inp + cached)
        cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        con = sqlite3.connect(self.agy_home / "conversation_summaries.db")
        con.execute("CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, title text, status text, workspace_uris text, step_count integer, last_modified_time text)")
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
            (cid, "AGY 任务", "CASCADE_RUN_STATUS_IDLE", json.dumps(["file:///D:/workspace/demo-repo"]), 2, "2026-11-27 01:05:00.1234567+00:00"),
        )
        con.commit()
        con.close()
        tpath = self.agy_home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        tpath.parent.mkdir(parents=True, exist_ok=True)
        agy_lines = [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-27T01:04:00Z", "content": "<USER_REQUEST>\nRun lint with gemini-4-neon-high\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-11-27T01:04:10Z", "input_tokens": 1000, "cache_read_tokens": 9000, "output_tokens": 200, "content": "AGY done"},
        ]
        tpath.write_text("\n".join(json.dumps(x) for x in agy_lines), encoding="utf-8")

        # 3. Claude Sonnet subagent
        sub = self.claude_home / "projects" / "demo-repo" / "s1" / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        (sub / "agent-s1.meta.json").write_text(json.dumps({"agentType": "general-purpose", "description": "Sonnet doc sync", "model": "sonnet", "finished": True}), encoding="utf-8")
        (sub / "agent-s1.jsonl").write_text(
            "\n".join([
                json.dumps({"type": "user", "timestamp": "2026-11-27T01:02:00Z", "cwd": r"D:\workspace\demo-repo", "message": {"role": "user", "content": "Sync doc"}}),
                json.dumps({"type": "assistant", "timestamp": "2026-11-27T01:02:05Z", "message": {"model": "claude-sonnet-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": "Synced"}]}}),
            ]),
            encoding="utf-8",
        )

        # Mock switchers for non-secret active_accounts
        fake_codex = type("FakeMod", (), {"get_codex_status": staticmethod(lambda: {"current_active": {"email": "u@example.com", "plan_type": "plus", "access_token": "SECRET"}})})
        fake_agy = type("FakeAgy", (), {"get_antigravity_status": staticmethod(lambda **kw: {"active_profile_id": "2号", "current_active": {"email": "a@example.com", "token": "SECRET"}, "profiles": [{"id": "2号", "name": "2号"}]})})

        with patch.dict(sys.modules, {"codex_switcher": fake_codex, "antigravity_switcher": fake_agy}):
            state1 = agent_monitor.get_state(limit=45)
        self.assertTrue(state1["changed"])
        self.assertEqual(state1["counts"], {"all": 3, "codex": 1, "agy": 1, "claude": 1})
        self.assertEqual(state1["codex_quota"]["secondary_used_percent"], 38.0)
        self.assertEqual(state1["active_accounts"], {"codex_email": "u@example.com", "codex_plan": "plus", "agy_label": "2号", "agy_email": "a@example.com"})
        self.assertNotIn("SECRET", json.dumps(state1))

        # Check AGY token cache <= input (never > 100%)
        agy_sess = next(s for s in state1["sessions"] if s["worker"] == "agy")
        tok = agy_sess["turns"][0]["tokens"]
        self.assertLessEqual(tok["cached"], tok["input"])
        self.assertEqual(tok["input"], 10000)

        # Fingerprint short-circuit
        state2 = agent_monitor.get_state(limit=45, fingerprint=state1["fingerprint"])
        self.assertFalse(state2["changed"])
        self.assertEqual(state2["fingerprint"], state1["fingerprint"])

        # Mtime parse cache hit on repeat un-fingerprinted call
        with patch.object(agent_monitor, "_parse_agy_transcript_uncached", side_effect=AssertionError("should hit parse cache")):
            state3 = agent_monitor.get_state(limit=45, fingerprint="")
        self.assertEqual(len(state3["sessions"]), 3)

    def test_codex_rollout_index_ttl_cache(self):
        import codex_rollout_index
        codex_rollout_index.invalidate_cache()
        day_dir = self.codex_home / "sessions" / "2026" / "11" / "27"
        day_dir.mkdir(parents=True, exist_ok=True)
        fp = day_dir / "rollout-idx.jsonl"
        fp.write_text("{}\n", encoding="utf-8")

        entries1 = codex_rollout_index.list_rollout_entries(str(self.codex_home / "sessions"), ttl=60.0)
        self.assertEqual(len(entries1), 1)
        with patch.object(codex_rollout_index, "_scan_rollouts", side_effect=AssertionError("should hit TTL cache")):
            entries2 = codex_rollout_index.list_rollout_entries(str(self.codex_home / "sessions"), ttl=60.0)
        self.assertEqual(entries1, entries2)
        codex_rollout_index.invalidate_cache()

    def test_stats_server_dispatch_tables(self):
        import stats_server
        with patch.object(stats_server, "health", return_value={"ok": True}):
            handled, code, payload = stats_server._dispatch_get_table("/api/stats/health", {})
        self.assertTrue(handled)
        self.assertEqual(code, 200)
        self.assertEqual(payload, {"ok": True})

        handled, code, _ = stats_server._dispatch_get_table("/api/agent-monitor/state", {"fingerprint": [""]})
        self.assertTrue(handled)
        self.assertEqual(code, 200)

        handled_miss, _, _ = stats_server._dispatch_get_table("/api/nonexistent/route", {})
        self.assertFalse(handled_miss)

        handled_post, code_post, payload_post = stats_server._dispatch_post_table("/api/modules/uninstall", {"id": "dashboard"})
        self.assertTrue(handled_post)
        self.assertEqual(code_post, 400)
        self.assertFalse(payload_post.get("ok"))


if __name__ == "__main__":
    unittest.main()
