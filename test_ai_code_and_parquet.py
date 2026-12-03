# -*- coding: utf-8 -*-
import html
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ai_code_rankings
import ai_fetcher
import ai_hub
import hf_parquet


def _zigzag_u(n):
    return (n << 1) ^ (n >> 63)


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _thrift_compact_struct(fields):
    """Minimal Thrift Compact encoder for tests: fields = [(fid, type_id, val)]."""
    out = bytearray()
    last_fid = 0
    for fid, tid, val in fields:
        delta = fid - last_fid
        if 1 <= delta <= 15:
            out.append((delta << 4) | tid)
        else:
            out.append(tid)
            out.extend(_varint(_zigzag_u(fid)))
        last_fid = fid
        if tid in (4, 5, 6):
            out.extend(_varint(_zigzag_u(val)))
        elif tid == 8:
            raw = val if isinstance(val, (bytes, bytearray)) else str(val).encode("utf-8")
            out.extend(_varint(len(raw)))
            out.extend(raw)
        elif tid == 9:
            elem_t, items = val
            if len(items) < 15:
                out.append((len(items) << 4) | elem_t)
            else:
                out.append((15 << 4) | elem_t)
                out.extend(_varint(len(items)))
            for item in items:
                if elem_t == 8:
                    raw = item if isinstance(item, (bytes, bytearray)) else str(item).encode("utf-8")
                    out.extend(_varint(len(raw)))
                    out.extend(raw)
                elif elem_t == 12:
                    out.extend(_thrift_compact_struct(item))
                elif elem_t == 5:
                    out.extend(_varint(_zigzag_u(item)))
        elif tid == 12:
            out.extend(_thrift_compact_struct(val))
    out.append(0)
    return bytes(out)


def _build_minimal_parquet(names, scores):
    """Build a valid uncompressed Parquet file with 2 REQUIRED columns."""
    n = len(names)
    col1_body = b"".join(struct.pack("<I", len(s.encode())) + s.encode() for s in names)
    col2_body = b"".join(struct.pack("<d", float(v)) for v in scores)

    ph1 = _thrift_compact_struct([
        (1, 5, 0),
        (2, 5, len(col1_body)),
        (3, 5, len(col1_body)),
        (5, 12, [(1, 5, n), (2, 5, 0), (3, 5, 0), (4, 5, 0)]),
    ])
    ph2 = _thrift_compact_struct([
        (1, 5, 0),
        (2, 5, len(col2_body)),
        (3, 5, len(col2_body)),
        (5, 12, [(1, 5, n), (2, 5, 0), (3, 5, 0), (4, 5, 0)]),
    ])
    off1 = 4
    c1_chunk = ph1 + col1_body
    off2 = off1 + len(c1_chunk)
    c2_chunk = ph2 + col2_body

    cm1 = [
        (1, 5, 6),
        (2, 9, (5, [0])),
        (3, 9, (8, [b"model_name"])),
        (4, 5, 0),
        (5, 6, n),
        (6, 6, len(c1_chunk)),
        (7, 6, len(c1_chunk)),
        (9, 6, off1),
    ]
    cm2 = [
        (1, 5, 5),
        (2, 9, (5, [0])),
        (3, 9, (8, [b"score"])),
        (4, 5, 0),
        (5, 6, n),
        (6, 6, len(c2_chunk)),
        (7, 6, len(c2_chunk)),
        (9, 6, off2),
    ]
    rg = [
        (1, 9, (12, [[(2, 6, 0), (3, 12, cm1)], [(2, 6, 0), (3, 12, cm2)]])),
        (2, 6, len(c1_chunk) + len(c2_chunk)),
        (3, 6, n),
    ]
    schema = [
        [(4, 8, b"schema"), (5, 5, 2)],
        [(1, 5, 6), (3, 5, 0), (4, 8, b"model_name")],
        [(1, 5, 5), (3, 5, 0), (4, 8, b"score")],
    ]
    footer = _thrift_compact_struct([
        (1, 5, 1),
        (2, 9, (12, schema)),
        (3, 6, n),
        (4, 9, (12, [rg])),
    ])
    return b"PAR1" + c1_chunk + c2_chunk + footer + struct.pack("<I", len(footer)) + b"PAR1"


