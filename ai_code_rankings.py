# -*- coding: utf-8 -*-
"""垂直代码与聚合榜单适配器（LiveCodeBench / Vals AI / Scale SEAL）。

全部结构源自 2026-12-03 实测上游：
1. Vals AI（https://www.vals.ai/benchmarks/...）：Astro `<astro-island props="...">`
   内嵌完整 JSON，覆盖 LiveCodeBench（143 款，比 livecodebench.github.io 停更的
   2025-04 数据更新更全）、Vals Index（经济价值聚合）、SWE-bench Verified、
   Vibe Code v1.1.1、SRE-Bench；
2. Scale SEAL（https://scale.com/leaderboard/...）：Next.js RSC 流内嵌模型数组，
   覆盖 SWE-bench Pro、SWE Atlas 1.1、HLE-Diamond、MCP Atlas 等抗污染榜。

单榜失败只记录错误并由 `_merge_rankings_cache` 保留旧缓存，不拖垮整轮刷新。
"""
import html as html_mod
import inspect
import json
import math
import re
import time

PAGE_TIMEOUT = 25
MAX_ROWS = 100

LIVECODEBENCH_URL = "https://www.vals.ai/benchmarks/lcb"

VALS_CATEGORY_OPTIONS = [
    {"id": "vals__index", "name": "Vals Index · 经济价值聚合"},
    {"id": "vals__swebench", "name": "SWE-bench Verified"},
    {"id": "vals__vibe_code", "name": "Vibe Code v1.1.1"},
    {"id": "vals__srebench", "name": "SRE-Bench"},
]

SEAL_CATEGORY_OPTIONS = [
    {"id": "seal__swe_bench_pro", "name": "SWE-bench Pro"},
    {"id": "seal__swe_atlas", "name": "SWE Atlas 1.1"},
    {"id": "seal__hle_diamond", "name": "HLE-Diamond"},
    {"id": "seal__mcp_atlas", "name": "MCP Atlas"},
]

VALS_DEFAULT_BOARD = "vals__index"
SEAL_DEFAULT_BOARD = "seal__swe_bench_pro"

VALS_BENCHMARK_SPECS = (
    {
        "id": "livecodebench",
        "dim_key": "lcb",
        "url": LIVECODEBENCH_URL,
        "name": "LiveCodeBench 竞赛编程榜",
        "subnav_name": "LiveCodeBench",
        "benchmark": "LiveCodeBench (hosted by Vals AI)",
        "description": "无污染竞赛编程题（LeetCode / AtCoder / Codeforces）pass@1 实测，含单题耗时与成本。",
        "source_id": "livecodebench",
    },
    {
        "id": "vals__swebench",
        "dim_key": "swebench",
        "url": "https://www.vals.ai/benchmarks/swebench",
        "name": "Vals · SWE-bench Verified",
        "subnav_name": "SWE-bench Verified",
        "benchmark": "Vals AI · SWE-bench Verified",
        "description": "真实 GitHub 仓库 Issue 自动修复与单测通过率。",
        "source_id": "vals",
    },
    {
        "id": "vals__vibe_code",
        "dim_key": "vibe_code",
        "url": "https://www.vals.ai/benchmarks/vibe-code-v1-1-1",
        "name": "Vals · Vibe Code v1.1.1",
        "subnav_name": "Vibe Code v1.1.1",
        "benchmark": "Vals AI · Vibe Code v1.1.1",
        "description": "端到端交互式应用构建与全栈编程实测。",
        "source_id": "vals",
    },
    {
        "id": "vals__srebench",
        "dim_key": "srebench",
        "url": "https://www.vals.ai/benchmarks/srebench",
        "name": "Vals · SRE-Bench",
        "subnav_name": "SRE-Bench",
        "benchmark": "Vals AI · SRE-Bench",
        "description": "生产环境故障定位、运维排障与系统恢复 Agent 实测。",
        "source_id": "vals",
    },
)

