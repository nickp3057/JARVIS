"""The room voice: "Hey JARVIS" on the Surface's mic and speakers.

Runs inside JARVIS Core (``python -m app.main --server``) when ``ROOM_VOICE=1``,
on the same runtime the apps use, so the iPad can show it live
(``brain/voice_presence.py`` -> ``GET /api/voice/stream``).

Built for smart-speaker speed:

1. openWakeWord ``hey_jarvis`` on every 80 ms frame; a soft "listen" sound.
2. Record until ~1 s of silence (``VOICE_SILENCE_END_MS``). While you
   talk, a tiny Whisper model (``VOICE_LIVE_MODEL``, tiny.en) captions it
   live for the iPad; the main model (``WHISPER_MODEL``; base.en suits the
   Optiplex) makes the final transcript.
3. Plain home commands (scenes, on/off, brightness) run directly
   (``speech/quick_commands.py``) and answer with a jingle, no words.
4. Everything else is a normal turn with a "spoken reply" hint: one short
   sentence. A reply of just "Done." after a home action becomes the jingle.
5. After a spoken answer, a short follow-up window (``VOICE_FOLLOWUP_S``)
   takes the next question without the wake word.

Smart-speaker extras:

- Instant answers with no model (``speech/quick_answers.py``): time, date,
  weather now, timers ("ten minute pasta timer", "how long's left",
  "cancel the timer"), volume ("volume 4", "louder"), "stop", "say that
  again"; "good morning" runs the morning routine (``speech/good_morning.py``).
- Timers ring on the speaker (the ``alarm`` beeps, then "Sir, your pasta
  timer is done") until "Hey JARVIS" (or stop, or the app) dismisses them,
  for at most ``ROOM_ALARM_RING_S`` (120). Reminders and broadcasts get a
  chime and are spoken; other announcements wait out ``ROOM_QUIET_HOURS``.
  Away (the Peace scene, every light off): alerts, reminders and
  announcements stay silent in the room (``away_hush``, ``ROOM_AWAY_MUTE``);
  timers someone set, the wake-up ring and broadcasts Nick sends still sound.
  Core's room voice owns ``runtime.pop_due_reminders()`` in server mode.
- Barge-in: "Hey JARVIS" while he's talking cuts him off and listens
  (``VOICE_BARGE_IN``, on by default).
- Night mode: ``speech/room_volume.py`` lowers the speaker in quiet hours.
- ``announce(text)``: speak a broadcast from the phone or a chat
  (``POST /api/voice/announce``, the ``announce_in_room`` tool).
- ``hush()``: tap the iPad while he's listening, thinking or talking and the
  whole exchange ends (``POST /api/voice/hush``): playback stops, a capture or
  follow-up window closes, a reply still being written is never spoken, and
  he waits for "Hey JARVIS" again. For a room full of people talking, where
  each overheard sentence kept the follow-up window open.

The wake word works at the end too ("game time, Jarvis"): a little audio
from before the wake word is kept and used when nothing follows it.

Satellites (``speech/satellites.py``): an iPad on the companion app can lend
its mic and speaker. Each satellite gets its own wake detector; when more
than one mic hears "Hey JARVIS" within ``SATELLITE_ARBITRATION_MS`` (350),
the highest wake score answers, and that exchange (capture, follow-ups, the
goodnight questions, barge-in) listens on that mic. Whatever JARVIS says or
plays goes to the desk speaker and every satellite at once, at the same
loudness (``satellites.play_everywhere``); the wake-up backup ring rings
them all at ``ROOM_ALARM_VOLUME``.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import os
import re
import threading
import time

import numpy as np

from brain import voice_presence, voice_shortcuts
from jarvis_logger import get_logger
from speech import room_sounds, room_volume, satellites
from speech.audio import FRAME_MS, SAMPLE_RATE, MicStream, rescan_devices, rms, rms_threshold
from speech.wake_words import strip_wake_word

log = get_logger(__name__)

_JINGLE_REPLIES = {"done", "yes sir", "yes, sir", "ok", "okay"}
# While a timer rings, any of these (with or without "Hey JARVIS") stops it.
_GUEST_ALARM_LINE = "That alarm is Nick's to stop, I'm afraid. He can end it from his phone."
_DISMISS = re.compile(r"\b(stop|cancel|dismiss|enough|off|okay|ok|thanks|thank you|got it|i'm up|i'm awake|shut up|quiet)\b")
# "I'm up, leave the lights" while the wake-up rings: stop the alarm only.
_JARVIS = re.compile(r"\bjarvis\b", re.IGNORECASE)


def desk_mic_on() -> bool:
    """``DESK_MIC`` (default on): 0 stops the Surface's own mic from waking
    JARVIS or voting in voice ID, so only the iPads listen (Nick, 2026-11-19:
    the desk mic kept scoring him as a guest). The desk speaker still talks.
    Read live, so ``update_setting`` takes effect on the next frame."""
    return os.getenv("DESK_MIC", "1").strip().lower() not in ("0", "off", "false", "no")


def _tv_playing() -> bool:
    """The Movie scene is on, the room TV reports a film playing, or the TV
    is simply on (YouTube, Netflix and the consoles never report playback,
    and their dialogue woke him as "Beep." and "completely different
    languages for", 2026-11-24/27)."""
    try:
        from app import status_hub
        if status_hub.home_scenes().get("current") == "scene.movie":
            return True
        from brain import light_sync
        playback = light_sync.controller.clock.current()
        if playback and playback.moving:
            return True
        from brain import wake_alarm
        return wake_alarm.tv_is_on()
    except Exception:  # noqa: BLE001 - unknown: treat it as not playing
        return False


def _sounds_like_the_tv(text: str, speaker) -> bool:  # noqa: ANN001
    """A wake while the TV plays that is nothing like Nick's voice (score
    under ``VOICE_TV_FLOOR``, default 0.30; his own turns score 0.44 and up,
    the film's 0.1-0.2) and never says "Jarvis" in the transcript. Those
    were the film's own dialogue setting him off. 0 turns it off."""
    try:
        floor = float(os.getenv("VOICE_TV_FLOOR", "0.30"))
    except ValueError:
        floor = 0.30
    if floor <= 0 or speaker.score is None or speaker.score >= floor or _JARVIS.search(text):
        return False
    # Under ``VOICE_JUNK_FLOOR`` (default 0.12) it's nobody in the room, TV
    # or not: a phone video, a game, people in the hall. Three weeks of logs
    # (2026-11-10..29) had ~25 such wakes ("89-yarder from Utah", "Vroom
    # Vroom", "I'm gonna call Kat") and Nick's own commands above that or
    # saying "Jarvis".
    try:
        junk = float(os.getenv("VOICE_JUNK_FLOOR", "0.12"))
    except ValueError:
        junk = 0.12
    # Three words or more: a short command ("goodnight", "game time") from
    # Nick at a bad angle still counts.
    if speaker.score < junk and len(text.split()) >= 3:
        return True
    return _tv_playing()


_KEEP_LIGHTS = re.compile(r"\b(leave|keep|don'?t (?:turn|touch|change)|no)\b.*\blights?\b")


def _streaming_enabled() -> bool:
    """STREAMING_TTS: speak a model reply a sentence at a time as it's written."""
    return os.getenv("STREAMING_TTS", "false").strip().lower() in ("1", "true", "yes", "on")


def _vocabulary_prompt() -> str:
    """A sentence of the room's own words (scene and device names, timers,
    volume) so Whisper hears "desk lights" rather than "this flights"."""
    names: list[str] = []
    try:
        from app import status_hub
        names += [s["name"] for s in status_hub.home_scenes().get("scenes", [])][:10]
        names += [e["friendly_name"] for e in status_hub.home_entities().get("entities", [])][:12]
    except Exception:  # noqa: BLE001 - Home Assistant down: the generic words still help
        log.debug("No HA names for the Whisper prompt", exc_info=True)
    listed = ", ".join(dict.fromkeys(n.replace("’", "'") for n in names if n))
    base = "Hey Jarvis, turn on the lights. Set a timer for 10 minutes. Volume up. What's the weather? Pause the music. Barn Door Protocol, stand down."
    return f"{base} {listed}." if listed else base


def enabled() -> bool:
    return os.getenv("ROOM_VOICE", "").strip().lower() in ("1", "true", "yes", "on")


def _seconds(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


class RoomVoice:
    """The listen -> transcribe -> act loop. Detector and transcribers can be
    passed in (tests); by default they are openWakeWord and faster-whisper."""

    def __init__(self, runtime, *, detector=None, final=None, live=None,  # noqa: ANN001
                 satellite_detector=None) -> None:  # noqa: ANN001
        from speech.stt import Transcriber
        from speech.wake import WakeDetector
        self.runtime = runtime  # JarvisRuntime (not imported: avoids a cycle)
        self.detector = detector or WakeDetector()
        self.final = final or Transcriber()
        if live is None:
            live_model = os.getenv("VOICE_LIVE_MODEL", "tiny.en").strip()
            live = Transcriber(model_size=live_model) if live_model and live_model != "off" else None
        self.live = live
        self.stop = threading.Event()
        self.stream = None
        self.last_reply = ""
        self._barged = False
        self._hushed = threading.Event()  # a screen tap ended this exchange (hush())
        self._broadcasts: deque[str] = deque(maxlen=10)
        self._ringing_since: float | None = None
        self._next_ring = 0.0
        self._next_duties = 0.0
        self._spoke = False
        self._noise = 0.0  # the room's background level (RMS), learned between commands
        self._wake_hits = 0  # consecutive frames over the threshold (debounce)
        # Near-miss bursts per mic: (peak score, frames over the threshold); see _note_near_miss.
        self._near: dict[str, tuple[float, int]] = {}
        self._near_logged: dict[str, float] = {}
        self._last_wake_score = 0.0  # the score of the last wake that fired
        # The satellite this exchange is on (None: the desk mic and speaker).
        self._source = None
        self._satellite_detector = satellite_detector  # factory, for tests
        # Teach JARVIS my voice from the iPad (``enroll_from``): listen on this
        # mic ("desk" or a satellite's name) with no wake word until it's done.
        self._enroll_mic: str | None = None
        self._enroll_started = False
        self._quiet_listen = False

    # --- lifecycle -----------------------------------------------------------

    def preload(self) -> None:
        """Load models up front so the first "Hey JARVIS" isn't slow."""
        prompt = _vocabulary_prompt()
        for model in (self.final, self.live):
            if model is not None and hasattr(model, "prompt"):
                model.prompt = prompt
        self.detector._ensure_loaded()  # noqa: SLF001
        silence = np.zeros(SAMPLE_RATE // 2, dtype=np.int16)
        self.final.transcribe(silence)
        if self.live is not None:
            self.live.transcribe(silence)
        for name in ("listen", "done", "error"):
            room_sounds._render(name)  # noqa: SLF001

    def run_forever(self) -> None:
        """Keeps going through a missing or unplugged mic (retries every 30 s)."""
        while not self.stop.is_set():
            try:
                self.preload()
                with MicStream() as stream:
                    log.info("Room voice listening for 'hey jarvis'")
                    self._loop(stream)
            except Exception:  # noqa: BLE001
                log.exception("Room voice stopped; retrying in 30 s")
                voice_presence.update("idle")
                self.stop.wait(30)
                rescan_devices()  # a mic plugged in since startup is invisible until PortAudio rescans

    # --- the loop ------------------------------------------------------------

    def _loop(self, stream: MicStream) -> None:
        self.stream = stream  # routines (goodnight) listen for an answer on it
        need_wake = True
        barged = False
        while not self.stop.is_set():
            self._drain_all(stream)
            if barged:  # "Hey JARVIS" cut him off: listen straight away
                voice_presence.update("listening")
                self._sound("listen")
                audio = self._capture(self._in(), None, start_timeout=_seconds("VOICE_START_TIMEOUT_S", 4.0))
            elif need_wake:
                from speech import room_music
                room_music.voice_done()  # music "Hey JARVIS" paused comes back
                if not self._wait_for_wake(stream):
                    return
                room_music.pause_for_voice()
                self._hushed.clear()  # a tap while idle mustn't cut off the next "Hey JARVIS"
                self._warm_connections()  # handshakes happen while Nick is still talking
                # Enrolling from the iPad: no wake word, so no preroll to fall back on
                # (it would turn a silent turn into a sample of the room).
                preroll = None if self._enroll_mic else self._in().get_recent_audio(_seconds("VOICE_PREROLL_S", 2.0))
                voice_presence.update("listening")
                if not self._quiet_listen:
                    self._sound("listen")
                audio = self._capture(self._in(), preroll, start_timeout=_seconds("VOICE_START_TIMEOUT_S", 4.0))
            else:  # follow-up: no wake word, a shorter wait
                voice_presence.update("listening")
                audio = self._capture(self._in(), None, start_timeout=_seconds("VOICE_FOLLOWUP_S", 8.0))
            if audio is None:
                voice_presence.update("idle")
                need_wake = True
                barged = False
                continue
            need_wake = not self._handle(audio)
            barged, self._barged = self._barged, False
            if self._hushed.is_set():  # tapped mid-exchange: no follow-up, no barge-in listen
                voice_presence.update("idle")
                need_wake, barged = True, False

    def _warm_connections(self) -> None:
        """Open the connections this exchange will need (transcript, model,
        speech) in the background; each skips its ~90 ms handshake later."""
        try:
            from speech import stt, tts
            stt.warm_cloud()
            tts.warm_cloud()
            self.runtime.warm()
        except Exception:  # noqa: BLE001 - only a head start; never worth a missed command
            log.debug("Connection warm-up failed", exc_info=True)

    def hush(self) -> bool:
        """End the current exchange (a tap on the iPad). True if there was one."""
        from speech.tts import stop_playback
        busy = voice_presence.current()["phase"] != "idle"
        if busy:
            log.info("Room voice hushed from a screen")
            self._hushed.set()
            stop_playback()
            satellites.stop_all()
            voice_presence.update("idle", reply="")
        return busy

    def _heard_wake(self, frame: np.ndarray) -> bool:
        """True only after the wake word scores over the threshold on
        ``WAKE_CONSECUTIVE`` frames in a row (default 2). One stray frame of
        noise or TV chatter crossing the line no longer wakes him; a real
        "Hey JARVIS" clears several frames easily. Resetting the detector
        (after a fire, barge-in or dismissal) also resets the streak."""
        from speech.wake import wake_threshold
        try:
            scores = self.detector._model.predict(frame)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            log.exception("openWakeWord predict() failed; skipping frame")
            return False
        top = max(scores.values(), default=0.0)
        if top < wake_threshold():
            self._wake_hits = 0
            self._note_near_miss("desk", top, fired=False)
            return False
        self._wake_hits += 1
        try:
            needed = max(1, int(os.getenv("WAKE_CONSECUTIVE", "2")))
        except ValueError:
            needed = 2
        if self._wake_hits < needed:
            self._note_near_miss("desk", top, fired=False)
            return False
        self._note_near_miss("desk", top, fired=True)
        log.info("Wake word fired (score=%.2f, %d frames)", top, self._wake_hits)
        self._wake_hits = 0
        self._last_wake_score = top
        return True

    # --- satellites (speech/satellites.py) ------------------------------------

    def _in(self):  # noqa: ANN202
        """The mic this exchange listens on: a satellite's, or the desk's."""
        source = self._source
        if source is not None and source.connected:
            return source
        return self.stream

    def _drain_all(self, stream) -> None:  # noqa: ANN001
        stream.drain()
        for sat in satellites.connected():
            sat.drain()

    def _sat_detector(self, sat):  # noqa: ANN001, ANN202
        if sat.detector is None:
            if self._satellite_detector is not None:
                sat.detector = self._satellite_detector()
            else:
                from speech.wake import WakeDetector
                sat.detector = WakeDetector()
                sat.detector._ensure_loaded()  # noqa: SLF001
        return sat.detector

    def _sat_heard_wake(self, sat, frame: np.ndarray) -> float | None:  # noqa: ANN001
        """A satellite's own wake word check (same threshold and streak as
        the desk mic). The score when it fired, else None."""
        from speech.wake import wake_threshold
        try:
            scores = self._sat_detector(sat)._model.predict(frame)  # noqa: SLF001
        except Exception:  # noqa: BLE001
            log.exception("Satellite %s: wake word predict() failed", sat.name)
            return None
        top = max(scores.values(), default=0.0)
        if top < wake_threshold():
            sat.wake_hits = 0
            self._note_near_miss(sat.name, top, fired=False)
            return None
        sat.wake_hits += 1
        try:
            needed = max(1, int(os.getenv("WAKE_CONSECUTIVE", "2")))
        except ValueError:
            needed = 2
        if sat.wake_hits < needed:
            self._note_near_miss(sat.name, top, fired=False)
            return None
        self._note_near_miss(sat.name, top, fired=True)
        log.info("Wake word fired on satellite %s (score=%.2f)", sat.name, top)
        sat.wake_hits = 0
        return top

    def _note_near_miss(self, mic: str, top: float, *, fired: bool) -> None:
        """Log a wake word that almost fired, so misses can be tuned
        (Nick, 2026-11-19: "sometimes Hey JARVIS doesn't hear me the first
        time"; a miss used to leave no trace). A burst of frames scoring at
        least ``WAKE_NEAR_MISS`` x the threshold (default 0.6) that ends
        without firing logs one line with its peak and how many frames
        cleared the threshold (a 1-frame peak means ``WAKE_CONSECUTIVE``
        cut it). At most one line per mic every 10 s, so TV chatter can't
        flood the log."""
        from speech.wake import wake_threshold
        threshold = wake_threshold()
        if fired:
            self._near.pop(mic, None)
            return
        try:
            ratio = float(os.getenv("WAKE_NEAR_MISS", "0.6"))
        except ValueError:
            ratio = 0.6
        if ratio <= 0:
            return
        if top >= threshold * ratio:
            peak, over = self._near.get(mic, (0.0, 0))
            self._near[mic] = (max(peak, top), over + (top >= threshold))
            return
        burst = self._near.pop(mic, None)
        if burst is None:
            return
        now = time.monotonic()
        if now - self._near_logged.get(mic, -1e9) < 10.0:
            return
        self._near_logged[mic] = now
        log.info("Wake near-miss on %s: peak %.2f (threshold %.2f), %d frame(s) over, %s needed",
                 mic, burst[0], threshold, burst[1], os.getenv("WAKE_CONSECUTIVE", "2"))

    def _reset_detectors(self) -> None:
        self.detector.reset()
        self._wake_hits = 0
        for sat in satellites.connected():
            if sat.detector is not None:
                sat.detector.reset()
            sat.wake_hits = 0

    @staticmethod
    def _sound(name: str, wait: bool = False) -> None:
        """A room-voice sound: the desk speaker, and every satellite with it."""
        if satellites.connected():
            satellites.sound_everywhere(name, wait=wait)
        elif wait:
            room_sounds.play(name, wait=True)
        else:
            room_sounds.play(name)

    @staticmethod
    def _voice_out(text: str, cache: bool | str, interrupt: threading.Event | None) -> None:
        """Say ``text`` in the room: the desk speaker alone (TTS's own path,
        with its cache), or with satellites, every speaker at once."""
        if satellites.connected():
            satellites.say_everywhere(text, interrupt)
            return
        from speech.tts import speak
        speak(text, cache=cache)

    @staticmethod
    def _stop_output() -> None:
        from speech.tts import stop_playback
        stop_playback()
        satellites.stop_all()

    def _wait_for_wake(self, stream: MicStream) -> bool:
        """Listen on the desk mic and every satellite. The first mic to hear
        "Hey JARVIS" opens a short window (``SATELLITE_ARBITRATION_MS``) for
        the others; the highest score wins and becomes ``self._source``.
        With no satellites connected it's the desk mic alone, no delay."""
        self._source = None
        self._quiet_listen = False
        self._reset_detectors()
        candidates: list[tuple[float, object]] = []  # (score, satellite or None for the desk)
        deadline = 0.0
        while not self.stop.is_set():
            self._duties(stream)
            if self._enroll_turn():
                return True
            sats = satellites.connected()
            frame = stream.read(timeout=0.05 if sats or candidates else 0.5)
            if frame is not None and desk_mic_on():  # DESK_MIC=0: the frame is just drained
                self._learn_noise(frame)
                if self._heard_wake(frame):
                    candidates.append((self._last_wake_score, None))
            for sat in sats:
                while (sat_frame := sat.read(0)) is not None:
                    sat.learn_noise(sat_frame)
                    score = self._sat_heard_wake(sat, sat_frame)
                    if score is not None:
                        candidates.append((score, sat))
            if not candidates:
                continue
            if not deadline:
                deadline = time.monotonic() + (_seconds("SATELLITE_ARBITRATION_MS", 350) / 1000 if sats else 0)
            if time.monotonic() < deadline:
                continue
            score, winner = max(candidates, key=lambda c: c[0])
            candidates, deadline = [], 0.0
            if len(sats):
                log.info("Wake word: %s answers (score %.2f)", getattr(winner, "name", "desk"), score)
            if self._ringing_since is not None or self._wake_ringing():  # "Hey JARVIS" while ringing: that's stop
                self._dismiss_alarms()
                self._reset_detectors()
                continue
            self._source = winner
            return True
        return False

    def _enroll_turn(self) -> bool:
        """While enrolling from the iPad: take the next line on the chosen mic
        without the wake word (the listen tone only the first time)."""
        mic = self._enroll_mic
        if mic is None:
            return False
        from brain import speaker_id
        if not speaker_id.enrolling():
            self._enroll_mic = None
            return False
        source = None if mic == "desk" else satellites.get(mic)
        if mic != "desk" and (source is None or not source.connected):
            return False  # the iPad dropped: wait for it (or "Hey JARVIS")
        self._source = source
        self._quiet_listen, self._enroll_started = self._enroll_started, True
        return True

    def _other_mics(self, seconds: float) -> dict[str, np.ndarray]:
        """The same moment on every mic but the one that answered, for voice
        ID: any mic that knows Nick's voice counts (``speaker_id.identify``)."""
        source = self._source
        clips: dict[str, np.ndarray] = {}
        try:
            if source is not None and getattr(self, "stream", None) is not None and desk_mic_on():
                clips["desk"] = self.stream.get_recent_audio(seconds)
            for sat in satellites.connected():
                if sat is not source:
                    clips[sat.name] = sat.get_recent_audio(seconds)
        except Exception:  # noqa: BLE001 - the answering mic alone still decides
            log.debug("Voice ID: other mics unavailable", exc_info=True)
        return {name: clip for name, clip in clips.items() if clip.size}

    def enroll_from(self, mic: str) -> None:
        self._enroll_mic, self._enroll_started = mic, False

    # --- alarms, reminders, broadcasts ------------------------------------------

    def _duties(self, stream: MicStream) -> None:
        """Between wake-word frames: ring timers, speak what's due."""
        now = time.monotonic()
        if now >= self._next_duties:
            self._next_duties = now + 1.0
            try:
                due = list(self.runtime.pop_due_reminders())
            except Exception:  # noqa: BLE001
                log.debug("pop_due_reminders failed", exc_info=True)
                due = []
            for item in due:
                self._deliver(item)
            while self._broadcasts:
                self._chime_and_say(self._broadcasts.popleft())
        if self._ringing_since is None and self._wake_ringing():
            # Wake-up backup (brain/wake_alarm.py): the TV didn't come on.
            if now >= self._next_ring:
                self._next_ring = now + 3.5
                level = room_volume.ring_alarm()  # ROOM_ALARM_VOLUME, never the night level
                room_sounds.play("alarm")
                satellites.ring_all("alarm", level=level)  # the nightstand iPad is right by the bed
        if self._ringing_since is not None:
            if not self._alarming() or now - self._ringing_since > _seconds("ROOM_ALARM_RING_S", 120):
                self._ringing_since = None
                voice_presence.update("idle")
            elif now >= self._next_ring:
                self._next_ring = now + 3.5
                room_volume.prepare()
                self._sound("alarm")
        if self._spoke:
            self._spoke = False
            self._drain_all(stream)  # don't hear ourselves as the wake word
            self._reset_detectors()

    def _deliver(self, item) -> None:  # noqa: ANN001
        from brain.reminders import Reminder
        from brain.timers import Timer
        from speech import quick_answers
        if isinstance(item, Timer):
            label = quick_answers.timer_label(item.message)
            log.info("Timer ringing: %s", item.id)
            self._ringing_since = time.monotonic()
            self._next_ring = 0.0
            room_volume.prepare()
            self._sound("alarm", wait=True)
            self._say(f"Sir, your {label} timer is done." if label else "Sir, your timer is done.")
            voice_presence.update("speaking", reply="Time's up")
        elif away_hush():
            log.info("Room is away (Peace, lights off): not saying %s", type(item).__name__)
        elif isinstance(item, Reminder):
            self._chime_and_say(f"Reminder, sir: {item.message}")
        elif not room_volume.quiet_now() and os.getenv("ROOM_ANNOUNCEMENTS", "1").strip().lower() not in (
                "0", "off", "false", "no"):
            self._chime_and_say(str(getattr(item, "message", "") or ""))

    def _chime_and_say(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        room_volume.prepare()
        self._sound("chime", wait=True)
        self._say(text)
        voice_presence.update("idle")

    @staticmethod
    def _wake_ringing() -> bool:
        from brain import wake_alarm
        return wake_alarm.ringing()

    def _alarming(self) -> list:
        from brain import timers
        try:
            return [t for t in timers.active_timers() if t.alarming]
        except Exception:  # noqa: BLE001
            return []

    def _dismiss_alarms(self, lights: bool = True) -> bool:
        from brain import timers, wake_alarm
        if self._wake_ringing():
            wake_alarm.im_up(lights=lights)  # stops the ring, lights on (unless kept), TV wake screen closes
            log.info("Dismissed the wake-up backup ring")
            self._sound("done")
            voice_presence.update("idle")
            return True
        ringing = self._alarming()
        for t in ringing:
            timers.dismiss_timer(t.id)
        self._ringing_since = None
        if ringing:
            log.info("Dismissed %d ringing timer(s)", len(ringing))
            self._sound("done")
            voice_presence.update("idle")
        return bool(ringing)

    def broadcast(self, text: str) -> None:
        self._broadcasts.append(text)

    # --- speaking (with barge-in) ------------------------------------------------

    def _speak(self, text: str, cache: bool | str = False) -> bool:
        """Say ``text``; True if Nick cut in with the wake word."""
        self.last_reply = text
        return self._play(lambda interrupt: self._voice_out(text, cache, interrupt))

    def _play(self, say) -> bool:  # noqa: ANN001
        """``_play_now`` with the room music (``speech/room_music.py``) out of the way."""
        from speech import room_music
        with room_music.hold():
            return self._play_now(say)

    def _play_now(self, say) -> bool:  # noqa: ANN001
        """Run ``say(interrupt_event)`` while listening for a barge-in; True if
        Nick cut in with the wake word. The event is set by a barge-in or a
        hush, so a reply spoken a sentence at a time stops between sentences
        too, not only mid-clip."""
        room_volume.prepare()
        stream = self._in()
        if self._hushed.is_set():
            return False
        if stream is None or os.getenv("VOICE_BARGE_IN", "1").strip().lower() in ("0", "off", "false", "no"):
            say(self._hushed)  # a hush is the only way to stop it
            return False
        interrupt = threading.Event()
        done = threading.Event()

        def run() -> None:
            try:
                say(interrupt)
            finally:
                done.set()

        threading.Thread(target=run, name="room-voice-speak", daemon=True).start()
        self._reset_detectors()  # the satellites' too, not only the desk's
        stream.drain()
        while not done.is_set() and not self.stop.is_set():
            if self._hushed.is_set():  # synthesis may finish after the tap's stop: keep it quiet
                interrupt.set()
                self._stop_output()
                done.wait(0.1)
                continue
            frame = stream.read(timeout=0.1)
            if frame is not None and self._heard_barge_in(frame):
                log.info("Barge-in: stopped speaking")
                interrupt.set()
                self._stop_output()
                done.wait(2)
                self._reset_detectors()
                return True
        return False

    def _heard_barge_in(self, frame: np.ndarray) -> bool:
        """The wake word on this exchange's mic while JARVIS talks.

        Not on an iPad satellite unless ``VOICE_SATELLITE_BARGE_IN=1``: its mic
        has no echo cancellation and sits next to its own speaker, so JARVIS's
        voice set the wake word off within a second of him starting to talk
        (6 of 20 spoken replies on the bed iPad, 2026-11-23..28), cutting him
        off mid-answer and ending the exchange. A tap on the iPad still hushes him."""
        source = self._source
        if source is not None and source.connected:
            if os.getenv("VOICE_SATELLITE_BARGE_IN", "0").strip().lower() not in ("1", "on", "true", "yes"):
                return False
            return self._sat_heard_wake(source, frame) is not None
        return self._heard_wake(frame)

    def _learn_noise(self, frame: np.ndarray) -> None:
        """Track the room's background level while nobody's talking to JARVIS
        (a slow average, so a word now and then barely moves it)."""
        level = rms(frame)
        self._noise = level if self._noise == 0.0 else self._noise * 0.98 + min(level, self._noise * 3) * 0.02

    def _speech_level(self) -> float:
        """RMS that counts as speech: a few times the room's background, never
        stricter than MIC_RMS_THRESHOLD (a mic across the room is quiet)."""
        ceiling = rms_threshold()  # live: JARVIS may have retuned it
        source = self._source
        noise = source.noise if source is not None and source.connected else self._noise
        if noise <= 0:
            return ceiling
        floor = _seconds("VOICE_MIN_RMS", 90)
        return min(ceiling, max(floor, noise * _seconds("VOICE_NOISE_RATIO", 2.5)))

    def _capture(self, stream: MicStream, preroll: np.ndarray | None, start_timeout: float) -> np.ndarray | None:
        """One utterance, captioned live; None if nobody spoke."""
        silence_end = int(_seconds("VOICE_SILENCE_END_MS", 1000) / FRAME_MS)
        min_frames = int(_seconds("VOICE_MIN_UTTERANCE_MS", 1000) / FRAME_MS)
        max_frames = int(_seconds("VOICE_MAX_UTTERANCE_S", 15) * 1000 / FRAME_MS)
        start_frames = int(start_timeout * 1000 / FRAME_MS)
        # Speech before the wake word ("game time, Jarvis"): the preroll minus the wake word itself.
        loud = self._speech_level()
        before_wake = None
        if preroll is not None and preroll.size > SAMPLE_RATE:
            head = preroll[: -int(SAMPLE_RATE * 0.9)]
            if any(rms(head[i:i + 1280]) > loud for i in range(0, head.size, 1280)):
                before_wake = preroll
        if before_wake is not None:
            start_frames = min(start_frames, int(1200 / FRAME_MS))  # it was said already: don't wait long

        frames: list[np.ndarray] = []
        lead_in: deque[np.ndarray] = deque(maxlen=3)  # the quiet start of the first word
        started, quiet, waited, peak = False, 0, 0, 0.0
        captions = _LiveCaptions(self.live, before_wake)
        try:
            for _ in range(max_frames):
                if self.stop.is_set() or self._hushed.is_set():
                    return None
                frame = stream.read(timeout=0.5)
                if frame is None:
                    continue
                level = rms(frame)
                peak = max(peak, level)
                voiced = level > loud
                if not started:
                    if voiced:
                        started = True
                        frames.extend(lead_in)
                        frames.append(frame)
                    else:
                        lead_in.append(frame)
                        waited += 1
                        if waited >= start_frames:
                            break
                    continue
                frames.append(frame)
                captions.feed(frames)
                quiet = 0 if voiced else quiet + 1
                if quiet >= silence_end and len(frames) >= min_frames:
                    break
        finally:
            captions.stop()
        if frames:
            log.info("Room voice captured %.1f s (peak %.0f, room %.0f, speech above %.0f)",
                     len(frames) * FRAME_MS / 1000, peak, self._noise, loud)
            audio = np.concatenate(frames)
            return np.concatenate([before_wake, audio]) if before_wake is not None else audio
        return before_wake

    def _handle(self, audio: np.ndarray) -> bool:
        """Transcribe and act. True keeps a follow-up window open."""
        from brain import speaker_id, voice_trust
        from speech import good_morning, goodnight, quick_answers, quick_commands
        voice_presence.update("thinking")
        if speaker_id.enrolling():  # "learn my voice": this sentence is a sample, not a command
            source = self._source  # the satellite that heard it gets its own print
            said = speaker_id.take_sample(audio, getattr(source, "name", None) if source is not None else None)
            voice_presence.update("speaking", reply=said)
            self._speak(said)
            voice_presence.update("idle")
            return speaker_id.enrolling()  # keep listening without the wake word until done
        started = time.perf_counter()
        # Whose voice it is (40-80 ms of CPU) is worked out while the
        # transcript is on its way back from the cloud, not after it.
        verdict: list = []

        also = self._other_mics(len(audio) / SAMPLE_RATE)

        def who() -> None:
            try:
                verdict.append(speaker_id.identify(audio, also=also) if also else speaker_id.identify(audio))
            except Exception:  # noqa: BLE001 - decided below: an unknown voice is a guest
                log.exception("Voice ID failed")

        identifying = threading.Thread(target=who, name="voice-id", daemon=True)
        identifying.start()
        text = strip_wake_word(self.final.transcribe(audio)).strip()
        log.info("Room voice heard %r (%.0f ms)", text, (time.perf_counter() - started) * 1000)
        identifying.join()
        if self._hushed.is_set():
            return False
        voice_presence.update(transcript=text)
        if not text:
            voice_presence.update("idle")
            return False
        # Nick, or a guest who can't use locked tools.
        speaker = verdict[0] if verdict else voice_trust.guest("voice ID failed")
        if _sounds_like_the_tv(text, speaker):
            # The film said something like "Jarvis" (Hunger Games, 2026-11-19):
            # nobody in the room talked, so say nothing at all.
            log.info("Room voice ignored %r: TV playing, voice score %.2f, no 'Jarvis'", text, speaker.score or 0.0)
            voice_presence.update("idle")
            return False

        # A staged proposal (a trade, a fix) is waiting on a bare "yes": the
        # answer goes to the gate, never to a fast path that would leave it armed.
        routed = self._answer_to_proposal(text, speaker)
        if routed is not None:
            return routed

        if (self._alarming() or self._wake_ringing()) and _DISMISS.search(text.lower()):
            if self._wake_ringing() and not speaker.verified:
                # Nick's wake-up is his to end: a guest's "stop" doesn't count as him being up.
                log.info("Wake-up ring: ignored a guest's dismissal (%s)", speaker.reason)
                self._say(_GUEST_ALARM_LINE)
                voice_presence.update("idle")
                return False
            self._dismiss_alarms(lights=not _KEEP_LIGHTS.search(text.lower()))
            voice_presence.update("idle")
            return False

        if good_morning.is_good_morning(text) and speaker.verified:
            good_morning.run(self._say)
            voice_presence.update("idle")
            return False

        try:
            answer = quick_answers.answer(text, self.last_reply)
        except Exception:  # noqa: BLE001
            log.exception("Quick answer failed for %r", text)
            answer = None
        if answer is not None:
            log.info("Room voice quick answer: %s", answer.kind)
            if answer.stop:
                self._dismiss_alarms()
                self._stop_output()
                voice_presence.update("idle")
                return False
            if answer.say:
                voice_presence.update("speaking", reply=answer.say)
                self._barged = self._speak(answer.say, cache="auto")
                voice_presence.update("idle")
                return False
            self._finish(answer.sound or "done", "")
            return False

        if goodnight.is_goodnight(text):
            # A guest gets the Goodnight scene but not the alarm question: only
            # Nick moves or skips his wake-up (with voice ID off, everyone is Nick).
            outcome = goodnight.run(self._say, self._listen_for_answer, self._lights_out,
                                    ask_alarm=speaker.verified)
            log.info("Goodnight routine: alarm %s", outcome)
            voice_presence.update("idle")
            return False

        try:
            quick = quick_commands.run(text)
        except Exception:  # noqa: BLE001
            log.exception("Quick command failed for %r", text)
            quick = None
        if quick is not None:
            log.info("Room voice quick command: %s ok=%s %s", quick.action, quick.ok, quick.error)
            self._finish("done" if quick.ok else "error", "" if quick.ok else "That didn't work, sir.")
            return False

        shortcut = voice_shortcuts.lookup(text)
        if shortcut is not None:  # learned from how Claude handled this phrase before
            from brain import tool_health, tools
            with voice_trust.speaking(speaker):
                result = tools.execute_tool(*shortcut)
            worked = not tool_health.looks_like_failure(result) and not result.startswith("Tool error")
            voice_shortcuts.used(text, worked)
            log.info("Room voice shortcut %r -> %s: %s", text, shortcut[0], result[:120])
            self._finish("done" if worked else "error", "" if worked else "That didn't work, sir.")
            return False

        return self._converse(text, speaker)

    def _answer_to_proposal(self, text: str, speaker) -> bool | None:  # noqa: ANN001
        """While a confirm-gate "yes" is armed in the room session: a yes or a
        code goes to the model turn (the gate there checks who may approve,
        and money needs a voiceprint match); "cancel" / "never mind" / "forget
        it" cancels it out loud; anything else disarms it and carries on down
        the normal paths. None: nothing armed, or the utterance carries on."""
        from brain import confirm_gate, voice_trust
        session = getattr(self.runtime, "room_session_id", None)
        if not isinstance(session, str) or not confirm_gate.awaiting_yes(session):
            return None
        kind = confirm_gate.reply_kind(text)
        if kind in ("yes", "codes"):
            log.info("Room voice: %r answers a staged proposal", text)
            return self._converse(text, speaker)
        if kind == "cancel" and speaker.verified:
            with voice_trust.speaking(speaker):
                said = confirm_gate.conversation_action(text, session)
            if self._alarming() or self._wake_ringing():
                self._dismiss_alarms()
            if said:
                voice_presence.update("speaking", reply=said)
                self._speak(said)
            voice_presence.update("idle")
            return False
        # Anything else (or a guest's "cancel"): no longer armed, so a later
        # "okay" can't approve it; it stays open for "approve <code>" or the app.
        confirm_gate.conversation_action(text, session, handled=True)
        return None

    def _converse(self, text: str, speaker) -> bool:  # noqa: ANN001
        """A model turn in the room session; True keeps a follow-up window open."""
        from brain import voice_trust
        if _streaming_enabled() and getattr(self.runtime, "brain_online", False):
            return self._converse_streamed(text, speaker)
        try:
            with voice_trust.speaking(speaker):
                reply = self.runtime.respond(text, spoken=True, room=True)
        except Exception:  # noqa: BLE001
            log.exception("Room voice turn failed")
            self._finish("error", "Something went wrong, sir.")
            return False
        if self._hushed.is_set():  # tapped while he was thinking: keep the answer to himself
            log.info("Room voice reply dropped after a hush: %r", reply[:80])
            return False
        return self._answer(text, reply)

    def _answer(self, text: str, reply: str) -> bool:
        """Say a finished reply (or play the jingle for a bare "Done." after a
        tool); True keeps a follow-up window open."""
        if self.runtime.last_used_tools and reply.strip().lower().rstrip(".!") in _JINGLE_REPLIES:
            self._learn(text)
            self._finish("done", "")
            return False
        voice_presence.update("speaking", reply=reply)
        self._barged = self._speak(reply, cache="auto")  # a reply said before replays without synthesis
        voice_presence.update("idle")
        return self._wants_follow_up(reply)

    def _wants_follow_up(self, reply: str) -> bool:
        # A question or a chat keeps listening briefly; a finished task doesn't,
        # unless it asked something ("which one?") or waits on Nick's yes.
        from brain import confirm_gate
        asked = "?" in reply or confirm_gate.awaiting_yes(self.runtime.room_session_id)
        return (asked or not self.runtime.last_used_tools) and not self._barged

    def _converse_streamed(self, text: str, speaker) -> bool:  # noqa: ANN001
        """A model turn spoken sentence by sentence while Claude is still
        writing the rest (``STREAMING_TTS``), so a long answer starts as soon
        as its first sentence exists instead of after the last one.

        One worker thread runs the whole turn: the runtime's turn lock is
        re-entrant (owned by the thread that took it) and voice trust is a
        context variable, so neither may hop threads mid-turn. It always
        drains the reply, even after a hush or barge-in, so history keeps
        what was said. A reply that is one sentence (or "Done.") ends before
        anything is spoken and takes the normal path: jingle, cache, presence.
        """
        import queue

        from brain import voice_trust
        from speech.tts import _split_ready_sentences, speak_stream

        fragments: queue.Queue = queue.Queue()
        parts: list[str] = []
        end = object()
        failed = threading.Event()

        def produce() -> None:
            try:
                with voice_trust.speaking(speaker):
                    for fragment in self.runtime.respond_streaming(text, spoken=True, room=True):
                        if fragment:
                            parts.append(fragment)
                            fragments.put(fragment)
            except Exception:  # noqa: BLE001
                log.exception("Room voice turn failed")
                failed.set()
            finally:
                fragments.put(end)

        threading.Thread(target=produce, name="room-voice-turn", daemon=True).start()

        head, finished = "", False
        while True:  # thinking: wait for a whole first sentence (or the end)
            item = fragments.get()
            if item is end:
                finished = True
                break
            head += item
            if _split_ready_sentences(head)[0]:
                break

        if failed.is_set() and not head.strip():
            self._finish("error", "Something went wrong, sir.")
            return False
        if self._hushed.is_set():
            log.info("Room voice reply dropped after a hush: %r", head[:80])
            return False
        if finished:
            return self._answer(text, head) if head.strip() else False

        def rest():
            yield head
            while (item := fragments.get()) is not end:
                yield item
            voice_presence.update(reply="".join(parts).strip())

        log.info("Room voice streaming its reply: %r…", head[:60])
        voice_presence.update("speaking", reply=head.strip())
        if satellites.connected():
            self._barged = self._play(lambda interrupt: satellites.say_stream_everywhere(rest(), interrupt))
        else:
            self._barged = self._play(lambda interrupt: speak_stream(rest(), interrupt_event=interrupt))
        self.last_reply = "".join(parts).strip()
        voice_presence.update("idle")
        if self._barged or self._hushed.is_set():
            return False  # the turn finishes writing in the background
        return self._wants_follow_up(self.last_reply)

    def _learn(self, text: str) -> None:
        """A simple action Claude did for this phrase: maybe now a shortcut."""
        try:
            if voice_shortcuts.observe(text, self.runtime.last_turn_tools):
                log.info("Room voice learned a shortcut: %r", text)
                self.runtime.record_event(kind="notice", source="room-voice", title="Learned a voice shortcut",
                                          detail=f'"{voice_shortcuts.normalize(text)}" now runs instantly.')
        except Exception:  # noqa: BLE001
            log.exception("Shortcut learning failed")

    # --- for routines that hold a short conversation (goodnight) ---------------

    def _say(self, text: str) -> None:
        if self._hushed.is_set():
            return
        voice_presence.update("speaking", reply=text)
        room_volume.prepare()
        self.last_reply = text
        from speech import room_music
        with room_music.hold():
            self._voice_out(text, True, self._hushed)  # routine lines repeat: instant from the second time
        self._spoke = True

    def _listen_for_answer(self) -> str | None:
        """One reply, no wake word needed; None if Nick says nothing."""
        self._in().drain()  # what's queued is JARVIS's own question, not the answer
        voice_presence.update("listening")
        audio = self._capture(self._in(), None, start_timeout=_seconds("VOICE_FOLLOWUP_S", 8.0))
        if audio is None:
            return None
        voice_presence.update("thinking")
        text = strip_wake_word(self.final.transcribe(audio)).strip()
        voice_presence.update(transcript=text)
        log.info("Room voice answer %r", text)
        return text

    def _lights_out(self) -> None:
        """HA's Goodnight scene, in the background so "Sleep well" isn't kept waiting."""
        from app import status_hub

        def run() -> None:
            try:
                scenes = status_hub.home_scenes().get("scenes", [])
                scene = next((s for s in scenes if s["entity_id"] == "scene.goodnight"
                              or s["name"].lower().replace(" ", "") == "goodnight"), None)
                if scene is None:
                    log.warning("Goodnight routine: no Goodnight scene in Home Assistant")
                    return
                status_hub.activate_scene(scene["entity_id"])
            except Exception:  # noqa: BLE001
                log.exception("Goodnight scene failed")

        threading.Thread(target=run, name="goodnight-scene", daemon=True).start()

    def _finish(self, phase: str, reply: str) -> None:
        voice_presence.update(phase, reply=reply)
        room_volume.prepare()
        self._sound("done" if phase == "done" else "error", wait=True)
        time.sleep(0.6)  # long enough for a screen to show the tick
        voice_presence.update("idle")


class _LiveCaptions:
    """Re-transcribes the utterance so far with the tiny model, at most one
    pass at a time, and publishes it as the live transcript."""

    def __init__(self, model, before: np.ndarray | None) -> None:  # noqa: ANN001
        self.model, self.before = model, before
        self.busy = threading.Lock()
        self.last_len = 0
        self.stopped = False

    def feed(self, frames: list[np.ndarray]) -> None:
        if self.model is None or self.stopped or len(frames) - self.last_len < 6:  # ~0.5 s of new audio
            return
        if not self.busy.acquire(blocking=False):
            return
        self.last_len = len(frames)
        audio = np.concatenate(frames)
        if self.before is not None:
            audio = np.concatenate([self.before, audio])
        threading.Thread(target=self._run, args=(audio,), daemon=True).start()

    def _run(self, audio: np.ndarray) -> None:
        try:
            text = strip_wake_word(self.model.transcribe(audio)).strip()
            # A late pass must not overwrite the final transcript.
            if text and not self.stopped and voice_presence.current()["phase"] == "listening":
                voice_presence.update(transcript=text)
        except Exception:  # noqa: BLE001
            log.debug("live caption failed", exc_info=True)
        finally:
            self.busy.release()

    def stop(self) -> None:
        self.stopped = True


_voice: RoomVoice | None = None


def start(runtime) -> RoomVoice | None:  # noqa: ANN001
    """Start the room voice thread once, if ROOM_VOICE is on."""
    global _voice
    if _voice is not None or not enabled():
        return _voice
    _voice = RoomVoice(runtime)
    threading.Thread(target=_voice.run_forever, name="room-voice", daemon=True).start()
    from speech import room_music
    room_music.start()  # Spotify on every room speaker, when ROOM_MUSIC=1 and librespot is installed
    from brain import event_bus
    event_bus.subscribe("room", _on_alert)
    return _voice


def stop() -> None:
    from speech import room_music
    room_music.stop()
    if _voice is not None:
        _voice.stop.set()


def hush() -> bool:
    """End the room voice's current exchange; False when idle or not running."""
    return _voice.hush() if _voice is not None else False


def announce(text: str) -> bool:
    """Speak ``text`` on the room speaker (with a chime) at the next pause;
    False when the room voice isn't running here."""
    text = (text or "").strip()
    if _voice is None or not text:
        return False
    _voice.broadcast(text[:400])
    return True


def enroll_from(mic: str) -> bool:
    """Teach JARVIS my voice from the iPad: arm voice ID enrolment for ``mic``
    ("desk" or a satellite's name) and listen there for the lines, no wake
    word needed. False when the room voice isn't running here."""
    from brain import speaker_id
    if _voice is None:
        return False
    speaker_id.start_enrollment(mic)
    _voice.enroll_from(mic)
    return True


def _alert_line(title: str, message: str) -> str:
    """What the room hears for an alert: the message's first two sentences
    (it usually names the subject), else the title."""
    text = (message or "").strip() or (title or "").strip()
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(sentences[:2])[:300]


def away_hush() -> bool:
    """Peace scene, lights all off (``status_hub.room_away``): the room keeps
    its own counsel. ``ROOM_AWAY_MUTE=0`` turns this off."""
    if os.getenv("ROOM_AWAY_MUTE", "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    from app import status_hub
    return status_hub.room_away()


def _on_alert(alert) -> None:  # noqa: ANN001 - brain.event_bus.Alert
    """Bus subscriber: an alert that buzzes the phone is also said in the
    room (chime first, desk and iPads together), so a notification sound
    never comes without words. Not passive ones, not the wake-up alarm (it
    has its own ring), not in quiet hours, not while the room is away
    (``away_hush``), and not from a source in ``ROOM_SILENT_ALERT_SOURCES``
    (default ``investing,schwab``: money news reaches the phone, never the
    speaker; Nick got read market-open drops in bed); ``ROOM_ALERTS=0``
    turns it off."""
    if _voice is None or not alert.push or alert.grouping.get("passive"):
        return
    if alert.kind.startswith("wake"):
        return
    silent = os.getenv("ROOM_SILENT_ALERT_SOURCES", "investing,schwab")
    if str(alert.source or "").strip().lower() in {s.strip().lower() for s in silent.split(",") if s.strip()}:
        return
    if os.getenv("ROOM_ALERTS", "1").strip().lower() in ("0", "off", "false", "no"):
        return
    if room_volume.quiet_now() or away_hush():
        return
    line = _alert_line(alert.title, alert.message)
    if line:
        _voice.broadcast(line)
