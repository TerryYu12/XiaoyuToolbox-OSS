# -*- coding: utf-8 -*-
"""Codex 窗口分摊口径单元测试(2026-10-11,离线不触碰真实 rollout 文件)。

覆盖 _codex_window_ratio 与 _codex_models / codex_stats 的模型×时间二维
分摊:长寿会话文件的全会话累计按窗口内事件 token 权重切分,明细之和 ==
卡片总量,「全部」窗口与旧累计口径严格一致。
"""
import unittest
from unittest.mock import patch

import stats_api


def _ev(ts, pure=0, out=0, cr=0, cw=0, model="m1"):
    return (ts, pure, out, cr, cw, model)


def _mock_item(model_rows, events, cum=(1000, 0, 0, 100)):
    """构造 _codex_scan 缓存项:(key, per-file行, 模型明细行, 逐事件行)。"""
    inp, cached, cw, outp = cum
    row = (0, len(events), inp, cached, cw, outp)
    return ((0, 0), row, model_rows, events)


def _two_model_fixture():
    """长寿会话:全累计 input=1000/output=100;事件权重 m1=880、m2=220,
    其中今日(since=1000)各有一条权重 110 的事件。"""
    model_rows = [
        (0, "m1", 4, 800, 0, 0, 80),
        (0, "m2", 2, 200, 0, 0, 20),
    ]
    events = [
        _ev(500, pure=300, out=30, model="m1"),
        _ev(500, pure=300, out=30, model="m1"),
        _ev(2000, pure=100, out=10, model="m1"),
        _ev(2000, pure=100, out=10, model="m1"),
        _ev(500, pure=100, out=10, model="m2"),
        _ev(2000, pure=100, out=10, model="m2"),
    ]
    return _mock_item(model_rows, events)


class TestCodexWindowRatio(unittest.TestCase):

    def test_all_window_is_one(self):
        events = [_ev(100, pure=10), _ev(200, pure=30)]
        self.assertEqual(stats_api._codex_window_ratio(events, None), 1.0)

    def test_no_events_is_one(self):
        self.assertEqual(stats_api._codex_window_ratio([], 1000), 1.0)

    def test_window_split(self):
        # 历史权重 10,窗口内权重 30 → 0.75
        events = [_ev(500, pure=10), _ev(1500, pure=30)]
        self.assertAlmostEqual(stats_api._codex_window_ratio(events, 1000), 0.75)


class TestCodexModels(unittest.TestCase):

    def test_window_split_and_total_consistency(self):
        rows = {r["model"]: r
                for r in stats_api._codex_models(1000, {"f": _two_model_fixture()})}
        # m1: 全累计 880 × 窗口占比 220/880 = 220;m2: 220 × 110/220 = 110
        self.assertEqual(rows["m1"]["total_tokens"], 220)
        self.assertEqual(rows["m2"]["total_tokens"], 110)
        # 明细 total 之和 == 卡片总量 (1000+100) × file_ratio(330/1100) = 330
        self.assertEqual(sum(r["total_tokens"] for r in rows.values()), 330)
        # requests = 窗口内去重事件数(模型级精分摊,≠ 文件级均摊)
        self.assertEqual(rows["m1"]["requests"], 2)
        self.assertEqual(rows["m2"]["requests"], 1)

    def test_all_window_untouched(self):
        rows = {r["model"]: r
                for r in stats_api._codex_models(None, {"f": _two_model_fixture()})}
        self.assertEqual(rows["m1"]["total_tokens"], 880)
        self.assertEqual(rows["m2"]["total_tokens"], 220)
        self.assertEqual(rows["m1"]["requests"], 4)
        self.assertEqual(rows["m2"]["requests"], 2)

    def test_ts_failures_redistributed_by_events(self):
        # 模型行存在但该模型无带时间戳事件:其份额按 events 分布摊给其他
        # 模型(事件只定分布、绝对量以文件累计为基),不再独立成行
        model_rows = [(0, "m3", 5, 100, 0, 0, 0)]
        events = [_ev(500, pure=400, out=0, model="m1")]
        item = _mock_item(model_rows, events, cum=(500, 0, 0, 0))
        rows = stats_api._codex_models(1000, {"f": item})
        self.assertNotIn("m3", [r["model"] for r in rows])
        # 窗口内 0 事件 → 全部计 0
        self.assertEqual(sum(r["total_tokens"] for r in rows), 0)

    def test_file_without_events_uses_precomputed_rows(self):
        # 无带时间戳事件的文件:沿用预制分摊行整窗计入(与旧口径一致)
        model_rows = [(0, "m3", 5, 100, 0, 0, 0)]
        item = _mock_item(model_rows, [], cum=(100, 0, 0, 0))
        rows = {r["model"]: r for r in stats_api._codex_models(1000, {"f": item})}
        self.assertEqual(rows["m3"]["total_tokens"], 100)
        self.assertEqual(rows["m3"]["requests"], 5)


