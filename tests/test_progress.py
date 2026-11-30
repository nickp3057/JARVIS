"""The iPads' progress bars: GET /api/progress (2026-11-29)."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app.server as server
from brain import progress
from integrations import qbittorrent

TORRENTS = [
    {"hash": "a", "name": "Iron.Man.2008.1080p.BluRay.x264", "progress": 0.42, "state": "downloading",
     "dlspeed": 5_200_000, "eta": 600},
    {"hash": "b", "name": "Andor.S01.2160p", "progress": 0.9, "state": "metaDL", "dlspeed": 0, "eta": 8640000},
    {"hash": "c", "name": "Done.2020.1080p", "progress": 1.0, "state": "uploading", "dlspeed": 0, "eta": 0},
    {"hash": "d", "name": "Paused.2020.1080p", "progress": 0.3, "state": "pausedDL", "dlspeed": 0, "eta": -1},
]


class ProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        progress._forget()
        self.addCleanup(progress._forget)
        env = patch.dict(os.environ, {"JARVIS_API_TOKEN": "admin"})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(server.app)
        self.auth = {"Authorization": "Bearer admin"}

    def _get(self, torrents=TORRENTS) -> dict:
        with patch.object(qbittorrent, "is_configured", return_value=True), \
                patch.object(qbittorrent, "torrent_info", return_value=(True, torrents)):
            return self.client.get("/api/progress", headers=self.auth).json()

    def test_only_moving_downloads_nearest_done_first(self) -> None:
        items = self._get()["items"]
        self.assertEqual([i["id"] for i in items], ["dl:b", "dl:a"])
        self.assertEqual(items[1]["title"], "Iron Man")
        self.assertEqual(items[1]["eta_s"], 600)
        self.assertEqual(items[1]["detail"], "5.2 MB/s")
        self.assertIsNone(items[0]["eta_s"])  # qBittorrent's "unknown"

    def test_reported_job_shows_then_finishes(self) -> None:
        progress.report("cleancut", "Cleaning Heat", 0.5, detail="Pass 1 of 2")
        items = self._get([])["items"]
        self.assertEqual(items, [{"id": "job:cleancut", "kind": "job", "title": "Cleaning Heat",
                                  "detail": "Pass 1 of 2", "fraction": 0.5, "eta_s": None}])
        progress.finish("cleancut")
        self.assertEqual(self._get([])["items"], [])

    def test_stale_job_drops_off(self) -> None:
        progress.report("x", "Stuck", 0.1)
        progress._jobs["x"]["_at"] -= progress._STALE_S + 1
        self.assertEqual(self._get([])["items"], [])

    def test_qbittorrent_down_keeps_jobs(self) -> None:
        progress.report("x", "Job", None)
        with patch.object(qbittorrent, "is_configured", return_value=True), \
                patch.object(qbittorrent, "torrent_info", side_effect=RuntimeError("down")):
            items = self.client.get("/api/progress", headers=self.auth).json()["items"]
        self.assertEqual([i["title"] for i in items], ["Job"])

    def test_needs_token(self) -> None:
        self.assertEqual(self.client.get("/api/progress").status_code, 401)


if __name__ == "__main__":
    unittest.main()
