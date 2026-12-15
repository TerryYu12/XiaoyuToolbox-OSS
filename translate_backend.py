# -*- coding: utf-8 -*-
"""Qwen3.5 本地翻译后端：常驻 llama-server + OpenAI 兼容 API。

关键点（实测）：
  - 必须 --jinja + --reasoning-format none，否则 Qwen3.5 输出思维链，
    70-80% token 浪费在自我推演上，有效产出≈0。
  - chat_template_kwargs.enable_thinking=False 是 API 侧等价开关。
"""
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path

import local_model_manager as lmm

HERMES = os.environ.get("LOCALAPPDATA", r"C:\Users\11\AppData\Local")
# 注意：runtimes/ 和 models/ 都在 hermes/ 目录下，不是直接在 Local 下（历史兼容常量保留）
RT = Path(HERMES) / "hermes" / "runtimes" / "llamacpp" / "b10679" / "cuda"
# models 是 junction -> F:\AI Flies\hermes work\hermes-models，必须走 hermes 这一层
MODELS = Path(HERMES) / "hermes" / "models"
# junction 失效时的兜底真身
MODELS_FALLBACK = Path(r"F:\AI Flies\hermes work\hermes-models")

PORT = 8899
HOST = "127.0.0.1"

# 翻译方向 -> 系统提示。temperature 低保证稳定，不花哨。
SYS_ZH = lmm.SYS_ZH
SYS_EN = lmm.SYS_EN


def _read_raw_config_dict():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
    return {}


def get_active_local_model(cfg=None):
    """获取当前选中的托管本地 GGUF 模型名或路径。"""
    c = cfg if cfg is not None else load_trans_engine_config()
    m = (c.get("local_model") or "").strip()
    if m:
        return m
    raw = _read_raw_config_dict()
    legacy_m = (raw.get("model") or "").strip()
    return legacy_m or "Qwen3.5-4B-Q4_K_M.gguf"


def get_active_local_display_name(cfg=None):
    """返回供前端 / 浮窗徽标展示的人类可读本地模型名称。"""
    c = cfg if cfg is not None else load_trans_engine_config()
    prov = (c.get("local_provider") or "managed").strip().lower()
    if prov == "ollama":
        m = (c.get("local_ollama_model") or "").strip()
        return f"Ollama · {m}" if m else "Ollama (未选模型)"
    if prov == "lmstudio":
        m = (c.get("local_lmstudio_model") or "").strip()
        short = m.split("/")[-1] if m else ""
        return f"LM Studio · {short}" if short else "LM Studio (未选模型)"
    m = get_active_local_model(c)
    return Path(m).stem if m else "Qwen3.5-4B-Q4_K_M"


def server_path(cfg=None):
    c = cfg if cfg is not None else load_trans_engine_config()
    p = lmm.resolve_runtime_path(c.get("local_runtime_path", ""))
    if p is None:
        raise FileNotFoundError(
            "未找到 llama-server.exe，请在「翻译引擎 → 本地模型」指定运行时路径或切换 Ollama / LM Studio"
        )
    return p


def model_path(name=None, cfg=None):
    c = cfg if cfg is not None else load_trans_engine_config()
    target = (name or "").strip() or get_active_local_model(c)
    return lmm.resolve_model_path(
        target,
        models_dir=c.get("local_models_dir", ""),
        custom_models=c.get("local_custom_models") or [],
    )


def port_busy(port=PORT):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, port)) == 0


def kill_server_by_port(port=PORT):
    """按端口精确定位监听进程并终止（避免按进程名误杀）。"""
    no_win = 0x08000000
    killed = False
    try:
        out = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=8,
            creationflags=no_win,
        )
        pids = set()
        for line in out.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 5 and "LISTENING" in parts:
                local_addr = parts[1]
                if local_addr.endswith(f":{port}"):
                    pid = parts[-1]
                    if pid.isdigit() and int(pid) > 0:
                        pids.add(pid)
        for pid in pids:
            r = subprocess.run(
                ["taskkill", "/F", "/PID", pid],
                capture_output=True,
                text=True,
                encoding="gbk",
                errors="replace",
                timeout=8,
                creationflags=no_win,
            )
            if r.returncode == 0:
                killed = True
    except Exception as e:
        print(f"杀进程失败({port}): {e}", file=sys.stderr)
    return killed or not port_busy(port)


