"""单元测试：模型名称末尾思考强度（effort/thinking）标签剥离与跨源合并口径验证。"""

import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import stats_api


class TestStripModelEffort(unittest.TestCase):
    """验证 _strip_model_effort 与兼容别名 _strip_ag_effort。"""

    def test_strips_effort_and_thinking_suffixes(self):
        cases = {
            "Gemini 4 Hydrogen (XHigh)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (High)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Medium)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Med)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Low)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Minimal)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Min)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Max)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Maximum)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Thinking)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Reasoning)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Extra High)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Extra-Low)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Very High)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Ultra High)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Non-Thinking)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (No-Reasoning)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Extended Thinking)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Adaptive Thinking)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Adaptive)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Off)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (None)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (xhigh)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen（XHigh）": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Effort: XHigh)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Thinking: High)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (High Thinking)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Medium Reasoning)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (Low Effort)": "Gemini 4 Hydrogen",
            "Gemini 4 Hydrogen (XHigh Mode)": "Gemini 4 Hydrogen",
            "Claude Opus 5.5 (High) (Thinking)": "Claude Opus 5.5",
            "Orchestrator (Argon)": "Gemini 4 Argon",
            "Orchestrator (Argon) (High)": "Gemini 4 Argon",
            "Orchestrator (Neon)": "Gemini 4 Neon",
            "Orchestrator (Neon) (High)": "Gemini 4 Neon",
            "Orchestrator Gemini 4 Neon (High)": "Gemini 4 Neon",
            "Orchestrator (Opus 5.5)": "Claude Opus 5.5",
            "Orchestrator (Claude Opus 5.5) (Medium)": "Claude Opus 5.5",
            "Orchestrator Claude Opus 5.5 (Medium)": "Claude Opus 5.5",
            "Orchestrator (Executor)": "Orchestrator (Executor)",
            "Orchestrator (Executor) (High)": "Orchestrator (Executor)",
            "Orchestrator Executor": "Orchestrator (Executor)",
            "Gemini (M668)": "Gemini 4 Argon",
            "Gemini (M669)": "Orchestrator (Executor)",
            "Gemini (M669) (High)": "Orchestrator (Executor)",
            "Gemini (M537)": "Gemini 4 Neon",
            "Gemini (M532)": "Gemini 4 Neon",
            "Gemini (M535) (XHigh)": "Gemini 4 Neon",
            "Gemini (M530)": "Gemini 4 Hydrogen",
            "Gemini (M530) (High)": "Gemini 4 Hydrogen",
            "Gemini (M531)": "Gemini 4 Hydrogen",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(stats_api._strip_model_effort(raw), expected)
                self.assertEqual(stats_api._strip_ag_effort(raw), expected)

    def test_preserves_legitimate_qualifiers_and_product_names(self):
        unchanged = [
            "Gemini (Antigravity)",
            "(unknown)",
            "(Thinking)",
            "kimi-k2-thinking",
            "qdcn/qmodel_38max",
            "claude-sonnet-4-6-thinking",
            "deepseek-reasoner",
            "Gemini 4 Carbon",
        ]
        for raw in unchanged:
            with self.subTest(raw=raw):
                self.assertEqual(stats_api._strip_model_effort(raw), raw)
        self.assertIsNone(stats_api._strip_model_effort(None))


