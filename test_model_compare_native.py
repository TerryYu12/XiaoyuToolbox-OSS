"""Offline parity fixtures for the public /api/ai/models entry point."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ai_hub as hub


class ComparePageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "ai_models_cache.json")
        p = patch.object(hub, "MODELS_CACHE_FILE", self.path)
        p.start()
        self.addCleanup(p.stop)
        self.fast = hub._native_model_page

    def check(self, cached, source="aa", board="text", q="", limit=300, native=True):
        raw = cached if isinstance(cached, bytes) else json.dumps(
            cached, indent=1, ensure_ascii=False).encode()
        self.path.write_bytes(raw)
        with patch.object(hub, "_native_model_page", None):
            expect = hub.load_ai_models(q, limit, source, board)
        got = hub.load_ai_models(q, limit, source, board)
        self.assertEqual(expect, got)
        self.assertEqual(raw, self.path.read_bytes())
        if native and self.fast is not None:
            try:
                limit = max(1, min(int(limit), 5000))
            except (TypeError, ValueError):
                limit = 300
            projected = hub._project_model_page(raw, source, board, q, limit, hub.FALLBACK_CAP_DIMS
                                                if source == "aa" else [])
            self.assertIsNotNone(projected, "native path unexpectedly declined")
            self.assertEqual(expect, projected)
        return got

    def test_ignore_other_sources_and_preserve_raw_models(self):
        model = {"name": "Big", "org": "X", "x": 2**159, "cap": {"z": 2.675, "a": -0.0}}
        for source in ("aa", "livebench", "vals"):
            got = self.check({"sources": {source: {"models": [model], "dimensions": [{"key": "z"}],
                                                   "updated_at": "now", "published_at": "then"},
                                          "arena": {"boards": {}}}}, source=source)
            self.assertIsNone(got["board"])
            self.assertEqual(got["items"], [model])
            self.assertEqual(list(got["items"][0]["cap"]), ["z", "a"])
            self.assertEqual(got["published_at"], "then")
            self.assertEqual(got["dimensions"], [{"key": "z"}])

    def test_legacy_aa_only(self):
        old = {"models": [{"name": "A"}], "updated_at": "old"}
        self.assertEqual(self.check(old)["dimensions"], hub.FALLBACK_CAP_DIMS)
        self.assertEqual(self.check(old, source="vals", native=False)["items"], [])

    def test_arena_board_and_metadata(self):
        boards = {"z-last": {"board": "z-last", "models": [{"name": "Z"}]},
                  "a-first": {"board": "a-first", "updated_at": "board",
                              "models": [{"name": "A"}]}}
        source = {"boards": boards, "updated_at": "source", "published_at": "day",
                  "board_options": [{"id": "z-last"}, {"id": "a-first"}]}
        root = {"sources": {"arena": source}}
        fallback = self.check(root, "arena", "not-found")
        self.assertEqual(fallback["board"], "z-last")
        self.assertEqual(fallback["items"][0]["name"], "Z")
        self.assertEqual(fallback["updated_at"], "source")
        self.assertEqual(fallback["published_at"], "day")
        self.assertEqual(fallback["board_options"], source["board_options"])
        matched = self.check(root, "arena", "a-first")
        self.assertEqual(matched["updated_at"], "board")
        self.assertEqual(matched["source_updated_at"], "source")
        boards["text"] = {"board": "text", "models": [{"name": "T"}]}
        self.assertEqual(self.check(root, "arena", "missing")["board"], "text")
        boards["empty"] = {}
        self.assertEqual(self.check(root, "arena", "empty", native=False)["board"], "text")
        boards.clear()
        self.assertEqual(self.check(root, "arena", "missing", native=False)["board"], "missing")

    def test_query_limits_and_stable_order(self):
        rows = [{"name": f"Demo {n}", "org": "样本"} for n in range(5008)]
        for q, limit, expected in [(" DEmO ", "21", 21), ("样本", "9000", 5000),
                                    ("  ", 0, 1), ("", "bad", 300)]:
            got = self.check({"models": rows}, q=q, limit=limit)
            self.assertEqual(got["items"], rows[:expected])
            self.assertEqual(got["total"], len(rows))
        self.assertEqual(self.check({"models": rows}, q="not there")["total"], 0)

    def test_unicode_and_numeric_compatibility(self):
        rows = [{"name": "İstanbul", "org": "ΕΛΛΑΣ"}, {"name": "测🚀", "org": "Moon"}]
        for q in ("i\u0307", "ελλας", "🚀"):
            self.assertEqual(self.check({"models": rows}, q=q, native=False)["total"], 1)
        nonstandard = b'{"models":[{"name":"Case","x":Infinity}]}'
        self.assertEqual(self.check(nonstandard, native=False)["items"][0]["x"], float("inf"))
        self.check(b'{"models":[{"name":"\\udc80"}]}', native=False)

    def test_missing_broken_and_unknown(self):
        self.assertEqual(hub.load_ai_models()["items"], [])
        for raw in (b"", b"{}", b"not JSON", b'{"models":[', b'{"models":["\xff"]}'):
            self.assertEqual(self.check(raw, native=False)["total"], 0)
        self.assertEqual(self.check({}, source="nope", native=False)["status"], "error")

    def test_read_only_same_size_refresh_and_failing_extension(self):
        for name in ("aaa", "bbb"):
            root = {"models": [{"name": name}]}
            self.assertEqual(self.check(root)["items"][0]["name"], name)
        with patch.object(hub, "_native_model_page", side_effect=OSError("incompatible ABI")):
            self.assertEqual(hub.load_ai_models()["items"][0]["name"], "bbb")


if __name__ == "__main__":
    unittest.main()
