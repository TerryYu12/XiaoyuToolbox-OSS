# -*- coding: utf-8 -*-
"""本地翻译模型管理器：路径解耦、硬件探测、GGUF 解析、多模型模板、断点续传下载与外部服务探测。

注意架构约束：
  selection.py 顶层 import translate_backend.py；
  translate_backend.py import 本模块。
  因此本模块严禁 import selection / tray_app / stats_server / popup，保持单向依赖。
"""
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

SYS_ZH = (
    "You are a professional literary translator. "
    "Translate the user text into natural, fluent Chinese. "
    "Output ONLY the translation. No explanations, no notes, no source echo."
)
SYS_EN = (
    "You are a professional translator. "
    "Translate the user text into natural English. "
    "Output ONLY the translation. No explanations, no notes, no source echo."
)

PROMPT_PROFILES = {
    "auto": {
        "id": "auto",
        "label": "自动识别",
        "desc": "按文件名与 GGUF 元数据匹配参数及模板",
    },
    "qwen_think": {
        "id": "qwen_think",
        "label": "Qwen / 关思考链",
        "desc": "--jinja -rea off --reasoning-format auto + enable_thinking=False",
    },
    "hy_mt": {
        "id": "hy_mt",
        "label": "HY-MT 混元专译",
        "desc": "单轮翻译指令，不传 system 消息",
    },
    "translategemma": {
        "id": "translategemma",
        "label": "TranslateGemma",
        "desc": "结构化 source/target_lang_code，失败降级纯文本",
    },
    "generic_chat": {
        "id": "generic_chat",
        "label": "通用 Chat",
        "desc": "标准 system + user 消息",
    },
}

RECOMMENDED_MODELS = [
    {
        "id": "hy-mt1.5-1.8b",
        "name": "HY-MT1.5-1.8B",
        "quant": "Q4_K_M",
        "size_bytes": 1133080512,
        "size_gb": 1.13,
        "vram_gb": 2,
        "langs": "33 语种",
        "spec": "33 语种专译",
        "profile": "hy_mt",
        "match_prefixes": ["hy-mt1.5-1.8b", "hy-mt-1.8b", "hymt1.5-1.8b"],
        "recommended_filename": "HY-MT1.5-1.8B-Q4_K_M.gguf",
        "modelscope_url": "https://www.modelscope.cn/models/Tencent-Hunyuan/HY-MT1.5-1.8B-GGUF",
        "huggingface_url": "https://huggingface.co/tencent/HY-MT1.5-1.8B-GGUF",
        "download_mirrors": [
            ("ModelScope", "https://www.modelscope.cn/models/Tencent-Hunyuan/HY-MT1.5-1.8B-GGUF/resolve/master/HY-MT1.5-1.8B-Q4_K_M.gguf"),
            ("HF-Mirror", "https://hf-mirror.com/tencent/HY-MT1.5-1.8B-GGUF/resolve/main/HY-MT1.5-1.8B-Q4_K_M.gguf"),
            ("HuggingFace", "https://huggingface.co/tencent/HY-MT1.5-1.8B-GGUF/resolve/main/HY-MT1.5-1.8B-Q4_K_M.gguf"),
        ],
    },
    {
        "id": "qwen3.5-4b",
        "name": "Qwen3.5-4B",
        "quant": "Q4_K_M",
        "size_bytes": 2740937888,
        "size_gb": 2.74,
        "vram_gb": 4,
        "langs": "多语通用",
        "spec": "中英通用",
        "profile": "qwen_think",
        "match_prefixes": ["qwen3.5-4b", "qwen3-4b"],
        "recommended_filename": "Qwen3.5-4B-Q4_K_M.gguf",
        "modelscope_url": "https://www.modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF",
        "huggingface_url": "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF",
        "download_mirrors": [
            ("ModelScope", "https://www.modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF/resolve/master/Qwen3.5-4B-Q4_K_M.gguf"),
            ("HF-Mirror", "https://hf-mirror.com/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf"),
            ("HuggingFace", "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf"),
        ],
    },
    {
        "id": "translategemma-4b",
        "name": "TranslateGemma-4B",
        "quant": "Q4_K_M",
        "size_bytes": 2489909312,
        "size_gb": 2.49,
        "vram_gb": 4,
        "langs": "55 语种",
        "spec": "55 语种专译",
        "profile": "translategemma",
        "match_prefixes": ["translategemma-4b"],
        "recommended_filename": "translategemma-4b-it-Q4_K_M.gguf",
        "modelscope_url": "https://www.modelscope.cn/models/bullerwins/translategemma-4b-it-GGUF",
        "huggingface_url": "https://huggingface.co/mradermacher/translategemma-4b-it-GGUF",
        "download_mirrors": [
            ("ModelScope", "https://www.modelscope.cn/models/bullerwins/translategemma-4b-it-GGUF/resolve/master/translategemma-4b-it-Q4_K_M.gguf"),
            ("ModelScope 备用", "https://www.modelscope.cn/models/42ailab/TranslateGemma-4B-GGUF/resolve/master/translategemma-4b-it-Q4_K_M.gguf"),
            ("HF-Mirror", "https://hf-mirror.com/mradermacher/translategemma-4b-it-GGUF/resolve/main/translategemma-4b-it-Q4_K_M.gguf"),
            ("HuggingFace", "https://huggingface.co/mradermacher/translategemma-4b-it-GGUF/resolve/main/translategemma-4b-it-Q4_K_M.gguf"),
        ],
    },
    {
        "id": "hy-mt1.5-7b",
        "name": "HY-MT1.5-7B",
        "quant": "Q4_K_M",
        "size_bytes": 4624649312,
        "size_gb": 4.62,
        "vram_gb": 8,
        "langs": "33 语种",
        "spec": "33 语种 7B 专译",
        "profile": "hy_mt",
        "match_prefixes": ["hy-mt1.5-7b", "hy-mt-7b", "hymt1.5-7b"],
        "recommended_filename": "HY-MT1.5-7B-Q4_K_M.gguf",
        "modelscope_url": "https://www.modelscope.cn/models/Tencent-Hunyuan/HY-MT1.5-7B-GGUF",
        "huggingface_url": "https://huggingface.co/tencent/HY-MT1.5-7B-GGUF",
        "download_mirrors": [
            ("ModelScope", "https://www.modelscope.cn/models/Tencent-Hunyuan/HY-MT1.5-7B-GGUF/resolve/master/HY-MT1.5-7B-Q4_K_M.gguf"),
            ("HF-Mirror", "https://hf-mirror.com/tencent/HY-MT1.5-7B-GGUF/resolve/main/HY-MT1.5-7B-Q4_K_M.gguf"),
            ("HuggingFace", "https://huggingface.co/tencent/HY-MT1.5-7B-GGUF/resolve/main/HY-MT1.5-7B-Q4_K_M.gguf"),
        ],
    },
]

