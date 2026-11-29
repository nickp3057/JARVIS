"""The iPads' island players: GET /api/now-playing and its buttons (2026-11-29)."""
import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app.server as server
from brain import now_playing
from integrations import plex, spotify, tv_remote

TRACK = {"track": "Rap God", "artist": "Eminem", "album": "MMLP2", "album_art_url": "https://i.scdn.co/x",
         "is_playing": True, "device": "NICKS-PC", "progress_ms": 1000, "duration_ms": 363000}
EPISODE = {"type": "episode", "title": "Pilot", "grandparent_title": "The Office", "parent_index": 1, "index": 1,
           "thumb": "/library/metadata/1/thumb", "state": "paused", "view_offset_ms": 5, "duration_ms": 10,
           "player": {"title": "Nick's Room TV", "product": "Plex for Android (TV)", "local": True}}
REMOTE = dict(EPISODE, player={"title": "Friend", "product": "Plex for Android (TV)", "local": False})


class NowPlayingTests(unittest.TestCase):
    def setUp(self) -> None:
        now_playing._forget()
        env = patch.dict(os.environ, {"JARVIS_API_TOKEN": "admin", "LIGHT_SYNC_PLEX_PLAYER": ""})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(server.app)
        self.auth = {"Authorization": "Bearer admin"}

    def test_both_sources(self) -> None:
        with patch.object(spotify, "current_track_structured", return_value=TRACK), \
                patch.object(plex, "is_configured", return_value=True), \
                patch.object(plex, "sessions", return_value=(True, [REMOTE, EPISODE])):
            items = self.client.get("/api/now-playing", headers=self.auth).json()["items"]
        self.assertEqual([i["source"] for i in items], ["spotify", "tv"])
        self.assertEqual(items[0]["title"], "Rap God")
        self.assertTrue(items[0]["playing"])
        self.assertEqual(items[1]["title"], "The Office")
        self.assertEqual(items[1]["subtitle"], "S1 · E1 · Pilot")
        self.assertFalse(items[1]["playing"])

    def test_nothing_and_someone_elses_stream(self) -> None:
        with patch.object(spotify, "current_track_structured", return_value=None), \
                patch.object(plex, "is_configured", return_value=True), \
                patch.object(plex, "sessions", return_value=(True, [REMOTE])):
            self.assertEqual(self.client.get("/api/now-playing", headers=self.auth).json(), {"items": []})

    def test_buttons(self) -> None:
        sp = MagicMock()
        with patch.object(spotify, "_get_client", return_value=sp):
            self.assertEqual(self.client.post("/api/now-playing/spotify/pause", headers=self.auth).status_code, 200)
            self.client.post("/api/now-playing/spotify/next", headers=self.auth)
        sp.pause_playback.assert_called_once()
        sp.next_track.assert_called_once()
        with patch.object(tv_remote, "press", return_value=(True, "ok")) as press:
            self.client.post("/api/now-playing/tv/play", headers=self.auth)
        press.assert_called_once_with("play_pause")
        self.assertEqual(self.client.post("/api/now-playing/tv/explode", headers=self.auth).status_code, 400)

    def test_needs_the_token(self) -> None:
        self.assertEqual(self.client.get("/api/now-playing").status_code, 401)


if __name__ == "__main__":
    unittest.main()