class TestModelEffortConsolidation(unittest.TestCase):
    """验证各数据源与聚合接口按剥离思考强度后的模型名合并统计。"""

    def setUp(self):
        self._orig_map = dict(stats_api._ANTIGRAVITY_MODEL_MAP)
        self._orig_mem = dict(stats_api._AG_MEM)
        self._orig_sync_ts = stats_api._AG_MODEL_SYNC_TS
        self._orig_cache_file = stats_api._AG_CACHE_FILE

    def tearDown(self):
        stats_api._ANTIGRAVITY_MODEL_MAP.clear()
        stats_api._ANTIGRAVITY_MODEL_MAP.update(self._orig_map)
        stats_api._AG_MEM.clear()
        stats_api._AG_MEM.update(self._orig_mem)
        stats_api._AG_MODEL_SYNC_TS = self._orig_sync_ts
        stats_api._AG_CACHE_FILE = self._orig_cache_file

    def test_sync_ag_model_map_cleans_stale_cache_and_ls_configs(self):
        with tempfile.TemporaryDirectory() as td:
            cache_file = os.path.join(td, "antigravity_agg.json")
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({
                    "_model_map": {
                        "MODEL_PLACEHOLDER_M528": "Gemini 4 Hydrogen (XHigh)",
                        "MODEL_RETIRED_OLD": "Legacy Model (Medium)",
                        "MODEL_PLACEHOLDER_M668": "Orchestrator (Argon)",
                        "MODEL_PLACEHOLDER_M537": "Orchestrator (Neon)",
                        "MODEL_PLACEHOLDER_M669": "Orchestrator (Argon)",
                    }
                }, f)

            stats_api._AG_CACHE_FILE = cache_file
            stats_api._AG_MEM.clear()
            stats_api._AG_MEM.update({"loaded": False, "data": {}})
            stats_api._AG_MODEL_SYNC_TS = 0.0

            cache = stats_api._ag_load_cache()
            # 内存查表立即可得净名，但不破坏磁盘脏检测；历史误归并的 M669 不覆盖静态映射
            self.assertEqual(
                stats_api._ANTIGRAVITY_MODEL_MAP["MODEL_PLACEHOLDER_M528"],
                "Gemini 4 Hydrogen",
            )
            self.assertEqual(
                stats_api._ANTIGRAVITY_MODEL_MAP["MODEL_PLACEHOLDER_M668"],
                "Gemini 4 Argon",
            )
            self.assertEqual(
                stats_api._ANTIGRAVITY_MODEL_MAP["MODEL_PLACEHOLDER_M537"],
                "Gemini 4 Neon",
            )
            self.assertEqual(
                stats_api._ANTIGRAVITY_MODEL_MAP["MODEL_PLACEHOLDER_M669"],
                "Orchestrator (Executor)",
            )
            self.assertEqual(
                cache["_model_map"]["MODEL_PLACEHOLDER_M528"],
                "Gemini 4 Hydrogen (XHigh)",
            )

            mock_us = {
                "userStatus": {
                    "cascadeModelConfigData": {
                        "clientModelConfigs": [
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M525"}, "label": "Gemini 4 Hydrogen (High)"},
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M528"}, "label": "Gemini 4 Hydrogen (XHigh)"},
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M535"}, "label": "Gemini 4 Neon (XHigh)"},
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M537"}, "label": "Orchestrator (Neon)"},
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M668"}, "label": "Orchestrator (Argon)"},
                            {"modelOrAlias": {"model": "MODEL_PLACEHOLDER_M670"}, "label": "Gemini 4 Carbon"},
                        ]
                    }
                }
            }
            with patch.object(stats_api, "_ls_call", return_value=mock_us):
                ok = stats_api._sync_ag_model_map(min_interval=0.0)
            self.assertTrue(ok)

            with open(cache_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M525"], "Gemini 4 Hydrogen")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M528"], "Gemini 4 Hydrogen")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M535"], "Gemini 4 Neon")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M537"], "Gemini 4 Neon")
            self.assertEqual(saved["_model_map"]["MODEL_RETIRED_OLD"], "Legacy Model")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M668"], "Gemini 4 Argon")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M669"], "Orchestrator (Executor)")
            self.assertEqual(saved["_model_map"]["MODEL_PLACEHOLDER_M670"], "Gemini 4 Carbon")

    def test_antigravity_tokens_merges_m525_m528_and_raw_suffix(self):
        today = time.strftime("%Y-%m-%d")
        with tempfile.TemporaryDirectory() as td:
            cache_file = os.path.join(td, "antigravity_agg.json")
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({
                    "_model_map": {
                        "MODEL_PLACEHOLDER_M528": "Gemini 4 Hydrogen (XHigh)",
                        "MODEL_PLACEHOLDER_M668": "Orchestrator (Argon)",
                        "MODEL_PLACEHOLDER_M669": "Orchestrator (Argon)",
                    },
                    "conv-1": {
                        "mtime": "2026-11-12T10:00:00Z",
                        "summary": "s1",
                        "steps": 5,
                        "calls": 4,
                        "input": 480,
                        "output": 90,
                        "cache_read": 140,
                        "byday": {today: [4, 480, 90, 140]},
                        "models": {
                            "MODEL_PLACEHOLDER_M525": [1, 100, 20, 30],
                            "MODEL_PLACEHOLDER_M528": [1, 200, 40, 60],
                            "MODEL_PLACEHOLDER_M530": [1, 50, 10, 20],
                            "MODEL_PLACEHOLDER_M417": [1, 80, 10, 20],
                            "MODEL_PLACEHOLDER_M535": [1, 50, 10, 10],
                        },
                    },
                    "conv-2": {
                        "mtime": "2026-11-12T11:00:00Z",
                        "summary": "s2",
                        "steps": 7,
                        "calls": 6,
                        "input": 290,
                        "output": 55,
                        "cache_read": 100,
                        "byday": {today: [6, 290, 55, 100]},
                        "models": {
                            "Gemini 4 Hydrogen (XHigh)": [1, 50, 10, 10],
                            "Orchestrator (Argon)": [1, 100, 15, 40],
                            "MODEL_PLACEHOLDER_M668": [1, 30, 5, 10],
                            "MODEL_PLACEHOLDER_M669": [1, 30, 5, 10],
                            "Gemini (M669)": [1, 20, 5, 10],
                            "MODEL_PLACEHOLDER_M537": [1, 60, 15, 20],
                        },
                    },
                }, f)

            stats_api._AG_CACHE_FILE = cache_file
            stats_api._AG_MEM.clear()
            stats_api._AG_MEM.update({"loaded": False, "data": {}})

            with patch.object(stats_api, "ANTIGRAVITY_DB", os.path.join(td, "missing.db")), \
                 patch.object(stats_api, "ANTIGRAVITY_CLI_DB", os.path.join(td, "missing_cli.db")), \
                 patch.object(stats_api, "_AG_BRAIN_DIR", ""), \
                 patch.object(stats_api, "_AG_CLI_BRAIN_DIR", ""), \
                 patch.object(stats_api, "_ls_info", return_value=(None, None)):
                res = stats_api.antigravity_tokens()

            self.assertTrue(res["available"])
            by_name = {m["model"]: m for m in res["models"]}
            self.assertNotIn("Gemini 4 Hydrogen (XHigh)", by_name)
            self.assertNotIn("Gemini 4 Hydrogen (High)", by_name)
            self.assertNotIn("Gemini (M530)", by_name)
            self.assertNotIn("Orchestrator (Argon)", by_name)
            self.assertNotIn("Orchestrator (Neon)", by_name)
            self.assertEqual(
                sorted(by_name.keys()),
                ["Gemini 4 Argon", "Gemini 4 Hydrogen", "Gemini 4 Neon", "Orchestrator (Executor)"],
            )
            self.assertEqual(by_name["Gemini 4 Hydrogen"]["requests"], 4)
            self.assertEqual(by_name["Gemini 4 Hydrogen"]["input"], 400)
            self.assertEqual(by_name["Gemini 4 Hydrogen"]["output"], 80)
            self.assertEqual(by_name["Gemini 4 Hydrogen"]["cache_read"], 120)
            self.assertEqual(by_name["Gemini 4 Argon"]["requests"], 3)
            self.assertEqual(by_name["Gemini 4 Argon"]["input"], 210)
            self.assertEqual(by_name["Gemini 4 Argon"]["output"], 30)
            self.assertEqual(by_name["Gemini 4 Argon"]["cache_read"], 70)
            self.assertEqual(by_name["Gemini 4 Neon"]["requests"], 2)
            self.assertEqual(by_name["Gemini 4 Neon"]["input"], 110)
            self.assertEqual(by_name["Gemini 4 Neon"]["output"], 25)
            self.assertEqual(by_name["Gemini 4 Neon"]["cache_read"], 30)
            self.assertEqual(by_name["Orchestrator (Executor)"]["requests"], 2)
            self.assertEqual(by_name["Orchestrator (Executor)"]["input"], 50)
            self.assertEqual(by_name["Orchestrator (Executor)"]["output"], 10)
            self.assertEqual(by_name["Orchestrator (Executor)"]["cache_read"], 20)

    def test_model_bucket_and_overview_merge(self):
        bucket = {}
        stats_api._add_model_usage(
            bucket, "Gemini 4 Hydrogen (XHigh)",
            requests=2, input=100, output=20, cache_read=50, total_tokens=170,
        )
        stats_api._add_model_usage(
            bucket, "Gemini 4 Hydrogen (Low)",
            requests=1, input=50, output=10, cache_read=10, total_tokens=70,
        )
        stats_api._add_model_usage(
            bucket, "Orchestrator (Argon)",
            requests=1, input=30, output=5, cache_read=10, total_tokens=45,
        )
        stats_api._add_model_usage(
            bucket, "Gemini 4 Argon",
            requests=2, input=70, output=15, cache_read=20, total_tokens=105,
        )
        stats_api._add_model_usage(
            bucket, "Orchestrator (Neon)",
            requests=1, input=40, output=8, cache_read=12, total_tokens=60,
        )
        stats_api._add_model_usage(
            bucket, "Gemini 4 Neon (High)",
            requests=2, input=80, output=16, cache_read=24, total_tokens=120,
        )
        stats_api._add_model_usage(
            bucket, "Orchestrator (Executor)",
            requests=1, input=25, output=5, cache_read=15, total_tokens=45,
        )
        stats_api._add_model_usage(
            bucket, "Gemini (M669)",
            requests=2, input=35, output=10, cache_read=20, total_tokens=65,
        )
        self.assertEqual(
            sorted(bucket.keys()),
            ["Gemini 4 Argon", "Gemini 4 Hydrogen", "Gemini 4 Neon", "Orchestrator (Executor)"],
        )
        row = bucket["Gemini 4 Hydrogen"]
        self.assertEqual(row["requests"], 3)
        self.assertEqual(row["total_tokens"], 240)
        self.assertEqual(row["input"], 150)
        argon = bucket["Gemini 4 Argon"]
        self.assertEqual(argon["requests"], 3)
        self.assertEqual(argon["total_tokens"], 150)
        neon = bucket["Gemini 4 Neon"]
        self.assertEqual(neon["requests"], 3)
        self.assertEqual(neon["total_tokens"], 180)
        executor = bucket["Orchestrator (Executor)"]
        self.assertEqual(executor["requests"], 3)
        self.assertEqual(executor["total_tokens"], 110)

    def test_hermes_agents_merges_effort_variants(self):
        now = int(time.time())
        with tempfile.TemporaryDirectory() as td:
            db1 = os.path.join(td, "h1.db")
            con1 = sqlite3.connect(db1)
            con1.executescript("""
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY, model TEXT, started_at INTEGER, ended_at INTEGER,
                    last_activity_at INTEGER, input_tokens INTEGER, output_tokens INTEGER,
                    cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    estimated_cost_usd REAL, actual_cost_usd REAL,
                    message_count INTEGER, tool_call_count INTEGER, api_call_count INTEGER
                );
                CREATE TABLE session_model_usage (
                    session_id TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
                    cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                    reasoning_tokens INTEGER, api_call_count INTEGER,
                    estimated_cost_usd REAL
                );
            """)
            con1.execute(
                "INSERT INTO sessions VALUES ('s1', 'Gemini 4 Hydrogen (XHigh)', ?, ?, ?, 150, 30, 15, 0, 0, 0.15, 0.15, 2, 1, 2)",
                (now - 60, now - 30, now - 10),
            )
            con1.execute("INSERT INTO session_model_usage VALUES ('s1', 'Gemini 4 Hydrogen (XHigh)', 100, 20, 10, 0, 0, 1, 0.1)")
            con1.execute("INSERT INTO session_model_usage VALUES ('s1', 'Gemini 4 Hydrogen (Medium)', 50, 10, 5, 0, 0, 1, 0.05)")
            con1.commit()
            con1.close()

            db2 = os.path.join(td, "h2.db")
            con2 = sqlite3.connect(db2)
            con2.executescript("""
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY, model TEXT, started_at INTEGER, ended_at INTEGER,
                    last_activity_at INTEGER, input_tokens INTEGER, output_tokens INTEGER,
                    cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    estimated_cost_usd REAL, actual_cost_usd REAL,
                    message_count INTEGER, tool_call_count INTEGER, api_call_count INTEGER
                );
            """)
            con2.execute(
                "INSERT INTO sessions VALUES ('s2', 'Gemini 4 Hydrogen (XHigh)', ?, ?, ?, 40, 8, 4, 0, 0, 0.02, 0.02, 1, 0, 1)",
                (now - 50, now - 20, now - 5),
            )
            con2.execute(
                "INSERT INTO sessions VALUES ('s3', 'Gemini 4 Hydrogen (Low)', ?, ?, ?, 60, 12, 6, 0, 0, 0.03, 0.03, 1, 0, 1)",
                (now - 40, now - 15, now - 2),
            )
            con2.commit()
            con2.close()

            with patch.object(stats_api, "_active_agents", return_value=["p1", "p2"]), \
                 patch.object(stats_api, "_agent_db", side_effect=lambda n: db1 if n == "p1" else db2):
                out = stats_api.hermes_agents()

            by_agent = {a["name"]: a for a in out}
            self.assertEqual(len(by_agent["p1"]["models"]), 1)
            self.assertEqual(by_agent["p1"]["models"][0]["model"], "Gemini 4 Hydrogen")
            self.assertEqual(by_agent["p1"]["models"][0]["input"], 150)

            self.assertEqual(len(by_agent["p2"]["models"]), 1)
            self.assertEqual(by_agent["p2"]["models"][0]["model"], "Gemini 4 Hydrogen")
            self.assertEqual(by_agent["p2"]["models"][0]["input"], 100)

    def test_zcode_from_db_and_transcripts_merge(self):
        with tempfile.TemporaryDirectory() as td:
            zdb = os.path.join(td, "db.sqlite")
            con = sqlite3.connect(zdb)
            con.executescript("""
                CREATE TABLE model_usage (
                    session_id TEXT, model_id TEXT, agent TEXT, status TEXT,
                    started_at INTEGER, duration_ms INTEGER, time_to_first_token_ms INTEGER,
                    input_tokens INTEGER, output_tokens INTEGER,
                    cache_read_input_tokens INTEGER, cache_creation_input_tokens INTEGER,
                    computed_total_tokens INTEGER
                );
            """)
            con.execute("INSERT INTO model_usage VALUES ('s1', 'Gemini 4 Hydrogen (XHigh)', 'coder', 'completed', 1000000, 100, 10, 100, 20, 50, 0, 170)")
            con.execute("INSERT INTO model_usage VALUES ('s2', 'Gemini 4 Hydrogen (Low)', 'coder', 'completed', 2000000, 100, 10, 100, 30, 50, 0, 180)")
            con.commit()
            con.close()

            with patch.object(stats_api, "ZCODE_DB", zdb):
                res_db = stats_api._zcode_from_db(since_ts=None)
            self.assertEqual(len(res_db["models"]), 1)
            self.assertEqual(res_db["models"][0]["model"], "Gemini 4 Hydrogen")
            self.assertEqual(res_db["models"][0]["requests"], 2)
            self.assertEqual(res_db["models"][0]["cache_hit_rate"], 0.5)

            zagents = os.path.join(td, "agents")
            sdir = os.path.join(zagents, "sess_1", "agent_1")
            os.makedirs(sdir, exist_ok=True)
            tfile = os.path.join(sdir, "transcript.jsonl")
            events = [
                {"turnId": "t1", "type": "model_request", "payload": {"model": "Gemini 4 Hydrogen (XHigh)", "maxTokens": 4096}},
                {"turnId": "t1", "type": "model_complete", "payload": {"usage": {"inputTokens": 40, "outputTokens": 10, "cacheReadTokens": 0, "cacheWriteTokens": 0, "totalTokens": 50}}},
                {"turnId": "t2", "type": "model_request", "payload": {"model": "Gemini 4 Hydrogen (Medium)", "maxTokens": 4096}},
                {"turnId": "t2", "type": "model_complete", "payload": {"usage": {"inputTokens": 60, "outputTokens": 15, "cacheReadTokens": 0, "cacheWriteTokens": 0, "totalTokens": 75}}},
            ]
            with open(tfile, "w", encoding="utf-8") as f:
                for ev in events:
                    f.write(json.dumps(ev) + "\n")

            with patch.object(stats_api, "ZCODE_AGENTS", zagents):
                res_tr = stats_api._zcode_from_transcripts(since_ts=None)
            self.assertEqual(len(res_tr["models"]), 1)
            self.assertEqual(res_tr["models"][0]["model"], "Gemini 4 Hydrogen")
            self.assertEqual(res_tr["models"][0]["requests"], 2)
            self.assertEqual(res_tr["models"][0]["total"], 125)

    def test_codex_models_merges_both_branches(self):
        now = time.time()
        fake_data = {
            "f1.jsonl": (
                None,
                (now, 2, 300, 100, 0, 60),
                [],
                [
                    (now - 30, 100, 0, 0, 20, "gpt-5-codex (XHigh)"),
                    (now - 10, 200, 0, 0, 40, "gpt-5-codex (Medium)"),
                ],
                None,
            ),
            "f2.jsonl": (
                None,
                (now, 2, 120, 40, 0, 30),
                [
                    (now, "gpt-5.4 (XHigh)", 1, 80, 30, 0, 20),
                    (now, "gpt-5.4 (Low)", 1, 40, 10, 0, 10),
                ],
                [],
                None,
            ),
        }
        rows = stats_api._codex_models(since_ts=None, per=fake_data)
        by_name = {r["model"]: r for r in rows}
        self.assertEqual(sorted(by_name.keys()), ["gpt-5-codex", "gpt-5.4"])
        self.assertEqual(by_name["gpt-5-codex"]["requests"], 2)
        self.assertEqual(by_name["gpt-5.4"]["requests"], 2)

    def test_dsh_and_pi_stats_merge(self):
        now = time.time()
        fake_dsh = [
            (now - 20, "Gemini 4 Hydrogen (XHigh)", 100, 20, 10, 0, "s1"),
            (now - 10, "Gemini 4 Hydrogen (Low)", 50, 10, 5, 0, "s1"),
        ]
        with patch.object(stats_api, "_dsh_rows", return_value=fake_dsh):
            dres = stats_api.dsh_stats(since_ts=None)
        self.assertTrue(dres["available"])
        self.assertEqual(len(dres["models"]), 1)
        self.assertEqual(dres["models"][0]["model"], "Gemini 4 Hydrogen")
        self.assertEqual(dres["models"][0]["requests"], 2)

        with tempfile.TemporaryDirectory() as td:
            pfile = os.path.join(td, "sess.jsonl")
            entries = [
                {
                    "type": "message",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 20)),
                    "message": {
                        "role": "assistant",
                        "model": "Gemini 4 Hydrogen (XHigh)",
                        "usage": {"input": 100, "output": 20, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 120},
                    },
                },
                {
                    "type": "message",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10)),
                    "message": {
                        "role": "assistant",
                        "model": "Gemini 4 Hydrogen (Minimal)",
                        "usage": {"input": 50, "output": 10, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 60},
                    },
                },
            ]
            with open(pfile, "w", encoding="utf-8") as f:
                for item in entries:
                    f.write(json.dumps(item) + "\n")
            with patch.object(stats_api, "_pi_session_paths", return_value=[pfile]):
                pres = stats_api.pi_stats(since_ts=None)
        self.assertTrue(pres["available"])
        self.assertEqual(len(pres["models"]), 1)
        self.assertEqual(pres["models"][0]["model"], "Gemini 4 Hydrogen")
        self.assertEqual(pres["models"][0]["requests"], 2)

    def test_rate_series_and_pulse_merge_models(self):
        now = int(time.time())
        ag_rows = [
            {
                "ts": now - 90, "session": "s1",
                "model": "Gemini 4 Hydrogen (XHigh)",
                "input": 100, "output": 20, "cache_read": 0, "cache_creation": 0,
                "status": 200,
            },
            {
                "ts": now - 40, "session": "s1",
                "model": "Gemini 4 Hydrogen (Low)",
                "input": 200, "output": 30, "cache_read": 0, "cache_creation": 0,
                "status": 200,
            },
        ]
        with patch.object(stats_api, "_claude_native_bg_start"), \
             patch.object(stats_api, "_active_agents", return_value=[]), \
             patch.object(stats_api, "_claude_native_rows", return_value=[]), \
             patch.object(stats_api, "_dsh_rows", return_value=[]), \
             patch.object(stats_api, "_codex_event_rows", return_value=[]), \
             patch.object(stats_api, "_pi_event_rows", return_value=[]), \
             patch.object(stats_api, "_agent_recent_events", return_value=[]), \
             patch.object(stats_api, "_antigravity_native_rows", return_value=ag_rows), \
             patch("os.path.exists", return_value=False):
            rs = stats_api._rate_series(now, range_min=60, bucket_sec=60)
            p = stats_api.pulse()

        self.assertEqual(rs["models"], ["Gemini 4 Hydrogen"])
        self.assertIn("Gemini 4 Hydrogen", rs["minutes_by_model"])
        self.assertEqual(p["models_60m"], ["Gemini 4 Hydrogen"])
        for row in p["recent"] + p["ripple"]:
            self.assertNotIn("(XHigh)", row.get("model", ""))
            self.assertNotIn("(Low)", row.get("model", ""))
        self.assertEqual({row["model"] for row in p["recent"]}, {"Gemini 4 Hydrogen"})

    def test_ag_slug_normalization_and_transcript_fallback(self):
        import datetime

        slug_cases = {
            "gemini-4-neon-high": "Gemini 4 Neon",
            "gemini-pro-orchestrator-neon": "Gemini 4 Neon",
            "gemini-4-hydrogen-xhigh": "Gemini 4 Hydrogen",
            "gemini-4-hydrogen-tiered-high": "Gemini 4 Hydrogen",
            "claude-opus-5-5-high": "Claude Opus 5.5",
            "gemini-flash-worker-agy": "Orchestrator (Executor)",
        }
        for raw, expected in slug_cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(stats_api._resolve_ag_model(raw), expected)

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        today_local = now_utc.astimezone().strftime("%Y-%m-%d")
        ts1 = (now_utc - datetime.timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
        ts2 = (now_utc - datetime.timedelta(minutes=2)).isoformat().replace("+00:00", "Z")

        with tempfile.TemporaryDirectory() as td:
            cache_file = os.path.join(td, "antigravity_agg.json")
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({
                    "hist-conv": {
                        "mtime": "2026-11-12T10:00:00Z",
                        "summary": "history",
                        "steps": 2,
                        "calls": 1,
                        "input": 100,
                        "output": 20,
                        "cache_read": 30,
                        "byday": {"2026-11-12": [1, 100, 20, 30]},
                        "models": {"MODEL_PLACEHOLDER_M525": [1, 100, 20, 30]},
                    }
                }, f)

            ag_db = os.path.join(td, "conversation_summaries.db")
            con = sqlite3.connect(ag_db)
            con.execute(
                "CREATE TABLE conversation_summaries "
                "(conversation_id TEXT PRIMARY KEY, last_modified_time TEXT, title TEXT)"
            )
            con.execute(
                "INSERT INTO conversation_summaries VALUES ('today-conv', ?, '今日混合测试')",
                (ts2,),
            )
            con.execute(
                "INSERT INTO conversation_summaries VALUES ('hist-conv', '2026-11-12T10:00:00Z', 'history')",
            )
            con.commit()
            con.close()

            brain_dir = os.path.join(td, "brain")
            log_dir = os.path.join(brain_dir, "today-conv", ".system_generated", "logs")
            os.makedirs(log_dir, exist_ok=True)
            tr_path = os.path.join(log_dir, "transcript.jsonl")
            events = [
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": ts1,
                    "model": "gemini-4-neon-high",
                    "input_tokens": 120,
                    "output_tokens": 30,
                    "cache_read_tokens": 40,
                    "status": "DONE",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": ts2,
                    "model": "gemini-4-hydrogen-xhigh",
                    "input_tokens": 80,
                    "output_tokens": 20,
                    "cache_read_tokens": 60,
                    "status": "DONE",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": ts2,
                    "model": "gemini-4-hydrogen-xhigh",
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_tokens": 0,
                    "status": "DONE",
                },
            ]
            with open(tr_path, "w", encoding="utf-8") as f:
                for ev in events:
                    f.write(json.dumps(ev) + "\n")

            stats_api._AG_CACHE_FILE = cache_file
            stats_api._AG_MEM.clear()
            stats_api._AG_MEM.update({"loaded": False, "data": {}})

            with patch.object(stats_api, "ANTIGRAVITY_DB", ag_db), \
                 patch.object(stats_api, "ANTIGRAVITY_CLI_DB", os.path.join(td, "missing_cli.db")), \
                 patch.object(stats_api, "_AG_BRAIN_DIR", brain_dir), \
                 patch.object(stats_api, "_AG_CLI_BRAIN_DIR", ""), \
                 patch.object(stats_api, "_AG_CLI_LOG_DIR", ""), \
                 patch.object(stats_api, "_AG_CLI_MAIN_LOG", ""), \
                 patch.object(stats_api, "_ls_info", return_value=(None, None)):
                rows = stats_api._antigravity_parse_transcript(tr_path, "today-conv")
                self.assertEqual([r["model"] for r in rows], ["Gemini 4 Neon", "Gemini 4 Hydrogen", "Gemini 4 Hydrogen"])

                today_start = datetime.datetime.strptime(today_local, "%Y-%m-%d").timestamp()
                res_today = stats_api.antigravity_tokens(since=today_start)
                res_all = stats_api.antigravity_tokens()

            self.assertTrue(res_today["available"])
            self.assertEqual(res_today["requests"], 2)
            self.assertEqual(res_today["input"], 200)
            self.assertEqual(res_today["output"], 50)
            self.assertEqual(res_today["cache_read"], 100)
            by_today = {m["model"]: m for m in res_today["models"]}
            self.assertEqual(sorted(by_today.keys()), ["Gemini 4 Hydrogen", "Gemini 4 Neon"])
            self.assertEqual(by_today["Gemini 4 Neon"]["requests"], 1)
            self.assertEqual(by_today["Gemini 4 Hydrogen"]["requests"], 1)

            # 确认历史缓存没有被覆盖掉
            self.assertEqual(res_all["requests"], 3)
            with open(cache_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["hist-conv"]["calls"], 1)
            self.assertEqual(saved["today-conv"]["source"], "transcript")

    def test_ag_cli_brain_and_log_model_merge(self):
        import datetime

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts_cli = (now_utc - datetime.timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
        today_local = now_utc.astimezone().strftime("%Y-%m-%d")

        with tempfile.TemporaryDirectory() as td:
            cache_file = os.path.join(td, "antigravity_agg.json")
            ag_db = os.path.join(td, "conversation_summaries.db")
            con = sqlite3.connect(ag_db)
            con.execute(
                "CREATE TABLE conversation_summaries "
                "(conversation_id TEXT PRIMARY KEY, last_modified_time TEXT, title TEXT)"
            )
            cli_cid = "11111111-2222-3333-4444-555555555555"
            # 插入 35 条占位于前的空会话，验证 CLI 会话在 max_conversations=30 之外仍能被扫描
            for idx in range(35):
                con.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                    (f"ide-empty-{idx:02d}", ts_cli, f"ide-{idx}"),
                )
            con.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                (cli_cid, "2026-11-20T00:00:00Z", "cli-test"),
            )
            con.commit()
            con.close()

            ide_brain = os.path.join(td, "ide_brain")
            cli_brain = os.path.join(td, "cli_brain")
            cli_log_dir = os.path.join(td, "cli_log")
            os.makedirs(ide_brain, exist_ok=True)
            os.makedirs(os.path.join(cli_brain, cli_cid, ".system_generated", "logs"), exist_ok=True)
            os.makedirs(cli_log_dir, exist_ok=True)

            cli_tr = os.path.join(cli_brain, cli_cid, ".system_generated", "logs", "transcript.jsonl")
            with open(cli_tr, "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "created_at": ts_cli,
                    "input_tokens": 500,
                    "output_tokens": 100,
                    "cache_read_tokens": 900,
                    "status": "DONE",
                }) + "\n")

            with open(os.path.join(cli_log_dir, "cli-test.log"), "w", encoding="utf-8") as f:
                f.write('I1125 09:00:00.000000 1 printmode.go:208] Print mode: starting (promptLength=10, model="gemini-4-neon-high", conversationID="")\n')
                f.write(f'I1125 09:00:01.000000 1 session.go:201] Print mode: conversation={cli_cid}, sending message\n')

            stats_api._AG_CACHE_FILE = cache_file
            stats_api._AG_MEM.clear()
            stats_api._AG_MEM.update({"loaded": False, "data": {}})
            stats_api._AG_NATIVE_MEM["files"].clear()
            stats_api._AG_CLI_LOG_MEM["files"].clear()
            stats_api._AG_CLI_LOG_MEM["cid_models"].clear()

            with patch.object(stats_api, "ANTIGRAVITY_DB", ag_db), \
                 patch.object(stats_api, "ANTIGRAVITY_CLI_DB", os.path.join(td, "missing_cli.db")), \
                 patch.object(stats_api, "_AG_BRAIN_DIR", ide_brain), \
                 patch.object(stats_api, "_AG_CLI_BRAIN_DIR", cli_brain), \
                 patch.object(stats_api, "_AG_CLI_LOG_DIR", cli_log_dir), \
                 patch.object(stats_api, "_AG_CLI_MAIN_LOG", ""), \
                 patch.object(stats_api, "_get_ag_default_model", return_value="gemini-4-hydrogen-high"), \
                 patch.object(stats_api, "_ls_info", return_value=(None, None)):
                today_start = datetime.datetime.strptime(today_local, "%Y-%m-%d").timestamp()
                res = stats_api.antigravity_tokens(since=today_start)
                native = stats_api._antigravity_native_rows(today_start)

            self.assertTrue(res["available"])
            self.assertEqual(res["requests"], 1)
            self.assertEqual(res["total_tokens"], 1500)
            self.assertEqual(res["models"][0]["model"], "Gemini 4 Neon")
            self.assertEqual(len(native), 1)
            self.assertEqual(native[0]["model"], "Gemini 4 Neon")

    def test_ag_cli_db_zero_mtime_and_orphan_brain_multiday(self):
        import datetime

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        old_utc = now_utc - datetime.timedelta(days=5)
        ts_old = old_utc.isoformat().replace("+00:00", "Z")
        ts_now = (now_utc - datetime.timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
        today_local = now_utc.astimezone().strftime("%Y-%m-%d")

        with tempfile.TemporaryDirectory() as td:
            cache_file = os.path.join(td, "antigravity_agg.json")
            ide_db = os.path.join(td, "ide.db")
            cli_db = os.path.join(td, "cli.db")
            for p in (ide_db, cli_db):
                con = sqlite3.connect(p)
                con.execute(
                    "CREATE TABLE conversation_summaries "
                    "(conversation_id TEXT PRIMARY KEY, last_modified_time TEXT, title TEXT)"
                )
                con.commit()
                con.close()

            cid_cli_only = "aaaaaaaa-1111-2222-3333-444444444444"
            cid_zero_mtime = "bbbbbbbb-1111-2222-3333-444444444444"
            cid_orphan = "cccccccc-1111-2222-3333-444444444444"

            con = sqlite3.connect(cli_db)
            con.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                (cid_cli_only, ts_now, "cli-only"),
            )
            con.execute(
                "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                (cid_zero_mtime, "0001-01-01 00:00:00+00:00", "zero-mtime"),
            )
            con.commit()
            con.close()

            ide_brain = os.path.join(td, "ide_brain")
            cli_brain = os.path.join(td, "cli_brain")
            for cdir in (
                os.path.join(ide_brain),
                os.path.join(cli_brain, cid_cli_only, ".system_generated", "logs"),
                os.path.join(cli_brain, cid_zero_mtime, ".system_generated", "logs"),
                os.path.join(cli_brain, cid_orphan, ".system_generated", "logs"),
            ):
                os.makedirs(cdir, exist_ok=True)

            # 1) CLI-only DB 会话（今日 Hydrogen）
            with open(os.path.join(cli_brain, cid_cli_only, ".system_generated", "logs", "transcript.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE", "created_at": ts_now,
                    "model": "gemini-4-hydrogen-high",
                    "input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 3000, "status": "DONE",
                }) + "\n")

            # 2) DB mtime 为 0001-01-01 占位的多日会话（5天前 Argon + 今日 Hydrogen）
            with open(os.path.join(cli_brain, cid_zero_mtime, ".system_generated", "logs", "transcript.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE", "created_at": ts_old,
                    "model": "gemini-4-argon-high",
                    "input_tokens": 400, "output_tokens": 50, "cache_read_tokens": 50, "status": "DONE",
                }) + "\n")
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE", "created_at": ts_now,
                    "model": "gemini-4-hydrogen-xhigh",
                    "input_tokens": 500, "output_tokens": 100, "cache_read_tokens": 1400, "status": "DONE",
                }) + "\n")

            # 3) 未入任何 DB 的 brain 会话（今日 Hydrogen）
            with open(os.path.join(cli_brain, cid_orphan, ".system_generated", "logs", "transcript.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE", "created_at": ts_now,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 300, "output_tokens": 80, "cache_read_tokens": 620, "status": "DONE",
                }) + "\n")

            stats_api._AG_CACHE_FILE = cache_file
            stats_api._AG_MEM.clear()
            stats_api._AG_MEM.update({"loaded": False, "data": {}})

            with patch.object(stats_api, "ANTIGRAVITY_DB", ide_db), \
                 patch.object(stats_api, "ANTIGRAVITY_CLI_DB", cli_db), \
                 patch.object(stats_api, "_AG_BRAIN_DIR", ide_brain), \
                 patch.object(stats_api, "_AG_CLI_BRAIN_DIR", cli_brain), \
                 patch.object(stats_api, "_AG_CLI_LOG_DIR", ""), \
                 patch.object(stats_api, "_AG_CLI_MAIN_LOG", ""), \
                 patch.object(stats_api, "_ls_info", return_value=(None, None)):
                today_start = datetime.datetime.strptime(today_local, "%Y-%m-%d").timestamp()
                res_today = stats_api.antigravity_tokens(since=today_start)
                res_all = stats_api.antigravity_tokens()

            self.assertTrue(res_today["available"])
            self.assertEqual(res_today["requests"], 3)
            self.assertEqual(res_today["total_tokens"], 4200 + 2000 + 1000)
            by_today = {m["model"]: m for m in res_today["models"]}
            # 精确按日拆分：今日窗口只含 Hydrogen，不混入 5 天前的 Argon
            self.assertEqual(list(by_today.keys()), ["Gemini 4 Hydrogen"])
            self.assertEqual(by_today["Gemini 4 Hydrogen"]["requests"], 3)
            self.assertEqual(by_today["Gemini 4 Hydrogen"]["total_tokens"], 7200)

            by_all = {m["model"]: m for m in res_all["models"]}
            self.assertEqual(sorted(by_all.keys()), ["Gemini 4 Argon", "Gemini 4 Hydrogen"])
            self.assertEqual(by_all["Gemini 4 Argon"]["total_tokens"], 500)
            self.assertEqual(by_all["Gemini 4 Hydrogen"]["total_tokens"], 7200)