_GGUF_FILE_TYPES = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
    19: "IQ2_XXS",
    20: "IQ2_XS",
    21: "Q2_K_S",
    22: "IQ3_XS",
    23: "IQ3_XXS",
    24: "IQ1_S",
    25: "IQ4_NL",
    26: "IQ3_S",
    27: "IQ3_M",
    28: "IQ2_S",
    29: "IQ2_M",
    30: "IQ4_XS",
    31: "IQ1_M",
    32: "BF16",
    36: "TQ1_0",
    37: "TQ2_0",
}

_GGUF_SCALAR_SIZES = {
    0: 1,   # UINT8
    1: 1,   # INT8
    2: 2,   # UINT16
    3: 2,   # INT16
    4: 4,   # UINT32
    5: 4,   # INT32
    6: 4,   # FLOAT32
    7: 1,   # BOOL
    10: 8,  # UINT64
    11: 8,  # INT64
    12: 8,  # FLOAT64
}

_QUANT_RE = re.compile(
    r"(IQ[1-4]_[A-Z]+|TQ[12]_0|Q[2-8]_K_[SML]|Q[2-8]_[01K]|BF16|F16|F32)",
    re.IGNORECASE,
)

_GGUF_CACHE_LOCK = threading.Lock()
_GGUF_CACHE = {}  # (norm_path, mtime_ns, size) -> dict


def _localappdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))


def default_models_dir() -> Path:
    return _localappdata() / "XiaoyuToolbox" / "models"


def default_runtime_dir() -> Path:
    return _localappdata() / "XiaoyuToolbox" / "runtime" / "llamacpp"


def legacy_model_dirs() -> list[Path]:
    return [
        _localappdata() / "hermes" / "models",
        Path(r"F:\AI Flies\hermes work\hermes-models"),
    ]


def legacy_runtime_dirs() -> list[Path]:
    return [
        _localappdata() / "hermes" / "runtimes" / "llamacpp",
    ]


