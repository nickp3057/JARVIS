"""What's playing in Nick's world, for the iPads' Dynamic Island-style
players (``GET /api/now-playing``): Spotify on any device, and Plex on the
room TV. ``control`` is the pill's buttons (play, pause, next, previous).

Spotify's Web API has a rate limit and two iPads poll this every few
seconds, so a snapshot is cached briefly (``_TTL_S``) and dropped after a
control so the pill shows the change at once.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from jarvis_logger import get_logger

log = get_logger(__name__)

_TTL_S = 2.5
_lock = threading.Lock()
_cache: tuple[float, dict[str, Any]] | None = None
ACTIONS = ("play", "pause", "next", "previous")


def _spotify() -> dict[str, Any] | None:
    from integrations import spotify
    track = spotify.current_track_structured()
    if not track:
        return None
    return {"source": "spotify", "title": track["track"], "subtitle": track["artist"],
            "art": track.get("album_art_url") or "", "playing": bool(track.get("is_playing")),
            "device": track.get("device", ""), "progress_ms": track.get("progress_ms", 0),
            "duration_ms": track.get("duration_ms", 0)}


def _tv() -> dict[str, Any] | None:
    """Plex playing on the room TV (the light-sync player pick, so another
    Plex client elsewhere in the house doesn't show up)."""
    from integrations import plex
    if not plex.is_configured():
        return None
    ok, sessions = plex.sessions()
    if not ok or not sessions:
        return None
    session = _room_session(sessions)
    if session is None:
        return None
    if session.get("type") == "episode":
        title = session.get("grandparent_title") or session["title"]
        season, episode = session.get("parent_index"), session.get("index")
        prefix = f"S{season} · E{episode} · " if season and episode else ""
        subtitle = prefix + session["title"]
    else:
        title = session["title"]
        subtitle = str(session.get("year") or "Movie")
    return {"source": "tv", "title": title, "subtitle": subtitle, "art": session.get("thumb", ""),
            "playing": session.get("state") == "playing", "device": "TV",
            "progress_ms": session.get("view_offset_ms", 0), "duration_ms": session.get("duration_ms", 0)}


def _room_session(sessions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Plex on the room TV, film or episode: ``LIGHT_SYNC_PLEX_PLAYER`` when
    set, else a local Android TV player. Never a friend streaming remotely."""
    import os
    from brain import light_sync
    wanted = os.getenv("LIGHT_SYNC_PLEX_PLAYER", "").strip().lower()
    for s in sessions:
        p = s.get("player") or {}
        names = [str(p.get(k, "")).lower() for k in ("title", "product", "machine_id")]
        if wanted and (wanted in names or wanted in names[0]):
            return s
    if wanted:
        return None
    room = [s for s in sessions if light_sync._android_tv(s) and (s.get("player") or {}).get("local")]  # noqa: SLF001
    return room[0] if room else None


def snapshot() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache and time.monotonic() - _cache[0] < _TTL_S:
            return _cache[1]
    items = []
    for source in (_spotify, _tv):
        try:
            item = source()
        except Exception:  # noqa: BLE001 - one source down mustn't hide the other
            log.debug("Now playing: %s failed", source.__name__, exc_info=True)
            item = None
        if item:
            items.append(item)
    result = {"items": items}
    with _lock:
        _cache = (time.monotonic(), result)
    return result


def _forget() -> None:
    global _cache
    with _lock:
        _cache = None


def control(source: str, action: str) -> tuple[bool, str]:
    if action not in ACTIONS:
        return False, f"Unknown action {action!r}"
    try:
        if source == "spotify":
            from integrations import spotify
            sp = spotify._get_client()  # noqa: SLF001
            if sp is None:
                return False, "Spotify isn't configured"
            {"play": lambda: sp.start_playback(),  # resume where it is, on the device it's on
             "pause": sp.pause_playback, "next": sp.next_track, "previous": sp.previous_track}[action]()
        elif source == "tv":
            from integrations import tv_remote
            key = {"play": "play_pause", "pause": "play_pause", "next": "fast_forward", "previous": "rewind"}[action]
            ok, detail = tv_remote.press(key)
            if not ok:
                return False, detail
        else:
            return False, f"Unknown source {source!r}"
    except Exception as exc:  # noqa: BLE001
        log.warning("Now playing: %s %s failed", source, action, exc_info=True)
        return False, str(exc)
    finally:
        _forget()
    return True, "ok"