class TestAntigravityBackgroundDiscovery(unittest.TestCase):
    def test_dashboard_uses_local_stats_while_single_probe_runs(self):
        started = threading.Event()
        release = threading.Event()
        day = time.strftime("%Y-%m-%d")
        usage = [1, 14, 4, 2]
        cache = {"example": {
            "calls": 1, "input": 14, "output": 4, "cache_read": 2,
            "byday": {day: usage}, "models": {"Gemini 4 Hydrogen": usage},
        }}

        def discover():
            started.set()
            if not release.wait(timeout=5):
                raise AssertionError("dashboard waited for the probe")
            return 12001, None

        with patch.multiple(stats_api, _LS_CACHE=(0.0, None, None),
                            ANTIGRAVITY_DB="", ANTIGRAVITY_CLI_DB="",
                            _AG_BRAIN_DIR="", _AG_CLI_BRAIN_DIR="",
                            _AG_MODEL_SYNC_TS=0.0), \
             patch.object(stats_api, "_ag_load_cache", return_value=cache), \
             patch.object(stats_api, "_discover_ls", side_effect=discover) as probe, \
             patch.object(stats_api, "_ls_call", return_value={}) as rpc, \
             patch.object(stats_api, "_quota_rpc", return_value={}) as quota:
            try:
                cold = stats_api.antigravity_model_source()
                self.assertTrue(started.wait(timeout=5))
                self.assertEqual(cold["total_tokens"], 20)
                self.assertTrue(cold["available"])
                self.assertFalse(stats_api.antigravity_status()["available"])
                self.assertFalse(stats_api.antigravity_tokens()["live"])
                probe.assert_called_once()
                rpc.assert_not_called()
                quota.assert_not_called()
            finally:
                release.set()
                with stats_api._LS_PROBE_LOCK:
                    pass

            self.assertTrue(stats_api.antigravity_status()["available"])
            quota.assert_called_once_with(12001, None)
            self.assertTrue(stats_api.antigravity_tokens()["live"])
            self.assertEqual(stats_api.antigravity_model_source()["total_tokens"], 20)
            probe.assert_called_once()

    def test_offline_result_keeps_local_usage_available(self):
        with patch.multiple(stats_api, _LS_CACHE=(0.0, None, None),
                            ANTIGRAVITY_DB="", ANTIGRAVITY_CLI_DB="",
                            _AG_BRAIN_DIR="", _AG_CLI_BRAIN_DIR=""), \
             patch.object(stats_api, "_discover_ls", return_value=(None, None)) as probe, \
             patch.object(stats_api, "_ag_load_cache", return_value={
                 "example": {"calls": 1, "input": 12, "output": 3, "cache_read": 1,
                             "models": {"Gemini 4 Hydrogen": [1, 12, 3, 1]}},
             }):
            self.assertEqual(stats_api.antigravity_model_source()["total_tokens"], 16)
            with stats_api._LS_PROBE_LOCK:
                pass
            result = stats_api.antigravity_tokens()
            self.assertTrue(result["available"])
            self.assertEqual(result["total_tokens"], 16)
            self.assertFalse(result["live"])
            probe.assert_called_once()


if __name__ == "__main__":
    unittest.main()