def _norm_key(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    return os.path.normcase(str(resolved))


def _dedupe_dirs(dirs: list[Path]) -> list[Path]:
    seen = set()
    out = []
    for d in dirs:
        if not d:
            continue
        key = _norm_key(d)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def resolve_runtime_path(custom_path: str = "") -> Path | None:
    """按优先级解析 llama-server.exe 路径：自定路径 -> XiaoyuToolbox 运行时 -> Hermes 历史运行时 -> PATH。"""
    custom = (custom_path or "").strip().strip('"')
    if custom:
        cp = Path(custom)
        if cp.is_file() and cp.name.lower() == "llama-server.exe":
            return cp
        if cp.is_dir():
            cand = cp / "llama-server.exe"
            if cand.is_file():
                return cand

    roots = [default_runtime_dir()] + legacy_runtime_dirs()
    cands: list[tuple[float, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for p in root.rglob("llama-server.exe"):
                if not p.is_file():
                    continue
                parts_l = [part.lower() for part in p.parts]
                if "probe" in parts_l:
                    continue
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    mtime = 0.0
                cands.append((mtime, p))
        except OSError:
            continue
        if cands:
            cands.sort(key=lambda item: item[0], reverse=True)
            return cands[0][1]

    for cmd in ("llama-server", "llama-server.exe"):
        found = shutil.which(cmd)
        if found and Path(found).is_file():
            return Path(found)
    return None


def inspect_runtime(custom_path: str = "") -> dict:
    p = resolve_runtime_path(custom_path)
    if p is None:
        return {
            "found": False,
            "path": "",
            "source": "missing",
            "version_hint": "",
        }
    p_str = str(p)
    p_low = p_str.lower()
    custom_clean = (custom_path or "").strip().strip('"')
    custom_matched = False
    if custom_clean:
        cp = Path(custom_clean)
        if _norm_key(p) == _norm_key(cp) or (cp.is_dir() and _norm_key(p) == _norm_key(cp / "llama-server.exe")):
            custom_matched = True
    if custom_matched:
        source = "custom"
    elif str(default_runtime_dir()).lower() in p_low:
        source = "managed"
    elif "hermes" in p_low:
        source = "hermes"
    else:
        source = "path"

    version_hint = ""
    for part in reversed(p.parts[:-1]):
        if re.match(r"^b\d+$", part, re.IGNORECASE) or "vulkan" in part.lower() or "cuda" in part.lower():
            version_hint = part
            break
    if not version_hint:
        version_hint = p.parent.name
    return {
        "found": True,
        "path": p_str,
        "source": source,
        "version_hint": version_hint,
    }


def resolve_model_path(
    model_ref: str,
    models_dir: str = "",
    custom_models: list[str] | None = None,
) -> Path:
    """解析本地 GGUF 模型路径：支持绝对路径、自定目录、默认托管目录、Hermes 历史目录及导入列表。"""
    ref = (model_ref or "").strip().strip('"')
    if not ref:
        raise FileNotFoundError("未指定本地模型路径或文件名")

    p = Path(ref)
    if p.suffix.lower() == ".gguf" and p.is_file():
        return p

    search_dirs: list[Path] = []
    if models_dir and str(models_dir).strip():
        search_dirs.append(Path(str(models_dir).strip().strip('"')))
    search_dirs.append(default_models_dir())
    search_dirs.extend(legacy_model_dirs())
    search_dirs = _dedupe_dirs(search_dirs)

    fname = p.name
    for d in search_dirs:
        cand = d / fname
        if cand.is_file():
            return cand

    for cm in (custom_models or []):
        cp = Path(str(cm).strip().strip('"'))
        if cp.is_file() and (_norm_key(cp) == _norm_key(p) or cp.name.lower() == fname.lower()):
            return cp

    searched = ", ".join(str(d) for d in search_dirs)
    raise FileNotFoundError(f"模型不存在: {ref}（已搜索目录: {searched}）")


def _extract_quant_from_name(name: str) -> str:
    m = _QUANT_RE.search(name or "")
    return m.group(1).upper() if m else ""


def _read_u32(f) -> int:
    b = f.read(4)
    if len(b) != 4:
        raise EOFError("GGUF unexpected EOF (u32)")
    return struct.unpack("<I", b)[0]


def _read_u64(f, small_v1: bool) -> int:
    if small_v1:
        return _read_u32(f)
    b = f.read(8)
    if len(b) != 8:
        raise EOFError("GGUF unexpected EOF (u64)")
    return struct.unpack("<Q", b)[0]


def _read_str_bytes(f, small_v1: bool, max_len: int = 1048576) -> bytes:
    n = _read_u64(f, small_v1)
    if n > max_len:
        raise ValueError(f"GGUF string too large: {n}")
    data = f.read(n)
    if len(data) != n:
        raise EOFError("GGUF unexpected EOF (str)")
    return data


def _skip_str(f, small_v1: bool) -> None:
    n = _read_u64(f, small_v1)
    if n > 67108864:
        raise ValueError(f"GGUF string too large: {n}")
    if n:
        f.seek(n, os.SEEK_CUR)


def _skip_gguf_value(f, vtype: int, small_v1: bool, depth: int = 0) -> None:
    if depth > 4:
        raise ValueError("GGUF array nesting too deep")
    sz = _GGUF_SCALAR_SIZES.get(vtype)
    if sz is not None:
        f.seek(sz, os.SEEK_CUR)
        return
    if vtype == 8:  # STRING
        _skip_str(f, small_v1)
        return
    if vtype == 9:  # ARRAY
        elem_type = _read_u32(f)
        count = _read_u64(f, small_v1)
        if count > 10_000_000:
            raise ValueError(f"GGUF array too large: {count}")
        elem_sz = _GGUF_SCALAR_SIZES.get(elem_type)
        if elem_sz is not None:
            f.seek(count * elem_sz, os.SEEK_CUR)
            return
        if elem_type == 8:
            # 词表类大字符串数组：只读长度并 seek 跳过内容，避免分配大量字符串对象
            unpack_fmt = "<I" if small_v1 else "<Q"
            len_sz = 4 if small_v1 else 8
            read = f.read
            seek = f.seek
            unpack = struct.unpack
            for _ in range(count):
                lb = read(len_sz)
                if len(lb) != len_sz:
                    raise EOFError("GGUF unexpected EOF (array str)")
                (slen,) = unpack(unpack_fmt, lb)
                if slen:
                    seek(slen, os.SEEK_CUR)
            return
        for _ in range(count):
            _skip_gguf_value(f, elem_type, small_v1, depth + 1)
        return
    raise ValueError(f"Unknown GGUF value type: {vtype}")


def _read_gguf_scalar(f, vtype: int):
    fmts = {
        0: ("<B", 1),
        1: ("<b", 1),
        2: ("<H", 2),
        3: ("<h", 2),
        4: ("<I", 4),
        5: ("<i", 4),
        6: ("<f", 4),
        7: ("<?", 1),
        10: ("<Q", 8),
        11: ("<q", 8),
        12: ("<d", 8),
    }
    spec = fmts.get(vtype)
    if spec is None:
        return None
    fmt, sz = spec
    b = f.read(sz)
    if len(b) != sz:
        raise EOFError("GGUF unexpected EOF (scalar)")
    return struct.unpack(fmt, b)[0]


def read_gguf_metadata(path: Path | str) -> dict:
    """纯 Python 零依赖读取 GGUF 头元数据（带 mtime/size 内存缓存）。"""
    p = Path(path)
    try:
        st = p.stat()
    except OSError as e:
        return {"valid_gguf": False, "error": f"无法访问文件: {e}", "size_bytes": 0}

    cache_key = (_norm_key(p), st.st_mtime_ns, st.st_size)
    with _GGUF_CACHE_LOCK:
        cached = _GGUF_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

    quant_guess = _extract_quant_from_name(p.name)
    meta = {
        "valid_gguf": False,
        "version": 0,
        "architecture": "",
        "name": "",
        "file_type": quant_guess,
        "has_think_template": False,
        "size_bytes": st.st_size,
    }
    try:
        with open(p, "rb", buffering=1024 * 1024) as f:
            magic = f.read(4)
            if magic != b"GGUF":
                meta["error"] = "不是有效的 GGUF 文件（魔数不匹配）"
                return meta
            version = _read_u32(f)
            if version not in (1, 2, 3):
                meta["error"] = f"不支持的 GGUF 版本: {version}"
                return meta
            small_v1 = version == 1
            _tensor_count = _read_u64(f, small_v1)
            kv_count = _read_u64(f, small_v1)
            meta["valid_gguf"] = True
            meta["version"] = int(version)

            want_keys = {
                "general.architecture",
                "general.name",
                "general.file_type",
                "tokenizer.chat_template",
            }
            limit = min(int(kv_count), 256)
            found_all = False
            for _ in range(limit):
                key = _read_str_bytes(f, small_v1, max_len=4096).decode("utf-8", "replace")
                vtype = _read_u32(f)
                if key in want_keys or key.startswith("tokenizer.chat_template."):
                    if vtype == 8:
                        val = _read_str_bytes(f, small_v1, max_len=262144).decode("utf-8", "replace")
                        if key == "general.architecture":
                            meta["architecture"] = val.strip()
                        elif key == "general.name":
                            meta["name"] = val.strip()
                        elif key.startswith("tokenizer.chat_template"):
                            low_tpl = val.lower()
                            if "<think>" in low_tpl or "enable_thinking" in low_tpl:
                                meta["has_think_template"] = True
                    elif vtype in _GGUF_SCALAR_SIZES:
                        val = _read_gguf_scalar(f, vtype)
                        if key == "general.file_type" and isinstance(val, int):
                            ft = _GGUF_FILE_TYPES.get(val)
                            if ft:
                                meta["file_type"] = ft
                    else:
                        _skip_gguf_value(f, vtype, small_v1)
                else:
                    _skip_gguf_value(f, vtype, small_v1)

                if (
                    meta["architecture"]
                    and meta["name"]
                    and meta["file_type"]
                    and meta["has_think_template"]
                ):
                    found_all = True
                    break
            if not found_all and not meta["file_type"]:
                meta["file_type"] = quant_guess
    except Exception as e:
        if not meta["valid_gguf"]:
            meta["error"] = str(e)[:120]
        else:
            meta["parse_warning"] = str(e)[:120]

    with _GGUF_CACHE_LOCK:
        if len(_GGUF_CACHE) > 256:
            _GGUF_CACHE.clear()
        _GGUF_CACHE[cache_key] = dict(meta)
    return meta


def infer_prompt_profile(model_name: str, gguf_meta: dict | None = None) -> str:
    """根据模型文件名与 GGUF 元数据自动推断 prompt_profile。"""
    meta = gguf_meta or {}
    combined = " ".join([
        str(model_name or ""),
        str(meta.get("name") or ""),
        str(meta.get("architecture") or ""),
    ]).lower()

    if any(k in combined for k in ("hy-mt", "hymt", "hunyuan-mt")):
        return "hy_mt"
    if "translategemma" in combined:
        return "translategemma"
    if (
        any(k in combined for k in ("qwen3", "deepseek-r1", "qwq", "think"))
        or bool(meta.get("has_think_template"))
    ):
        return "qwen_think"
    return "generic_chat"


def resolve_prompt_profile(
    configured_profile: str,
    model_name: str,
    gguf_meta: dict | None = None,
) -> str:
    prof = (configured_profile or "auto").strip().lower()
    if prof in PROMPT_PROFILES and prof != "auto":
        return prof
    return infer_prompt_profile(model_name, gguf_meta)


def llama_server_extra_args(profile: str) -> list[str]:
    """按模板返回 llama-server 额外启动参数，避免对非思考模型盲目追加 -rea off。"""
    if profile == "qwen_think":
        return ["--jinja", "-rea", "off", "--reasoning-format", "auto"]
    return ["--jinja"]


def _has_cjk(text: str) -> bool:
    return any(
        0x4E00 <= ord(c) <= 0x9FFF
        or 0x3040 <= ord(c) <= 0x30FF
        or 0xAC00 <= ord(c) <= 0xD7AF
        for c in (text or "")
    )


def build_translation_payload(
    profile: str,
    text: str,
    to: str = "zh",
    stream: bool = False,
    max_tokens: int = 400,
    model: str | None = None,
    structured_gemma: bool = True,
) -> dict:
    """按 prompt_profile 构造 /v1/chat/completions 请求体。"""
    eff_profile = profile if profile in PROMPT_PROFILES and profile != "auto" else "generic_chat"

    if eff_profile == "hy_mt":
        if to == "zh":
            prompt = f"将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n{text}"
        elif _has_cjk(text):
            prompt = f"将以下文本翻译为英语，注意只需要输出翻译后的结果，不要额外解释：\n{text}"
        else:
            prompt = f"Translate the following segment into English, without additional explanation.\n{text}"
        payload = {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
            "stream": stream,
        }
    elif eff_profile == "translategemma":
        src_code = "zh" if _has_cjk(text) else "en"
        tgt_code = "zh" if to == "zh" else "en"
        if structured_gemma:
            messages = [{
                "role": "user",
                "content": [{
                    "type": "text",
                    "source_lang_code": src_code,
                    "target_lang_code": tgt_code,
                    "text": text,
                }],
            }]
        else:
            lang_names = {"zh": "Chinese", "en": "English"}
            src_name = lang_names[src_code]
            tgt_name = lang_names[tgt_code]
            prompt = (
                f"You are a professional {src_name} ({src_code}) to {tgt_name} ({tgt_code}) translator. "
                f"Your goal is to accurately convey the meaning and nuances of the original {src_name} text "
                f"while adhering to {tgt_name} grammar, vocabulary, and cultural sensitivities. "
                f"Produce only the {tgt_name} translation, without any additional explanations or commentary.\n\n"
                f"Please translate the following {src_name} text into {tgt_name}:\n\n{text}"
            )
            messages = [{"role": "user", "content": prompt}]
        payload = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
            "stream": stream,
        }
    elif eff_profile == "qwen_think":
        sys_prompt = SYS_ZH if to == "zh" else SYS_EN
        payload = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": text},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
            "stream": stream,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    else:  # generic_chat
        sys_prompt = SYS_ZH if to == "zh" else SYS_EN
        payload = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": text},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
            "stream": stream,
        }

    if model:
        payload["model"] = model
    return payload


def scan_local_models(
    models_dir: str = "",
    custom_models: list[str] | None = None,
) -> list[dict]:
    """扫描托管目录、Hermes 历史目录及手动导入的 .gguf 文件，并按真实路径去重。"""
    dir_entries: list[tuple[str, Path]] = []
    custom_dir = (models_dir or "").strip().strip('"')
    if custom_dir:
        dir_entries.append(("managed", Path(custom_dir)))
    dir_entries.append(("managed", default_models_dir()))
    for ld in legacy_model_dirs():
        dir_entries.append(("hermes", ld))

    seen_files: set[str] = set()
    seen_dirs: set[str] = set()
    items: list[dict] = []

    def _add_file(p: Path, source: str):
        if not p.is_file() or p.suffix.lower() != ".gguf":
            return
        key = _norm_key(p)
        if key in seen_files:
            return
        seen_files.add(key)
        meta = read_gguf_metadata(p)
        size_bytes = int(meta.get("size_bytes") or 0)
        profile = infer_prompt_profile(p.name, meta)
        items.append({
            "id": str(p),
            "name": p.stem,
            "filename": p.name,
            "path": str(p),
            "source": source,
            "size_bytes": size_bytes,
            "size_gb": round(size_bytes / (1024 ** 3), 2),
            "gguf": meta,
            "inferred_profile": profile,
        })

    for source, d in dir_entries:
        dkey = _norm_key(d)
        if dkey in seen_dirs:
            continue
        seen_dirs.add(dkey)
        if not d.is_dir():
            continue
        try:
            files = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        for f in files:
            if f.is_file() and f.suffix.lower() == ".gguf":
                _add_file(f, source)

    for cm in (custom_models or []):
        raw = str(cm or "").strip().strip('"')
        if raw:
            _add_file(Path(raw), "custom")

    order = {"managed": 0, "hermes": 1, "custom": 2}
    items.sort(key=lambda item: (order.get(item["source"], 9), item["filename"].lower()))
    return items


def get_recommended_catalog(
    scanned_models: list[dict] | None = None,
    models_dir: str = "",
    hardware: dict | None = None,
) -> list[dict]:
    """返回推荐模型清单，附加已安装状态、断点续传 .part 进度、下载任务与硬件匹配度。"""
    scanned = scanned_models if scanned_models is not None else []
    hw = hardware if hardware is not None else detect_hardware()
    target_dir = Path(models_dir.strip()) if models_dir and models_dir.strip() else default_models_dir()
    tasks = download_manager.snapshot()

    catalog = []
    for entry in RECOMMENDED_MODELS:
        rec = dict(entry)
        prefixes = [p.lower() for p in rec.get("match_prefixes", [])]
        matched = None
        for item in scanned:
            fn = (item.get("filename") or "").lower()
            gname = str((item.get("gguf") or {}).get("name") or "").lower()
            if any(pref in fn or pref in gname for pref in prefixes):
                matched = item
                break
        rec["installed"] = matched is not None
        rec["installed_path"] = matched["path"] if matched else ""
        rec["installed_filename"] = matched["filename"] if matched else ""
        rec["installed_source"] = matched.get("source", "") if matched else ""
        rec["fit"] = evaluate_model_fit(rec, hw)

        part_bytes = 0
        part_pct = 0.0
        part_file = target_dir / (rec["recommended_filename"] + ".part")
        if not rec["installed"] and part_file.is_file():
            try:
                part_bytes = part_file.stat().st_size
                total_exp = int(rec.get("size_bytes") or 0)
                if total_exp > 0 and part_bytes > 0:
                    part_pct = round(min(99.9, (part_bytes / total_exp) * 100.0), 1)
            except OSError:
                part_bytes = 0
        rec["partial_bytes"] = part_bytes
        rec["partial_percent"] = part_pct
        rec["download_task"] = tasks.get(f"model:{rec['id']}")
        catalog.append(rec)
    return catalog


# ================================================== 二期：硬件检测 / 断点续传下载 / 运行时安装 / 安全删除

_HW_LOCK = threading.Lock()
_HW_CACHE = None

_FALLBACK_LLAMA_TAG = "b13304"
_FALLBACK_LLAMA_ASSETS = {
    "vulkan": [
        (
            f"llama-{_FALLBACK_LLAMA_TAG}-bin-win-vulkan-x64.zip",
            f"https://github.com/ggml-org/llama.cpp/releases/download/{_FALLBACK_LLAMA_TAG}/llama-{_FALLBACK_LLAMA_TAG}-bin-win-vulkan-x64.zip",
            30_500_000,
        ),
    ],
    "cpu": [
        (
            f"llama-{_FALLBACK_LLAMA_TAG}-bin-win-cpu-x64.zip",
            f"https://github.com/ggml-org/llama.cpp/releases/download/{_FALLBACK_LLAMA_TAG}/llama-{_FALLBACK_LLAMA_TAG}-bin-win-cpu-x64.zip",
            27_300_000,
        ),
    ],
    "cuda": [
        (
            f"llama-{_FALLBACK_LLAMA_TAG}-bin-win-cuda-12.4-x64.zip",
            f"https://github.com/ggml-org/llama.cpp/releases/download/{_FALLBACK_LLAMA_TAG}/llama-{_FALLBACK_LLAMA_TAG}-bin-win-cuda-12.4-x64.zip",
            387_300_000,
        ),
        (
            f"cudart-llama-bin-win-cuda-12.4-x64.zip",
            f"https://github.com/ggml-org/llama.cpp/releases/download/{_FALLBACK_LLAMA_TAG}/cudart-llama-bin-win-cuda-12.4-x64.zip",
            391_400_000,
        ),
    ],
}


def _short_gpu_name(name: str) -> str:
    s = re.sub(r"\b(NVIDIA|GeForce|AMD|Radeon|Intel\(R\)|Corporation|GPU)\b", "", name or "", flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip() or (name or "")


def detect_hardware(force_refresh: bool = False) -> dict:
    """探测本机内存与显卡显存（进程内缓存一次）。"""
    global _HW_CACHE
    with _HW_LOCK:
        if _HW_CACHE is not None and not force_refresh:
            return dict(_HW_CACHE)

    ram_gb = 0.0
    try:
        import psutil
        ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
    except Exception:
        pass
    cpu_cores = os.cpu_count() or 4
    gpu_name = ""
    short_gpu = ""
    vram_gb = 0.0
    vendor = "none"
    no_win = 0x08000000

    # 1) NVIDIA 精确显存探测
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=no_win,
        )
        if r.returncode == 0 and r.stdout.strip():
            first = r.stdout.strip().splitlines()[0]
            parts = [x.strip() for x in first.split(",")]
            if parts:
                gpu_name = parts[0]
                short_gpu = _short_gpu_name(gpu_name)
                vendor = "nvidia"
                if len(parts) > 1:
                    try:
                        vram_gb = round(float(parts[1]) / 1024.0, 1)
                    except ValueError:
                        pass
    except Exception:
        pass

    # 2) WMI 兜底探测（AMD / Intel / 核显）
    if not gpu_name:
        try:
            ps = (
                "Get-CimInstance Win32_VideoController | "
                "Where-Object { $_.Name -and $_.Name -notlike '*Basic Display*' } | "
                "Select-Object Name, AdapterRAM | ConvertTo-Json -Compress"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                creationflags=no_win,
            )
            if r.returncode == 0 and r.stdout.strip():
                raw = json.loads(r.stdout.strip())
                rows = raw if isinstance(raw, list) else [raw]
                best = None
                for row in rows:
                    nm = str(row.get("Name") or "").strip()
                    if not nm:
                        continue
                    ar = int(row.get("AdapterRAM") or 0)
                    if best is None or ar > int(best.get("AdapterRAM") or 0):
                        best = row
                if best:
                    gpu_name = str(best.get("Name") or "").strip()
                    short_gpu = _short_gpu_name(gpu_name)
                    low = gpu_name.lower()
                    if "nvidia" in low or "geforce" in low or "rtx" in low:
                        vendor = "nvidia"
                    elif "amd" in low or "radeon" in low:
                        vendor = "amd"
                    elif "intel" in low:
                        vendor = "intel"
                    else:
                        vendor = "other"
                    ar = int(best.get("AdapterRAM") or 0)
                    if ar > 0:
                        vram_gb = round(ar / (1024 ** 3), 1)
        except Exception:
            pass

    rec_backend = "vulkan" if vendor != "none" else "cpu"
    hw = {
        "ram_gb": ram_gb,
        "cpu_cores": cpu_cores,
        "gpu_name": gpu_name,
        "short_gpu": short_gpu,
        "vram_gb": vram_gb,
        "vendor": vendor,
        "recommended_backend": rec_backend,
    }
    with _HW_LOCK:
        _HW_CACHE = dict(hw)
    return hw


def evaluate_model_fit(rec: dict, hw: dict) -> str:
    """按显卡显存与系统内存判定推荐模型的适配档位：recommended / ok / tight。"""
    vram = float(hw.get("vram_gb") or 0)
    ram = float(hw.get("ram_gb") or 0)
    vendor = hw.get("vendor") or "none"
    need_vram = float(rec.get("vram_gb") or 4)
    size_gb = float(rec.get("size_gb") or 2.5)

    if vendor != "none" and vram > 0:
        if vram >= need_vram + 1 or (vram >= need_vram and size_gb <= vram * 0.75):
            return "recommended"
        if vram >= need_vram or ram >= need_vram * 2:
            return "ok"
        return "tight"
    if ram >= need_vram * 3:
        return "ok"
    return "tight"


class DownloadCancelled(Exception):
    """下载任务被用户主动取消。"""


def _mirror_proxy_modes(mirror_name: str, url: str) -> list[bool]:
    nm = (mirror_name or "").lower()
    ul = (url or "").lower()
    if "127.0.0.1" in ul or "localhost" in ul:
        return [False]
    if any(k in nm or k in ul for k in ("modelscope", "hf-mirror", "gh-proxy", "加速")):
        return [False, True]
    return [True, False]


def _parse_content_range_total(header_val: str | None) -> int:
    if not header_val:
        return 0
    m = re.search(r"/(\d+)\s*$", header_val.strip())
    return int(m.group(1)) if m else 0


def _download_file_resumable(
    mirrors: list[tuple[str, str]],
    dest_path: Path,
    cancel_evt: threading.Event,
    on_progress,
    expected_size: int = 0,
    chunk_size: int = 262144,
    timeout: float = 20.0,
) -> Path:
    """支持 HTTP Range 断点续传与多镜像自动接力的流式下载器。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")
    errors: list[str] = []

    for mirror_name, url in mirrors:
        for use_proxy in _mirror_proxy_modes(mirror_name, url):
            for retry_no_range in (False, True):
                if cancel_evt.is_set():
                    raise DownloadCancelled()
                existing = 0 if retry_no_range else (part_path.stat().st_size if part_path.is_file() else 0)
                headers = {"User-Agent": "XiaoyuToolbox/2.6"}
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"

                op = urllib.request.build_opener(
                    urllib.request.ProxyHandler(None if use_proxy else {})
                )
                req = urllib.request.Request(url, headers=headers)
                try:
                    resp = op.open(req, timeout=timeout)
                except urllib.error.HTTPError as e:
                    if e.code == 416:
                        if expected_size > 0 and existing >= expected_size:
                            on_progress(existing, expected_size, 0, mirror_name)
                            return part_path
                        part_path.unlink(missing_ok=True)
                        if not retry_no_range:
                            continue
                    errors.append(f"{mirror_name}({ '代理' if use_proxy else '直连' }): HTTP {e.code}")
                    break
                except Exception as e:
                    errors.append(f"{mirror_name}({ '代理' if use_proxy else '直连' }): {str(e)[:60]}")
                    break

                try:
                    status = getattr(resp, "status", 200)
                    if status == 206 and existing > 0:
                        mode = "ab"
                        downloaded = existing
                        cr_total = _parse_content_range_total(resp.headers.get("Content-Range"))
                        cl = int(resp.headers.get("Content-Length") or 0)
                        total_bytes = cr_total or ((existing + cl) if cl else expected_size)
                    else:
                        mode = "wb"
                        downloaded = 0
                        cl = int(resp.headers.get("Content-Length") or 0)
                        total_bytes = cl or expected_size

                    on_progress(downloaded, total_bytes, 0, mirror_name)
                    win_t = time.monotonic()
                    win_bytes = 0
                    last_emit = 0.0
                    speed_bps = 0

                    with open(part_path, mode) as f:
                        while True:
                            if cancel_evt.is_set():
                                raise DownloadCancelled()
                            buf = resp.read(chunk_size)
                            if not buf:
                                break
                            f.write(buf)
                            n = len(buf)
                            downloaded += n
                            win_bytes += n
                            now = time.monotonic()
                            dt = now - win_t
                            if dt >= 0.8:
                                speed_bps = int(win_bytes / dt)
                                win_t = now
                                win_bytes = 0
                            if (now - last_emit) >= 0.25:
                                if speed_bps == 0 and dt > 0.05:
                                    speed_bps = int(win_bytes / dt)
                                on_progress(downloaded, total_bytes, speed_bps, mirror_name)
                                last_emit = now

                    if total_bytes > 0 and downloaded < total_bytes:
                        errors.append(f"{mirror_name}: 连接提前中断 ({downloaded}/{total_bytes})")
                        break
                    final_dt = max(time.monotonic() - win_t, 0.05)
                    final_spd = speed_bps or int(win_bytes / final_dt)
                    on_progress(downloaded, total_bytes or downloaded, final_spd, mirror_name)
                    return part_path
                except DownloadCancelled:
                    raise
                except Exception as e:
                    errors.append(f"{mirror_name}: {str(e)[:60]}")
                    break
                finally:
                    try:
                        resp.close()
                    except Exception:
                        pass
                break

    raise RuntimeError("所有镜像下载失败: " + "; ".join(errors[-3:]))


def resolve_llamacpp_release(
    backend: str = "vulkan",
    api_url: str = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15",
) -> tuple[str, list[tuple[str, str, int]]]:
    """解析最新含 Windows 二进制包的 llama.cpp release 资产清单（失败回落已核实版本）。"""
    bk = (backend or "vulkan").strip().lower()
    if bk not in ("vulkan", "cuda", "cpu"):
        raise ValueError(f"不支持的运行时后端: {backend}")

    for use_proxy in (False, True):
        op = urllib.request.build_opener(urllib.request.ProxyHandler(None if use_proxy else {}))
        req = urllib.request.Request(api_url, headers={"User-Agent": "XiaoyuToolbox"})
        try:
            with op.open(req, timeout=8) as r:
                rels = json.loads(r.read().decode("utf-8", "replace"))
            for rel in (rels if isinstance(rels, list) else []):
                tag = str(rel.get("tag_name") or "").strip()
                assets = rel.get("assets") or []
                if bk == "vulkan":
                    m = [a for a in assets if str(a.get("name", "")).endswith("-bin-win-vulkan-x64.zip")]
                    if m:
                        a = m[0]
                        return tag, [(a["name"], a["browser_download_url"], int(a.get("size") or 0))]
                elif bk == "cpu":
                    m = [a for a in assets if str(a.get("name", "")).endswith("-bin-win-cpu-x64.zip")]
                    if m:
                        a = m[0]
                        return tag, [(a["name"], a["browser_download_url"], int(a.get("size") or 0))]
                else:
                    bins = [
                        a for a in assets
                        if "-bin-win-cuda-" in str(a.get("name", ""))
                        and str(a.get("name", "")).endswith("-x64.zip")
                        and not str(a.get("name", "")).startswith("cudart-")
                    ]
                    if not bins:
                        continue
                    bins.sort(key=lambda x: (0 if "12.4" in x["name"] else 1, x["name"]))
                    main_a = bins[0]
                    m_ver = re.search(r"cuda-([0-9.]+)-x64\.zip$", main_a["name"])
                    c_ver = m_ver.group(1) if m_ver else ""
                    cudarts = [
                        a for a in assets
                        if str(a.get("name", "")) == f"cudart-llama-bin-win-cuda-{c_ver}-x64.zip"
                    ]
                    out = [(main_a["name"], main_a["browser_download_url"], int(main_a.get("size") or 0))]
                    if cudarts:
                        ca = cudarts[0]
                        out.append((ca["name"], ca["browser_download_url"], int(ca.get("size") or 0)))
                    return tag, out
        except Exception:
            continue

    return _FALLBACK_LLAMA_TAG, list(_FALLBACK_LLAMA_ASSETS[bk])


def delete_managed_model(target_path: str, models_dir: str = "") -> dict:
    """安全删除托管目录内的 .gguf 或 .part 文件（绝不越界删除 Hermes 或其他路径）。"""
    raw = (target_path or "").strip().strip('"')
    if not raw:
        raise ValueError("未指定待删除路径")
    managed_root = (
        Path(models_dir.strip()).resolve()
        if models_dir and models_dir.strip()
        else default_models_dir().resolve()
    )
    p = Path(raw).resolve()
    low_name = p.name.lower()
    if p.parent != managed_root or not (low_name.endswith(".gguf") or low_name.endswith(".gguf.part")):
        raise ValueError("仅允许删除当前托管目录内的 .gguf 或 .part 文件")
    if not p.exists():
        raise FileNotFoundError(f"文件不存在: {p}")
    p.unlink()
    with _GGUF_CACHE_LOCK:
        _GGUF_CACHE.clear()
    return {"ok": True, "deleted": str(p)}


class DownloadManager:
    """管理推荐模型与 llama.cpp 运行时的异步断点续传下载与校验安装。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._tasks: dict[str, dict] = {}
        self._cancels: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._part_paths: dict[str, list[Path]] = {}
        self._on_runtime_installed = None

    def set_runtime_installed_hook(self, cb):
        self._on_runtime_installed = cb

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._tasks.items()}

    def _update_task(self, task_id: str, **fields):
        with self._lock:
            t = self._tasks.get(task_id)
            if t is not None:
                t.update(fields)

    def start_model_download(self, model_id: str, models_dir: str = "") -> dict:
        rec = next((m for m in RECOMMENDED_MODELS if m["id"] == model_id), None)
        if not rec:
            raise ValueError(f"未知推荐模型 ID: {model_id}")

        task_id = f"model:{model_id}"
        target_dir = Path(models_dir.strip()) if models_dir and models_dir.strip() else default_models_dir()
        dest_path = target_dir / rec["recommended_filename"]
        part_path = dest_path.with_name(dest_path.name + ".part")

        with self._lock:
            cur = self._tasks.get(task_id)
            if cur and cur.get("state") in ("queued", "downloading", "verifying"):
                return dict(cur)
            cancel_evt = threading.Event()
            self._cancels[task_id] = cancel_evt
            self._part_paths[task_id] = [part_path]
            task = {
                "task_id": task_id,
                "kind": "model",
                "target_id": model_id,
                "name": rec["name"],
                "state": "queued",
                "downloaded_bytes": 0,
                "total_bytes": int(rec.get("size_bytes") or 0),
                "percent": 0.0,
                "speed_bps": 0,
                "eta_sec": 0,
                "mirror": "",
                "error": "",
                "dest_path": str(dest_path),
            }
            self._tasks[task_id] = task

        def _worker():
            try:
                self._update_task(task_id, state="downloading", error="")

                def _on_prog(dl: int, tot: int, spd: int, mir: str):
                    pct = round(min(100.0, (dl / tot) * 100.0), 1) if tot > 0 else 0.0
                    eta = int((tot - dl) / spd) if (tot > dl and spd > 0) else 0
                    self._update_task(
                        task_id,
                        state="downloading",
                        downloaded_bytes=dl,
                        total_bytes=tot,
                        percent=pct,
                        speed_bps=spd,
                        eta_sec=eta,
                        mirror=mir,
                    )

                got_part = _download_file_resumable(
                    rec["download_mirrors"],
                    dest_path,
                    cancel_evt,
                    _on_prog,
                    expected_size=int(rec.get("size_bytes") or 0),
                )
                self._update_task(task_id, state="verifying", speed_bps=0, eta_sec=0)
                with _GGUF_CACHE_LOCK:
                    _GGUF_CACHE.clear()
                meta = read_gguf_metadata(got_part)
                if not meta.get("valid_gguf"):
                    got_part.unlink(missing_ok=True)
                    raise ValueError(meta.get("error") or "GGUF 校验失败，已清理异常文件")
                os.replace(got_part, dest_path)
                final_sz = dest_path.stat().st_size if dest_path.is_file() else int(rec.get("size_bytes") or 0)
                self._update_task(
                    task_id,
                    state="completed",
                    downloaded_bytes=final_sz,
                    total_bytes=final_sz,
                    percent=100.0,
                    speed_bps=0,
                    eta_sec=0,
                )
            except DownloadCancelled:
                self._update_task(task_id, state="cancelled", speed_bps=0, eta_sec=0)
            except Exception as e:
                self._update_task(task_id, state="error", error=str(e)[:180], speed_bps=0, eta_sec=0)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._threads[task_id] = th
        th.start()
        return self.snapshot()[task_id]

    def start_runtime_install(self, backend: str = "vulkan", release_resolver=None) -> dict:
        bk = (backend or "vulkan").strip().lower()
        if bk not in ("vulkan", "cuda", "cpu"):
            raise ValueError(f"不支持的运行时后端: {backend}")

        task_id = f"runtime:{bk}"
        with self._lock:
            for tid, t in self._tasks.items():
                if tid.startswith("runtime:") and t.get("state") in ("queued", "downloading", "extracting"):
                    if tid == task_id:
                        return dict(t)
                    raise RuntimeError(f"已有运行时安装任务正在运行: {t.get('name')}")
            cancel_evt = threading.Event()
            self._cancels[task_id] = cancel_evt
            self._part_paths[task_id] = []
            task = {
                "task_id": task_id,
                "kind": "runtime",
                "target_id": bk,
                "name": f"llama.cpp ({bk})",
                "state": "queued",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 0.0,
                "speed_bps": 0,
                "eta_sec": 0,
                "mirror": "",
                "error": "",
                "dest_path": "",
            }
            self._tasks[task_id] = task

        def _worker():
            dl_dir = default_runtime_dir() / "_dl"
            staging = None
            downloaded_zips: list[Path] = []
            try:
                resolver = release_resolver or resolve_llamacpp_release
                tag, assets = resolver(bk)
                total_all = sum(int(sz or 0) for _, _, sz in assets)
                self._update_task(task_id, state="downloading", total_bytes=total_all)

                done_prefix = 0
                for idx, (fname, url_or_mirrors, exp_sz) in enumerate(assets):
                    if cancel_evt.is_set():
                        raise DownloadCancelled()
                    zip_dest = dl_dir / fname
                    downloaded_zips.append(zip_dest)
                    with self._lock:
                        self._part_paths[task_id].append(zip_dest.with_name(zip_dest.name + ".part"))

                    if isinstance(url_or_mirrors, list):
                        mirrors = url_or_mirrors
                    elif "127.0.0.1" in url_or_mirrors or "localhost" in url_or_mirrors:
                        mirrors = [("MockLocal", url_or_mirrors)]
                    else:
                        mirrors = [
                            ("GitHub 加速", f"https://gh-proxy.com/{url_or_mirrors}"),
                            ("GitHub", url_or_mirrors),
                        ]

                    def _on_prog(dl: int, tot: int, spd: int, mir: str, prefix=done_prefix, count=len(assets), step=idx):
                        cur_all = prefix + dl
                        tot_all = total_all if total_all > 0 else (prefix + tot)
                        pct = round(min(99.5, (cur_all / tot_all) * 100.0), 1) if tot_all > 0 else 0.0
                        eta = int((tot_all - cur_all) / spd) if (tot_all > cur_all and spd > 0) else 0
                        lbl = f"{mir} ({step + 1}/{count})" if count > 1 else mir
                        self._update_task(
                            task_id,
                            state="downloading",
                            downloaded_bytes=cur_all,
                            total_bytes=tot_all,
                            percent=pct,
                            speed_bps=spd,
                            eta_sec=eta,
                            mirror=lbl,
                        )

                    part = _download_file_resumable(
                        mirrors,
                        zip_dest,
                        cancel_evt,
                        _on_prog,
                        expected_size=int(exp_sz or 0),
                    )
                    os.replace(part, zip_dest)
                    done_prefix += zip_dest.stat().st_size

                self._update_task(task_id, state="extracting", speed_bps=0, eta_sec=0)
                staging = default_runtime_dir() / f".staging-{tag}-{bk}"
                shutil.rmtree(staging, ignore_errors=True)
                staging.mkdir(parents=True, exist_ok=True)
                for zp in downloaded_zips:
                    with zipfile.ZipFile(zp, "r") as zf:
                        zf.extractall(staging)

                found_exes = list(staging.rglob("llama-server.exe"))
                if not found_exes:
                    raise RuntimeError("解压包内未找到 llama-server.exe")
                src_dir = found_exes[0].parent
                final_dir = default_runtime_dir() / f"{tag}-{bk}"
                if final_dir.exists():
                    shutil.rmtree(final_dir, ignore_errors=True)
                final_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_dir), str(final_dir))
                final_exe = final_dir / "llama-server.exe"
                if not final_exe.is_file():
                    raise RuntimeError("运行时落位失败")

                for zp in downloaded_zips:
                    zp.unlink(missing_ok=True)
                shutil.rmtree(staging, ignore_errors=True)

                if callable(self._on_runtime_installed):
                    try:
                        self._on_runtime_installed(str(final_exe))
                    except Exception:
                        pass

                self._update_task(
                    task_id,
                    state="completed",
                    percent=100.0,
                    speed_bps=0,
                    eta_sec=0,
                    dest_path=str(final_exe),
                )
            except DownloadCancelled:
                self._update_task(task_id, state="cancelled", speed_bps=0, eta_sec=0)
            except Exception as e:
                self._update_task(task_id, state="error", error=str(e)[:180], speed_bps=0, eta_sec=0)
            finally:
                if staging and staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._threads[task_id] = th
        th.start()
        return self.snapshot()[task_id]

    def cancel_task(self, task_id: str, discard: bool = False, models_dir: str = "") -> dict:
        with self._lock:
            ev = self._cancels.get(task_id)
            th = self._threads.get(task_id)
            parts = list(self._part_paths.get(task_id) or [])
        if ev is not None:
            ev.set()
        if th is not None and th.is_alive():
            th.join(timeout=3.0)

        if discard:
            for pp in parts:
                try:
                    pp.unlink(missing_ok=True)
                except OSError:
                    pass
            if task_id.startswith("model:"):
                mid = task_id.split(":", 1)[1]
                rec = next((m for m in RECOMMENDED_MODELS if m["id"] == mid), None)
                if rec:
                    tdir = Path(models_dir.strip()) if models_dir and models_dir.strip() else default_models_dir()
                    try:
                        (tdir / (rec["recommended_filename"] + ".part")).unlink(missing_ok=True)
                    except OSError:
                        pass

        with self._lock:
            t = self._tasks.get(task_id)
            if t is not None and t.get("state") in ("queued", "downloading", "verifying", "extracting"):
                t["state"] = "cancelled"
                t["speed_bps"] = 0
                t["eta_sec"] = 0
            return dict(t) if t is not None else {"task_id": task_id, "state": "cancelled"}


