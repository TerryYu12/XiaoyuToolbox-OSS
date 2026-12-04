"""单元测试：仪表盘多源按日热力图聚合 stats_api.daily_heatmap()。"""

import datetime
import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import stats_api


class TestDailyHeatmap(unittest.TestCase):
    """验证 daily_heatmap 对多种本机来源的按日聚合与口径隔离。"""

    def test_aggregates_multi_sources_by_local_day(self):
        now = int(time.time())
        today0 = now - 600
        yest0 = today0 - 86400
        today_str = time.strftime("%Y-%m-%d", time.localtime(today0))
        yest_str = time.strftime("%Y-%m-%d", time.localtime(yest0))

        with tempfile.TemporaryDirectory() as td:
            # 1. Hermes DB
            hdb = os.path.join(td, "hermes.db")
            con = sqlite3.connect(hdb)
            con.execute(
                "CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL, "
                "ended_at REAL, last_activity_at REAL, model TEXT, "
                "input_tokens INT, output_tokens INT, cache_read_tokens INT, "
                "cache_write_tokens INT, api_call_count INT)"
            )
            con.execute(
                "CREATE TABLE session_model_usage (session_id TEXT, model TEXT, "
                "input_tokens INT, output_tokens INT, cache_read_tokens INT, "
                "cache_write_tokens INT, api_call_count INT, first_seen REAL, last_seen REAL)"
            )
            con.execute(
                "INSERT INTO sessions VALUES ('s1', ?, ?, ?, 'claude-4', 0, 0, 0, 0, 2)",
                (today0, today0 + 60, today0 + 60),
            )
            con.execute(
                "INSERT INTO session_model_usage VALUES ('s1', 'claude-4', 100, 50, 200, 10, 2, ?, ?)",
                (today0, today0 + 60),
            )
            con.commit()
            con.close()

            # 2. ZCode DB
            zdb = os.path.join(td, "zcode.db")
            zcon = sqlite3.connect(zdb)
            zcon.execute(
                "CREATE TABLE model_usage (started_at INT, input_tokens INT, output_tokens INT, "
                "cache_read_input_tokens INT, cache_creation_input_tokens INT, computed_total_tokens INT)"
            )
            zcon.execute(
                "INSERT INTO model_usage VALUES (?, 500, 100, 300, 0, 600)",
                (yest0 * 1000,),
            )
            zcon.commit()
            zcon.close()

            claude_rows = [
                {
                    "ts": today0 + 120,
                    "input": 20,
                    "output": 30,
                    "cache_read": 40,
                    "cache_creation": 5,
                    "cc_haha": False,
                },
                {
                    "ts": yest0 + 120,
                    "input": 10,
                    "output": 15,
                    "cache_read": 0,
                    "cache_creation": 0,
                    "cc_haha": True,
                },
            ]
            ag_ret = {
                "available": True,
                "by_day": [
                    {"date": today_str, "requests": 3, "input": 1000, "output": 200, "cache_read": 5000}
                ],
            }

            with patch.object(stats_api, "_claude_native_rows", return_value=claude_rows), \
                 patch.object(stats_api, "_dsh_rows", return_value=[]), \
                 patch.object(stats_api, "_active_agents", return_value=["default"]), \
                 patch.object(stats_api, "_agent_db", return_value=hdb), \
                 patch.object(stats_api, "_codex_scan", return_value={}), \
                 patch.object(stats_api, "ZCODE_DB", zdb), \
                 patch.object(stats_api, "_pi_session_paths", return_value=[]), \
                 patch.object(stats_api, "_opencode_db_candidates", return_value=[]), \
                 patch.object(stats_api, "_opencode_salvage_rows", return_value=[]), \
                 patch.object(stats_api, "_opencode_router_rows", return_value=[]), \
                 patch.object(stats_api, "_mimocode_db_candidates", return_value=[]), \
                 patch.object(stats_api, "WORKBUDDY_TRACE_DIR", os.path.join(td, "no_wb")), \
                 patch.object(stats_api, "antigravity_tokens", return_value=ag_ret):
                res = stats_api.daily_heatmap(days=30)

        self.assertTrue(res["available"])
        self.assertEqual(res["days"], 30)
        by_date = {e["date"]: e["sources"] for e in res["entries"]}

        self.assertIn(today_str, by_date)
        self.assertEqual(by_date[today_str]["claude"]["total"], 95)
        self.assertEqual(by_date[today_str]["claude"]["requests"], 1)
        self.assertEqual(by_date[today_str]["hermes"]["total"], 360)
        self.assertEqual(by_date[today_str]["hermes"]["requests"], 2)
        self.assertEqual(by_date[today_str]["antigravity"]["total"], 6200)
        self.assertEqual(by_date[today_str]["antigravity"]["requests"], 3)

        self.assertIn(yest_str, by_date)
        self.assertEqual(by_date[yest_str]["cc_haha"]["total"], 25)
        self.assertEqual(by_date[yest_str]["zcode"]["total"], 600)
        self.assertEqual(by_date[yest_str]["zcode"]["input"], 200)
        self.assertEqual(by_date[yest_str]["zcode"]["cache_read"], 300)


if __name__ == "__main__":
    unittest.main()
