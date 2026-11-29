# -*- coding: utf-8 -*-
"""Pi / OMP 本地统计模块单元测试。

覆盖:
- _pi_session_dirs / _pi_session_paths 多目录扫描 (~/.pi 与 ~/.omp)
- pi_model_source 模型来源解析 (聚合、窗口过滤)
- pi_stats 工具卡数据构建 (token 统计、成本计算、模型明细)
- _pi_event_rows 逐事件提取 (时间戳、模型、纯 input / output / cache / cost)
"""
import os
import unittest
import stats_api


class TestPiOmpStats(unittest.TestCase):

    def test_session_dirs_discovery(self):
        dirs = stats_api._pi_session_dirs()
        self.assertIsInstance(dirs, list)
        for d in dirs:
            self.assertTrue(os.path.isdir(d))

    def test_session_paths(self):
        paths = stats_api._pi_session_paths()
        self.assertIsInstance(paths, list)
        self.assertTrue(len(paths) > 0, "应能发现本机存在的 Pi 或 OMP session 文件")
        # 验证能发现 .omp 目录下的 session
        has_omp = any(".omp" in p for p in paths)
        self.assertTrue(has_omp, "应发现 ~/.omp 下的 session 文件")

    def test_pi_model_source_all(self):
        res = stats_api.pi_model_source(since_ts=None)
        self.assertTrue(res.get("available"))
        self.assertTrue(res.get("has_data"))
        self.assertEqual(res.get("id"), "pi")
        self.assertEqual(res.get("name"), "Pi / OMP")
        self.assertGreater(res.get("total_tokens", 0), 0)
        self.assertGreater(res.get("requests", 0), 0)
        self.assertIsInstance(res.get("models"), list)
        self.assertTrue(len(res["models"]) > 0)

    def test_pi_stats_all(self):
        tool = stats_api.pi_stats(since_ts=None)
        self.assertTrue(tool.get("available"))
        self.assertEqual(tool.get("name"), "Pi / OMP")
        self.assertEqual(tool.get("app_type"), "pi")
        self.assertEqual(tool.get("group"), "Pi")
        self.assertGreater(tool.get("total_tokens", 0), 0)
        self.assertGreater(tool.get("requests", 0), 0)
        self.assertGreater(tool.get("sessions", 0), 0)
        self.assertIsInstance(tool.get("models"), list)
        if tool.get("cost_usd") is not None:
            self.assertGreaterEqual(tool["cost_usd"], 0.0)

    def test_pi_event_rows(self):
        events = stats_api._pi_event_rows(since_ts=0)
        self.assertIsInstance(events, list)
        self.assertTrue(len(events) > 0, "应提取到至少一条历史事件")
        ev = events[0]
        # 结构: (ts, pure_input, output, cache_read, cache_write, model, cost)
        self.assertGreaterEqual(len(ev), 7)
        self.assertIsInstance(ev[0], (int, float))
        self.assertIsInstance(ev[5], str)  # model name
        self.assertIsInstance(ev[6], (int, float))  # cost

    def test_tools_overview_includes_pi(self):
        overview = stats_api.tools_overview(since=None)
        tools = overview.get("tools", [])
        pi_tool = next((t for t in tools if t.get("name") == "Pi / OMP" or t.get("app_type") == "pi"), None)
        self.assertIsNotNone(pi_tool, "tools_overview 应包含 Pi / OMP 工具条目")
        self.assertEqual(pi_tool.get("group"), "Pi")
        self.assertGreater(pi_tool.get("total_tokens", 0), 0)


if __name__ == "__main__":
    unittest.main()
