# -*- coding: utf-8 -*-
"""多 Agent 实时监控只读后端（Codex · AGY CLI · Claude Code 子代理）。

纯标准库实现，供 stats_server.py 提供 GET /api/agent-monitor/state：
- Codex: ~/.codex/state_*.sqlite + ~/.codex/sessions/.../rollout-*.jsonl + codex-worker-dispatches.json + 周额度
- AGY CLI: ~/.gemini/antigravity-cli/conversation_summaries.db + brain/<cid>/.../transcript.jsonl + live stream-json
- Claude Code 子代理: ~/.claude/projects/*/*/subagents/agent-*.jsonl + .meta.json
- 活跃账号摘要: 从 codex_switcher / antigravity_switcher 读取非敏感展示字段（15s TTL）
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import threading
import time
import urllib.parse
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timedelta, timezone


BASE_DIR = pathlib.Path(__file__).resolve().parent

_CACHE_LOCK = threading.Lock()
_PARSE_CACHE: OrderedDict[tuple[str, str], tuple[tuple[int, int], object]] = OrderedDict()
_PARSE_CACHE_MAX = 128

_ACCOUNT_LOCK = threading.Lock()
_ACCOUNT_CACHE: dict[str, object] = {"ts": 0.0, "data": None}
_ACCOUNT_TTL = 15.0


def _get_codex_home() -> pathlib.Path:
    env = os.environ.get("CODEX_HOME")
    return pathlib.Path(os.path.abspath(os.path.expanduser(env or "~/.codex")))


def _get_agy_home() -> pathlib.Path:
    env = os.environ.get("AGY_CLI_HOME")
    return pathlib.Path(os.path.abspath(os.path.expanduser(env or "~/.gemini/antigravity-cli")))


def _get_claude_home() -> pathlib.Path:
    env = os.environ.get("CLAUDE_HOME")
    return pathlib.Path(os.path.abspath(os.path.expanduser(env or "~/.claude")))


def _get_monitor_data_dir() -> pathlib.Path:
    env = os.environ.get("AGENT_MONITOR_HOME")
    if env:
        return pathlib.Path(os.path.abspath(os.path.expanduser(env)))
    return BASE_DIR / "runtime" / "agent_monitor"


def _cached_parse(kind: str, path: pathlib.Path, parser_fn, *extra_args):
    try:
        st = path.stat()
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    key = (kind, str(path))
    with _CACHE_LOCK:
        hit = _PARSE_CACHE.get(key)
        if hit and hit[0] == sig:
            _PARSE_CACHE.move_to_end(key)
            return hit[1]
    parsed = parser_fn(path, *extra_args)
    if parsed is not None:
        with _CACHE_LOCK:
            _PARSE_CACHE[key] = (sig, parsed)
            _PARSE_CACHE.move_to_end(key)
            while len(_PARSE_CACHE) > _PARSE_CACHE_MAX:
                _PARSE_CACHE.popitem(last=False)
    return parsed


def clean_path(p) -> str:
    if not p:
        return ""
    s = str(p)
    if s.startswith("\\\\?\\"):
        s = s[4:]
    return s


def path_key(p) -> str:
    value = os.path.normpath(clean_path(p)) if p else ""
    return value.lower() if os.name == "nt" else value


def parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            if value > 1e12:
                value /= 1000.0
            return datetime.fromtimestamp(value, tz=timezone.utc)
        s = str(value).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)
        if " " in s and "T" not in s:
            s = s.replace(" ", "T", 1)
        return datetime.fromisoformat(s)
    except Exception:
        return None


def fmt_ts(value) -> str:
    dt = parse_dt(value)
    if not dt:
        return "-"
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def to_epoch_ms(value) -> int | None:
    dt = parse_dt(value)
    return int(dt.timestamp() * 1000) if dt else None


def normalize_project_and_worktree(cwd: str) -> tuple[str, str, str]:
    """将 `<repo>/.claude/worktrees/<wt>` 等归并到主仓库名与统一正斜杠 group_cwd。"""
    cleaned = clean_path(cwd)
    if not cleaned:
        return "unknown", "", ""
    norm = cleaned.replace("\\", "/").rstrip("/")
    m = re.match(r"^(.*?)/(?:\.claude/worktrees|\.worktrees|worktrees)/([^/]+)$", norm, re.IGNORECASE)
    if m:
        repo_root = m.group(1)
        wt_name = m.group(2)
        proj = pathlib.PurePosixPath(repo_root).name or pathlib.Path(cleaned).name or "unknown"
        return proj, wt_name, repo_root
    return pathlib.Path(cleaned).name or "unknown", "", norm


def make_unified_diff(old_text: str, new_text: str, rel_label: str = "file", max_chars: int = 8000) -> str:
    diff_lines = list(
        difflib.unified_diff(
            (old_text or "").splitlines(),
            (new_text or "").splitlines(),
            fromfile=f"a/{rel_label}",
            tofile=f"b/{rel_label}",
            n=2,
            lineterm="",
        )
    )
    if not diff_lines:
        return ""
    text = "\n".join(diff_lines)
    return text[:max_chars] + "\n... (truncated)" if len(text) > max_chars else text


def make_added_diff(content: str, max_lines: int = 160, max_chars: int = 8000) -> str:
    raw_lines = (content or "").splitlines()
    text = "\n".join("+" + ln for ln in raw_lines[:max_lines])
    if len(raw_lines) > max_lines:
        text += f"\n... (+{len(raw_lines) - max_lines} more lines)"
    return text[:max_chars] + "\n... (truncated)" if len(text) > max_chars else text


def _record_file(files: list[dict], path: str, kind: str) -> None:
    existing = next((x for x in files if path_key(x["path"]) == path_key(path)), None)
    if existing is None:
        files.append({"path": path, "kind": kind})
    elif kind == "delete":
        existing["kind"] = "delete"
    elif existing["kind"] != "add":
        existing["kind"] = kind


def _unwrap_json_str(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        return str(value)
    s = value.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded
        except Exception:
            pass
    return value


def _decode_file_uri(uri: str) -> str:
    if not uri:
        return ""
    if uri.startswith("file:///"):
        raw = urllib.parse.unquote(uri[8:])
        return raw.replace("/", "\\") if os.name == "nt" else "/" + raw
    if uri.startswith("file://"):
        return urllib.parse.unquote(uri[7:])
    return uri


def _ro_sqlite_connect(db_path: pathlib.Path) -> sqlite3.Connection:
    uri = db_path.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    return sqlite3.connect(f"{uri}?mode=ro", uri=True)


def _strip_discipline_footer(text: str) -> str:
    marker = "[EXECUTION DISCIPLINE]"
    idx = text.find(marker)
    return text[:idx].strip() if idx != -1 else text.strip()


def _load_json_list(path: pathlib.Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Codex CLI 解析
# ---------------------------------------------------------------------------

def _read_codex_header(path: pathlib.Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            line = f.readline()
        if not line:
            return None
        obj = json.loads(line)
        if obj.get("type") != "session_meta":
            return None
        pl = obj.get("payload") or {}
        return {
            "session_id": pl.get("id") or pl.get("session_id") or "",
            "source": pl.get("source") or "",
            "cwd": clean_path(pl.get("cwd") or ""),
            "created_at": obj.get("timestamp"),
        }
    except Exception:
        return None


def _format_codex_cmd(item: dict) -> str:
    parsed = item.get("parsed_cmd")
    if isinstance(parsed, list) and parsed:
        parts = [p.get("cmd", "") for p in parsed if isinstance(p, dict) and p.get("cmd")]
        if parts:
            return " && ".join(parts)
    cmd = item.get("command")
    if isinstance(cmd, list):
        if len(cmd) >= 3 and cmd[1] in ("-Command", "-c"):
            return str(cmd[2])
        return " ".join(str(x) for x in cmd)
    return str(cmd or "")


def _parse_codex_rollout_uncached(path: pathlib.Path) -> list[dict]:
    if not path.is_file():
        return []
    turns: list[dict] = []
    current: dict | None = None
    last_model = ""
    last_effort = ""
    last_cwd = ""

    def ensure_turn(turn_id, ts):
        nonlocal current
        if current is None or (turn_id and current.get("turn_id") != turn_id):
            current = {
                "turn_id": turn_id or f"turn-{len(turns) + 1}",
                "started_at": ts,
                "ended_at": None,
                "status": "running",
                "model": last_model,
                "dispatcher_model": "",
                "effort": last_effort,
                "cwd": last_cwd,
                "prompt": "",
                "final_message": "",
                "events": [],
                "files": [],
                "cmd_count": 0,
                "tokens": None,
            }
            turns.append(current)
        return current

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    for raw in lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        t = obj.get("type")
        ts = obj.get("timestamp")
        pl = obj.get("payload") or {}

        if t == "turn_context":
            last_model = pl.get("model") or last_model
            last_effort = pl.get("effort") or last_effort
            last_cwd = clean_path(pl.get("cwd") or last_cwd)
            tr = ensure_turn(pl.get("turn_id"), ts)
            tr["model"] = last_model
            tr["effort"] = last_effort
            tr["cwd"] = last_cwd

        elif t == "event_msg":
            sub = pl.get("type")
            if sub == "task_started":
                tid = (pl.get("turn_attribution") or {}).get("turn_id") or pl.get("turn_id")
                tr = ensure_turn(tid, ts)
                tr["started_at"] = ts
            elif sub == "thread_settings_applied":
                ts_obj = pl.get("thread_settings") or {}
                last_model = ts_obj.get("model") or last_model
                if current:
                    current["model"] = last_model
            elif sub == "item_completed":
                tr = ensure_turn(pl.get("turn_id"), ts)
                item = pl.get("item") or {}
                itype = item.get("type")
                if itype == "UserMessage":
                    texts = [c.get("text", "") for c in (item.get("content") or []) if isinstance(c, dict)]
                    full = "\n".join(x for x in texts if x).strip()
                    if full and not tr["prompt"]:
                        tr["prompt"] = _strip_discipline_footer(full)
                elif itype == "AgentMessage":
                    texts = [c.get("text", "") or c.get("Text", "") for c in (item.get("content") or []) if isinstance(c, dict)]
                    msg = "\n".join(x for x in texts if x).strip()
                    if msg:
                        if item.get("phase") == "commentary":
                            tr["events"].append({"kind": "commentary", "ts": fmt_ts(ts), "text": msg})
                        else:
                            tr["final_message"] = msg
                elif itype == "CommandExecution":
                    cmd_str = _format_codex_cmd(item)
                    dur_obj = item.get("duration") or {}
                    dur_s = None
                    if isinstance(dur_obj, dict) and "secs" in dur_obj:
                        dur_s = round(dur_obj.get("secs", 0) + dur_obj.get("nanos", 0) / 1e9, 2)
                    out = str(item.get("aggregated_output") or "")
                    if len(out) > 4000:
                        out = out[:4000] + "\n... (truncated)"
                    tr["cmd_count"] += 1
                    tr["events"].append({
                        "kind": "command",
                        "ts": fmt_ts(ts),
                        "cmd": cmd_str,
                        "exit_code": item.get("exit_code"),
                        "duration_s": dur_s,
                        "output": out,
                    })
                elif itype == "FileChange":
                    changes = item.get("changes") or {}
                    file_items = []
                    for fpath, meta in changes.items():
                        cpath = clean_path(fpath)
                        kind = meta.get("type", "edit") if isinstance(meta, dict) else "edit"
                        diff = ""
                        if isinstance(meta, dict):
                            if meta.get("unified_diff"):
                                diff = str(meta["unified_diff"])
                            elif meta.get("content"):
                                diff = make_added_diff(str(meta["content"]), max_lines=180, max_chars=10000)
                        if len(diff) > 10000:
                            diff = diff[:10000] + "\n... (truncated)"
                        file_items.append({"path": cpath, "kind": kind, "diff": diff})
                        _record_file(tr["files"], cpath, kind)
                    if file_items:
                        tr["events"].append({"kind": "file_change", "ts": fmt_ts(ts), "changes": file_items})
            elif sub == "token_count":
                info = pl.get("info") or {}
                usage = info.get("last_token_usage") or info.get("total_token_usage") or {}
                if current and usage:
                    inp = usage.get("input_tokens", 0) or 0
                    cached = usage.get("cached_input_tokens", 0) or 0
                    out = usage.get("output_tokens", 0) or 0
                    reas = usage.get("reasoning_output_tokens", 0) or 0
                    tot = usage.get("total_tokens", inp + out) or 0
                    current["tokens"] = {
                        "input": inp,
                        "cached": cached,
                        "output": out,
                        "reasoning": reas,
                        "total": tot,
                    }
            elif sub in ("task_complete", "turn_aborted"):
                tid = (pl.get("turn_attribution") or {}).get("turn_id") or pl.get("turn_id")
                tr = ensure_turn(tid, ts)
                tr["ended_at"] = ts
                if sub == "turn_aborted" or pl.get("status") == "aborted":
                    tr["status"] = "aborted"
                elif tr["status"] != "aborted":
                    if pl.get("error") or pl.get("status") in ("error", "failed"):
                        tr["status"] = "failed"
                    elif tr["status"] == "running":
                        tr["status"] = "completed"
                if pl.get("last_agent_message"):
                    tr["final_message"] = pl["last_agent_message"]

    for tr in turns:
        s_dt = parse_dt(tr["started_at"])
        e_dt = parse_dt(tr["ended_at"])
        tr["duration_s"] = round((e_dt - s_dt).total_seconds(), 1) if (s_dt and e_dt) else None
        tr["started_ms"] = to_epoch_ms(tr["started_at"])
        tr["started_fmt"] = fmt_ts(tr["started_at"])
        tr["ended_fmt"] = fmt_ts(tr["ended_at"])
    return turns


def _parse_codex_rollout(path_str: str) -> list[dict]:
    if not path_str:
        return []
    res = _cached_parse("codex", pathlib.Path(path_str), _parse_codex_rollout_uncached)
    return [dict(t) for t in res] if isinstance(res, list) else []


def _latest_state_db(codex_home: pathlib.Path) -> pathlib.Path:
    return max(codex_home.glob("state_*.sqlite"), key=lambda p: p.stat().st_mtime, default=codex_home / "state_missing.sqlite")


def _list_recent_codex_rollouts(sessions_dir: pathlib.Path, days: int = 3) -> list[pathlib.Path]:
    if not sessions_dir.is_dir():
        return []
    import codex_rollout_index
    cutoff = time.time() - days * 86400
    entries = codex_rollout_index.list_rollout_entries(str(sessions_dir), include_archived=False, ttl=5.0)
    recent = [pathlib.Path(p) for p, mtime, _sz in entries if mtime >= cutoff]
    if recent:
        return recent
    return [pathlib.Path(p) for p, _mtime, _sz in entries]


def _collect_codex_sessions(limit: int, monitor_dispatches: list[dict]) -> tuple[list[dict], dict | None]:
    codex_home = _get_codex_home()
    state_db = _latest_state_db(codex_home)
    sessions_dir = codex_home / "sessions"
    legacy_log = codex_home / "codex-worker-dispatches.json"

    legacy_dispatches = [d for d in _load_json_list(legacy_log) if d.get("direction", "ag_to_codex") == "ag_to_codex"]
    codex_mon_dispatches = [d for d in monitor_dispatches if d.get("worker") == "codex"]
    dispatches = legacy_dispatches + codex_mon_dispatches

    target_sids = {d["session_id"] for d in dispatches if d.get("session_id")}
    by_sid_raw: dict[str, dict] = {}

    if state_db.is_file():
        try:
            with closing(_ro_sqlite_connect(state_db)) as con:
                q_base = "SELECT id, rollout_path, cwd, created_at, updated_at, model, reasoning_effort, tokens_used FROM threads WHERE source = 'exec'"
                rows = con.execute(q_base + " ORDER BY updated_at DESC LIMIT ?", (limit + 5,)).fetchall()
                if target_sids:
                    ph = ",".join("?" for _ in target_sids)
                    rows += con.execute(q_base + f" AND id IN ({ph})", tuple(target_sids)).fetchall()
            for r in rows:
                rp = clean_path(r[1])
                mtime = pathlib.Path(rp).stat().st_mtime if rp and pathlib.Path(rp).is_file() else (r[4] or 0)
                by_sid_raw[r[0]] = {
                    "session_id": r[0],
                    "rollout_path": rp,
                    "cwd": clean_path(r[2]),
                    "created_at": r[3],
                    "updated_at": mtime,
                    "model": r[5] or "",
                    "effort": r[6] or "",
                    "tokens_used": r[7] or 0,
                }
        except sqlite3.OperationalError:
            pass

    scan_paths = _list_recent_codex_rollouts(sessions_dir, days=3) if state_db.is_file() else list(sessions_dir.glob("*/*/*/rollout-*.jsonl"))
    for fp in scan_paths:
        try:
            st = fp.stat()
        except OSError:
            continue
        hdr = _read_codex_header(fp)
        if not hdr or hdr.get("source") != "exec" or not hdr.get("session_id"):
            continue
        sid = hdr["session_id"]
        if sid in by_sid_raw:
            by_sid_raw[sid]["updated_at"] = max(by_sid_raw[sid]["updated_at"], st.st_mtime)
            if not by_sid_raw[sid]["rollout_path"]:
                by_sid_raw[sid]["rollout_path"] = str(fp)
        else:
            by_sid_raw[sid] = {
                "session_id": sid,
                "rollout_path": str(fp),
                "cwd": hdr["cwd"],
                "created_at": hdr["created_at"],
                "updated_at": st.st_mtime,
                "model": "",
                "effort": "",
                "tokens_used": 0,
            }

    threads = sorted(by_sid_raw.values(), key=lambda x: float(x.get("updated_at") or 0), reverse=True)[:limit]
    sessions: list[dict] = []
    by_sid: dict[str, dict] = {}
    for th in threads:
        turns = _parse_codex_rollout(th["rollout_path"])
        if not turns:
            continue
        model = th["model"] or next((t["model"] for t in reversed(turns) if t["model"]), "unknown")
        effort = th["effort"] or next((t["effort"] for t in reversed(turns) if t["effort"]), "")
        project, worktree, group_cwd = normalize_project_and_worktree(th["cwd"])
        item = {
            "session_id": th["session_id"],
            "dispatch_ids": [],
            "direction": "claude_to_codex",
            "worker": "codex",
            "dispatcher": "claude",
            "title": "",
            "worktree": worktree,
            "report_path": "",
            "cwd": th["cwd"],
            "group_cwd": group_cwd,
            "project": project,
            "model": model,
            "effort": effort,
            "updated_fmt": fmt_ts(th["updated_at"]),
            "updated_ms": to_epoch_ms(th["updated_at"]),
            "tokens_used": th["tokens_used"],
            "status": turns[-1]["status"],
            "turns": turns,
        }
        sessions.append(item)
        by_sid[th["session_id"]] = item

    # Attach dispatch metadata
    matched_turns = set()
    dispatches.sort(key=lambda d: to_epoch_ms(d.get("started_at")) or 0, reverse=True)
    for d in dispatches:
        status = d.get("status")
        try:
            if int(d.get("exit_code") or 0) != 0:
                status = "failed"
        except (TypeError, ValueError):
            pass
        sid = d.get("session_id") or ""
        d_ms = to_epoch_ms(d.get("started_at")) or 0
        session = by_sid.get(sid)
        if session:
            rollout_turns = session["turns"]
            candidates = [
                t for t in rollout_turns
                if (not d_ms or (t["started_ms"] is not None and -5000 <= t["started_ms"] - d_ms < 120_000))
                and (sid, t["turn_id"]) not in matched_turns
            ]
            turn = min(candidates, key=lambda t: abs((t["started_ms"] or 0) - d_ms), default=None) if candidates else None
            if turn is not None:
                matched_turns.add((sid, turn["turn_id"]))
                did = d.get("dispatch_id") or ""
                turn["dispatch_id"] = did
                turn["dispatcher_model"] = d.get("dispatcher_model") or ""
                if d.get("task_name") and not session.get("title"):
                    session["title"] = d["task_name"]
                if d.get("report_path") and not session.get("report_path"):
                    session["report_path"] = d["report_path"]
                if d.get("direction") == "ag_to_codex":
                    session["direction"] = "ag_to_codex"
                    session["dispatcher"] = "antigravity"
                elif d.get("dispatcher"):
                    session["dispatcher"] = d["dispatcher"]
                if did and did not in session["dispatch_ids"]:
                    session["dispatch_ids"].append(did)
                if status == "failed" and turn["status"] != "aborted":
                    turn["status"] = "failed"
                session["status"] = rollout_turns[-1]["status"]
                continue

        if status in ("running", "failed"):
            cwd = clean_path(d.get("target_root", ""))
            project, worktree, group_cwd = normalize_project_and_worktree(cwd)
            did = d.get("dispatch_id") or ""
            turn = {
                "turn_id": "pending-" + did if did else "pending",
                "dispatch_id": did,
                "started_ms": d_ms,
                "started_fmt": fmt_ts(d.get("started_at")),
                "ended_fmt": "-",
                "duration_s": None,
                "status": status,
                "model": d.get("model") or "config default",
                "dispatcher_model": d.get("dispatcher_model") or "",
                "effort": d.get("effort") or "medium",
                "cwd": cwd,
                "prompt": _strip_discipline_footer(d.get("prompt_preview") or ""),
                "final_message": "",
                "events": [{"kind": "commentary", "ts": fmt_ts(d.get("started_at")), "text": "任务已派发，等待 Codex 启动并写入事件流..."}] if status == "running" else [],
                "files": [],
                "cmd_count": 0,
                "tokens": None,
            }
            sessions.insert(0, {
                "session_id": sid or did or "pending",
                "dispatch_ids": [did] if did else [],
                "direction": d.get("direction") or "claude_to_codex",
                "worker": "codex",
                "dispatcher": d.get("dispatcher") or ("antigravity" if d.get("direction") == "ag_to_codex" else "claude"),
                "title": d.get("task_name") or "",
                "worktree": worktree,
                "report_path": d.get("report_path") or "",
                "cwd": cwd,
                "group_cwd": group_cwd,
                "project": project,
                "model": turn["model"],
                "effort": turn["effort"],
                "updated_fmt": turn["started_fmt"],
                "updated_ms": d_ms,
                "tokens_used": 0,
                "status": status,
                "turns": [turn],
            })

    quota = extract_codex_quota(sessions_dir)
    return sessions, quota


def extract_codex_quota(sessions_dir: pathlib.Path) -> dict | None:
    if not sessions_dir.is_dir():
        return None
    rollouts: list[tuple[float, pathlib.Path]] = []
    for fp in _list_recent_codex_rollouts(sessions_dir, days=4):
        try:
            rollouts.append((fp.stat().st_mtime, fp))
        except OSError:
            continue
    rollouts.sort(key=lambda x: x[0], reverse=True)

    for _mtime, fp in rollouts[:5]:
        try:
            size = fp.stat().st_size
            with fp.open("rb") as f:
                if size > 65536:
                    f.seek(size - 65536)
                chunk = f.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for raw in reversed(chunk.splitlines()):
            if "rate_limits" not in raw:
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            rl = (obj.get("payload") or {}).get("rate_limits")
            if not isinstance(rl, dict):
                continue
            sec = rl.get("secondary") or {}
            pri = rl.get("primary") or {}
            if "used_percent" in sec or "used_percent" in pri:
                return {
                    "limit_id": rl.get("limit_id") or "codex",
                    "secondary_used_percent": sec.get("used_percent"),
                    "primary_used_percent": pri.get("used_percent"),
                    "updated_fmt": fmt_ts(obj.get("timestamp")),
                }
    return None


# ---------------------------------------------------------------------------
# AGY CLI 解析
# ---------------------------------------------------------------------------

def _strip_user_request_tags(text: str) -> str:
    s = (text or "").strip()
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", s, re.DOTALL)
    return m.group(1).strip() if m else s


def _parse_agy_command_result(content: str) -> tuple[int | None, str]:
    if not content:
        return None, ""
    exit_code = None
    m = re.search(r"Command exited with code (-?\d+)\.", content)
    if m:
        try:
            exit_code = int(m.group(1))
        except ValueError:
            exit_code = None
    marker = "Command output:\n"
    idx = content.find(marker)
    if idx != -1:
        out = content[idx + len(marker):]
    else:
        out = "\n".join(ln for ln in content.splitlines() if not ln.startswith(("Created At:", "Completed At:"))).strip()
    if len(out) > 4000:
        out = out[:4000] + "\n... (truncated)"
    return exit_code, out


def _parse_agy_transcript_uncached(path: pathlib.Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    records = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            records.append(json.loads(raw))
        except Exception:
            continue
    if not records:
        return []

    turns: list[dict] = []
    current: dict | None = None
    pending_cmd_events: list[dict | None] = []
    last_ts = None

    def start_turn(turn_idx: int, ts, prompt_text: str) -> dict:
        nonlocal current, pending_cmd_events
        pending_cmd_events = []
        current = {
            "turn_id": f"turn-{turn_idx}",
            "started_at": ts,
            "ended_at": None,
            "status": "completed",
            "model": "",
            "dispatcher_model": "",
            "effort": "",
            "cwd": "",
            "prompt": prompt_text,
            "final_message": "",
            "events": [],
            "files": [],
            "cmd_count": 0,
            "tokens": None,
        }
        turns.append(current)
        return current

    for rec in records:
        rtype = rec.get("type")
        ts = rec.get("created_at")
        if ts:
            last_ts = ts

        if rtype == "USER_INPUT":
            prompt_text = _strip_user_request_tags(str(rec.get("content") or ""))
            tr = start_turn(len(turns) + 1, ts, prompt_text)
            m_mod = re.search(r"\b(gemini-[a-z0-9.\-]+|claude-[a-z0-9.\-]+|gpt-[a-z0-9.\-]+)\b", prompt_text, re.IGNORECASE)
            if m_mod:
                tr["model"] = m_mod.group(1)
            continue

        if current is None:
            current = start_turn(1, ts, "")

        if rtype == "PLANNER_RESPONSE":
            inp = int(rec.get("input_tokens") or 0)
            cached = int(rec.get("cache_read_tokens") or 0)
            out = int(rec.get("output_tokens") or 0)
            total_in = inp + cached
            if total_in or out:
                current["tokens"] = {
                    "input": total_in,
                    "cached": cached,
                    "output": out,
                    "reasoning": 0,
                    "total": total_in + out,
                }
            thinking = str(rec.get("thinking") or "").strip()
            content_text = str(rec.get("content") or "").strip()
            tool_calls = rec.get("tool_calls") or []

            if content_text:
                if tool_calls:
                    current["events"].append({"kind": "commentary", "ts": fmt_ts(ts), "text": content_text[:1200]})
                else:
                    current["final_message"] = content_text
                    current["ended_at"] = ts
            elif thinking and not tool_calls:
                current["events"].append({"kind": "commentary", "ts": fmt_ts(ts), "text": thinking[:600]})

            pending_cmd_events = []
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                tname = str(tc.get("name") or "")
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                if tname == "run_command":
                    cmd_str = _unwrap_json_str(args.get("CommandLine") or args.get("command") or "")
                    ev = {
                        "kind": "command",
                        "ts": fmt_ts(ts),
                        "cmd": cmd_str or _unwrap_json_str(args.get("toolSummary") or "run_command"),
                        "exit_code": None,
                        "duration_s": None,
                        "output": "",
                    }
                    current["cmd_count"] += 1
                    current["events"].append(ev)
                    pending_cmd_events.append(ev)
                elif tname in ("edit_file", "replace_file_content", "multi_replace_file_content"):
                    fpath = clean_path(_unwrap_json_str(args.get("Path") or args.get("TargetFile") or ""))
                    if fpath:
                        target = _unwrap_json_str(args.get("Target") or args.get("TargetContent") or "")
                        repl = _unwrap_json_str(args.get("Replacement") or args.get("ReplacementContent") or "")
                        diff = make_unified_diff(target, repl, pathlib.Path(fpath).name) if (target or repl) else ""
                        _record_file(current["files"], fpath, "update")
                        current["events"].append({"kind": "file_change", "ts": fmt_ts(ts), "changes": [{"path": fpath, "kind": "update", "diff": diff}]})
                elif tname in ("write_file", "write_to_file"):
                    fpath = clean_path(_unwrap_json_str(args.get("Path") or args.get("TargetFile") or ""))
                    if fpath:
                        body = _unwrap_json_str(args.get("Content") or args.get("CodeContent") or "")
                        kind = "update" if str(args.get("Overwrite", "")).lower() == "true" else "add"
                        diff = make_added_diff(body) if body else ""
                        _record_file(current["files"], fpath, kind)
                        current["events"].append({"kind": "file_change", "ts": fmt_ts(ts), "changes": [{"path": fpath, "kind": kind, "diff": diff}]})
                else:
                    pending_cmd_events.append(None)

        elif rtype == "GENERIC":
            if pending_cmd_events:
                ev = pending_cmd_events.pop(0)
                if ev is not None:
                    exit_code, out = _parse_agy_command_result(str(rec.get("content") or ""))
                    ev["exit_code"] = exit_code if exit_code is not None else (0 if rec.get("status") == "DONE" else None)
                    ev["output"] = out

        elif rtype == "ERROR_MESSAGE":
            err = str(rec.get("error") or rec.get("content") or "").strip()
            if err:
                current["events"].append({"kind": "commentary", "ts": fmt_ts(ts), "text": f"[AGY Error] {err[:600]}"})

    for tr in turns:
        if not tr["ended_at"] and last_ts:
            tr["ended_at"] = last_ts
        s_dt = parse_dt(tr["started_at"])
        e_dt = parse_dt(tr["ended_at"])
        tr["duration_s"] = round((e_dt - s_dt).total_seconds(), 1) if (s_dt and e_dt) else None
        tr["started_ms"] = to_epoch_ms(tr["started_at"])
        tr["started_fmt"] = fmt_ts(tr["started_at"])
        tr["ended_fmt"] = fmt_ts(tr["ended_at"])
    return turns


def parse_agy_stream_json(path: pathlib.Path, dispatch: dict) -> dict | None:
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    cid = dispatch.get("session_id") or ""
    cwd = clean_path(dispatch.get("target_root") or "")
    model = dispatch.get("model") or "agy-cli"
    effort = dispatch.get("effort") or ""
    started_at = dispatch.get("started_at")
    started_ms = to_epoch_ms(started_at)
    status = dispatch.get("status") or "running"
    final_message = ""
    duration_s = None
    tokens = None
    events: list[dict] = []
    files: list[dict] = []
    cmd_count = 0
    step_events: dict[int, dict] = {}

    for raw in lines:
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        ev_type = obj.get("event")
        if ev_type == "init":
            cid = obj.get("conversation_id") or cid
            init = obj.get("init") or {}
            model = init.get("model") or model
            cwd = clean_path(init.get("cwd") or cwd)
        elif ev_type == "step_update":
            su = obj.get("step_update") or {}
            cid = su.get("conversation_id") or cid
            sidx = su.get("step_index")
            stype = su.get("step_type")
            state = su.get("state")
            usage = su.get("usage")
            if isinstance(usage, dict) and (usage.get("total_tokens") or usage.get("input_tokens")):
                inp = int(usage.get("input_tokens") or 0)
                cached = int(usage.get("cache_read_tokens") or 0)
                out = int(usage.get("output_tokens") or 0)
                tot = int(usage.get("total_tokens") or (inp + out))
                tokens = {
                    "input": max(inp, cached),
                    "cached": cached,
                    "output": out,
                    "reasoning": int(usage.get("thinking_tokens") or 0),
                    "total": tot,
                }
            if stype == "tool":
                tname = su.get("tool_name") or ""
                tinfo = su.get("tool_info") or {}
                params = tinfo.get("parameters") or {}
                err = tinfo.get("error")
                dur = su.get("duration_seconds")
                if tname == "run_command":
                    ev = step_events.get(sidx)
                    if ev is None:
                        ev = {
                            "kind": "command",
                            "ts": fmt_ts(started_at),
                            "cmd": str(params.get("CommandLine") or params.get("command") or "run_command"),
                            "exit_code": None,
                            "duration_s": None,
                            "output": "",
                        }
                        cmd_count += 1
                        events.append(ev)
                        if sidx is not None:
                            step_events[sidx] = ev
                    if dur is not None:
                        ev["duration_s"] = round(float(dur), 2)
                    if state == "DONE":
                        ev["exit_code"] = 0
                    elif state == "ERROR":
                        ev["exit_code"] = 1
                        if isinstance(err, dict):
                            ev["output"] = str(err.get("message") or err.get("type") or "Tool error")[:2000]
                elif tname in ("edit_file", "write_file", "replace_file_content", "write_to_file") and sidx not in step_events:
                    fpath = clean_path(params.get("Path") or params.get("TargetFile") or "")
                    if fpath:
                        if tname in ("edit_file", "replace_file_content"):
                            diff = make_unified_diff(
                                str(params.get("Target") or params.get("TargetContent") or ""),
                                str(params.get("Replacement") or params.get("ReplacementContent") or ""),
                                pathlib.Path(fpath).name,
                            )
                            kind = "update"
                        else:
                            diff = make_added_diff(str(params.get("Content") or params.get("CodeContent") or ""))
                            kind = "update" if params.get("Overwrite") else "add"
                        _record_file(files, fpath, kind)
                        ev = {"kind": "file_change", "ts": fmt_ts(started_at), "changes": [{"path": fpath, "kind": kind, "diff": diff}]}
                        events.append(ev)
                        if sidx is not None:
                            step_events[sidx] = ev
        elif ev_type == "result":
            res = obj.get("result") or {}
            cid = res.get("conversation_id") or cid
            final_message = str(res.get("response") or "")
            if res.get("duration_seconds") is not None:
                duration_s = round(float(res["duration_seconds"]), 1)
            usage = res.get("usage")
            if isinstance(usage, dict) and (usage.get("total_tokens") or usage.get("input_tokens")):
                inp = int(usage.get("input_tokens") or 0)
                cached = int(usage.get("cache_read_tokens") or 0)
                out = int(usage.get("output_tokens") or 0)
                tokens = {
                    "input": max(inp, cached),
                    "cached": cached,
                    "output": out,
                    "reasoning": int(usage.get("thinking_tokens") or 0),
                    "total": int(usage.get("total_tokens") or (inp + out)),
                }
            rstat = str(res.get("status") or "").upper()
            if rstat == "SUCCESS":
                status = "completed"
            elif rstat in ("ERROR", "FAILED"):
                status = "failed"
            denied = res.get("denied_actions") or []
            if denied and not final_message:
                names = ", ".join(str(x.get("display_name") or x.get("action") or "") for x in denied if isinstance(x, dict))
                events.append({"kind": "commentary", "ts": fmt_ts(started_at), "text": f"权限拦截: {names}"})

    project, worktree, group_cwd = normalize_project_and_worktree(cwd)
    try:
        st_mtime = path.stat().st_mtime
    except OSError:
        st_mtime = None
    updated_ms = to_epoch_ms(st_mtime) or started_ms or 0
    return {
        "session_id": f"agy:{cid or dispatch.get('dispatch_id') or 'pending'}",
        "dispatch_ids": [dispatch["dispatch_id"]] if dispatch.get("dispatch_id") else [],
        "direction": "claude_to_agy",
        "worker": "agy",
        "dispatcher": dispatch.get("dispatcher") or "claude",
        "title": dispatch.get("task_name") or "",
        "worktree": worktree,
        "report_path": dispatch.get("report_path") or "",
        "cwd": cwd,
        "group_cwd": group_cwd,
        "project": project,
        "model": model,
        "dispatcher_model": dispatch.get("dispatcher_model") or "Claude",
        "effort": effort,
        "updated_fmt": fmt_ts(st_mtime or started_at),
        "updated_ms": updated_ms,
        "tokens_used": (tokens or {}).get("total", 0),
        "status": status,
        "turns": [{
            "turn_id": dispatch.get("dispatch_id") or "turn-1",
            "dispatch_id": dispatch.get("dispatch_id") or "",
            "started_ms": started_ms,
            "started_fmt": fmt_ts(started_at),
            "ended_fmt": fmt_ts(dispatch.get("ended_at") or (st_mtime if status != "running" else None)),
            "duration_s": duration_s,
            "status": status,
            "model": model,
            "dispatcher_model": dispatch.get("dispatcher_model") or "Claude",
            "effort": effort,
            "cwd": cwd,
            "prompt": dispatch.get("prompt_preview") or "",
            "final_message": final_message,
            "events": events,
            "files": files,
            "cmd_count": cmd_count,
            "tokens": tokens,
        }],
    }


def collect_agy_sessions(limit: int = 25, monitor_dispatches: list[dict] | None = None) -> list[dict]:
    agy_home = _get_agy_home()
    db_path = agy_home / "conversation_summaries.db"
    brain_dir = agy_home / "brain"

    agy_dispatches = [d for d in (monitor_dispatches or []) if d.get("worker") == "agy"]
    dispatch_by_cid = {d["session_id"]: d for d in agy_dispatches if d.get("session_id")}

    meta_by_cid: dict[str, dict] = {}
    if db_path.is_file():
        try:
            with closing(_ro_sqlite_connect(db_path)) as con:
                rows = con.execute(
                    "SELECT conversation_id, title, status, workspace_uris, step_count, last_modified_time "
                    "FROM conversation_summaries ORDER BY last_modified_time DESC LIMIT ?",
                    (limit * 2,),
                ).fetchall()
            for cid, title, status, ws_raw, step_count, last_mod in rows:
                cwd = ""
                try:
                    ws_list = json.loads(ws_raw) if ws_raw else []
                    if isinstance(ws_list, list) and ws_list:
                        cwd = _decode_file_uri(str(ws_list[0]))
                except Exception:
                    pass
                meta_by_cid[cid] = {
                    "title": title or "",
                    "status": "running" if "RUNNING" in str(status or "").upper() else "completed",
                    "cwd": cwd,
                    "step_count": step_count or 0,
                    "last_modified_time": last_mod,
                }
        except sqlite3.OperationalError:
            pass

    candidates: list[tuple[float, str, pathlib.Path]] = []
    if brain_dir.is_dir():
        for entry in brain_dir.iterdir():
            if not entry.is_dir():
                continue
            tpath = entry / ".system_generated" / "logs" / "transcript.jsonl"
            if not tpath.is_file():
                continue
            try:
                candidates.append((tpath.stat().st_mtime, entry.name, tpath))
            except OSError:
                continue
    candidates.sort(key=lambda x: x[0], reverse=True)

    sessions: list[dict] = []
    seen_cids: set[str] = set()
    for mtime, cid, tpath in candidates[:limit]:
        raw_turns = _cached_parse("agy", tpath, _parse_agy_transcript_uncached)
        if not raw_turns:
            continue
        turns = [dict(t) for t in raw_turns]
        meta = meta_by_cid.get(cid) or {}
        disp = dispatch_by_cid.get(cid)
        cwd = clean_path((disp.get("target_root") if disp else "") or meta.get("cwd") or "")
        default_model = (disp.get("model") if disp else "") or "agy-cli"
        for tr in turns:
            tr["cwd"] = tr["cwd"] or cwd
            tr["model"] = tr["model"] or default_model

        status = meta.get("status") or "completed"
        if disp:
            dstat = disp.get("status")
            if dstat in ("running", "failed"):
                status = dstat
            elif dstat == "completed" and status == "running":
                status = "completed"
            turns[-1]["dispatch_id"] = disp.get("dispatch_id") or ""
            turns[-1]["dispatcher_model"] = disp.get("dispatcher_model") or "Claude"
            if disp.get("effort"):
                turns[-1]["effort"] = disp["effort"]
        turns[-1]["status"] = status

        project, worktree, group_cwd = normalize_project_and_worktree(cwd)
        model = turns[-1]["model"] or default_model
        effort = turns[-1]["effort"] or ""
        if not effort:
            m_eff = re.search(r"-(low|medium|high|xhigh|max)$", model, re.IGNORECASE)
            if m_eff:
                effort = m_eff.group(1).lower()

        updated_ms = to_epoch_ms(mtime) or to_epoch_ms(meta.get("last_modified_time")) or 0
        tok_total = (turns[-1].get("tokens") or {}).get("total", 0)
        sessions.append({
            "session_id": f"agy:{cid}",
            "raw_session_id": cid,
            "dispatch_ids": [disp["dispatch_id"]] if disp and disp.get("dispatch_id") else [],
            "direction": "claude_to_agy",
            "worker": "agy",
            "dispatcher": (disp.get("dispatcher") if disp else None) or "claude",
            "title": (disp.get("task_name") if disp else "") or meta.get("title") or "",
            "worktree": worktree,
            "report_path": (disp.get("report_path") if disp else "") or "",
            "cwd": cwd,
            "group_cwd": group_cwd,
            "project": project,
            "model": model,
            "dispatcher_model": (disp.get("dispatcher_model") if disp else "") or "Claude",
            "effort": effort,
            "updated_fmt": fmt_ts(mtime),
            "updated_ms": updated_ms,
            "tokens_used": tok_total,
            "status": status,
            "turns": turns,
        })
        seen_cids.add(cid)

    runs_dir = _get_monitor_data_dir() / "runs"
    for disp in agy_dispatches:
        cid = disp.get("session_id") or ""
        if cid and cid in seen_cids:
            continue
        did = disp.get("dispatch_id") or ""
        stream_path = pathlib.Path(disp.get("stream_log") or (runs_dir / f"{did}.jsonl"))
        parsed = _cached_parse("agy_stream", stream_path, parse_agy_stream_json, disp)
        if parsed:
            sessions.append(parsed)

    return sessions


# ---------------------------------------------------------------------------
# Claude Code 子代理 (Sonnet) 解析
# ---------------------------------------------------------------------------

def _extract_claude_tool_result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(content or "")


def _parse_claude_subagent_uncached(jsonl_path: pathlib.Path) -> dict | None:
    if not jsonl_path.is_file():
        return None
    meta_path = jsonl_path.with_suffix(".meta.json")
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            meta = {}

    try:
        st = jsonl_path.stat()
        lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    agent_id = jsonl_path.stem.removeprefix("agent-")
    cwd = ""
    model = ""
    dispatcher_model = str(meta.get("pickedEffortModel") or "Claude Opus")
    title = str(meta.get("description") or "")
    prompt = ""
    final_message = ""
    started_at = None
    ended_at = None
    events: list[dict] = []
    files: list[dict] = []
    cmd_count = 0
    cmd_by_tool_id: dict[str, dict] = {}
    tokens = None
    last_stop_reason = None

    for raw in lines:
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        ts = obj.get("timestamp")
        if ts and not started_at:
            started_at = ts
        if ts:
            ended_at = ts
        if obj.get("cwd") and not cwd:
            cwd = clean_path(obj["cwd"])

        rtype = obj.get("type")
        if rtype == "attachment":
            att = obj.get("attachment") or {}
            if att.get("type") == "environment":
                wd = (att.get("snapshot") or {}).get("workingDirectory")
                if wd and not cwd:
                    cwd = clean_path(wd)
            elif att.get("type") == "model":
                mid = (att.get("identity") or {}).get("modelId")
                if mid and not model:
                    model = str(mid)
            continue

        if rtype == "user":
            msg = obj.get("message") or {}
            content = msg.get("content")
            if isinstance(content, str) and content.strip() and not prompt:
                prompt = content.strip()
            elif isinstance(content, list):
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    if blk.get("type") == "text" and blk.get("text") and not prompt:
                        prompt = str(blk["text"]).strip()
                    elif blk.get("type") == "tool_result":
                        ev = cmd_by_tool_id.get(blk.get("tool_use_id"))
                        if ev is not None:
                            ev["exit_code"] = 1 if blk.get("is_error") else 0
                            out = _extract_claude_tool_result_text(blk.get("content"))
                            if len(out) > 4000:
                                out = out[:4000] + "\n... (truncated)"
                            ev["output"] = out

        elif rtype == "assistant":
            msg = obj.get("message") or {}
            if msg.get("model"):
                model = str(msg["model"])
            stop_reason = msg.get("stop_reason")
            if stop_reason:
                last_stop_reason = stop_reason
            usage = msg.get("usage")
            if isinstance(usage, dict):
                inp = int(usage.get("input_tokens") or 0)
                cache_read = int(usage.get("cache_read_input_tokens") or 0)
                cache_create = int(usage.get("cache_creation_input_tokens") or 0)
                out = int(usage.get("output_tokens") or 0)
                thinking_tok = int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0)
                total_in = inp + cache_read + cache_create
                if total_in or out:
                    tokens = {"input": total_in, "cached": cache_read, "output": out, "reasoning": thinking_tok, "total": total_in + out}
            blocks = msg.get("content") or []
            if not isinstance(blocks, list):
                continue
            has_tool_use = any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks)
            for blk in blocks:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text":
                    txt = str(blk.get("text") or "").strip()
                    if not txt:
                        continue
                    if stop_reason == "end_turn" or not has_tool_use:
                        final_message = txt
                    else:
                        events.append({"kind": "commentary", "ts": fmt_ts(ts), "text": txt[:1200]})
                elif btype == "tool_use":
                    tname = str(blk.get("name") or "")
                    inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                    tid = blk.get("id")
                    if tname == "Bash":
                        ev = {"kind": "command", "ts": fmt_ts(ts), "cmd": str(inp.get("command") or ""), "exit_code": None, "duration_s": None, "output": ""}
                        cmd_count += 1
                        events.append(ev)
                        if tid:
                            cmd_by_tool_id[tid] = ev
                    elif tname == "Edit":
                        fpath = clean_path(inp.get("file_path") or "")
                        if fpath:
                            diff = make_unified_diff(str(inp.get("old_string") or ""), str(inp.get("new_string") or ""), pathlib.Path(fpath).name)
                            _record_file(files, fpath, "update")
                            events.append({"kind": "file_change", "ts": fmt_ts(ts), "changes": [{"path": fpath, "kind": "update", "diff": diff}]})
                    elif tname == "MultiEdit":
                        fpath = clean_path(inp.get("file_path") or "")
                        edits = inp.get("edits") if isinstance(inp.get("edits"), list) else []
                        if fpath and edits:
                            diffs = [
                                make_unified_diff(str(ed.get("old_string") or ""), str(ed.get("new_string") or ""), pathlib.Path(fpath).name, max_chars=2000)
                                for ed in edits[:8] if isinstance(ed, dict)
                            ]
                            _record_file(files, fpath, "update")
                            events.append({"kind": "file_change", "ts": fmt_ts(ts), "changes": [{"path": fpath, "kind": "update", "diff": "\n".join(d for d in diffs if d)}]})
                    elif tname == "Write":
                        fpath = clean_path(inp.get("file_path") or "")
                        if fpath:
                            diff = make_added_diff(str(inp.get("content") or ""))
                            _record_file(files, fpath, "add")
                            events.append({"kind": "file_change", "ts": fmt_ts(ts), "changes": [{"path": fpath, "kind": "add", "diff": diff}]})

    if not prompt and not final_message and not events:
        return None

    if "finished" in meta:
        status = "completed" if meta["finished"] else "running"
    elif last_stop_reason == "end_turn" or final_message:
        status = "completed"
    else:
        age_s = datetime.now(timezone.utc).timestamp() - st.st_mtime
        status = "running" if age_s < 1800 else "completed"

    if not model:
        model = str(meta.get("model") or "claude-subagent")

    project, worktree, group_cwd = normalize_project_and_worktree(cwd)
    s_dt = parse_dt(started_at)
    e_dt = parse_dt(ended_at)
    duration_s = round((e_dt - s_dt).total_seconds(), 1) if (s_dt and e_dt) else None
    updated_ms = to_epoch_ms(st.st_mtime) or to_epoch_ms(ended_at) or 0

    return {
        "session_id": f"claude:{agent_id}",
        "raw_session_id": agent_id,
        "dispatch_ids": [],
        "direction": "claude_to_claude",
        "worker": "claude",
        "dispatcher": "claude",
        "title": title,
        "worktree": worktree,
        "report_path": "",
        "cwd": cwd,
        "group_cwd": group_cwd,
        "project": project,
        "model": model,
        "dispatcher_model": dispatcher_model,
        "effort": str(meta.get("agentType") or ""),
        "updated_fmt": fmt_ts(st.st_mtime),
        "updated_ms": updated_ms,
        "tokens_used": (tokens or {}).get("total", 0),
        "status": status,
        "turns": [{
            "turn_id": f"subagent-{agent_id}",
            "started_ms": to_epoch_ms(started_at),
            "started_fmt": fmt_ts(started_at),
            "ended_fmt": fmt_ts(ended_at) if status != "running" else "-",
            "duration_s": duration_s,
            "status": status,
            "model": model,
            "dispatcher_model": dispatcher_model,
            "effort": str(meta.get("agentType") or ""),
            "cwd": cwd,
            "prompt": prompt or title,
            "final_message": final_message,
            "events": events,
            "files": files,
            "cmd_count": cmd_count,
            "tokens": tokens,
        }],
    }


def collect_claude_subagent_sessions(limit: int = 25) -> list[dict]:
    projects_dir = _get_claude_home() / "projects"
    if not projects_dir.is_dir():
        return []
    candidates: list[tuple[float, pathlib.Path]] = []
    for fp in projects_dir.glob("*/*/subagents/agent-*.jsonl"):
        try:
            st = fp.stat()
        except OSError:
            continue
        if st.st_size >= 100:
            candidates.append((st.st_mtime, fp))
    candidates.sort(key=lambda x: x[0], reverse=True)

    sessions: list[dict] = []
    for _mtime, fp in candidates[:limit]:
        sess = _cached_parse("claude", fp, _parse_claude_subagent_uncached)
        if sess:
            sessions.append(sess)
    return sessions


# ---------------------------------------------------------------------------
# 活跃账号展示（只读非敏感字段 + 15s TTL） & 状态聚合
# ---------------------------------------------------------------------------

def get_active_accounts_summary() -> dict:
    now = time.time()
    with _ACCOUNT_LOCK:
        if _ACCOUNT_CACHE["data"] is not None and now - float(_ACCOUNT_CACHE["ts"]) < _ACCOUNT_TTL:
            return dict(_ACCOUNT_CACHE["data"])

    info = {"codex_email": "", "codex_plan": "", "agy_label": "", "agy_email": ""}
    try:
        import codex_switcher
        cs = codex_switcher.get_codex_status()
        ca = (cs.get("current_active") or {}) if isinstance(cs, dict) else {}
        info["codex_email"] = str(ca.get("email") or "")
        info["codex_plan"] = str(ca.get("plan_type") or "")
    except Exception:
        pass
    try:
        import antigravity_switcher
        ags = antigravity_switcher.get_antigravity_status(include_quotas=False, force_quota=False)
        if isinstance(ags, dict):
            aca = ags.get("current_active") or {}
            info["agy_email"] = str(aca.get("email") or "")
            aid = str(ags.get("active_profile_id") or "")
            matched = next((p for p in (ags.get("profiles") or []) if isinstance(p, dict) and p.get("id") == aid), None)
            info["agy_label"] = str((matched or {}).get("name") or aid)
    except Exception:
        pass

    with _ACCOUNT_LOCK:
        _ACCOUNT_CACHE["ts"] = now
        _ACCOUNT_CACHE["data"] = dict(info)
    return info


def _compute_fingerprint(limit: int, worker: str) -> str:
    parts: list[str] = [f"lim:{limit}", f"wk:{worker}"]
    codex_home = _get_codex_home()
    for p in (_latest_state_db(codex_home), codex_home / "codex-worker-dispatches.json"):
        if p.is_file():
            try:
                st = p.stat()
                parts.append(f"cx:{p.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
    for fp in sorted(_list_recent_codex_rollouts(codex_home / "sessions", days=2))[-10:]:
        try:
            st = fp.stat()
            parts.append(f"cxr:{fp.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass

    data_dir = _get_monitor_data_dir()
    dlog = data_dir / "dispatches.json"
    if dlog.is_file():
        try:
            st = dlog.stat()
            parts.append(f"md:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pass
    runs_dir = data_dir / "runs"
    if runs_dir.is_dir():
        for fp in sorted(runs_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime_ns if p.exists() else 0, reverse=True)[:8]:
            try:
                st = fp.stat()
                parts.append(f"run:{fp.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass

    agy_home = _get_agy_home()
    adb = agy_home / "conversation_summaries.db"
    for p in (adb, adb.with_name(adb.name + "-wal")):
        if p.is_file():
            try:
                st = p.stat()
                parts.append(f"agdb:{p.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                pass
    brain_dir = agy_home / "brain"
    if brain_dir.is_dir():
        recent_agy = []
        for entry in brain_dir.iterdir():
            tp = entry / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                st = tp.stat()
                recent_agy.append((st.st_mtime_ns, entry.name[:8], st.st_size))
            except OSError:
                continue
        recent_agy.sort(reverse=True)
        for mns, name, sz in recent_agy[:8]:
            parts.append(f"ag:{name}:{mns}:{sz}")

    projects_dir = _get_claude_home() / "projects"
    if projects_dir.is_dir():
        recent_cl = []
        for fp in projects_dir.glob("*/*/subagents/agent-*.jsonl"):
            try:
                st = fp.stat()
                recent_cl.append((st.st_mtime_ns, fp.name, st.st_size))
            except OSError:
                continue
        recent_cl.sort(reverse=True)
        for mns, name, sz in recent_cl[:8]:
            parts.append(f"cl:{name}:{mns}:{sz}")

    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def get_state(limit: int = 45, fingerprint: str = "", worker: str = "all") -> dict:
    limit = max(1, min(int(limit or 45), 120))
    worker = worker if worker in ("all", "codex", "agy", "claude") else "all"
    fp = _compute_fingerprint(limit, worker)
    if fingerprint and fingerprint == fp:
        return {"changed": False, "fingerprint": fp, "server_time_ms": int(time.time() * 1000)}

    mon_dispatches = _load_json_list(_get_monitor_data_dir() / "dispatches.json")
    per_limit = max(20, min(limit, 30))

    codex_sessions, codex_quota = _collect_codex_sessions(per_limit, mon_dispatches)
    agy_sessions = collect_agy_sessions(per_limit, mon_dispatches)
    claude_sessions = collect_claude_subagent_sessions(per_limit)

    all_sessions = codex_sessions + agy_sessions + claude_sessions
    all_sessions.sort(key=lambda s: (s.get("status") == "running", int(s.get("updated_ms") or 0)), reverse=True)
    all_sessions = all_sessions[:limit]

    counts = {"all": len(all_sessions), "codex": 0, "agy": 0, "claude": 0}
    for s in all_sessions:
        wk = s.get("worker") or "codex"
        if wk in counts:
            counts[wk] += 1

    visible = [s for s in all_sessions if worker == "all" or s.get("worker") == worker]
    return {
        "changed": True,
        "fingerprint": fp,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "server_time_ms": int(time.time() * 1000),
        "counts": counts,
        "codex_quota": codex_quota,
        "active_accounts": get_active_accounts_summary(),
        "sessions": visible,
    }