class TestCodexStats(unittest.TestCase):

    def _patch_scan(self, item):
        return (patch.object(stats_api, "_codex_scan", return_value={"f": item}),
                patch.object(stats_api, "_codex_ccs_cost", return_value=(0.0, 0)))

    def test_window_split(self):
        pa, pb = self._patch_scan(_two_model_fixture())
        with pa, pb:
            tool = stats_api.codex_stats(1000)
        self.assertTrue(tool["available"])
        self.assertEqual(tool["total_tokens"], 330)      # (1000+100) × 0.3
        self.assertEqual(tool["requests"], 3)            # 窗口内去重事件数
        self.assertEqual(tool["cache_hit_rate"], 0.0)
        self.assertEqual(sum(m["total_tokens"] for m in tool["models"]),
                         tool["total_tokens"])

    def test_all_window_matches_legacy_cumulative(self):
        pa, pb = self._patch_scan(_two_model_fixture())
        with pa, pb:
            tool = stats_api.codex_stats(None)
        self.assertEqual(tool["total_tokens"], 1100)     # 与旧累计口径一致
        self.assertEqual(tool["requests"], 6)            # 全部去重事件数
        self.assertEqual(sum(m["total_tokens"] for m in tool["models"]),
                         tool["total_tokens"])

    def test_empty_scan_unavailable(self):
        with patch.object(stats_api, "_codex_scan", return_value={}):
            tool = stats_api.codex_stats(1000)
        self.assertFalse(tool["available"])

    def test_rollout_index_include_zst_and_stem_dedup(self):
        import os
        import shutil
        import tempfile
        import codex_rollout_index

        tmp = tempfile.mkdtemp(prefix="xy_codex_idx_")
        try:
            day_dir = os.path.join(tmp, "sessions", "2026", "12", "01")
            arch_dir = os.path.join(tmp, "archived_sessions")
            os.makedirs(day_dir, exist_ok=True)
            os.makedirs(arch_dir, exist_ok=True)

            p_plain = os.path.join(day_dir, "rollout-2026-12-01T00-00-00-a.jsonl")
            p_dup_zst = p_plain + ".zst"
            p_only_zst = os.path.join(day_dir, "rollout-2026-12-01T00-00-00-b.jsonl.zst")
            p_arch_zst = os.path.join(arch_dir, "rollout-2026-12-01T00-00-00-c.jsonl.zst")
            for fp in (p_plain, p_dup_zst, p_only_zst, p_arch_zst):
                with open(fp, "wb") as fh:
                    fh.write(b"{}\n")

            codex_rollout_index.invalidate_cache()
            plain_only = codex_rollout_index.list_rollout_paths(
                os.path.join(tmp, "sessions"), arch_dir, include_archived=True, include_zst=False, ttl=0
            )
            self.assertEqual(plain_only, [p_plain])

            with_zst = codex_rollout_index.list_rollout_paths(
                os.path.join(tmp, "sessions"), arch_dir, include_archived=True, include_zst=True, ttl=0
            )
            self.assertEqual(set(with_zst), {p_plain, p_only_zst, p_arch_zst})
        finally:
            codex_rollout_index.invalidate_cache()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
