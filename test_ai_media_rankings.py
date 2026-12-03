import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from ai_media_rankings import (
    MEDIA_CATEGORY_OPTIONS, MEDIA_DEFAULT_BOARDS, AA_BOARD_URLS,
    enrich_model_metadata, fetch_media_rankings, normalize_aa_rows,
    normalize_asr_rows,
)


class MediaRankingTests(unittest.TestCase):
    def test_asr_sorts_lower_wer_first_and_keeps_source_fields(self):
        rows = [
            {"model": "vendor/closed-asr", "avg": 4.34, "RTFx": None,
             "License": "Proprietary", "Size (B)": None},
            {"model": "vendor/open-asr", "avg": 8.73, "RTFx": 4014.67,
             "License": "apache-2.0", "Size (B)": 0.038},
        ]
        items = normalize_asr_rows(rows)
        self.assertEqual([item["model"] for item in items],
                         ["vendor/closed-asr", "vendor/open-asr"])
        self.assertEqual(items[0]["score"], 4.34)
        self.assertEqual(items[0]["direction"], "lower")
        self.assertEqual(items[0]["open_status"], "闭源")
        self.assertIsNone(items[0]["parameters_b"])
        self.assertEqual(items[1]["parameters_b"], 0.038)

    def test_asr_missing_fields_and_cap(self):
        rows = [{"model": f"m{i}", "avg": float(125 - i)} for i in range(125)]
        items = normalize_asr_rows(rows)
        self.assertEqual(len(items), 100)
        self.assertEqual([item["rank"] for item in items], list(range(1, 101)))
        self.assertEqual([item["score"] for item in items], list(map(float, range(1, 101))))
        self.assertEqual((items[0]["open_status"], items[0]["parameters_b"],
                          items[0]["license"]), ("未知", None, "未知"))

    def test_aa_public_rows_preserve_evidence(self):
        rows = [{"formatted": {"name": "MiniMax H3", "creator": "MiniMax",
                               "release_date": "2026-07", "price": "$7.80 /min"},
                 "values": {"id": "minimax-h3", "elo": 1220, "ci": "-8/+8",
                            "appearances": 8602, "open_weight_url":
                            "https://huggingface.co/minimax/h3"}}]
        item = normalize_aa_rows("video__text_to_video__audio", rows)[0]
        self.assertEqual((item["source_id"], item["score"], item["ci"], item["samples"]),
                         ("minimax-h3", 1220, "-8/+8", 8602))
        self.assertEqual((item["released"], item["price"], item["open_status"]),
                         ("2026-07", "$7.80 /min", "开放权重"))
        self.assertEqual(item["details"]["repository_url"],
                         "https://huggingface.co/minimax/h3")
        self.assertEqual((item["parameters_b"], item["license"]), (None, "未知"))

    def test_board_map(self):
        ids = [option["id"] for options in MEDIA_CATEGORY_OPTIONS.values()
               for option in options]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 10)
        self.assertEqual(set(ids) - {"audio__asr"}, set(AA_BOARD_URLS))
        for category, board_id in MEDIA_DEFAULT_BOARDS.items():
            self.assertIn(board_id, [option["id"] for option in
                                     MEDIA_CATEGORY_OPTIONS[category]])

    def test_metadata_cache_and_failure(self):
        items = [{"model": "a", "details": {"repository_url": "https://huggingface.co/acme/a"},
                  "parameters_b": None, "license": "未知", "open_status": "未知"},
                 {"model": "b", "details": {"repository_url": "https://huggingface.co/acme/a"},
                  "parameters_b": None, "license": "未知", "open_status": "未知"},
                 {"model": "c", "details": {"repository_url": "https://huggingface.co/acme/missing"},
                  "parameters_b": None, "license": "未知", "open_status": "未知"}]
        calls = []
        def fetch(repo):
            calls.append(repo)
            if repo.endswith("missing"):
                raise TimeoutError()
            return {"safetensors": {"parameters": {"F16": 1_200_000_000,
                                                     "BF16": 300_000_000}},
                    "license": "apache-2.0"}
        out, cache = enrich_model_metadata(items, {}, fetch)
        self.assertEqual(calls, ["acme/a", "acme/missing"])
        self.assertEqual([out[i]["parameters_b"] for i in range(2)], [1.5, 1.5])
        self.assertEqual([out[i]["license"] for i in range(2)], ["apache-2.0"] * 2)
        self.assertIsNone(out[2]["parameters_b"])
        self.assertIn("acme/a", cache)

    def test_fetch_selects_all_and_audio_modes_with_partial_error(self):
        global_audio = [
            {"formatted": {"name": "A"}, "values": {"id": "a", "elo": 1200}},
            {"formatted": {"name": "A duplicate"}, "values": {"id": "a", "elo": 1100}},
            {"formatted": {"name": "B"}, "values": {"id": "b", "elo": 1190}},
        ]
        page = {"tables": [
            {"tab": "All", "audioMode": "with_audio", "rows": global_audio},
            {"tab": "All", "audioMode": "without_audio", "rows":
             [{"formatted": {"name": "Silent"}, "values": {"id": "silent", "elo": 1000}}]},
            {"tab": "Animals", "audioMode": "with_audio", "rows":
             [{"formatted": {"name": "Animal"}, "values": {"id": "animal", "elo": 1500}}]},
        ]}
        def rsc(url):
            if url.endswith("image-to-video"):
                raise TimeoutError("image page")
            return page if "text-to-video" in url else {"tables": []}
        def ds(url):
            if "/splits?" in url:
                return {"splits": [{"config": "default", "split": "train"}]}
            return {"rows": [{"row": {"model": f"m{i}", "avg": 67 - i}}
                             for i in range(67)], "num_rows_total": 67}
        boards, metadata, errors = fetch_media_rankings(
            lambda url: {}, rsc, ds, {})
        self.assertEqual([i["source_id"] for i in
                          boards["video__text_to_video__audio"]["items"]], ["a", "b"])
        self.assertEqual([i["source_id"] for i in
                          boards["video__text_to_video__no_audio"]["items"]], ["silent"])
        self.assertNotIn("video__image_to_video__audio", boards)
        self.assertIn("video__image_to_video__audio", errors)
        self.assertEqual(len(boards["audio__asr"]["items"]), 67)
        self.assertEqual(boards["audio__asr"]["num_rows_total"], 67)
        self.assertEqual([i["score"] for i in boards["audio__asr"]["items"][:2]], [1, 2])
        self.assertIsInstance(metadata, dict)

    def test_asr_dataset_request_contract(self):
        urls = []
        def ds(url):
            urls.append(url)
            if "/splits?" in url:
                return {"splits": [{"config": "default", "split": "train"}]}
            return {"rows": [{"row": {"model": "a", "avg": 2}}], "num_rows_total": 1}
        fetch_media_rankings(lambda url: {}, lambda url: {"tables": []}, ds, {})
        self.assertEqual(len(urls), 2)
        splits = parse_qs(urlparse(urls[0]).query)
        rows = parse_qs(urlparse(urls[1]).query)
        self.assertEqual(splits["dataset"], ["hf-audio/open-asr-leaderboard-results"])
        self.assertEqual((rows["config"], rows["split"], rows["length"]),
                         (["default"], ["train"], ["100"]))