def pick_path_winforms(kind="gguf", initial_dir=""):
    """通过独立 PowerShell STA 子进程弹出原生文件/目录选择框（避免跨线程创建 Tk）。"""
    no_win = 0x08000000
    init_clean = (initial_dir or "").strip().replace("'", "''")
    if kind == "dir":
        script = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description='选择本地 GGUF 模型目录';"
            + (f"if(Test-Path '{init_clean}'){{$d.SelectedPath='{init_clean}'}};" if init_clean else "")
            + "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){Write-Output $d.SelectedPath}"
        )
    else:
        if kind == "runtime_exe":
            flt = "llama-server.exe|llama-server.exe|可执行文件 (*.exe)|*.exe|所有文件 (*.*)|*.*"
            title = "选择 llama-server.exe"
        else:
            flt = "GGUF 模型文件 (*.gguf)|*.gguf|所有文件 (*.*)|*.*"
            title = "选择本地 GGUF 模型"
        script = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.OpenFileDialog;"
            f"$d.Title='{title}';$d.Filter='{flt}';"
            + (f"if(Test-Path '{init_clean}'){{$d.InitialDirectory='{init_clean}'}};" if init_clean else "")
            + "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){Write-Output $d.FileName}"
        )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=no_win,
        )
        out = (res.stdout or "").strip()
        return out.splitlines()[-1].strip() if out else ""
    except Exception as e:
        print(f"[pick_path] WinForms 选择框失败: {e}", file=sys.stderr)
        return ""


def _probe_single_url(url, timeout=0.8):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with op.open(req, timeout=timeout) as r:
        return r.status == 200


def server_healthy(host=HOST, port=PORT, timeout=0.6):
    """检查 llama-server 是否已完成权重加载并可提供推理（GET /health == 200）。"""
    if not port_busy(port):
        return False
    try:
        return _probe_single_url(f"http://{host}:{port}/health", timeout=timeout)
    except Exception:
        return False


def is_local_ready(cfg=None):
    """检查当前选择的本地提供方是否就绪，返回 (ready: bool, reason: str)。"""
    c = cfg if cfg is not None else load_trans_engine_config()
    prov = (c.get("local_provider") or "managed").strip().lower()
    if prov == "ollama":
        model = (c.get("local_ollama_model") or "").strip()
        url = (c.get("local_ollama_url") or "http://127.0.0.1:11434").strip().rstrip("/")
        if not model:
            return False, "未选择 Ollama 模型，请在「翻译引擎 → 本地模型」选择可用模型"
        try:
            if _probe_single_url(f"{url}/api/tags", timeout=0.8):
                return True, ""
        except Exception:
            pass
        return False, f"Ollama 服务未启动或不可达（{url}）"
    if prov == "lmstudio":
        model = (c.get("local_lmstudio_model") or "").strip()
        url = (c.get("local_lmstudio_url") or "http://127.0.0.1:1234").strip().rstrip("/")
        if not model:
            return False, "未选择 LM Studio 模型，请在「翻译引擎 → 本地模型」选择可用模型"
        v1 = url if url.endswith("/v1") else f"{url}/v1"
        try:
            if _probe_single_url(f"{v1}/models", timeout=0.8):
                return True, ""
        except Exception:
            pass
        return False, f"LM Studio 服务未启动或不可达（{url}）"
    if not port_busy(PORT):
        return False, "本地模型后端未启动（8899 无监听），请启动模型或切换为云端/API引擎"
    if not server_healthy(HOST, PORT):
        return False, "本地模型正在加载权重，请稍候几秒再试"
    return True, ""


