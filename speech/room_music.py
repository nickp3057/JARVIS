"""Spotify on every room speaker at once (proof of concept, 2026-11-29).

"Hey JARVIS, play Rap God by Eminem" plays on the desk speaker and every
iPad satellite in sync. How:

1. ``librespot`` (an open-source Spotify Connect player; install with
   ``deploy/install-librespot.sh``) runs on the Surface as the Spotify
   device "JARVIS Room" (``ROOM_MUSIC_NAME``), writing raw PCM (16-bit
   stereo, 44.1 kHz) to a pipe instead of a sound card.
2. A reader thread here turns that into mono and plays it through
   ``satellites.play_everywhere``: the same path, offsets and loudness as
   JARVIS's own voice, so the desk and the iPads stay in step.
3. ``play_music`` aims at "JARVIS Room" for turns said to the room
   (``brain/tools._tool_play_music``), or when asked for "the room speakers".

One-time setup: librespot signs in through Spotify Connect. After the first
start, open Spotify on the phone (same Wi-Fi), tap the devices icon and pick
"JARVIS Room" once; the credentials are cached in ``memory/librespot``.

While he talks: "Hey JARVIS" pauses the music (so he can hear you) and it
resumes when the exchange ends, unless the exchange itself was about music.
Anything else JARVIS says or plays cuts the stream for that moment.

Settings: ``ROOM_MUSIC`` (1 = on), ``ROOM_MUSIC_NAME``, ``ROOM_MUSIC_BIN``
(default: ``librespot`` on PATH or ``~/.local/bin``), ``ROOM_MUSIC_ARGS``
(extra librespot flags), ``ROOM_MUSIC_GAIN`` (0-1 on top of the room volume,
default 0.6: music is mastered louder than speech).
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import threading
import time

import numpy as np

from jarvis_logger import get_logger

log = get_logger(__name__)

RATE = 44_100
_FRAME_BYTES = 4  # S16 stereo
_CHUNK = 4410 * _FRAME_BYTES  # 100 ms
_GAP_S = 0.8  # no audio this long = Spotify paused; the clip ends
_CACHE = Path(__file__).resolve().parent.parent / "memory" / "librespot"

_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_interrupt = threading.Event()  # set: end the clip now (JARVIS needs the speakers)
_playing = threading.Event()
_discard_until = 0.0
_paused_for_voice = False
_music_command = False
_holds = 0  # JARVIS is using the speakers: music waits (and is dropped) until he's done


def _on(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "on", "true", "yes")


def device_name() -> str:
    return os.getenv("ROOM_MUSIC_NAME", "JARVIS Room").strip() or "JARVIS Room"


def _binary() -> str | None:
    configured = os.getenv("ROOM_MUSIC_BIN", "").strip()
    if configured:
        return configured if Path(configured).exists() else None
    found = shutil.which("librespot")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "librespot"
    return str(local) if local.exists() else None


def enabled() -> bool:
    return _on("ROOM_MUSIC") and _binary() is not None


def running() -> bool:
    return _proc is not None and _proc.poll() is None


def playing() -> bool:
    return _playing.is_set()


def command() -> list[str]:
    _CACHE.mkdir(parents=True, exist_ok=True)
    return [_binary() or "librespot", "--name", device_name(), "--backend", "pipe", "--format", "S16",
            "--bitrate", "320", "--cache", str(_CACHE), "--disable-audio-cache",
            "--initial-volume", "100", "--volume-ctrl", "fixed", "--device-type", "speaker",
            *shlex.split(os.getenv("ROOM_MUSIC_ARGS", ""))]


def start() -> bool:
    """Start librespot and the reader (once). False when off or not installed."""
    global _proc
    if not enabled():
        return False
    with _lock:
        if running():
            return True
        try:
            _proc = subprocess.Popen(command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        except OSError:
            log.exception("Room music: couldn't start librespot")
            _proc = None
            return False
        proc = _proc
    log.info("Room music: librespot started as Spotify device %r", device_name())
    threading.Thread(target=_log_stderr, args=(proc,), name="room-music-log", daemon=True).start()
    threading.Thread(target=_reader, args=(proc,), name="room-music", daemon=True).start()
    return True


def stop() -> None:
    global _proc
    with _lock:
        proc, _proc = _proc, None
    _interrupt.set()
    if proc is not None and proc.poll() is None:
        proc.terminate()


def _log_stderr(proc: subprocess.Popen) -> None:
    for raw in iter(proc.stderr.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            log.info("librespot: %s", line[:300])


def _mono(data: bytes) -> bytes:
    usable = len(data) - len(data) % _FRAME_BYTES
    if usable <= 0:
        return b""
    stereo = np.frombuffer(data[:usable], dtype=np.int16).reshape(-1, 2).astype(np.int32)
    return ((stereo[:, 0] + stereo[:, 1]) // 2).astype(np.int16).tobytes()


def _read(fd: int, timeout: float) -> bytes | None:
    """Up to one chunk; b"" on a timeout, None when librespot is gone."""
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        return b""
    data = os.read(fd, _CHUNK)
    return data if data else None


def _reader(proc: subprocess.Popen) -> None:
    fd = proc.stdout.fileno()
    while proc.poll() is None:
        first = _read(fd, 1.0)
        if first is None:
            break
        if not first or _holds > 0 or time.monotonic() < _discard_until:
            continue
        _interrupt.clear()
        _play_clip(fd, first)
    _playing.clear()
    log.warning("Room music: librespot exited (code %s)", proc.poll())


def _play_clip(fd: int, first: bytes) -> None:
    """One stretch of music, until Spotify pauses or JARVIS needs the speakers."""
    from speech import satellites

    held = bytearray()

    def chunks():
        nonlocal held
        data: bytes | None = first
        while data and not _interrupt.is_set() and _holds == 0:
            held += data
            usable = len(held) - len(held) % _FRAME_BYTES
            if usable:
                out, held = bytes(held[:usable]), held[usable:]
                yield _mono(out)
            data = _read(fd, _GAP_S)

    _playing.set()
    log.info("Room music: playing on every speaker")
    try:
        gain = satellites.output_gain() * max(0.05, min(1.0, float(os.getenv("ROOM_MUSIC_GAIN", "0.6"))))
        satellites.play_everywhere(_scaled(chunks(), gain), RATE, interrupt=_interrupt, gain=1.0)
    except Exception:  # noqa: BLE001 - a broken clip mustn't kill the reader
        log.exception("Room music: playback failed")
    finally:
        _playing.clear()


def _scaled(chunks, gain: float):  # noqa: ANN001, ANN202
    """The desk speaker has no per-stream gain, so the music is scaled here
    (the satellites then play it at full: ``gain=1.0`` above)."""
    for chunk in chunks:
        if gain >= 0.999:
            yield chunk
            continue
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) * gain
        yield samples.astype(np.int16).tobytes()


@contextmanager
def hold():
    """JARVIS speaks or plays a sound: the music stops for that moment (what
    Spotify sends meanwhile is dropped, like a radio talked over) and comes
    back when he's done."""
    global _holds, _discard_until
    with _lock:
        _holds += 1
    if _playing.is_set():
        _interrupt.set()
        deadline = time.monotonic() + 1.0
        while _playing.is_set() and time.monotonic() < deadline:  # let the desk pipe close
            time.sleep(0.02)
    try:
        yield
    finally:
        with _lock:
            _holds -= 1
        _discard_until = time.monotonic() + 0.2