class MediaIntegrationTests(unittest.TestCase):
    """媒体榜接进刷新 / 缓存 / 分类后的行为（Task 2）。"""

    def setUp(self):
        import ai_fetcher
        import ai_hub
        self.fetcher = ai_fetcher
        self.hub = ai_hub
        self.tmp = tempfile.mkdtemp(prefix="media_rank_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_metadata_cache_is_separate_from_models_cache(self):
        meta_file = Path(self.tmp) / "ai_media_metadata_cache.json"
        models_file = Path(self.tmp) / "ai_models_cache.json"
        models_file.write_text('{"sources": {"aa": {"models": [1]}}}', encoding="utf-8")
        before = models_file.read_bytes()
        with mock.patch.object(self.fetcher, "MEDIA_METADATA_CACHE", meta_file), \
                mock.patch.object(
                    self.fetcher.ai_media_rankings, "fetch_media_rankings",
                    return_value=({"audio__asr": {"items": [{"model": "a"}]}},
                                  {"acme/a": {"license": "mit"}}, {})):
            rankings, errors = self.fetcher._fetch_media_rankings()
        self.assertEqual(list(rankings), ["audio__asr"])
        self.assertEqual(errors, {})
        self.assertEqual(json.loads(meta_file.read_text(encoding="utf-8")),
                         {"acme/a": {"license": "mit"}})
        self.assertEqual(models_file.read_bytes(), before)   # 对比目录缓存不得被动

    def test_malformed_metadata_cache_loads_empty(self):
        meta_file = Path(self.tmp) / "ai_media_metadata_cache.json"
        meta_file.write_text("{not json", encoding="utf-8")
        seen = {}
        with mock.patch.object(self.fetcher, "MEDIA_METADATA_CACHE", meta_file), \
                mock.patch.object(
                    self.fetcher.ai_media_rankings, "fetch_media_rankings",
                    side_effect=lambda http, rsc, ds, old: (
                        seen.update(old=old) or {}, {}, {})):
            self.fetcher._fetch_media_rankings()
        self.assertEqual(seen["old"], {})

    def test_full_refresh_includes_media_and_records_board_errors(self):
        media = {"audio__asr": {"items": [{"rank": 1, "model": "a"}]}}
        with mock.patch.object(self.fetcher, "_fetch_existing_rankings",
                               return_value=({}, {"models": [1]})), \
                mock.patch.object(self.fetcher, "_fetch_arena_dataset_rows",
                                  side_effect=RuntimeError("arena down")), \
                mock.patch.object(self.fetcher, "_fetch_livebench_source",
                                  side_effect=RuntimeError("lb down")), \
                mock.patch.object(self.fetcher, "_fetch_code_rankings",
                                  return_value=({}, None, {})), \
                mock.patch.object(self.fetcher, "_fetch_media_rankings",
                                  return_value=(media, {"image__editing": "boom"})):
            rankings, catalogs, errors = self.fetcher.fetch_rankings(None)
        self.assertIn("audio__asr", rankings)
        self.assertEqual(errors.get("media:image__editing"), "boom")

    def test_source_specific_refresh_never_calls_media(self):
        with mock.patch.object(self.fetcher, "_fetch_aa_source",
                               return_value=({"aa_index": {"items": [1]}}, {"models": [1]})), \
                mock.patch.object(self.fetcher, "_fetch_media_rankings",
                                  side_effect=AssertionError("媒体榜不该在单库刷新里跑")):
            rankings, catalogs, errors = self.fetcher.fetch_rankings("aa")
        self.assertIn("aa_index", rankings)
        self.assertEqual(errors, {})

    def test_failed_board_keeps_old_cache_and_aliases_read_arena(self):
        cache_file = Path(self.tmp) / "ai_rankings_cache.json"
        cache_file.write_text(json.dumps({"rankings": {
            "image__editing": {"items": [{"rank": 1, "model": "old"}]},
            "arena__vision__overall": {"items": [{"rank": 1, "model": "vp"}]},
            "arena__document__overall": {"items": [{"rank": 1, "model": "dp"}]},
        }}), encoding="utf-8")
        with mock.patch.object(self.fetcher, "RANK_CACHE", cache_file):
            keys = self.fetcher._merge_rankings_cache({
                "audio__asr": {"items": [{"rank": 1, "model": "new"}]},
                "image__editing": {"items": []},          # 抓取失败：不得盖掉旧行
            })
        merged = json.loads(cache_file.read_text(encoding="utf-8"))["rankings"]
        self.assertEqual([i["model"] for i in merged["image__editing"]["items"]], ["old"])
        self.assertEqual([i["model"] for i in merged["audio__asr"]["items"]], ["new"])
        self.assertIn("audio__asr", keys)

        with mock.patch.object(self.hub, "RANKINGS_CACHE_FILE", cache_file):
            vision = self.hub.load_ai_rankings("multimodal__vision")
            parent = self.hub.load_ai_rankings("multimodal")
            media = self.hub.load_ai_rankings("video")
        self.assertEqual(vision["category"], "multimodal__vision")
        self.assertEqual(vision["data"]["items"][0]["model"], "vp")
        self.assertEqual(parent["category"], "multimodal__vision")
        self.assertEqual(media["category"], "video__text_to_video__audio")
        self.assertEqual(sorted(media["source_categories"]["media"]),
                         ["audio", "image", "multimodal", "video"])
        self.assertEqual(len(media["source_categories"]["media"]["multimodal"]), 2)

    def test_media_category_missing_cache_reports_error_not_fallback(self):
        cache_file = Path(self.tmp) / "ai_rankings_cache.json"
        cache_file.write_text('{"rankings": {}}', encoding="utf-8")
        with mock.patch.object(self.hub, "RANKINGS_CACHE_FILE", cache_file):
            res = self.hub.load_ai_rankings("audio__tts")
        self.assertIsNone(res["data"])
        self.assertIn("刷新", res["error"])
        self.assertNotEqual(res["category"], "overall")     # 不许静默换成热度总榜
