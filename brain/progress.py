"""Anything long-running, with how far along it is, for the iPads' progress
bars (``GET /api/progress``, Nick 2026-11-29: "a progress bar on the iPad
for anything running").

Two sources: downloads moving in qBittorrent (read live), and jobs that
report themselves here with ``report(job_id, title, fraction)`` and
``finish(job_id)`` (the hook for Cleancut and other long jobs). A reported
job that goes quiet for ``_STALE_S`` drops off, so a crashed job never
leaves a bar stuck on the iPad.

Two iPads poll this every few seconds, so a snapshot is cached briefly.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from jarvis_logger import get_logger

log = get_logger(__name__)

_TTL_S = 3.0
_STALE_S = 600.0
_MAX_ITEMS = 6
_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_cache: tuple[float, dict[str, Any]] | None = None

# qBittorrent states that mean data is moving (or about to: metadata, allocating).
_MOVING = {"downloading", "forcedDL", "metaDL", "forcedMetaDL", "allocating"}


def report(job_id: str, title: str, fraction: float | None, detail: str = "", kind: str = "job") -> None:
    """Start or update a job's bar; ``fraction`` 0-1, or None while it can't tell."""
    global _cache
    value = None if fraction is None else max(0.0, min(1.0, float(fraction)))
    with _lock:
        _jobs[job_id] = {"id": f"job:{job_id}", "kind": kind, "title": title, "detail": detail,
                         "fraction": value, "eta_s": None, "_at": time.monotonic()}
        _cache = None


def finish(job_id: str) -> None:
    global _cache
    with _lock:
        _jobs.pop(job_id, None)
        _cache = None


def _reported() -> list[dict[str, Any]]:
    now = time.monotonic()
    with _lock:
        for key in [k for k, job in _jobs.items() if now - job["_at"] > _STALE_S]:
            del _jobs[key]
        return [{k: v for k, v in job.items() if not k.startswith("_")} for job in _jobs.values()]


def _downloads() -> list[dict[str, Any]]:
    from integrations import qbittorrent
    if not qbittorrent.is_configured():
        return []
    ok, torrents = qbittorrent.torrent_info("all")
    if not ok or not isinstance(torrents, list):
        return []
    items = []
    for t in torrents:
        progress = float(t.get("progress", 0) or 0)
        moving = str(t.get("state", "")) in _MOVING or int(t.get("dlspeed", 0) or 0) > 0
        if progress >= 1.0 or not moving:
            continue
        eta = int(t.get("eta", -1) or -1)
        speed = int(t.get("dlspeed", 0) or 0)
        items.append({"id": f"dl:{t.get('hash', '')}", "kind": "download",
                      "title": qbittorrent.friendly_name(str(t.get("name", "Download"))),
                      "detail": f"{speed / 1_000_000:.1f} MB/s" if speed else "Starting",
                      "fraction": round(progress, 4),
                      # qBittorrent says 8640000 for "don't know".
                      "eta_s": eta if 0 <= eta < 8_640_000 else None})
    # Nearest to done first: the one Nick's waiting on.
    items.sort(key=lambda i: -(i["fraction"] or 0))
    return items


def snapshot() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache and time.monotonic() - _cache[0] < _TTL_S:
            return _cache[1]
    items = _reported()
    try:
        items += _downloads()
    except Exception:  # noqa: BLE001 - qBittorrent down mustn't hide reported jobs
        log.debug("Progress: downloads failed", exc_info=True)
    result = {"items": items[:_MAX_ITEMS], "more": max(0, len(items) - _MAX_ITEMS)}
    with _lock:
        _cache = (time.monotonic(), result)
    return result


def _forget() -> None:
    global _cache
    with _lock:
        _cache = None
        _jobs.clear()
