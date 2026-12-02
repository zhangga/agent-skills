import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from test_native_history import collector, evidence


THREAD_ID = "agy:293e1b25-79be-4e40-89aa-90c0598302dc"
START = "2026-11-30T00:00:00Z"
END = "2026-12-01T00:00:00Z"


def varint(value):
    if value < 128:
        return bytes([value])
    return bytes([128 | (value & 127)]) + varint(value >> 7)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint((number << 3) | 2) + varint(len(value)) + value


class AntigravityHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        codex = root / "sessions"
        self.agy = root / "antigravity" / "conversations"
        codex.mkdir()
        self.agy.mkdir(parents=True)
        self.path = self.agy / "conversation.db"
        self.config = {"source_roots": [str(codex)], "antigravity_source_roots": [str(self.agy)],
                       "projects": [{"projectId": "game", "label": "Game", "path": "C:/work/game"}]}
        conn = sqlite3.connect(self.path)
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE trajectory_meta (trajectory_id TEXT, cascade_id TEXT, trajectory_type INT);
            CREATE TABLE parent_references (idx INT);
            CREATE TABLE trajectory_metadata_blob (id TEXT, data BLOB);
            CREATE TABLE steps (idx INT, step_type INT, status INT, step_format INT, metadata BLOB,
                                step_payload BLOB);
        """)
        conn.execute("INSERT INTO trajectory_meta VALUES (?, ?, 4)", ("trajectory", THREAD_ID[4:]))
        conn.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)",
                     (field(7, b"file:///c%3A/work/game"),))
        self.seconds = int(collector.instant(START).timestamp())
        self.add_step(conn, 0, 14, 19, field(2, b"Fix login; appsk=local-secret"), created=-10)
        self.add_step(conn, 1, 15, 20, field(1, b"Working") + field(7, b"tool call"))
        self.add_step(conn, 2, 132, 140, b"private tool result")
        self.add_step(conn, 3, 15, 20, field(1, b"Login fixed") + field(3, b"private reasoning"),
                      created=-1, completed=10)
        self.add_step(conn, 4, 15, 20, field(1, b"Still streaming"), status=2)
        conn.commit()
        self.conn = conn

    def add_step(self, conn, idx, kind, payload_field, content, *, status=3, created=0, completed=5):
        meta = field(1, field(1, self.seconds + created)) + field(8, field(1, self.seconds + completed))
        payload = field(1, kind) + field(payload_field, content)
        conn.execute("INSERT INTO steps VALUES (?,?,?,?,?,?)", (idx, kind, status, 0, meta, payload))

    def collect(self, state=None):
        return collector.collect(self.config, state or {}, collector.instant(START) -
                                 collector.timedelta(minutes=1), collector.instant(END),
                                 antigravity_since=collector.instant(START))

    def test_replay_redacts_context_and_uses_completion_time(self):
        batch = self.collect()
        self.assertTrue(batch["coverage"]["complete_local"])
        self.assertEqual(len(batch["threads"]), 1)
        thread = batch["threads"][0]
        self.assertEqual(thread["project_id"], "game")
        context, answer = thread["events"]
        self.assertTrue(context["context_only"])
        self.assertEqual(answer["time"], "2026-11-30T00:00:10Z")
        self.assertNotIn("local-secret", json.dumps(batch))
        self.assertNotIn("private", json.dumps(batch))
        self.assertNotIn("Still streaming", json.dumps(batch))
        bundle = evidence.extract(batch, {THREAD_ID: [answer["event_id"]]})
        self.assertEqual([e["kind"] for e in bundle["entries"]], ["user_message", "assistant_message"])
        self.assertTrue(bundle["entries"][0]["context_only"])
        self.assertEqual(bundle["entries"][1]["source_ordinal"], 3)
        again = self.collect({"sources": {THREAD_ID: {"event_ids": [answer["event_id"]]}}})
        self.assertEqual(again["coverage"]["antigravity_counts"]["new_events"], 0)
        self.add_step(self.conn, 5, 15, 20, field(1, b"Additional answer"))
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "history changed"):
            evidence.extract(batch, {THREAD_ID: [answer["event_id"]]})

    def test_duplicate_copies_and_unsupported_format(self):
        copy = self.agy / "duplicate.db"
        shutil.copyfile(self.path, copy)
        batch = self.collect()
        self.assertEqual(batch["coverage"]["antigravity_counts"]["duplicate_copies"], 1)
        self.assertEqual(len(batch["threads"]), 1)
        self.conn.execute("UPDATE steps SET step_format=99 WHERE idx=3")
        self.conn.commit()
        self.assertFalse(self.collect()["coverage"]["complete_local"])
