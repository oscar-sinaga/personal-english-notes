"""Regression tests for Voice exchange, using a disposable journal and fake Drive."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

_state = tempfile.TemporaryDirectory(prefix="english-exchange-test-")
os.environ["TRACKER_STATE_DIR"] = _state.name
from database import SessionLocal, engine
from models import StudySession
from practice import WIB
from server import app

BASE = "/workspaces/english-notes/api"
VOICE = BASE + "/external-learning"


class FakeDrive:
    def __init__(self):
        self.writes = {}
        self.archived = []
        self.report = None
        self.offline = False
        self.archive_fails = False

    def __call__(self, operation, **data):
        if self.offline or (operation == "archive" and self.archive_fails):
            raise HTTPException(503, "Fixture Drive temporarily unavailable.")
        if operation == "status":
            return {"connected": True}
        if operation == "put":
            name = data["name"]
            self.writes[name] = data["text"]
            return {"id": "synthetic-" + name.split(".")[0]}
        if operation == "list":
            return [{"id": "result_1", "name": "session.json", "mimeType": "application/json", "version": "7"}]
        if operation == "read":
            return {"item": {"id": "result_1", "version": "7"}, "text": json.dumps(self.report)}
        if operation == "archive":
            self.archived.append(data)
            return {"archived": True}
        raise AssertionError(operation)


class ExternalLearningTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.drive = FakeDrive()
        mock = patch("learning_drive.call", side_effect=self.drive)
        mock.start()
        self.addCleanup(mock.stop)
        self.topic = "Test PD and LGD " + str(uuid4())
        self.key = str(uuid4())

    def post(self, path, payload):
        return self.client.post(VOICE + path, json=payload)

    def prepare(self, **kwargs):
        data = {"topic": self.topic, "session_id": self.key, "objective": "Explain PD and LGD",
                "difficulty": "intermediate", **kwargs}
        response = self.post("/prepare", data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def report(self, **kwargs):
        return {
            "schema_version": "1.0", "provider": "ChatGPT", "mode": "voice", "topic": self.topic,
            "session_id": self.key, "source_references": [], "duration_minutes": 50,
            "questions_and_answers": [{"question": "What is PD?", "original_answer": "It are the chance of default.",
                                       "corrected_answer": "It is the probability of default.",
                                       "technical_feedback": "Correct concept", "english_feedback": "Use is.",
                                       "technical_assessment": "demonstrated", "transcript_uncertain": False}],
            "grammar_corrections": [{"original": "it are", "correction": "it is", "explanation": "Singular subject"}],
            "review_topics": ["Probability of default"], "session_summary": "Practised PD",
            **kwargs,
        }

    def journal(self):
        return self.client.get(BASE + "/practice", params={"topic": self.topic}).json()["items"]

    def timer(self, minutes=10, when=None):
        if when is None:
            return self.client.post(BASE + "/sessions", json={
                "topic_id": self.topic, "pillar": "Speaking", "duration_minutes": minutes,
            }).json()["id"]
        with SessionLocal() as db:
            row = StudySession(topic_id=self.topic, pillar="Speaking", duration_minutes=minutes,
                               created_at=when.strftime("%Y-%m-%d %H:%M"))
            db.add(row)
            db.commit()
            return row.id

    def test_context_has_book_identity_and_relevant_study_history(self):
        for context, content in (("Study", "Relevant personal practice."), ("Work", "OFFICE_PRIVATE_FIXTURE")):
            self.client.put(f"{BASE}/practice/{uuid4()}", json={
                "topic_id": self.topic, "context": context, "status": "completed",
                "skill": "Writing", "content": content,
            })
        reading = {"book": "siddiqi", "pdf_page": 21, "excerpt": "Synthetic excerpt",
                   "explanation": "PD explanation", "explain_it_back": "My explanation"}
        prepared = self.prepare(reading=reading)
        self.assertEqual(self.prepare(reading=reading), prepared)
        self.assertIn("Synthetic excerpt", prepared["markdown"])
        self.assertIn(self.key, prepared["markdown"])
        self.assertIn("Asia/Jakarta", prepared["markdown"])
        self.assertIn("Relevant personal practice.", prepared["markdown"])
        self.assertNotIn("OFFICE_PRIVATE_FIXTURE", prepared["markdown"])
        self.assertNotIn("request_hash", prepared["markdown"])
        if os.path.exists("/library/siddiqi.pdf"):
            self.assertIn('"printed_page": "1"', prepared["markdown"])
            self.assertIn("authorized India edition", prepared["markdown"])
        sync = self.post("/sessions/" + self.key + "/sync", {})
        self.assertEqual(sync.status_code, 200, sync.text)
        self.assertEqual(self.drive.writes["CURRENT_CONTEXT.md"], prepared["markdown"])
        self.assertIn("context", self.client.get(VOICE + "/sessions").json()["last_sync"])

    def test_rejects_invalid_json_unknown_id_and_changed_references(self):
        self.prepare(reading={"book": "anderson", "pdf_page": 36})
        for body in ("{broken", json.dumps(self.report(session_id=str(uuid4()))),
                     json.dumps(self.report(source_references=[{"book": "anderson", "pdf_page": 666}]))):
            self.assertEqual(self.post("/preview", {"text": body}).status_code, 422)
        self.assertEqual(self.journal(), [])

    def test_archives_after_commit_even_if_drive_fails_and_retries_idempotently(self):
        self.prepare()
        report = self.report(vocabulary=[{"term": self.key, "definition": "Synthetic definition"}])
        self.drive.report = report
        self.drive.archive_fails = True
        self.assertEqual(self.client.get(VOICE + "/results/result_1").status_code, 200)
        before = self.client.get(BASE + "/sessions/stats").json()["total_minutes"]
        payload = {"result": report, "drive_file": {"file_id": "result_1", "version": "7"},
                   "confirmed_minutes": 9, "vocabulary_indices": [0]}
        first = self.post("/confirm", payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["archive_pending"])
        self.assertIn("temporarily unavailable", first.json()["archive_error"])
        self.assertEqual(len(self.journal()), 1)
        self.assertIn("It are the chance of default.", self.journal()[0]["content"])
        self.assertIn("Correct concept", self.journal()[0]["feedback"])
        self.assertFalse(self.journal()[0]["guided"])
        self.assertEqual(len([row for row in self.client.get(BASE + "/vocabulary").json()
                              if row["term"] == self.key]), 1)
        self.assertEqual(self.client.get(BASE + "/tutor/reviews/" + self.key).status_code, 200)
        self.drive.archive_fails = False
        repeat = self.post("/confirm", payload)
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertFalse(repeat.json()["archive_pending"])
        self.assertEqual(self.drive.archived, [{"file_id": "result_1", "version": "7"}])
        self.assertEqual(len(self.journal()), 1)
        self.assertEqual(self.client.get(BASE + "/sessions/stats").json()["total_minutes"], before + 9)

    def test_offline_manual_import_links_timer_and_preserves_existing_entries(self):
        self.drive.offline = True
        self.prepare()
        self.assertEqual(self.post("/sessions/" + self.key + "/sync", {}).status_code, 503)
        self.assertFalse(self.client.get(VOICE + "/connection").json()["connected"])
        timer = self.timer()
        before = self.client.get(BASE + "/sessions/stats").json()["total_minutes"]
        report = self.report()
        self.assertEqual(self.post("/preview", {"text": '```json\n' + json.dumps(report) + '\n```'}).status_code, 200)
        response = self.post("/confirm", {"result": report, "timer_session_id": timer})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.journal()[0]["session_id"], timer)
        def occurrences():
            cards = self.client.get(BASE + "/study-progress").json()["cards"]
            return next(c["occurrences"] for c in cards if c["original"] == "it are")
        count = occurrences()
        self.post("/confirm", {"result": report, "timer_session_id": timer})
        self.assertEqual(occurrences(), count)
        self.assertEqual(self.client.get(BASE + "/sessions/stats").json()["total_minutes"], before)

    def test_overlap_does_not_create_a_duplicate_timer_entry(self):
        self.prepare()
        ended = datetime.now(WIB).replace(second=0, microsecond=0) - timedelta(minutes=10)
        self.timer(10, ended)
        report = self.report(started_at=(ended - timedelta(minutes=10)).isoformat())
        first = self.post("/confirm", {"result": report, "confirmed_minutes": 10})
        self.assertEqual(first.status_code, 409, first.text)
        self.assertEqual(self.journal(), [])

    def test_concurrent_save_increments_existing_duration_once(self):
        self.prepare()
        before = self.client.get(BASE + "/sessions/stats").json()["total_minutes"]
        payload = {"result": self.report(), "confirmed_minutes": 4}
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.post("/confirm", payload), range(2)))
        for response in responses:
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self.journal()), 1)
        self.assertEqual(self.client.get(BASE + "/sessions/stats").json()["total_minutes"], before + 4)

    def test_progress_makes_no_mastery_claim_from_uncertain_transcripts(self):
        self.prepare()
        report = self.report()
        report["questions_and_answers"].append({
            "question": "What is LGD?", "original_answer": "Uncertain transcription",
            "technical_assessment": "demonstrated", "transcript_uncertain": True,
        })
        response = self.post("/confirm", {"result": report})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.post("/progress/sync", {}).status_code, 200)
        self.assertIn(f"{self.topic}: 1 demonstrated, 0 partial, 0 need review, 1 discussed.",
                      self.drive.writes["Learning_Progress.md"])

    def test_progress_backup_excludes_work_text_and_preserves_csv_escaping(self):
        for context, answer in (("Work", "FIXTURE_PRIVATE_WORK"), ("Study", "=Formula literal")):
            self.client.put(f"{BASE}/practice/{uuid4()}", json={"topic_id": self.topic, "context": context,
                                                             "status": "completed", "content": answer})
        response = self.post("/progress/sync", {})
        self.assertEqual(response.status_code, 200, response.text)
        csv = self.drive.writes["Practice_Journal.csv"]
        self.assertNotIn("FIXTURE_PRIVATE_WORK", csv)
        self.assertIn("'=Formula literal", csv)
        self.assertIn("Writing".lower(), self.drive.writes["Learning_Progress.md"])
        self.assertEqual(self.post("/references/sync", {}).status_code, 200)
        self.assertIn("Module A", self.drive.writes["Course_Syllabus.md"])
        self.assertFalse(any(name.endswith(".pdf") for name in self.drive.writes))


def tearDownModule():
    engine.dispose()
    _state.cleanup()


if __name__ == "__main__":
    unittest.main()
