"""2026-11-29: 'everything but the fan off', the Candle Warmer's aliases,
and Spotify on every room speaker (speech/room_music.py)."""
import os
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from app import status_hub
from brain import tools, voice_trust
from integrations import spotify
from speech import quick_commands, room_music

ENTITIES = [
    {"entity_id": "fan.nicks_fan", "friendly_name": "Nick's Fan", "domain": "fan", "state": "on"},
    {"entity_id": "light.nicks_fan", "friendly_name": "Nick's Fan Light", "domain": "light", "state": "on"},
    {"entity_id": "light.lamp", "friendly_name": "Lamp", "domain": "light", "state": "on"},
    {"entity_id": "light.desk_lights_2", "friendly_name": "Desk Lights", "domain": "light", "state": "off"},
    {"entity_id": "switch.scentsy_socket_1", "friendly_name": "Candle Warmer", "domain": "switch", "state": "on"},
    # Never switched in bulk: the Wii U (Nick's rule) and anything not a light, fan or plug.
    {"entity_id": "switch.wii_u", "friendly_name": "Wii U", "domain": "switch", "state": "on"},
    {"entity_id": "media_player.room_tv", "friendly_name": "Room TV", "domain": "media_player", "state": "on"},
]


class AllOffExceptTests(unittest.TestCase):
    def setUp(self) -> None:
        for name, value in (("home_entities", {"entities": ENTITIES}), ("home_scenes", {"scenes": []})):
            p = patch.object(status_hub, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        control = patch.object(status_hub, "home_control", return_value={})
        self.control = control.start()
        self.addCleanup(control.stop)

    def off(self) -> set:
        return {c.args[0] for c in self.control.call_args_list}

    def test_everything_but_the_fan(self) -> None:
        for said in ("Everything but fan off", "turn off everything except the fan", "everything off except my fan"):
            self.control.reset_mock()
            result = quick_commands.run(said)
            self.assertTrue(result and result.ok, said)
            self.assertEqual(self.off(), {"light.nicks_fan", "light.lamp", "switch.scentsy_socket_1"}, said)

    def test_two_kept_and_unknown_goes_to_the_conversation(self) -> None:
        quick_commands.run("turn off everything except the fan and the lamp")
        self.assertEqual(self.off(), {"light.nicks_fan", "switch.scentsy_socket_1"})
        self.control.reset_mock()
        self.assertIsNone(quick_commands.run("everything off except the toaster"))
        self.control.assert_not_called()

    def test_candle_warmer_aliases(self) -> None:
        for said in ("Hey, Jarvis, turn my Sensei off", "turn off the scentsy", "sensi plug off", "candle warmer off"):
            self.control.reset_mock()
            self.assertTrue(quick_commands.run(said).ok, said)
            self.assertEqual(self.off(), {"switch.scentsy_socket_1"}, said)


class RoomMusicTests(unittest.TestCase):
    def test_stereo_to_mono_and_gain(self) -> None:
        stereo = np.array([1000, 3000, -2000, 0], dtype=np.int16).tobytes()
        self.assertEqual(np.frombuffer(room_music._mono(stereo), dtype=np.int16).tolist(), [2000, -1000])
        half = next(room_music._scaled(iter([np.array([1000], dtype=np.int16).tobytes()]), 0.5))
        self.assertEqual(np.frombuffer(half, dtype=np.int16).tolist(), [500])

    def test_hold_counts_and_releases(self) -> None:
        with room_music.hold():
            self.assertEqual(room_music._holds, 1)
        self.assertEqual(room_music._holds, 0)

    def test_room_voice_turn_plays_on_the_room_speakers(self) -> None:
        with patch.object(room_music, "running", return_value=True), \
                patch.object(spotify, "play_music", return_value="Playing.") as play:
            tools.execute_tool("play_music", {"query": "Rap God Eminem"})  # typed: usual device
            self.assertEqual(play.call_args.kwargs, {})
            with voice_trust.speaking(voice_trust.guest("test", score=0.5)):
                tools.execute_tool("play_music", {"query": "Rap God Eminem"})
            self.assertEqual(play.call_args.kwargs, {"device": room_music.device_name()})
            tools.execute_tool("play_music", {"query": "x", "where": "room"})
            self.assertEqual(play.call_args.kwargs, {"device": room_music.device_name()})

    def test_not_running_keeps_the_usual_device(self) -> None:
        with patch.object(room_music, "running", return_value=False), \
                patch.object(spotify, "play_music", return_value="Playing.") as play, \
                voice_trust.speaking(voice_trust.guest("test", score=0.5)):
            tools.execute_tool("play_music", {"query": "x"})
        self.assertEqual(play.call_args.kwargs, {})

    def test_voice_pause_resumes_unless_it_was_about_music(self) -> None:
        with patch.object(room_music, "_spotify") as call, \
                patch.object(room_music.threading, "Thread", side_effect=lambda target, args, **_: MagicMock(start=lambda: target(*args))):
            room_music._playing.set()
            room_music.pause_for_voice()
            room_music.voice_done()
            self.assertEqual([c.args[0] for c in call.call_args_list], ["pause", "resume"])
            call.reset_mock()
            room_music._playing.set()
            room_music.pause_for_voice()
            room_music.note_music_command()
            room_music.voice_done()
            self.assertEqual([c.args[0] for c in call.call_args_list], ["pause"])
        room_music._playing.clear()
        room_music._interrupt.clear()

    def test_off_without_the_setting(self) -> None:
        with patch.dict(os.environ, {"ROOM_MUSIC": "0"}):
            self.assertFalse(room_music.enabled())
            self.assertFalse(room_music.start())


if __name__ == "__main__":
    unittest.main()
