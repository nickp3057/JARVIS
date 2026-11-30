"""Wake near-misses are logged so missed "Hey JARVIS"es can be tuned (2026-11-29)."""
import os
import unittest
from unittest.mock import patch

from speech import room_voice


class NearMissTests(unittest.TestCase):
    def setUp(self) -> None:
        self.voice = room_voice.RoomVoice.__new__(room_voice.RoomVoice)
        self.voice._near, self.voice._near_logged = {}, {}
        env = patch.dict(os.environ, {"WAKE_THRESHOLD": "0.5", "WAKE_NEAR_MISS": "0.6", "WAKE_CONSECUTIVE": "2"})
        env.start()
        self.addCleanup(env.stop)

    def feed(self, mic, scores, fired_last=False):
        for i, s in enumerate(scores):
            self.voice._note_near_miss(mic, s, fired=fired_last and i == len(scores) - 1)

    def test_burst_that_never_fires_logs_its_peak(self) -> None:
        with self.assertLogs(room_voice.log, "INFO") as logs:
            self.feed("bed", [0.1, 0.35, 0.55, 0.42, 0.05])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Wake near-miss on bed: peak 0.55 (threshold 0.50), 1 frame(s) over, 2 needed", logs.output[0])

    def test_quiet_and_fired_bursts_log_nothing(self) -> None:
        with self.assertNoLogs(room_voice.log, "INFO"):
            self.feed("desk", [0.1, 0.2, 0.25, 0.1])          # never near
            self.feed("desk", [0.4, 0.6, 0.7], fired_last=True)  # fired
            self.feed("desk", [0.05])

    def test_one_line_per_mic_every_ten_seconds(self) -> None:
        with self.assertLogs(room_voice.log, "INFO") as logs:
            for _ in range(3):
                self.feed("door", [0.45, 0.0])
            self.feed("bed", [0.45, 0.0])
        self.assertEqual(len(logs.output), 2)

    def test_off_with_zero(self) -> None:
        with patch.dict(os.environ, {"WAKE_NEAR_MISS": "0"}), self.assertNoLogs(room_voice.log, "INFO"):
            self.feed("desk", [0.45, 0.0])


if __name__ == "__main__":
    unittest.main()