SEAL_BENCHMARK_SPECS = (
    {
        "id": "seal__swe_bench_pro",
        "url": "https://scale.com/leaderboard/swe_bench_pro_public_v2",
        "name": "Scale SEAL · SWE-bench Pro",
        "subnav_name": "SWE-bench Pro",
        "benchmark": "Scale SEAL · SWE-bench Pro (v2)",
        "description": "高难度企业级真实软件工程仓库任务（Scale AI 私有防污染评测）。",
    },
    {
        "id": "seal__swe_atlas",
        "url": "https://scale.com/leaderboard/swe-atlas",
        "name": "Scale SEAL · SWE Atlas 1.1",
        "subnav_name": "SWE Atlas 1.1",
        "benchmark": "Scale SEAL · SWE Atlas 1.1",
        "description": "大仓库代码理解、单元测试编写与跨文件重构综合评测。",
    },
    {
        "id": "seal__hle_diamond",
        "url": "https://scale.com/leaderboard/hle-diamond",
        "name": "Scale SEAL · HLE-Diamond",
        "subnav_name": "HLE-Diamond",
        "benchmark": "Scale SEAL · Humanity's Last Exam (Diamond)",
        "description": "人工专家审校的前沿高难推理集，抗数据污染。",
    },
    {
        "id": "seal__mcp_atlas",
        "url": "https://scale.com/leaderboard/mcp_atlas",
        "name": "Scale SEAL · MCP Atlas",
        "subnav_name": "MCP Atlas",
        "benchmark": "Scale SEAL · MCP Atlas",
        "description": "真实 MCP 工具链调用与多步 Agent 编排成功率评测。",
    },
)

VALS_CATALOG_DIMENSIONS = [
    {"key": "vals_index", "label": "Vals 综合价值", "english": "Vals Index", "unit": "%"},
    {"key": "coding_index", "label": "工程代码指数", "english": "Vals Coding", "unit": "%"},
    {"key": "lcb", "label": "LiveCodeBench", "english": "LiveCodeBench", "unit": "%"},
    {"key": "swebench", "label": "SWE-bench", "english": "SWE-bench Verified", "unit": "%"},
    {"key": "vibe_code", "label": "Vibe Code", "english": "Vibe Code v1.1.1", "unit": "%"},
    {"key": "srebench", "label": "SRE-Bench", "english": "SRE-Bench", "unit": "%"},
    {"key": "finance", "label": "金融实务", "english": "Finance", "unit": "%"},
    {"key": "legal", "label": "法律检索", "english": "Legal", "unit": "%"},
]

_PROVIDER_NAMES = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google",
    "deepseek": "DeepSeek",
    "zai": "Z.ai",
    "alibaba": "Alibaba",
    "kimi": "Moonshot AI",
    "meta": "Meta",
    "grok": "xAI",
    "mistralai": "Mistral",
    "xiaomi": "Xiaomi",
    "minimax": "MiniMax",
    "tencent": "Tencent",
    "cohere": "Cohere",
    "nvidia": "NVIDIA",
    "fireworks": "Fireworks",
    "together": "Together",
    "stepfun": "StepFun",
    "amazon": "Amazon",
    "microsoft": "Microsoft",
    "cursor": "Cursor",
    "thinkingmachines": "Thinking Machines",
    "reflection": "Reflection",
    "inception": "Inception",
    "poolside": "Poolside",
    "ai21labs": "AI21",
    "ant": "Ant Group",
}


def _call_with_timeout(fn, url, timeout):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    last_err = None
    for attempt in range(2):
        try:
            if "timeout" in params:
                return fn(url, timeout=timeout)
            return fn(url)
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.8)
    raise last_err