def start_server(model=None, ngl=None, threads=None, ctx=None, profile=None, cfg=None):
    """启动 llama-server（隐藏控制台），返回进程对象。"""
    if port_busy():
        raise RuntimeError(f"端口 {PORT} 已被占用")
    c = cfg if cfg is not None else load_trans_engine_config()
    ngl_val = int(c.get("ngl", 99) if ngl is None else ngl)
    threads_val = int(c.get("threads", 6) if threads is None else threads)
    ctx_val = int(c.get("ctx", 4096) if ctx is None else ctx)

    exe = str(server_path(c))
    mp = model_path(model, c)
    meta = lmm.read_gguf_metadata(mp)
    eff_profile = lmm.resolve_prompt_profile(
        profile if profile is not None else c.get("local_model_profile", "auto"),
        mp.name,
        meta,
    )
    extra_args = lmm.llama_server_extra_args(eff_profile)

    # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP：
    # PyInstaller onefile 引导器（runw.exe）把子进程放进不带 BREAKAWAY_OK 的 Job Object，
    # 传入 CREATE_BREAKAWAY_FROM_JOB (0x01000000) 在冻结版 exe 中必报 WinError 5 拒绝访问；
    # DETACHED_PROCESS 会削弱 CREATE_NO_WINDOW 导致偶发黑窗闪现，故沿用 NO_WINDOW | NEW_PROC_GROUP。
    flags = 0x08000000 | 0x00000200
    cmd = [
        exe, "-m", str(mp), "--alias", mp.stem,
        *extra_args,
        "-ngl", str(ngl_val), "-t", str(threads_val), "-fa", "1",
        "-c", str(ctx_val), "--port", str(PORT), "--host", HOST, "--no-webui",
    ]
    return subprocess.Popen(cmd, creationflags=flags,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_ready(timeout=180):
    """轮询 /health 直到就绪。"""
    deadline = time.time() + timeout
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.time() < deadline:
        try:
            r = op.open(f"http://{HOST}:{PORT}/health", timeout=2)
            if r.status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.7)
    return False


def strip_think(text):
    """剥掉 <think>...</think> 块。llama-server 的 --reasoning-format none
    在 Qwen3.5 上仍会残留空 think 标签，必须代码层兜底。"""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


class ThinkFilter:
    """流式 think 过滤器：<think>...</think> 标签可能被 chunk 切断，
    用状态机 + 前缀保护，保证不输出半截标签。"""

    def __init__(self):
        self.buf = ""
        self.in_think = False

    def feed(self, chunk):
        self.buf += chunk
        out = []
        while True:
            if self.in_think:
                idx = self.buf.find("</think>")
                if idx == -1:
                    safe = self._safe_cut()
                    if safe > 0:
                        self.buf = self.buf[safe:]
                    break
                self.buf = self.buf[idx + len("</think>"):]
                self.in_think = False
            else:
                idx = self.buf.find("<think>")
                if idx == -1:
                    safe = self._safe_cut()
                    if safe > 0:
                        out.append(self.buf[:safe])
                        self.buf = self.buf[safe:]
                    break
                out.append(self.buf[:idx])
                self.buf = self.buf[idx:]
                self.in_think = True
        return "".join(out)

    def _safe_cut(self):
        """可安全切走的位置：末尾若是 '<think>' 或 '</think>' 的前缀则保留。"""
        for tag in ("<think>", "</think>"):
            for n in range(min(len(self.buf), len(tag) - 1), 0, -1):
                if self.buf.endswith(tag[:n]):
                    return len(self.buf) - n
        return len(self.buf)

    def flush(self):
        return "" if self.in_think else self.buf