download_manager = DownloadManager()


def _http_get_json(url: str, timeout: float = 1.0) -> dict:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with op.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def probe_external_services(
    ollama_url: str = "http://127.0.0.1:11434",
    lmstudio_url: str = "http://127.0.0.1:1234",
    timeout: float = 1.0,
) -> dict:
    """探测本机已运行的 Ollama 与 LM Studio 服务及可用模型列表（显式绕开代理）。"""
    ol_base = (ollama_url or "http://127.0.0.1:11434").strip().rstrip("/")
    lms_base = (lmstudio_url or "http://127.0.0.1:1234").strip().rstrip("/")

    ol_res = {"available": False, "url": ol_base, "models": [], "error": ""}
    try:
        data = _http_get_json(f"{ol_base}/api/tags", timeout=timeout)
        models = []
        for m in (data.get("models") or []):
            name = (m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            sz = int(m.get("size") or 0)
            models.append({
                "name": name,
                "size_bytes": sz,
                "size_gb": round(sz / (1024 ** 3), 2) if sz else 0,
                "inferred_profile": infer_prompt_profile(name),
            })
        ol_res["available"] = True
        ol_res["models"] = models
    except Exception as e:
        ol_res["error"] = str(e)[:100]

    lms_res = {"available": False, "url": lms_base, "models": [], "error": ""}
    try:
        v1_base = lms_base if lms_base.endswith("/v1") else f"{lms_base}/v1"
        data = _http_get_json(f"{v1_base}/models", timeout=timeout)
        models = []
        for m in (data.get("data") or []):
            mid = (m.get("id") or "").strip()
            if not mid:
                continue
            models.append({
                "name": mid,
                "inferred_profile": infer_prompt_profile(mid),
            })
        lms_res["available"] = True
        lms_res["models"] = models
    except Exception as e:
        lms_res["error"] = str(e)[:100]

    return {"ollama": ol_res, "lmstudio": lms_res}
