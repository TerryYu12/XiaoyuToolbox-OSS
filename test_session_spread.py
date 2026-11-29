# -*- coding: utf-8 -*-
"""Hermes 会话按活跃区间分摊口径单元测试（2026-10-13，离线，临时库）。

覆盖 _session_spread 的窗口/边界/守恒，以及 _rate_series 对
[started_at, last_activity_at] 的分摊落桶（请求数仍记在会话启动桶；
跨窗会话只取窗内部分；已结束且落在窗外的会话不贡献）。
"""
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import stats_api

NOW = 1_800_000_030          # 30s into a minute bucket（1_800_000_000 % 60 == 0）


def _mk_ccs(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE proxy_request_logs (
        created_at INTEGER, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
        cache_read_tokens INTEGER, cache_creation_tokens INTEGER,
        input_token_semantics TEXT, total_cost_usd REAL,
        app_type TEXT, data_source TEXT)""")
    con.commit()
    con.close()


def _mk_hermes(path, sessions):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE sessions (
        started_at INTEGER, last_activity_at INTEGER, ended_at INTEGER, model TEXT,
        input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
        cache_write_tokens INTEGER, estimated_cost_usd REAL)""")
    con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)", sessions)
    con.commit()
    con.close()


class TestSessionSpread(unittest.TestCase):

    def test_full_overlap_conserves(self):
        # [1000, 1300) 对 60s 网格（起点 960）：首尾截断，占比之和 = 1
        s = stats_api._session_spread(1000, 1300, 60, 960, 10)
        self.assertEqual([b for b, _ in s], [0, 1, 2, 3, 4, 5])
        self.assertAlmostEqual(sum(f for _, f in s), 1.0)
        self.assertAlmostEqual(s[0][1], 20 / 300)
        self.assertAlmostEqual(s[-1][1], 40 / 300)

    def test_clip_to_window(self):
        # 会话 [0, 600) 只落在窗口 [240, 840) 内的部分：桶下标相对网格起点
        # （240 → 0），占比和 = 窗内 360s / 会话总长 600s
        s = stats_api._session_spread(0, 600, 60, 240, 10)
        self.assertEqual([b for b, _ in s], [0, 1, 2, 3, 4, 5])
        self.assertAlmostEqual(sum(f for _, f in s), 360 / 600)

    def test_missing_t1_single_point(self):
        s = stats_api._session_spread(1000, 0, 60, 960, 10)
        self.assertAlmostEqual(sum(f for _, f in s), 1.0)
        self.assertEqual([b for b, _ in s], [0, 1])

    def test_outside_window_empty(self):
        self.assertEqual(stats_api._session_spread(0, 100, 60, 240, 10), [])


class TestRateSeriesSpread(unittest.TestCase):

    SESSIONS = []

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ccs = os.path.join(self.tmp.name, "ccs.db")
        _mk_ccs(ccs)
        hermes = os.path.join(self.tmp.name, "state.db")
        _mk_hermes(hermes, type(self).SESSIONS)
        for a in (
            patch.object(stats_api, "CCS_DB", ccs),
            patch.object(stats_api, "HERMES", self.tmp.name),
            patch.object(stats_api, "AGENTS", ["default"]),
            patch.object(stats_api, "_agent_db", lambda name: hermes),
            patch.object(stats_api, "_claude_native_rows", lambda since=None: []),
            patch.object(stats_api, "_dsh_rows", lambda since=None: []),
            patch.object(stats_api, "_agent_recent_events", lambda since_ts: []),
            patch.object(stats_api, "_antigravity_native_rows", lambda since=None: []),
            patch.object(stats_api.os.path, "expanduser",
                         lambda p: os.path.join(self.tmp.name, "no_zcode.db")),
        ):
            a.start()
            self.addCleanup(a.stop)

    def _series(self, sessions, now=NOW, range_min=60):
        type(self).SESSIONS = sessions
        self.setUp()   # 重建临时库并重新打桩（addCleanup 会逐层清理）
        return stats_api._rate_series(now, range_min, 60)

    def test_live_session_spreads_and_current_bucket_nonzero(self):
        """活跃会话（30 分钟前开始、持续到现在）：分摊 30 个桶、
        最后一桶（当前分钟）> 0（修前恒 0），请求数记在启动桶。"""
        rs = self._series([(NOW - 1800, NOW, None, "m1", 600, 1200, 300, 900, 0.5)])
        mins = rs["minutes"]
        self.assertEqual(len(mins), 60)
        self.assertAlmostEqual(sum(m["output_tokens"] for m in mins), 1200.0)
        self.assertEqual(sum(m["requests"] for m in mins), 1)
        self.assertEqual(mins[29]["requests"], 1)          # 启动桶（cur_b-30 → 下标 29）
        self.assertEqual([i for i, m in enumerate(mins) if m["requests"]], [29])
        nz = [i for i, m in enumerate(mins) if m["output_tokens"] > 0]
        self.assertEqual(nz[0], 29)
        self.assertEqual(nz[-1], 59)                       # 当前桶也吃到分量
        self.assertGreater(mins[59]["output_tokens"], 0)
        # by_model 对齐且同一份数据
        self.assertIn("m1", rs["minutes_by_model"])
        self.assertGreater(rs["minutes_by_model"]["m1"][59]["output_tokens"], 0)

    def test_session_started_before_window_active_now(self):
        """2 小时前开始、仍在活跃：只取桶窗内部分，且当前桶非零。

        桶窗 = 最近 60 个分钟桶 [base, base+3600)，base = (cur_b-59)*60，
        故窗内重叠为 NOW-base（本用例 3570s），按占比 3570/7200 计入。
        """
        rs = self._series([(NOW - 7200, NOW, None, "m1", 0, 2400, 0, 0, 0.0)])
        mins = rs["minutes"]
        base = (NOW // 60 - 59) * 60
        self.assertAlmostEqual(sum(m["output_tokens"] for m in mins),
                               2400.0 * (NOW - base) / 7200.0)
        self.assertGreater(mins[59]["output_tokens"], 0)

    def test_ended_session_outside_window_contributes_nothing(self):
        """已结束且活跃区间落在窗外：[now-7200, now-3600] 无贡献。"""
        rs = self._series([(NOW - 7200, NOW - 3600, NOW - 3600, "m1", 10, 20, 0, 0, 0.0)])
        self.assertEqual(sum(m["output_tokens"] for m in rs["minutes"]), 0)

    def test_ended_session_inside_window_conserves(self):
        """窗内短会话（10 分钟）：全量计入，占比守恒，请求数 1 次。"""
        rs = self._series([(NOW - 900, NOW - 300, NOW - 300, "m1", 0, 600, 0, 0, 0.2)])
        mins = rs["minutes"]
        self.assertAlmostEqual(sum(m["output_tokens"] for m in mins), 600.0)
        self.assertEqual(sum(m["requests"] for m in mins), 1)
        self.assertAlmostEqual(sum(m["cost"] for m in mins), 0.2)


if __name__ == "__main__":
    unittest.main()
