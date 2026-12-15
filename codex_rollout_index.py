# -*- coding: utf-8 -*-
"""Codex rollout 文件共享索引（5 秒 TTL，Rust 加速可选，供 stats_api 与 agent_monitor 共用）。"""

from __future__ import annotations

import glob
import os
import threading
import time

try:
    import _xy_native
except (ImportError, OSError):
    _xy_native = None


_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, bool, bool], tuple[float, list[tuple[str, float, int]]]] = {}


def invalidate_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _stem_key(path: str, suffix_len: int) -> str:
    norm = os.path.normpath(path)
    base = norm[:-suffix_len]
    return base.lower() if os.name == "nt" else base


def _scan_rollouts_python(
    sessions_dir: str,
    archived_dir: str | None,
    include_archived: bool,
    include_zst: bool = False,
) -> list[tuple[str, float, int]]:
    paths: list[str] = []
    if sessions_dir and os.path.isdir(sessions_dir):
        paths.extend(glob.glob(os.path.join(sessions_dir, "*", "*", "*", "rollout-*.jsonl")))
    if include_archived and archived_dir and os.path.isdir(archived_dir):
        paths.extend(glob.glob(os.path.join(archived_dir, "rollout-*.jsonl")))

    if include_zst:
        plain_stems = {_stem_key(p, 6) for p in paths}
        zst_paths: list[str] = []
        if sessions_dir and os.path.isdir(sessions_dir):
            zst_paths.extend(glob.glob(os.path.join(sessions_dir, "*", "*", "*", "rollout-*.jsonl.zst")))
        if include_archived and archived_dir and os.path.isdir(archived_dir):
            zst_paths.extend(glob.glob(os.path.join(archived_dir, "rollout-*.jsonl.zst")))
        for zp in zst_paths:
            if _stem_key(zp, 10) not in plain_stems:
                paths.append(zp)

    entries: list[tuple[str, float, int]] = []
    for p in paths:
        try:
            st = os.stat(p)
            entries.append((p, st.st_mtime, st.st_size))
        except OSError:
            continue
    return entries


def _scan_rollouts(
    sessions_dir: str,
    archived_dir: str | None,
    include_archived: bool,
    include_zst: bool = False,
) -> list[tuple[str, float, int]]:
    native = getattr(_xy_native, "codex_rollout_entries", None)
    roots = (sessions_dir or "", (archived_dir or "") if include_archived else "")
    # Keep glob's spelling, drive-relative paths and patterns embedded in a
    # custom root. The native path is used for the ordinary absolute roots.
    if native is not None and all(
        not root or (isinstance(root, str) and os.path.isabs(root)
                     and os.path.normpath(root) == root and not glob.has_magic(root))
        for root in roots
    ):
        try:
            entries = native(*roots, True) if include_zst else native(*roots)
        except (TypeError, UnicodeError):
            entries = None
        if entries is not None:
            return entries
    return _scan_rollouts_python(sessions_dir, archived_dir, include_archived, include_zst=include_zst)


def list_rollout_entries(
    sessions_dir: str,
    archived_dir: str | None = None,
    *,
    include_archived: bool = True,
    include_zst: bool = False,
    ttl: float = 5.0,
) -> list[tuple[str, float, int]]:
    """返回 [(path, mtime, size), ...]，带线程安全 TTL 缓存。"""
    key = (
        os.path.normpath(sessions_dir or ""),
        os.path.normpath(archived_dir or ""),
        bool(include_archived),
        bool(include_zst),
    )
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return list(hit[1])

    entries = _scan_rollouts(sessions_dir, archived_dir, include_archived, include_zst=include_zst)
    with _LOCK:
        _CACHE[key] = (now, entries)
    return list(entries)


def list_rollout_paths(
    sessions_dir: str,
    archived_dir: str | None = None,
    *,
    include_archived: bool = True,
    include_zst: bool = False,
    ttl: float = 5.0,
) -> list[str]:
    return [
        p
        for p, _mt, _sz in list_rollout_entries(
            sessions_dir,
            archived_dir,
            include_archived=include_archived,
            include_zst=include_zst,
            ttl=ttl,
        )
    ]
