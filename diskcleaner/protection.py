# -*- coding: utf-8 -*-
"""AI 工作区与关键缓存保护引擎。

提供多维度只增不减的安全护栏，避免扫描或清理误伤活跃 AI 工作区、
核心配置/会话资产及高重建代价缓存：
1. 统一 AI 工具运行态/配置目录列表（rules 与 cleaner 单一权威源）
2. 用户持久化白名单（%LOCALAPPDATA%\\diskcleaner\\protected_paths.json）
3. 目录标记文件协议（.noclean / .cleanerignore 整子树剪枝）
4. AI 工作区语义文件识别（CLAUDE.md / AGENTS.md / GEMINI.md / SKILL.md 等）
5. 动态活跃进程工作区探针（通过 psutil 识别运行中 Agent/IDE/服务 cwd）
6. Git 脏工作区检测（存在未提交改动时保护产物与环境目录）
7. 环境变量定制缓存目录识别（HF_HOME / UV_CACHE_DIR / OLLAMA_MODELS 等）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from typing import Dict, List, Optional, Set, Tuple

try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False

# ============================================================
# 1. 统一 AI 工具目录与运行时保护区（rules.py 与 cleaner.py 共用）
# ============================================================
AI_PROTECTED_PATTERNS = [
    "{users}/*/.claude/**",
    "{users}/*/.gemini/**",
    "{users}/*/.antigravity-ide/**",
    "{users}/*/.hermes/**",
    "{users}/*/.openclaw/**",
    "{users}/*/.openclaw-autoclaw/**",
    "{users}/*/.agents/**",
    "{users}/*/.cc-switch/**",
    "{users}/*/.workbuddy/**",
    "{users}/*/.zcode/**",
    "{users}/*/.codex/**",
    "{users}/*/.cache/codex-runtimes/codex-primary-runtime/**",
    "{users}/*/appdata/local/openai/codex/**",
    "{users}/*/.config/mimocode/**",
    "{users}/*/.cache/claude/**",
    "{users}/*/.cache/opencode/**",
    "{users}/*/.cache/mimocode/**",
    "{users}/*/.trae/**",
    "{users}/*/.trae-cn/**",
    "{users}/*/.kiro/**",
    "{users}/*/.roo/**",
    "{users}/*/.continue/**",
    "{users}/*/.augment/**",
    "{users}/*/.codeium/**",
    "{users}/*/.qwen/**",
    "{users}/*/.qoder/**",
    "{users}/*/.commandcode/**",
    "{users}/*/.cherrystudio/**",
    "{users}/*/.aider-desk/**",
    "{users}/*/.ssh/**",
]

# cleaner.py 运行时子目录正则（与 AI_PROTECTED_PATTERNS 同步，不写死盘符与用户名）
AI_RUNTIME_REGEXES = [
    re.compile(r"^[a-z]:/users/[^/]+/\.(claude|gemini|antigravity-ide|hermes|openclaw|openclaw-autoclaw|agents|cc-switch|workbuddy|zcode|codex|trae|trae-cn|kiro|roo|continue|augment|codeium|qwen|qoder|commandcode|cherrystudio|aider-desk|ssh)(/|$)"),
    re.compile(r"^[a-z]:/users/[^/]+/\.cache/(codex-runtimes/codex-primary-runtime|claude|opencode|mimocode)(/|$)"),
    re.compile(r"^[a-z]:/users/[^/]+/appdata/local/openai/codex(/|$)"),
    re.compile(r"^[a-z]:/users/[^/]+/\.config/mimocode(/|$)"),
]

# AI 工作区关键文件与目录标记（只读判定，不参与自动删除）
AI_WORKSPACE_FILES = {
    "claude.md", "agents.md", "gemini.md", "skill.md", "memory.md",
    ".cursorrules", ".windsurfrules", ".clinerules", ".mcp.json",
    ".noclean", ".cleanerignore",
}

AI_WORKSPACE_DIRS = {
    ".claude", ".gemini", ".cursor", ".agents", ".codex",
    ".trae", ".kiro", ".roo", ".hermes", ".openclaw",
}

NOCLEAN_MARKERS = (".noclean", ".cleanerignore")

# 在这些缓存名/目录名里，如果属于活跃 AI 工作区或脏仓库，仍需谨慎处理
AI_SENSITIVE_RULES = {
    "py-venv", "electron-dist-old", "pre-update-zip", "state-snapshots",
    "hermes-scratch", "hermes-backups-old", "hermes-snapshots",
    "music-dist-old", "xy-old-apk", "facefix-env", "gfpgan-models",
    "user-temp", "tmp-dir", "py-cache", "pyc-files",
}

# 需要识别并保护/告警的环境变量定制缓存目录
CRITICAL_CACHE_ENV_VARS = (
    "HF_HOME", "HUGGINGFACE_HUB_CACHE", "OLLAMA_MODELS", "TORCH_HOME",
    "UV_CACHE_DIR", "PIP_CACHE_DIR", "NPM_CONFIG_CACHE", "PNPM_HOME",
    "CARGO_HOME", "GOPATH", "GRADLE_USER_HOME",
)

# 监听/监控其 cwd 的 AI 与开发进程名（小写）
_ACTIVE_PROC_NAMES = {
    "python.exe", "pythonw.exe", "node.exe", "bun.exe", "deno.exe",
    "claude.exe", "codex.exe", "gemini.exe", "antigravity.exe",
    "code.exe", "cursor.exe", "windsurf.exe", "trae.exe", "kiro.exe",
    "cloudflared.exe", "ollama.exe", "ollama app.exe",
    "uvicorn.exe", "xiaoyutoolbox.exe", "hermes.exe", "openclaw.exe",
}

_PROC_ROOTS_CACHE: Tuple[float, List[str]] = (0.0, [])


def norm_path(p: str) -> str:
    """统一路径格式为小写正斜杠（无尾斜杠）。"""
    return re.sub(r"[/\\]+", "/", (p or "").strip()).lower().rstrip("/")


def _protected_paths_file() -> str:
    base = os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
        "diskcleaner",
    )
    return os.path.join(base, "protected_paths.json")


def get_protected_paths() -> List[str]:
    """读取用户持久化的保护路径列表。"""
    fp = _protected_paths_file()
    if not os.path.isfile(fp):
        return []
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("paths", []) if isinstance(data, dict) else []
        out: List[str] = []
        seen: Set[str] = set()
        for item in raw:
            s = str(item or "").strip()
            if not s:
                continue
            k = norm_path(s)
            if k and k not in seen:
                seen.add(k)
                out.append(os.path.normpath(s))
        return out
    except Exception:
        return []


def _save_protected_paths(paths: List[str]) -> List[str]:
    fp = _protected_paths_file()
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    cleaned: List[str] = []
    seen: Set[str] = set()
    for item in paths:
        s = str(item or "").strip()
        if not s:
            continue
        normed = os.path.normpath(s)
        k = norm_path(normed)
        if k and k not in seen:
            seen.add(k)
            cleaned.append(normed)
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(
            {"paths": cleaned, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")},
            f,
            ensure_ascii=False,
            indent=2,
        )
    os.replace(tmp, fp)
    return cleaned


def add_protected_path(path: str) -> Tuple[bool, str, List[str]]:
    """新增一条用户保护路径。返回 (ok, message, paths)。"""
    raw = (path or "").strip().strip('"').strip("'")
    if not raw:
        return False, "路径不能为空", get_protected_paths()
    np = norm_path(raw)
    if re.match(r"^[a-z]:$", np):
        return False, "不能直接将整个磁盘根目录加入排除列表", get_protected_paths()
    cur = get_protected_paths()
    if any(norm_path(p) == np for p in cur):
        return True, "该路径已在保护列表中", cur
    cur.append(os.path.normpath(raw))
    updated = _save_protected_paths(cur)
    return True, f"已加入保护区: {os.path.normpath(raw)}", updated


def remove_protected_path(path: str) -> Tuple[bool, str, List[str]]:
    """移除一条用户保护路径。返回 (ok, message, paths)。"""
    np = norm_path(path)
    cur = get_protected_paths()
    nxt = [p for p in cur if norm_path(p) != np]
    if len(nxt) == len(cur):
        return False, "未找到该保护路径", cur
    updated = _save_protected_paths(nxt)
    return True, "已移除保护路径", updated


def is_under_any(path: str, prefixes: List[str]) -> bool:
    """判断 path 是否等于或位于任一规范化前缀子树之下。"""
    np = norm_path(path)
    if not np:
        return False
    for pre in prefixes:
        p = norm_path(pre)
        if p and (np == p or np.startswith(p + "/")):
            return True
    return False


def is_user_protected(path: str, protected_list: Optional[List[str]] = None) -> bool:
    """判断 path 是否命中用户持久化保护路径。"""
    plist = protected_list if protected_list is not None else get_protected_paths()
    return is_under_any(path, plist)


def has_noclean_marker(path: str, cache: Optional[Dict[str, bool]] = None) -> bool:
    """检查 path 自身或任意祖先目录是否存在 .noclean / .cleanerignore 标记文件。"""
    if not path:
        return False
    cur = os.path.abspath(path)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    checked: List[str] = []
    for _ in range(12):
        if not cur:
            break
        k = norm_path(cur)
        if not k or re.match(r"^[a-z]:$", k):
            break
        if cache is not None and k in cache:
            hit = cache[k]
            for ck in checked:
                cache[ck] = hit
            return hit
        checked.append(k)
        for marker in NOCLEAN_MARKERS:
            try:
                if os.path.exists(os.path.join(cur, marker)):
                    if cache is not None:
                        for ck in checked:
                            cache[ck] = True
                    return True
            except OSError:
                pass
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if cache is not None:
        for ck in checked:
            cache[ck] = False
    return False


def is_ai_critical_file(path: str) -> Tuple[bool, str]:
    """检查单个路径是否为 AI 工作区核心文件/标记，绝不允许自动清理。"""
    np = norm_path(path)
    base = os.path.basename(np)
    if base in AI_WORKSPACE_FILES:
        return True, f"AI 工作区核心标记/规范文件 ({base})"
    for seg in AI_WORKSPACE_DIRS:
        if f"/{seg}/" in np or np.endswith(f"/{seg}"):
            return True, f"AI 工具状态目录 ({seg})"
    return False, ""


def detect_ai_workspace(path: str, max_levels: int = 5) -> Optional[Tuple[str, str]]:
    """向上探测归属的 AI 工作区根目录。返回 (标签, 根目录路径) 或 None。"""
    cur = os.path.abspath(path)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    for _ in range(max_levels):
        if not cur:
            break
        k = norm_path(cur)
        if not k or re.match(r"^[a-z]:$", k):
            break
        try:
            for marker in ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".cursorrules", ".mcp.json"):
                if os.path.isfile(os.path.join(cur, marker)):
                    return f"AI 工作区 ({marker})", cur
            for dname in (".claude", ".gemini", ".cursor", ".agents", ".codex", ".hermes", ".openclaw"):
                if os.path.isdir(os.path.join(cur, dname)):
                    return f"AI 工作区 ({dname})", cur
        except OSError:
            pass
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _is_meaningful_proc_root(p: str) -> bool:
    """过滤掉盘根、用户主目录、Windows/System32 等过宽的 cwd，避免误锁全局。"""
    np = norm_path(p)
    if not np or re.match(r"^[a-z]:$", np):
        return False
    parts = np.split("/")
    if len(parts) < 2:
        return False
    # C:/Users/<name> 或 C:/Users 不作为整体保护根
    if parts[1] == "users" and len(parts) <= 3:
        return False
    if parts[1] in ("windows", "program files", "program files (x86)", "programdata"):
        return False
    # AppData/Local/Temp 本身不整根锁定，只锁定具体子目录
    if np.endswith("/appdata/local/temp") or np.endswith("/appdata/local") or np.endswith("/appdata/roaming"):
        return False
    return True


def get_active_process_roots(ttl_sec: float = 10.0) -> List[str]:
    """探测当前正在运行的 AI/开发进程的 cwd 与临时工作目录。"""
    global _PROC_ROOTS_CACHE
    now = time.time()
    if now - _PROC_ROOTS_CACHE[0] < ttl_sec:
        return list(_PROC_ROOTS_CACHE[1])

    roots: List[str] = []
    seen: Set[str] = set()
    if _HAS_PSUTIL:
        try:
            for proc in psutil.process_iter(["name", "cwd"]):
                try:
                    name = (proc.info.get("name") or "").lower()
                    if name not in _ACTIVE_PROC_NAMES:
                        continue
                    cwd = proc.info.get("cwd") or ""
                    if cwd and _is_meaningful_proc_root(cwd) and os.path.isdir(cwd):
                        k = norm_path(cwd)
                        if k not in seen:
                            seen.add(k)
                            roots.append(os.path.normpath(cwd))
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    pass
        except Exception:
            pass

    _PROC_ROOTS_CACHE = (now, roots)
    return list(roots)


def get_env_critical_caches() -> Dict[str, str]:
    """返回环境变量显式配置的外部关键缓存路径映射 {norm_path: env_var}。"""
    out: Dict[str, str] = {}
    for var in CRITICAL_CACHE_ENV_VARS:
        val = (os.environ.get(var) or "").strip()
        if val:
            np = norm_path(val)
            if np and len(np) > 3:
                out[np] = var
    return out


def find_git_root(path: str, max_levels: int = 5) -> Optional[str]:
    """向上查找最近的 .git 所在仓库根目录。"""
    cur = os.path.abspath(path)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    for _ in range(max_levels):
        if not cur:
            break
        k = norm_path(cur)
        if not k or re.match(r"^[a-z]:$", k):
            break
        try:
            if os.path.exists(os.path.join(cur, ".git")):
                return cur
        except OSError:
            pass
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def check_git_dirty(repo_root: str, cache: Optional[Dict[str, bool]] = None) -> bool:
    """检查 Git 仓库是否存在未提交修改或未跟踪文件（短超时防卡死）。"""
    if not repo_root:
        return False
    k = norm_path(repo_root)
    if cache is not None and k in cache:
        return cache[k]
    dirty = False
    try:
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(
            ["git", "-C", repo_root, "status", "--porcelain", "--untracked-files=normal"],
            capture_output=True,
            text=True,
            timeout=1.5,
            encoding="utf-8",
            errors="replace",
            **kwargs,
        )
        if res.returncode == 0 and bool(res.stdout.strip()):
            dirty = True
    except Exception:
        dirty = False
    if cache is not None:
        cache[k] = dirty
    return dirty


class ProtectionContext:
    """单次扫描分析或清理周期内复用的保护上下文（带缓存，避免重复 IO）。"""

    def __init__(self, include_processes: bool = True):
        self.user_paths: List[str] = get_protected_paths()
        self.active_roots: List[str] = get_active_process_roots() if include_processes else []
        self.env_caches: Dict[str, str] = get_env_critical_caches()
        self._noclean_cache: Dict[str, bool] = {}
        self._git_dirty_cache: Dict[str, bool] = {}

    def is_hard_excluded(self, path: str) -> Tuple[bool, str]:
        """用户白名单、.noclean 标记、AI 核心文件：扫描与清理阶段一律无条件跳过。"""
        if is_under_any(path, self.user_paths):
            return True, "命中用户保护白名单"
        if has_noclean_marker(path, self._noclean_cache):
            return True, "目录下存在 .noclean/.cleanerignore 保护标记"
        is_ai_file, reason = is_ai_critical_file(path)
        if is_ai_file:
            return True, reason
        return False, ""

    def is_active_runtime_path(self, path: str) -> bool:
        """是否落在运行中 AI/开发进程的工作目录树内。"""
        return is_under_any(path, self.active_roots)

    def inspect_context(self, path: str) -> dict:
        """返回路径的 AI 工作区、活跃进程、Git 脏状态与环境变量缓存上下文。"""
        ai_ws = detect_ai_workspace(path)
        git_root = find_git_root(path)
        git_dirty = check_git_dirty(git_root, self._git_dirty_cache) if git_root else False
        active_proc = self.is_active_runtime_path(path)
        env_var = ""
        np = norm_path(path)
        for ep, ev in self.env_caches.items():
            if np == ep or np.startswith(ep + "/") or ep.startswith(np + "/"):
                env_var = ev
                break
        return {
            "ai_workspace": ai_ws,
            "git_root": git_root,
            "git_dirty": git_dirty,
            "active_proc": active_proc,
            "env_var": env_var,
        }
