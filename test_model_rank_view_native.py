"""Offline parity for the optional accelerator at the leaderboard loader."""
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ai_hub as hub


def board(name, count=3):
    return {
        "name": name,
        "benchmark": "Fixture",
        "description": "公开榜单离线样本",
        "updated_at": "2026-12-13",
        "source": "live",
        "items": [
            {"rank": i + 1, "model": f"{name} {i}", "score": 7.0, "meta": [i, None]}
            for i in range(count)
        ],
    }


def fixture():
    result = {k: board(k) for k in (
        "overall", "aa_index", "cap_frontiercode", "cap_briefcase", "cap_gdpval",
        "cap_gpqa", "arena", "arena__text__overall", "arena__vision__overall",
        "livebench__overall", "livebench__reasoning", "livecodebench",
        "aa_coding_agent", "aa_cyber",
        hub.ai_code_rankings.VALS_DEFAULT_BOARD, hub.ai_code_rankings.SEAL_DEFAULT_BOARD,
        *hub.MEDIA_PARENT_ALIASES.values(), *hub.MEDIA_ARENA_ALIASES.values(),
    )}
    result["livebench__reasoning"]["subnav_name"] = "推理"
    result["arena__vision__overall"]["subnav_name"] = "视觉"
    return result


class ModelRankViewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name, "ranks.json")
        self.enterContext(patch.object(hub, "RANKINGS_CACHE_FILE", self.cache))
        self.enterContext(patch.object(hub, "MODELS_CACHE_FILE", Path(tmp.name, "no-models.json")))

    def put(self, rankings):
        self.cache.write_bytes(json.dumps({"rankings": rankings}, ensure_ascii=False).encode())

    def parity(self, categories):
        for category in categories:
            with self.subTest(category=category):
                result = hub.load_ai_rankings(category)
                with patch.object(hub, "_rankings_projection", None):
                    self.assertEqual(
                        json.dumps(result, ensure_ascii=False),
                        json.dumps(hub.load_ai_rankings(category), ensure_ascii=False),
                    )

    def test_public_aliases_rows_metadata_and_stable_order(self):
        self.put(fixture())
        self.parity([
            *fixture(), "capability", "livebench", "arena", "vals", "seal",
            *hub.MEDIA_PARENT_ALIASES, *hub.MEDIA_ARENA_ALIASES, "unknown",
            "cap_unavailable", "arena__absent", "livebench__absent",
        ])
        result = hub.load_ai_rankings("livebench")
        self.assertEqual(result["category"], "livebench__overall")
        self.assertEqual(result["data"]["updated_at"], "2026-12-13")
        self.assertEqual(result["source_categories"]["livebench"][1]["name"], "推理")
        self.assertEqual([r["rank"] for r in result["data"]["items"]], [1, 2, 3])

    def test_seeded_missing_boards_empty_items_and_reordered_chips(self):
        rng = random.Random(2240)
        for _ in range(24):
            boards = list(fixture().items())
            rng.shuffle(boards)
            chosen = {k: v for k, v in boards if rng.randrange(3)}
            for v in chosen.values():
                if rng.randrange(7) == 0:
                    v["items"] = []
            self.put(chosen)
            self.parity(("overall", "capability", "arena", "livebench", "livebench__reasoning",
                         "aa_cyber", "vals", "seal", "multimodal", "unknown"))

    def test_empty_source_never_displays_popularity_or_a_sibling(self):
        boards = fixture()
        aliases = {"arena": "arena__text__overall", "livebench": "livebench__overall",
                   "capability": "cap_frontiercode"}
        keys = [*aliases.values(), "cap_gpqa", "aa_coding_agent", "aa_cyber",
                "arena__vision__overall", "livebench__reasoning"]
        for key in keys:
            boards[key] = board("Empty " + key, 0)
        self.put(boards)
        for category in [*keys, *aliases]:
            with self.subTest(category=category):
                key = aliases.get(category, category)
                result = hub.load_ai_rankings(category)
                self.assertEqual(result["category"], key)
                self.assertEqual(result["data"], boards[key])
        self.parity([*keys, *aliases])
        self.assertEqual(hub.load_ai_rankings("overall")["data"], boards["overall"])
        self.assertEqual(hub.load_ai_rankings("unknown")["data"], boards["overall"])

    def test_empty_cache_only_uses_a_snapshot_for_the_same_category(self):
        self.put({"overall": {}, "coding": {}, "livebench__overall": {},
                  "cap_briefcase": board("Older dimension"), "cap_gdpval": board("Oldest")})
        for key in ("overall", "coding"):
            self.assertEqual(hub.load_ai_rankings(key)["data"]["name"], hub.RANKINGS_DATA[key]["name"])
        self.assertEqual(hub.load_ai_rankings("livebench")["data"]["items"], [])
        self.assertEqual(hub.load_ai_rankings("capability")["data"]["name"], "Older dimension")
        self.assertIsNone(hub.load_ai_rankings("arena__absent")["data"])

    def test_empty_missing_and_noncanonical_cache(self):
        self.parity(("overall", "capability", "arena", "livebench"))
        for raw in (b'{bad', b'[]', b'{"rankings":[]}', b'{"rankings":{}}',
                    b'{"rankings":{"overall":{},"overall":{"items":[{"rank":1,"model":"last"}]}}}',
                    b'{"rankings":{"arena__bad":{"name":"first","name":"last"}}}',
                    b'{"rankings":{"overall":{"items":[{"score":NaN}]}}}'):
            self.cache.write_bytes(raw)
            self.parity(("overall", "capability", "arena", "livebench"))

    def test_broken_record_does_not_hide_valid_boards(self):
        self.put({"overall": None, "arena__text__overall": [], "livebench__overall": board("OK")})
        self.parity(("overall", "arena", "livebench"))
        self.assertEqual(hub.load_ai_rankings("livebench")["data"], board("OK"))

    def test_optional_old_abi_or_runtime_error_keeps_python(self):
        self.put(fixture())
        expected = hub.load_ai_rankings("livebench")
        for replacement in (None, lambda *_: None, lambda *_: b"{not json", lambda *_: b"[]"):
            with patch.object(hub, "_rankings_projection", replacement):
                self.assertEqual(hub.load_ai_rankings("livebench"), expected)
        with patch.object(hub, "_rankings_projection", side_effect=RuntimeError("ABI")):
            self.assertEqual(hub.load_ai_rankings("livebench"), expected)

    @unittest.skipIf(hub._rankings_projection is None, "optional Rust module not built")
    def test_native_keeps_selected_rows_and_other_nav_only(self):
        self.put(fixture())
        with patch.object(hub, "_load_rankings_cache", side_effect=AssertionError("fallback used")):
            view = hub._load_rankings_view("livebench")
            self.assertEqual(view["livebench__overall"], board("livebench__overall"))
            self.assertEqual(view["livebench__reasoning"],
                             {"name": "livebench__reasoning", "subnav_name": "推理"})
            self.assertEqual(view["aa_index"], {})
            self.assertEqual(hub.load_ai_rankings("livebench")["data"], board("livebench__overall"))


if __name__ == "__main__":
    unittest.main()