def _num(val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _unwrap_astro(obj):
    if isinstance(obj, list) and len(obj) == 2 and isinstance(obj[0], int):
        t, v = obj
        if t == 0:
            return _unwrap_astro(v)
        if t == 1:
            return [_unwrap_astro(x) for x in v]
    if isinstance(obj, dict):
        return {k: _unwrap_astro(v) for k, v in obj.items()}
    return obj


def _extract_vals_islands(html_text):
    islands = []
    for raw_prop in re.findall(r'props="([^"]+)"', html_text or ""):
        if "benchmarkView" not in raw_prop and "regularLeaderboardItems" not in raw_prop:
            continue
        try:
            decoded = json.loads(html_mod.unescape(raw_prop))
            islands.append(_unwrap_astro(decoded))
        except Exception:
            continue
    return islands


def _norm_slug_key(raw):
    return re.sub(r"[^a-z0-9]", "", str(raw or "").lower())


def _format_vals_model_identity(raw_slug, display_names=None):
    slug = str(raw_slug or "").strip()
    if display_names:
        hit = display_names.get(_norm_slug_key(slug))
        if hit:
            return hit
    if "/" in slug:
        provider, rest = slug.split("/", 1)
    else:
        provider, rest = "", slug
    org = _PROVIDER_NAMES.get(provider.lower(), provider.title() if provider else "--")
    return rest or slug or "--", org


def _fmt_cost(val):
    v = _num(val)
    if v is None:
        return "--"
    if v >= 1:
        return f"${v:.2f}"
    if v >= 0.01:
        return f"${v:.3f}"
    return f"${v:.4f}"


def _fmt_latency(val):
    v = _num(val)
    if v is None:
        return "--"
    if v >= 60:
        return f"{v / 60:.1f}m"
    return f"{v:.1f}s"


def parse_vals_index_html(html_text, updated_at):
    """解析 Vals Index 经济价值聚合榜，返回 (ranking_dict, index_records)。"""
    target = None
    for island in _extract_vals_islands(html_text):
        if isinstance(island, dict) and isinstance(island.get("regularLeaderboardItems"), list):
            target = island
            break
    if not target:
        raise RuntimeError("Vals Index 页面未找到 regularLeaderboardItems")

    published_at = str(target.get("graphDate") or "")[:10]
    raw_items = target.get("regularLeaderboardItems") or []
    scored = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        acc = _num(row.get("accuracy"))
        name = str(row.get("model") or "").strip()
        if not name or acc is None:
            continue
        scored.append((acc, row))
    scored.sort(key=lambda x: (
        x[1].get("position") if isinstance(x[1].get("position"), (int, float)) else 10**9,
        -x[0],
    ))
    if len(scored) < 5:
        raise RuntimeError("Vals Index 有效条目过少")

    items = []
    records = []
    for idx, (acc, row) in enumerate(scored):
        rank = int(row["position"]) if isinstance(row.get("position"), (int, float)) else idx + 1
        name = str(row.get("model") or "--").strip()
        org = str(row.get("company") or "--").strip()
        slug = str(row.get("slug") or "").strip()
        sec_map = {}
        sec_parts = []
        for sec in (row.get("sections") or []):
            if not isinstance(sec, dict):
                continue
            lbl = str(sec.get("label") or "").strip()
            sval = _num(sec.get("score"))
            if lbl and sval is not None:
                sec_map[lbl.lower()] = round(sval, 2)
                sec_parts.append(f"{lbl} {sval:.1f}%")
        lat_sec = _num(row.get("latency"))
        if lat_sec is not None and lat_sec > 300:
            lat_sec = lat_sec / 1000.0
        item = {
            "rank": rank,
            "model": name,
            "org": org,
            "score": round(acc, 2),
            "value": round(acc, 2),
            "unit": "%",
            "cost": _fmt_cost(row.get("cost")),
            "latency": _fmt_latency(lat_sec),
            "breakdown": " · ".join(sec_parts[:4]) or "--",
            "published_at": published_at,
            "badge": "榜首" if rank == 1 else "",
        }
        if idx < MAX_ROWS:
            items.append(item)
        records.append({
            "slug": slug,
            "name": name,
            "org": org,
            "vals_index": round(acc, 2),
            "sections": sec_map,
            "cost_num": _num(row.get("cost")),
            "latency_num": round(lat_sec, 1) if lat_sec is not None else None,
        })

    ranking = {
        "name": "Vals Index · 经济价值聚合榜",
        "subnav_name": "Vals Index · 经济价值聚合",
        "benchmark": "Vals AI · Vals Index (Finance / Coding / Legal / Tax)",
        "description": "按美国各行业 GDP 权重聚合金融、代码、法律、税务四大真实专业任务，含单次评测成本与耗时。",
        "updated_at": updated_at,
        "published_at": published_at,
        "source": "live",
        "source_id": "vals",
        "items": items,
    }
    return ranking, records


def parse_vals_benchmark_html(html_text, spec, updated_at, display_names=None):
    """解析 Vals AI 单项基准页（LiveCodeBench / SWE-bench / Vibe Code / SRE-Bench）。"""
    bv = None
    graph_date = ""
    for island in _extract_vals_islands(html_text):
        if not isinstance(island, dict):
            continue
        candidate = island.get("benchmarkView")
        if isinstance(candidate, dict) and isinstance(candidate.get("tasks"), dict):
            bv = candidate
            graph_date = str(island.get("graphDate") or "")[:10]
            break
    if not bv:
        raise RuntimeError(f"Vals {spec['id']} 未找到 benchmarkView.tasks")

    meta = bv.get("metadata") if isinstance(bv.get("metadata"), dict) else {}
    published_at = str(meta.get("updated") or graph_date or "")[:10]
    tasks = bv.get("tasks") or {}
    overall = tasks.get("overall")
    if not isinstance(overall, dict) or not overall:
        first_key = next(iter(tasks), None)
        overall = tasks.get(first_key) if first_key else {}
    if not isinstance(overall, dict):
        raise RuntimeError(f"Vals {spec['id']} tasks 数据为空")

    scored = []
    for raw_slug, row in overall.items():
        if not isinstance(row, dict):
            continue
        acc = _num(row.get("accuracy"))
        if acc is None:
            continue
        scored.append((acc, raw_slug, row))
    scored.sort(key=lambda x: (-x[0], str(x[1]).lower()))
    if len(scored) < 5:
        raise RuntimeError(f"Vals {spec['id']} 有效模型过少（{len(scored)}）")

    items = []
    slug_scores = []
    for idx, (acc, raw_slug, row) in enumerate(scored):
        rank = idx + 1
        name, org = _format_vals_model_identity(raw_slug, display_names)
        stderr = _num(row.get("stderr"))
        lat = _num(row.get("latency"))
        score_val = round(acc, 2)
        item = {
            "rank": rank,
            "model": name,
            "org": org,
            "score": score_val,
            "value": score_val,
            "unit": "%",
            "ci": f"±{stderr:.2f}%" if stderr is not None else "--",
            "cost": _fmt_cost(row.get("cost_per_test")),
            "latency": _fmt_latency(lat),
            "published_at": published_at,
            "badge": "榜首" if rank == 1 else "",
        }
        if idx < MAX_ROWS:
            items.append(item)
        slug_scores.append({
            "slug": raw_slug,
            "name": name,
            "org": org,
            "score": score_val,
        })

    ranking = {
        "name": spec["name"],
        "subnav_name": spec["subnav_name"],
        "benchmark": spec["benchmark"],
        "description": spec["description"],
        "updated_at": updated_at,
        "published_at": published_at,
        "source": "live",
        "source_id": spec["source_id"],
        "items": items,
    }
    return ranking, slug_scores, published_at


def _rsc_model_arrays(stream):
    dec = json.JSONDecoder()
    best = []
    for m in re.finditer(r'\[\{"model":', stream or ""):
        try:
            val, _ = dec.raw_decode(stream, m.start())
        except Exception:
            continue
        if isinstance(val, list) and len(val) > len(best):
            best = val
    return best


def parse_scale_seal_stream(stream, spec, updated_at):
    """解析 Scale SEAL Next.js RSC 页面中的榜单模型数组。"""
    rows = _rsc_model_arrays(stream)
    live = [r for r in rows
            if isinstance(r, dict) and not r.get("deprecated")
            and _num(r.get("score")) is not None and str(r.get("model") or "").strip()]
    if len(live) < 5:
        raise RuntimeError(f"Scale SEAL {spec['id']} 有效模型过少（{len(live)}）")
    live.sort(key=lambda r: (
        r.get("rank") if isinstance(r.get("rank"), (int, float)) else 10**9,
        -_num(r.get("score")),
    ))
    dates = [str(r.get("createdAt") or "")[:10] for r in live if r.get("createdAt")]
    published_at = max(dates) if dates else ""
    items = []
    for idx, row in enumerate(live[:MAX_ROWS]):
        rank = int(row["rank"]) if isinstance(row.get("rank"), (int, float)) else idx + 1
        score_val = round(_num(row.get("score")), 2)
        ci_up = _num(row.get("confidenceInterval_upper"))
        items.append({
            "rank": rank,
            "model": str(row.get("model") or "--").strip(),
            "org": str(row.get("company") or "--").strip(),
            "score": score_val,
            "value": score_val,
            "unit": "%",
            "ci": f"±{ci_up:.2f}" if ci_up is not None else "--",
            "published_at": str(row.get("createdAt") or "")[:10] or published_at,
            "badge": "榜首" if rank == 1 else "",
        })
    return {
        "name": spec["name"],
        "subnav_name": spec["subnav_name"],
        "benchmark": spec["benchmark"],
        "description": spec["description"],
        "updated_at": updated_at,
        "published_at": published_at,
        "source": "live",
        "source_id": "seal",
        "items": items,
    }


def build_vals_catalog(index_records, bench_entries_by_dim, updated_at, published_at=""):
    """合并 Vals Index 与各垂直代码榜，构建可供「模型对比」消费的目录。"""
    models_by_key = {}
    for rec in index_records or ():
        key = _norm_slug_key(rec.get("slug") or rec.get("name"))
        if not key:
            continue
        sec = rec.get("sections") or {}
        cap = {"vals_index": rec["vals_index"]}
        if "coding" in sec:
            cap["coding_index"] = sec["coding"]
        if "finance" in sec:
            cap["finance"] = sec["finance"]
        if "legal" in sec:
            cap["legal"] = sec["legal"]
        models_by_key[key] = {
            "name": rec["name"],
            "org": rec["org"],
            "overall": rec["vals_index"],
            "cost": rec.get("cost_num"),
            "latency": rec.get("latency_num"),
            "cap": cap,
        }

    for dim_key, entries in (bench_entries_by_dim or {}).items():
        for entry in entries:
            key = _norm_slug_key(entry.get("slug") or entry.get("name"))
            if not key:
                continue
            record = models_by_key.setdefault(key, {
                "name": entry["name"],
                "org": entry["org"],
                "overall": None,
                "cost": None,
                "latency": None,
                "cap": {},
            })
            record["cap"][dim_key] = entry["score"]

    catalog_models = []
    for m in models_by_key.values():
        if not m["cap"]:
            continue
        if m["overall"] is None:
            vals = [v for v in m["cap"].values() if isinstance(v, (int, float))]
            if vals:
                m["overall"] = round(sum(vals) / len(vals), 2)
        catalog_models.append(m)

    catalog_models.sort(key=lambda m: (
        -(m["overall"] if m["overall"] is not None else -1e9),
        m["name"].lower(),
    ))
    return {
        "updated_at": updated_at,
        "published_at": published_at,
        "dimensions": list(VALS_CATALOG_DIMENSIONS),
        "models": catalog_models,
    }


def fetch_code_and_aggregator_rankings(http_get, rsc_stream, source=None):
    """抓取 LiveCodeBench、Vals AI（聚合+垂直代码）及 Scale SEAL 榜单。"""
    updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
    rankings = {}
    errors = {}
    display_names = {}
    index_records = []
    bench_entries_by_dim = {}
    published_dates = []

    want_lcb = source in (None, "livecodebench", "vals")
    want_vals = source in (None, "vals")
    want_seal = source in (None, "seal")

    if want_vals:
        try:
            html_idx = _call_with_timeout(http_get, "https://www.vals.ai/benchmarks/vals_index", PAGE_TIMEOUT)
            idx_rank, index_records = parse_vals_index_html(
                html_idx.decode("utf-8", "replace"), updated_at)
            rankings["vals__index"] = idx_rank
            if idx_rank.get("published_at"):
                published_dates.append(idx_rank["published_at"])
            for rec in index_records:
                k = _norm_slug_key(rec.get("slug"))
                if k:
                    display_names[k] = (rec["name"], rec["org"])
        except Exception as e:
            errors["vals__index"] = str(e)
            print(f"[ai_code_rankings] Vals Index 失败: {e}", flush=True)

    if want_lcb or want_vals:
        for spec in VALS_BENCHMARK_SPECS:
            if source == "livecodebench" and spec["id"] != "livecodebench":
                continue
            try:
                raw = _call_with_timeout(http_get, spec["url"], PAGE_TIMEOUT)
                rank_dict, slug_scores, pub = parse_vals_benchmark_html(
                    raw.decode("utf-8", "replace"), spec, updated_at, display_names)
                rankings[spec["id"]] = rank_dict
                bench_entries_by_dim[spec["dim_key"]] = slug_scores
                if pub:
                    published_dates.append(pub)
            except Exception as e:
                errors[spec["id"]] = str(e)
                print(f"[ai_code_rankings] {spec['id']} 失败: {e}", flush=True)

    if want_seal:
        for spec in SEAL_BENCHMARK_SPECS:
            try:
                stream = _call_with_timeout(rsc_stream, spec["url"], PAGE_TIMEOUT)
                rank_dict = parse_scale_seal_stream(stream, spec, updated_at)
                rankings[spec["id"]] = rank_dict
            except Exception as e:
                errors[spec["id"]] = str(e)
                print(f"[ai_code_rankings] {spec['id']} 失败: {e}", flush=True)

    vals_catalog = None
    if want_vals and (index_records or bench_entries_by_dim):
        pub_max = max(published_dates) if published_dates else ""
        vals_catalog = build_vals_catalog(index_records, bench_entries_by_dim, updated_at, pub_max)

    return rankings, vals_catalog, errors