def _resolve_local_request_ctx(host=HOST, port=PORT):
    """按配置解析本地推理端点、模型名与 prompt_profile。"""
    cfg = load_trans_engine_config()
    prov = (cfg.get("local_provider") or "managed").strip().lower()
    if prov == "ollama":
        base = (cfg.get("local_ollama_url") or "http://127.0.0.1:11434").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            url = base
        elif base.endswith("/v1"):
            url = f"{base}/chat/completions"
        else:
            url = f"{base}/v1/chat/completions"
        mdl = (cfg.get("local_ollama_model") or "").strip()
        if not mdl:
            raise RuntimeError("未选择 Ollama 模型")
        prof = lmm.resolve_prompt_profile(cfg.get("local_model_profile", "auto"), mdl)
        return url, mdl, prof, False
    if prov == "lmstudio":
        base = (cfg.get("local_lmstudio_url") or "http://127.0.0.1:1234").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            url = base
        elif base.endswith("/v1"):
            url = f"{base}/chat/completions"
        else:
            url = f"{base}/v1/chat/completions"
        mdl = (cfg.get("local_lmstudio_model") or "").strip()
        if not mdl:
            raise RuntimeError("未选择 LM Studio 模型")
        prof = lmm.resolve_prompt_profile(cfg.get("local_model_profile", "auto"), mdl)
        return url, mdl, prof, False

    active = get_active_local_model(cfg)
    meta = None
    try:
        mp = model_path(active, cfg)
        meta = lmm.read_gguf_metadata(mp)
        name_for_prof = mp.name
    except Exception:
        name_for_prof = Path(active).name if active else "Qwen3.5-4B-Q4_K_M.gguf"
    prof = lmm.resolve_prompt_profile(cfg.get("local_model_profile", "auto"), name_for_prof, meta)
    url = f"http://{host}:{port}/v1/chat/completions"
    return url, None, prof, True


def _open_local_completion(url, payload_dict, timeout):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    payload = json.dumps(payload_dict).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    return op.open(req, timeout=timeout)


def translate(text, to="zh", max_tokens=400, timeout=60, host=HOST, port=PORT):
    """同步翻译，返回字符串。失败抛异常。"""
    url, mdl, prof, is_managed = _resolve_local_request_ctx(host=host, port=port)
    structured = is_managed and prof == "translategemma"
    payload_dict = lmm.build_translation_payload(
        prof, text, to=to, stream=False, max_tokens=max_tokens,
        model=mdl, structured_gemma=structured,
    )
    try:
        r = _open_local_completion(url, payload_dict, timeout)
    except urllib.error.HTTPError as e:
        if structured and e.code in (400, 422, 500):
            payload_dict = lmm.build_translation_payload(
                prof, text, to=to, stream=False, max_tokens=max_tokens,
                model=mdl, structured_gemma=False,
            )
            r = _open_local_completion(url, payload_dict, timeout)
        else:
            raise
    with r:
        data = json.load(r)
    return strip_think(data["choices"][0]["message"]["content"])


def translate_stream(text, to="zh", max_tokens=400, timeout=60, host=HOST, port=PORT):
    """流式翻译，yield 每个 chunk。首字延迟约 0.5s。"""
    url, mdl, prof, is_managed = _resolve_local_request_ctx(host=host, port=port)
    structured = is_managed and prof == "translategemma"
    payload_dict = lmm.build_translation_payload(
        prof, text, to=to, stream=True, max_tokens=max_tokens,
        model=mdl, structured_gemma=structured,
    )
    try:
        r = _open_local_completion(url, payload_dict, timeout)
    except urllib.error.HTTPError as e:
        if structured and e.code in (400, 422, 500):
            payload_dict = lmm.build_translation_payload(
                prof, text, to=to, stream=True, max_tokens=max_tokens,
                model=mdl, structured_gemma=False,
            )
            r = _open_local_completion(url, payload_dict, timeout)
        else:
            raise
    flt = ThinkFilter()
    with r:
        for line in r:
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            try:
                obj = json.loads(body)
            except json.JSONDecodeError:
                continue
            delta = obj["choices"][0].get("delta", {})
            piece = delta.get("content")
            if piece:
                clean = flt.feed(piece)
                if clean:
                    yield clean
    tail = flt.flush()
    if tail:
        yield tail


