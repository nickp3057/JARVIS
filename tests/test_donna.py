import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app.server as server
import brain.donna as donna


class FakeClient:
    """Plays back scripted responses; records every request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **request):
        self.requests.append(request)
        return self.responses.pop(0)


def text(t, stop="end_turn"):
    return {"content": [{"type": "text", "text": t}], "stop_reason": stop}


def tool(name, args, tid="t1"):
    return {"content": [{"type": "tool_use", "id": tid, "name": name, "input": args}], "stop_reason": "tool_use"}


class DonnaTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = patch.object(donna, "_DB_PATH", Path(self.tmp.name) / "donna.db")
        self.patch.start()
        env = patch.dict("os.environ", {"DONNA_MODEL": "claude-sonnet-5-5", "DONNA_NOTES_MODEL": "claude-haiku-5-5"})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()


class ConversationTests(DonnaTestCase):
    def test_reply_runs_tools_and_keeps_the_session(self):
        client = FakeClient([tool("log_mood", {"score": 4, "note": "tired"}),
                             text("Four's honest. What's weighing most?")])
        out = donna.reply("rough week", client=client)
        self.assertEqual(out["reply"], "Four's honest. What's weighing most?")
        self.assertEqual(donna.moods()[0]["score"], 4)
        first = client.requests[0]
        self.assertEqual(first["model"], "claude-sonnet-5-5")
        self.assertIn("Donna", first["system"][0]["text"])
        self.assertIn("cache_control", first["system"][1])
        names = {t["name"] for t in first["tools"]}
        self.assertTrue({"recall_notes", "update_case_file", "web_search", "web_fetch"} <= names)
        web = [t for t in first["tools"] if t["name"] == "web_search"][0]
        self.assertIn("nhs.uk", web["allowed_domains"])
        # Second message: same session, history sent, nothing older.
        client2 = FakeClient([text("Go on.")])
        again = donna.reply("school mostly", client=client2)
        self.assertEqual(again["session_id"], out["session_id"])
        sent = client2.requests[0]["messages"]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "user"])

    def test_messages_carry_time_and_gap(self):
        with patch.object(donna.time, "time", return_value=1_000_000.0):
            donna.reply("morning", client=FakeClient([text("Hey.")]))
        later = 1_000_000.0 + 4 * 3600
        client = FakeClient([text("<note>Morning hello.</note><case_file>x</case_file>"), text("Welcome back.")])
        with patch.object(donna.time, "time", return_value=later):
            donna.reply("back again", client=client)
            stored = donna.current_session()["messages"][0]["text"]
        sent = client.requests[1]["messages"]
        self.assertEqual(len(sent), 1)  # 4 hours idle: a new session
        first = sent[0]["content"] if isinstance(sent[0]["content"], str) else sent[0]["content"][0]["text"]
        self.assertIn("4 hr since the last message", first)
        self.assertTrue(first.endswith("back again"))
        # Stored text stays clean.
        self.assertEqual(stored, "back again")

    def test_gap_wording(self):
        self.assertEqual(donna._gap(20), "moments")
        self.assertEqual(donna._gap(5 * 60), "5 min")
        self.assertEqual(donna._gap(90 * 60), "1 hr 30 min")
        self.assertEqual(donna._gap(3 * 86400), "3 days")

    def test_context_carries_case_file_notes_and_followups_only(self):
        donna.set_case_file("Nick is a student; brother Jake.")
        client = FakeClient([tool("add_followup", {"text": "Ask about the Jake call"}), text("Got it.")])
        donna.reply("I'll call Jake Friday", client=client)
        self.assertIn("brother Jake", client.requests[0]["system"][1]["text"])
        self.assertEqual(donna.open_followups()[0]["text"], "Ask about the Jake call")

    def test_end_session_writes_note_and_case_file(self):
        donna.reply("hi", client=FakeClient([text("Hey you.")]))
        notes = FakeClient([text("<note>Nick checked in briefly.</note><case_file>Nick: student.</case_file>")])
        self.assertTrue(donna.end_session(client=notes))
        self.assertEqual(notes.requests[0]["model"], "claude-haiku-5-5")
        self.assertEqual(donna.recent_notes()[0]["note"], "Nick checked in briefly.")
        self.assertEqual(donna.case_file(), "Nick: student.")
        self.assertIsNone(donna.current_session())

    def test_idle_session_is_closed_before_a_new_one(self):
        first = donna.reply("hi", client=FakeClient([text("Hey.")]))
        with donna._db() as conn:
            conn.execute("UPDATE sessions SET last_at = ?", (time.time() - donna.IDLE_END_S - 5,))
        client = FakeClient([text("<note>Short hello.</note><case_file>x</case_file>"), text("Welcome back.")])
        second = donna.reply("back again", client=client)
        self.assertNotEqual(second["session_id"], first["session_id"])
        self.assertEqual(donna.recent_notes()[0]["note"], "Short hello.")

    def test_checkin_and_recall(self):
        donna.reply("x", client=FakeClient([tool("schedule_checkin", {"when": "2999-01-01T09:00"}), text("Will do.")]))
        self.assertEqual(len(donna.pending_checkins()), 1)
        with donna._db() as conn:
            conn.execute("UPDATE sessions SET note = 'Talked about the internship offer.'")
        self.assertIn("internship", donna._tool_recall({"query": "internship"}))
        self.assertIn("No earlier", donna._tool_recall({"query": "volcano"}))

    def test_import_and_forget(self):
        client = FakeClient([text("Nick: works and studies; anxious about money.")])
        donna.import_history("A long earlier chat about money, school and family. " * 3, client=client)
        self.assertIn("money", donna.case_file())
        donna.forget_everything()
        self.assertEqual(donna.case_file(), "")


class RouteTests(DonnaTestCase):
    def test_help_me_reply_reads_screenshots_once_and_keeps_the_thread(self):
        client = FakeClient([text("Chat with Sam\nSam: you up?\nNick: yeah"),
                             text('She wants to talk.\n"yeah what\'s up"\n"always, call?"')])
        out = donna.reply("", images=["/9j/AAAA", "iVBORw0KGgo"], client=client)
        read, answer = client.requests
        self.assertEqual(read["model"], "claude-haiku-5-5")
        self.assertEqual([b["source"]["media_type"] for b in read["messages"][0]["content"][:2]],
                         ["image/jpeg", "image/png"])
        sent = answer["messages"][-1]["content"][0]["text"]
        self.assertIn("<shared_texts>\nChat with Sam\nSam: you up?", sent)
        self.assertIn(donna.DEFAULT_ASK, sent)
        self.assertIn("Chat with Sam", out["shared"])
        # The app sees his words and the thread apart; images never stored.
        shown = donna.current_session()["messages"][0]
        self.assertEqual((shown["text"], shown["shared"].splitlines()[0]), (donna.DEFAULT_ASK, "Chat with Sam"))
        self.assertNotIn("/9j/", str(donna._session_messages(out["session_id"])))
        # A follow-up ("shorter") still carries the thread to her.
        client2 = FakeClient([text('"call?"')])
        donna.reply("shorter", client=client2)
        self.assertIn("Sam: you up?", client2.requests[0]["messages"][0]["content"])

    def test_pasted_thread_needs_no_reading(self):
        client = FakeClient([text('"sounds good"')])
        donna.reply("what do I say", shared_text="Mom: dinner sunday?", client=client)
        self.assertEqual(len(client.requests), 1)
        with self.assertRaises(ValueError):
            donna.reply("", client=client)
        with self.assertRaises(ValueError):
            donna.reply("x", images=["a"] * 11, client=client)

    def test_routes(self):
        with patch.dict("os.environ", {"JARVIS_API_TOKEN": "t"}), \
                patch.object(donna, "_client", return_value=FakeClient([text("Hi Nick.")])):
            c = TestClient(server.app)
            h = {"Authorization": "Bearer t"}
            self.assertEqual(c.get("/api/donna").status_code, 401)
            self.assertIsNone(c.get("/api/donna", headers=h).json()["session"])
            self.assertEqual(c.post("/api/donna/message", headers=h, json={"text": " "}).status_code, 422)
            out = c.post("/api/donna/message", headers=h, json={"text": "hello"}).json()
            self.assertEqual(out["reply"], "Hi Nick.")
            state = c.get("/api/donna", headers=h).json()
            self.assertEqual(len(state["session"]["messages"]), 2)
            self.assertEqual(c.get("/api/donna/memory", headers=h).json()["notes"], [])
            self.assertEqual(c.delete("/api/donna/memory", headers=h).status_code, 204)


if __name__ == "__main__":
    unittest.main()