class CodeAndParquetTests(unittest.TestCase):
    def test_hf_parquet_roundtrip_and_snappy(self):
        # Snappy literal block: length 5 ("hello")
        compressed = bytes([5, (4 << 2) | 0]) + b"hello"
        self.assertEqual(hf_parquet.unsnappy(compressed), b"hello")

        pq = _build_minimal_parquet(["GLM-5.4 (Max)", "Claude Fable 5.2"], [1488.5, 1520.0])
        rows = hf_parquet.read_parquet(pq)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["model_name"], "GLM-5.4 (Max)")
        self.assertAlmostEqual(rows[1]["score"], 1520.0)

    def test_arena_filter_accepts_index_score_and_parquet_fallback(self):
        rows = ai_fetcher._filter_arena_rows([
            {"model_name": "GLM-5.4 (Max)", "index_score": 1450.2, "category": "overall"},
            {"model_name": "GLM-5.4 (Max)", "index_score": 1440.0, "category": "overall"},
            {"model_name": "BadRow", "category": "overall"},
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["model_name"], "GLM-5.4 (Max)")

        with mock.patch("ai_fetcher._discover_arena_configs", return_value=["agent"]), \
             mock.patch("ai_fetcher._fetch_arena_config_parquet", side_effect=RuntimeError("pq fail")), \
             mock.patch("ai_fetcher._fetch_arena_config_api", return_value=[{"model_name": "GLM-5.4 (Max)", "score": 1500.0}]):
            by_cfg, errs = ai_fetcher._fetch_arena_dataset_rows()
            self.assertIn("agent", by_cfg)
            self.assertEqual(errs, {})

    def test_vals_and_seal_parsers_and_isolation(self):
        idx_payload = {
            "graphDate": [0, "2026-12-02"],
            "regularLeaderboardItems": [1, [
                [0, {
                    "model": [0, "Claude Fable 5.2"],
                    "company": [0, "Anthropic"],
                    "accuracy": [0, "70.06"],
                    "position": [0, 1],
                    "slug": [0, "anthropic_claude-fable-5-2"],
                    "cost": [0, 17.9],
                    "latency": [0, 2600],
                    "sections": [1, [
                        [0, {"label": [0, "Coding"], "score": [0, 78.1]}],
                        [0, {"label": [0, "Finance"], "score": [0, 73.4]}],
                    ]],
                }],
                *[
                    [0, {
                        "model": [0, f"Model {i}"],
                        "company": [0, "Org"],
                        "accuracy": [0, str(60 - i)],
                        "position": [0, i + 2],
                        "slug": [0, f"org_model-{i}"],
                        "sections": [1, []],
                    }] for i in range(5)
                ],
            ]],
        }
        lcb_payload = {
            "graphDate": [0, "2026-09-01"],
            "benchmarkView": [0, {
                "metadata": [0, {"updated": [0, "2026-09-01"]}],
                "tasks": [0, {"overall": [0, {
                    "anthropic/claude-fable-5-2": [0, {"accuracy": [0, 91.2], "stderr": [0, 0.8], "latency": [0, 42.0], "cost_per_test": [0, 0.25]}],
                    "zai/glm-5.3": [0, {"accuracy": [0, 82.4], "stderr": [0, 1.1], "latency": [0, 18.0], "cost_per_test": [0, 0.04]}],
                    "openai/m3": [0, {"accuracy": [0, 75.0]}],
                    "google/m4": [0, {"accuracy": [0, 74.0]}],
                    "deepseek/m5": [0, {"accuracy": [0, 73.0]}],
                }]}],
            }],
        }
        idx_html = f'<astro-island props="{html.escape(json.dumps(idx_payload))}"></astro-island>'
        lcb_html = f'<astro-island props="{html.escape(json.dumps(lcb_payload))}"></astro-island>'
        seal_stream = 'prefix [{"model":"GLM 5.3 (mini-swe-agent) max","rank":1,"score":62.5,"confidenceInterval_upper":2.1,"company":"zai","createdAt":"2026-12-01T00:00:00Z","deprecated":false},' \
                      + ",".join(f'{{"model":"M{i}","rank":{i+2},"score":{50-i},"company":"Org","createdAt":"2026-11-30T00:00:00Z","deprecated":false}}' for i in range(5)) + "] suffix"

        def fake_get(url, timeout=20):
            if "vals_index" in url:
                return idx_html.encode("utf-8")
            if "/lcb" in url:
                return lcb_html.encode("utf-8")
            raise RuntimeError("boom " + url)

        def fake_rsc(url, timeout=20):
            if "swe_bench_pro_public_v2" in url:
                return seal_stream
            raise RuntimeError("seal fail " + url)

        ranks, catalog, errs = ai_code_rankings.fetch_code_and_aggregator_rankings(fake_get, fake_rsc, None)
        self.assertIn("vals__index", ranks)
        self.assertIn("livecodebench", ranks)
        self.assertIn("seal__swe_bench_pro", ranks)
        self.assertEqual(ranks["livecodebench"]["items"][0]["model"], "Claude Fable 5.2")
        self.assertEqual(ranks["livecodebench"]["items"][1]["org"], "Z.ai")
        self.assertIn("vals__swebench", errs)
        self.assertGreaterEqual(len(catalog["models"]), 6)

    def test_ai_hub_exposes_new_sources_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            rank_file = Path(tmp) / "ai_rankings_cache.json"
            models_file = Path(tmp) / "ai_models_cache.json"
            rank_file.write_text(json.dumps({
                "updated_at": "2026-12-03 07:30:00",
                "rankings": {
                    "livecodebench": {"name": "LiveCodeBench", "items": [{"rank": 1, "model": "M1", "org": "O", "score": 90.0}]},
                    "vals__swebench": {"name": "Vals SWE", "subnav_name": "SWE-bench Verified", "items": [{"rank": 1, "model": "M2", "org": "O", "score": 80.0}]},
                },
            }), encoding="utf-8")
            models_file.write_text(json.dumps({
                "schema_version": 2,
                "updated_at": "2026-12-03 07:30:00",
                "sources": {
                    "vals": {
                        "updated_at": "2026-12-03 07:30:00",
                        "published_at": "2026-12-02",
                        "dimensions": ai_code_rankings.VALS_CATALOG_DIMENSIONS,
                        "models": [{"name": "GLM-5.3", "org": "Z.ai", "overall": 75.0, "cap": {"lcb": 82.4}}],
                    }
                },
            }), encoding="utf-8")
            with mock.patch.object(ai_hub, "RANKINGS_CACHE_FILE", rank_file), \
                 mock.patch.object(ai_hub, "MODELS_CACHE_FILE", models_file):
                lcb = ai_hub.load_ai_rankings("livecodebench")
                self.assertEqual(lcb["data"]["items"][0]["model"], "M1")
                vals_missing = ai_hub.load_ai_rankings("vals")
                self.assertIsNone(vals_missing["data"])
                self.assertIn("尚未抓取", vals_missing["error"])
                vals_swe = ai_hub.load_ai_rankings("vals__swebench")
                self.assertEqual(vals_swe["data"]["items"][0]["model"], "M2")
                cat = ai_hub.load_ai_models(q="glm", source="vals")
                self.assertEqual(cat["total"], 1)
                self.assertEqual(cat["items"][0]["name"], "GLM-5.3")


if __name__ == "__main__":
    unittest.main()