def stop_server(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


# ================================================== 多引擎扩展 (本地 / 云端 / API)
# exe frozen 时 __file__ 指向 _MEIPASS 临时目录，配置读写会落到那里并在退出时丢失
# （见 AGENTS.md 规约 2.1）。这里不能复用 selection.CONFIG_PATH——selection 反过来
# import 本模块，会构成循环导入，故按同一规约就地镜像守卫。
if getattr(sys, "frozen", False):
    _APP_DIR = Path(sys.executable).resolve().parent
else:
    _APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = _APP_DIR / "config.json"


def load_trans_engine_config():
    """读取翻译引擎配置：默认云端引擎（本地翻译服务默认关闭）。"""
    defaults = {
        "trans_engine": "cloud",       # local | cloud | api
        "cloud_provider": "google",    # 兼容保留：多源接力后不再区分优先级
        "api_endpoint": "https://api.openai.com/v1",  # 标准占位符，开源版不再默认私有反代
        "api_key": "",
        "api_model": "gpt-4o-mini",
        "baidu_appid": "",             # 百度翻译开放平台（可选，配了才启用该源）
        "baidu_key": "",
        "local_provider": "managed",   # managed | ollama | lmstudio
        "local_model": "",             # 空时自动回落到 config.json:model 或默认模型
        "local_model_profile": "auto", # auto | qwen_think | hy_mt | translategemma | generic_chat
        "local_models_dir": "",
        "local_runtime_path": "",
        "local_custom_models": [],
        "local_ollama_url": "http://127.0.0.1:11434",
        "local_ollama_model": "",
        "local_lmstudio_url": "http://127.0.0.1:1234",
        "local_lmstudio_model": "",
        "ngl": 99,
        "threads": 6,
        "ctx": 4096,
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for k, v in defaults.items():
                    if k in data:
                        if k == "local_custom_models":
                            defaults[k] = [str(x) for x in data[k]] if isinstance(data[k], list) else []
                        elif k in ("ngl", "threads", "ctx"):
                            try:
                                defaults[k] = int(data[k])
                            except (TypeError, ValueError):
                                pass
                        else:
                            defaults[k] = data[k]
        except Exception:
            pass
    return defaults


def save_trans_engine_config(cfg_updates):
    """保存翻译引擎配置更新到 config.json。"""
    cur = {}
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:
            cur = {}
    cur.update(cfg_updates)
    lm = (cfg_updates.get("local_model") or "").strip() if "local_model" in cfg_updates else ""
    if lm:
        cur["model"] = lm
    # 原子替换：config.json 同时被热键设置（selection.save_config）读写，
    # frozen 修复后本函数写的是同一个真实文件，截断式直写会互相写坏。
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_FILE)
        return True
    except Exception as e:
        print(f"[trans_cfg] save error: {e}", file=sys.stderr)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


# ================================================== 云端多源翻译（免 key，自动接力）
# 单一 google 端点在本机代理抖动时会 SSL EOF 被掐断（2026-09-28 用户实测：
# urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING]）。云端改为多源接力：
# 依次试完全部源，任一成功即返回，全败抛聚合错误。必应 ttranslatev3 免 key
# 接口实测已被封（无论 cookie/IID/参数变体一律 statusCode 400，2026-09-28），
# 不再尝试；google 走系统代理与直连互为备份，mymemory 限 500 字符内兜底。

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


def _has_cjk(s):
    return any(0x4E00 <= ord(c) <= 0x9FFF or 0x3040 <= ord(c) <= 0x30FF
               or 0xAC00 <= ord(c) <= 0xD7AF for c in s)


def _gtx(text, to, use_proxy, timeout, host="translate.googleapis.com"):
    """Google 免费接口（client=gtx）。use_proxy=True 走系统代理，False 显式直连。"""
    target = "zh-CN" if to == "zh" else "en"
    q = urllib.parse.quote(text.strip())
    url = (f"https://{host}/translate_a/single"
           f"?client=gtx&sl=auto&tl={target}&dt=t&q={q}")
    req = urllib.request.Request(url, headers={"User-Agent": _UA,
                                               "Accept": "*/*"})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({} if not use_proxy else None))
    with op.open(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if data and data[0]:
        return "".join(p[0] for p in data[0] if p and p[0]).strip()
    return ""


def _mymemory(text, to, timeout):
    """MyMemory 翻译 API（免 key，单次限 500 字符，小文本兜底）。"""
    if len(text.strip()) > 480:
        return ""
    src = "zh-CN" if _has_cjk(text) else "en"
    dst = "en" if to == "en" else "zh-CN"
    q = urllib.parse.quote(text.strip())
    url = f"https://api.mymemory.translated.net/get?q={q}&langpair={src}|{dst}"
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.loads(op.open(req, timeout=timeout).read().decode("utf-8", "replace"))
    out = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    if out and "MYMEMORY WARNING" not in out and "QUERY LENGTH" not in out.upper():
        return out
    return ""


def _baidu_official(text, to, timeout):
    """百度翻译开放平台官方 API（直连，标准版每月 5 万字免费）。

    需在 fanyi-api.baidu.com 注册并把 appid/key 存进 config.json
    （baidu_appid / baidu_key）；未配置时返回空串让接力链跳过本源。
    标准版 QPS=1，并发撞限会抛错由链路兜底。"""
    cfg = load_trans_engine_config()
    appid = (cfg.get("baidu_appid") or "").strip()
    key = (cfg.get("baidu_key") or "").strip()
    if not (appid and key):
        return ""
    q = text.strip()[:2000]     # 标准版单请求 ≤6000 字节，保险截断
    salt = str(int(time.time()))
    sign = hashlib.md5((appid + q + salt + key).encode("utf-8")).hexdigest()
    body = urllib.parse.urlencode({
        "q": q, "from": "auto", "to": "zh" if to == "zh" else "en",
        "appid": appid, "salt": salt, "sign": sign,
    }).encode()
    req = urllib.request.Request(
        "https://fanyi-api.baidu.com/api/trans/vip/translate", data=body,
        headers={"User-Agent": _UA,
                 "Content-Type": "application/x-www-form-urlencoded"})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.loads(op.open(req, timeout=timeout).read().decode("utf-8", "replace"))
    if data.get("trans_result"):
        return "\n".join(t.get("dst", "") for t in data["trans_result"]).strip()
    if data.get("error_code"):
        raise RuntimeError(f"百度{data['error_code']}: {str(data.get('error_msg', ''))[:60]}")
    return ""


def _baidu_sug(text, to, timeout):
    """百度 sug 词典接口（免 key）：英文单词/短语 → 中文释义。

    实测（2026-09-28）只对拉丁字母短输入有效（整句/中文入参返回空 data），
    所以只对 ≤40 字符的无中文文本启用；返回词典释义而非整句翻译。"""
    t = text.strip()
    if to != "zh" or len(t) > 40 or _has_cjk(t):
        return ""
    body = urllib.parse.urlencode({"kw": t}).encode()
    req = urllib.request.Request("https://fanyi.baidu.com/sug", data=body,
                                 headers={"User-Agent": _UA,
                                          "Content-Type": "application/x-www-form-urlencoded"})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.loads(op.open(req, timeout=timeout).read().decode("utf-8", "replace"))
    items = data.get("data") or []
    if items and data.get("errno") == 0:
        return str(items[0].get("v", "")).strip()
    return ""


def translate_cloud(text, to="zh", provider="google", timeout=8):
    """云端免费翻译：多源自动接力（免 key 源 + 可选配置源）。

    依次尝试：google(系统代理) → google(直连) → google 备用域(直连) →
    baidu 官方 API(仅当配置了 baidu_appid/baidu_key) → baidu sug 词典
    (≤40 字符英文) → mymemory(≤480字符)。任一源成功即返回；全败抛聚合错误。
    """
    if not text or not text.strip():
        return ""
    attempts = [
        ("google", lambda: _gtx(text, to, True, timeout)),
        ("google-direct", lambda: _gtx(text, to, False, timeout)),
        ("google-alt", lambda: _gtx(text, to, False, timeout,
                                    host="translate.google.com")),
        ("baidu", lambda: _baidu_official(text, to, timeout)),
        ("baidu-sug", lambda: _baidu_sug(text, to, timeout)),
        ("mymemory", lambda: _mymemory(text, to, timeout)),
    ]
    errs = []
    for name, fn in attempts:
        try:
            out = fn()
            if out:
                return out
            errs.append(f"{name}: 空结果")
        except Exception as e:
            errs.append(f"{name}: {str(e)[:80]}")
    raise RuntimeError("云端各源均失败 -> " + "; ".join(errs))


def translate_api(text, to="zh", base_url=None, api_key=None, model=None, timeout=35):
    """自定义 API 接入翻译（兼容 OpenAI / DeepSeek / CommandCode 反代）。"""
    cfg = load_trans_engine_config()
    base_url = (base_url or cfg.get("api_endpoint") or "https://api.openai.com/v1").rstrip("/")
    api_key = api_key if api_key is not None else cfg.get("api_key")
    model = model or cfg.get("api_model") or "gpt-4o-mini"

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    sys_prompt = SYS_ZH if to == "zh" else SYS_EN
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": text},
        ],
        "temperature": 0.3,
        "max_tokens": 1024,
        "stream": False,
    }).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=payload, headers=headers)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    msg = data["choices"][0]["message"]["content"]
    return strip_think(msg)