def note_music_command() -> None:
    """A music tool ran this exchange: don't auto-resume after it."""
    global _music_command
    _music_command = True


def pause_for_voice() -> None:
    """"Hey JARVIS" while music plays: pause Spotify so he can hear Nick."""
    global _paused_for_voice, _music_command, _discard_until
    if not _playing.is_set():
        return
    _paused_for_voice, _music_command = True, False
    _interrupt.set()
    _discard_until = time.monotonic() + 1.5
    threading.Thread(target=_spotify, args=("pause",), name="room-music-pause", daemon=True).start()


def voice_done() -> None:
    """The exchange is over: resume what "Hey JARVIS" paused, unless it was
    about music ("pause", "play something else")."""
    global _paused_for_voice
    if not _paused_for_voice:
        return
    _paused_for_voice = False
    if not _music_command:
        threading.Thread(target=_spotify, args=("resume",), name="room-music-resume", daemon=True).start()


def _spotify(action: str) -> None:
    from integrations import spotify
    sp = spotify._get_client()  # noqa: SLF001
    if sp is None:
        return
    try:
        if action == "pause":
            sp.pause_playback()
        else:
            room = spotify._match_device(spotify._list_devices_raw(sp), device_name())  # noqa: SLF001
            if room is not None:
                sp.start_playback(device_id=room.get("id"))
    except Exception:  # noqa: BLE001
        log.warning("Room music: Spotify %s failed", action, exc_info=True)
