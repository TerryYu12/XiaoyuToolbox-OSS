# -*- coding: utf-8 -*-
"""Codex rollout 文件共享索引（5 秒 TTL，纯标准库，供 stats_api 与 agent_monitor 共用）。"""

from __future__ import annotations

import glob
import os
import threading
import time


_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, bool], tuple[float, list[tuple[str, float, int]]]] = {}


def invalidate_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _scan_rollouts(sessions_dir: str, archived_dir: str | None, include_archived: bool) -> list[tuple[str, float, int]]:
    paths: list[str] = []
    if sessions_dir and os.path.isdir(sessions_dir):
        paths.extend(glob.glob(os.path.join(sessions_dir, "*", "*", "*", "rollout-*.jsonl")))
    if include_archived and archived_dir and os.path.isdir(archived_dir):
        paths.extend(glob.glob(os.path.join(archived_dir, "rollout-*.jsonl")))

    entries: list[tuple[str, float, int]] = []
    for p in paths:
        try:
            st = os.stat(p)
            entries.append((p, st.st_mtime, st.st_size))
        except OSError:
            continue
    return entries


def list_rollout_entries(
    sessions_dir: str,
    archived_dir: str | None = None,
    *,
    include_archived: bool = True,
    ttl: float = 5.0,
) -> list[tuple[str, float, int]]:
    """返回 [(path, mtime, size), ...]，带线程安全 TTL 缓存。"""
    key = (os.path.normpath(sessions_dir or ""), os.path.normpath(archived_dir or ""), bool(include_archived))
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return list(hit[1])

    entries = _scan_rollouts(sessions_dir, archived_dir, include_archived)
    with _LOCK:
        _CACHE[key] = (now, entries)
    return list(entries)


def list_rollout_paths(
    sessions_dir: str,
    archived_dir: str | None = None,
    *,
    include_archived: bool = True,
    ttl: float = 5.0,
) -> list[str]:
    return [p for p, _mt, _sz in list_rollout_entries(sessions_dir, archived_dir, include_archived=include_archived, ttl=ttl)]
