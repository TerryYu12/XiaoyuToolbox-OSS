# -*- coding: utf-8 -*-
"""Claude 本机解析：无 usage 占位行过滤（2026-10-13，离线，临时 jsonl）。

背景：Claude Code 会话文件里会写 <synthetic> 之类的合成消息（错误/系统事件），
usage 全 0。此前只有模型来源表跳过它们，分钟桶/请求流等消费端会把它们当一行
请求（v-t 模型下拉出现 <synthetic>、请求数 +1）。现于 _claude_native_parse
源头过滤：零 usage 行不出现在逐条列表中（部分字段为 0 的正常行保留）。
"""
import os
import tempfile
import unittest

import stats_api


def _line(ts, mid, model, usage):
    import json as _json
    return _json.dumps({
        "type": "assistant", "timestamp": ts, "sessionId": "s1",
        "entrypoint": "sdk-cli",
        "message": {"id": mid, "model": model, "usage": usage},
    }, ensure_ascii=False)


class TestClaudeNativeParseFilter(unittest.TestCase):

    def _parse(self, lines):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        return stats_api._claude_native_parse(path)

    def test_synthetic_zero_usage_skipped(self):
        rows = self._parse([
            _line("2026-10-13T03:36:47.000Z", "syn1", "<synthetic>",
                  {"input_tokens": 0, "output_tokens": 0,
                   "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
            _line("2026-10-13T03:00:00.000Z", "real1", "claude-sonnet-4-5",
                  {"input_tokens": 100, "output_tokens": 50,
                   "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}),
            '{"type":"user","message":{"role":"user","content":"hi"}}',
        ])
        self.assertEqual([r["id"] for r in rows], ["real1"])
        self.assertEqual(rows[0]["input"], 100)
        self.assertEqual(rows[0]["cache_read"], 1000)
        self.assertNotIn("<synthetic>", [r["model"] for r in rows])

    def test_partial_usage_kept(self):
        """只有 output 非零的合法行必须保留（过滤只针对全零）。"""
        rows = self._parse([
            _line("2026-10-13T03:01:00.000Z", "m3", "m",
                  {"input_tokens": 0, "output_tokens": 7}),
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["output"], 7)


if __name__ == "__main__":
    unittest.main()