def translate_stream_api(text, to="zh", base_url=None, api_key=None, model=None, timeout=35):
    """自定义 API 流式翻译。"""
    cfg = load_trans_engine_config()
    base_url = (base_url or cfg.get("api_endpoint") or "https://api.openai.com/v1").rstrip("/")
    api_key = api_key if api_key is not None else cfg.get("api_key")
    model = model or cfg.get("api_model") or "gpt-4o-mini"

    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    sys_prompt = SYS_ZH if to == "zh" else SYS_EN
    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": text},
        ],
        "temperature": 0.3,
        "max_tokens": 1024,
        "stream": True,
    }).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=payload, headers=headers)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    flt = ThinkFilter()
    with op.open(req, timeout=timeout) as r:
        for line in r:
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            try:
                obj = json.loads(body)
            except json.JSONDecodeError:
                continue
            delta = obj["choices"][0].get("delta", {})
            piece = delta.get("content")
            if piece:
                clean = flt.feed(piece)
                if clean:
                    yield clean
    tail = flt.flush()
    if tail:
        yield tail


def translate_unified(text, to="zh", engine=None, **kwargs):
    """全场景统一翻译分发入口：按 engine（local/cloud/api）自动派发。"""
    cfg = load_trans_engine_config()
    eng = engine or cfg.get("trans_engine", "cloud")
    if eng == "cloud":
        return translate_cloud(text, to=to, provider=cfg.get("cloud_provider", "google"), **kwargs)
    elif eng == "api":
        return translate_api(text, to=to, **kwargs)
    else:
        # local
        return translate(text, to=to, **kwargs)


def translate_stream_unified(text, to="zh", engine=None, **kwargs):
    """全场景统一流式翻译分发入口。"""
    cfg = load_trans_engine_config()
    eng = engine or cfg.get("trans_engine", "cloud")
    if eng == "cloud":
        # 云端为瞬时返回，包装成 generator
        yield translate_cloud(text, to=to, provider=cfg.get("cloud_provider", "google"), **kwargs)
    elif eng == "api":
        for chunk in translate_stream_api(text, to=to, **kwargs):
            yield chunk
    else:
        for chunk in translate_stream(text, to=to, **kwargs):
            yield chunk


if __name__ == "__main__":
    # 命令行冒烟测试：确保 server 在跑且能翻
    print("[冒烟测试] 正在验证云端与本地接口...")
    try:
        cloud_out = translate_cloud("Hello world, AI agent is ready.", "zh")
        print(f"[云端测试成功]: {cloud_out}")
    except Exception as e:
        print(f"[云端测试异常]: {e}")

    if not port_busy():
        print("本地 8899 未监听，跳过本地冒烟")
    else:
        for src, to in [("The wound was deep.", "zh"), ("她把刀插回靴筒。", "en")]:
            t0 = time.time()
            out = translate(src, to)
            print(f"[{time.time()-t0:.2f}s] {to}: {out}")

