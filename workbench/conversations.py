"""SQLite-backed conversations for the local, single-user workbench."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class ConversationStore:
    def __init__(self, root: Path):
        directory = Path(root) / ".workbench"
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "conversations.sqlite3"
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, index_version TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    parent_id TEXT, branch_turn INTEGER,
                    summary_text TEXT NOT NULL DEFAULT '', summary_through INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL, question TEXT NOT NULL, method TEXT NOT NULL,
                    response_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(conversation_id, position)
                );
                CREATE INDEX IF NOT EXISTS turns_conversation ON turns(conversation_id, position);
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def create(self, index_version: str, title: str = "新对话", parent_id=None, branch_turn=None):
        identifier = uuid4().hex
        stamp = now()
        with self.connection() as db:
            db.execute("""INSERT INTO conversations
                (id,title,index_version,created_at,updated_at,parent_id,branch_turn)
                VALUES (?,?,?,?,?,?,?)""",
                (identifier, title, index_version, stamp, stamp, parent_id, branch_turn))
        return self.get(identifier)

    def list(self, query: str = ""):
        with self.connection() as db:
            rows = db.execute("""SELECT c.*, (SELECT COUNT(*) FROM turns t WHERE t.conversation_id=c.id) AS turn_count
                FROM conversations c WHERE ?='' OR c.title LIKE ?
                OR EXISTS (SELECT 1 FROM turns t WHERE t.conversation_id=c.id AND t.question LIKE ?)
                ORDER BY c.updated_at DESC, c.id DESC""", (query, f"%{query}%", f"%{query}%")).fetchall()
        return [dict(row) for row in rows]

    def get(self, identifier: str):
        with self.connection() as db:
            row = db.execute("SELECT * FROM conversations WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            turns = db.execute("SELECT * FROM turns WHERE conversation_id=? ORDER BY position", (identifier,)).fetchall()
        result = dict(row)
        result["turns"] = [{**dict(turn), "response": json.loads(turn["response_json"])} for turn in turns]
        for turn in result["turns"]:
            del turn["response_json"]
        return result

    def rename(self, identifier: str, title: str):
        title = title.strip()
        if not title:
            raise ValueError("对话标题不能为空")
        with self.connection() as db:
            updated = db.execute("UPDATE conversations SET title=?,updated_at=? WHERE id=?", (title, now(), identifier))
            if updated.rowcount == 0:
                raise KeyError(identifier)
        return self.get(identifier)

    def delete(self, identifier: str):
        with self.connection() as db:
            deleted = db.execute("DELETE FROM conversations WHERE id=?", (identifier,))
            if deleted.rowcount == 0:
                raise KeyError(identifier)

    def branch(self, identifier: str, turn_index: int):
        original = self.get(identifier)
        if turn_index < 0 or turn_index > len(original["turns"]):
            raise ValueError("分支位置无效")
        branch = self.create(original["index_version"], original["title"] + " · 分支", identifier, turn_index)
        with self.connection() as db:
            for turn in original["turns"][:turn_index]:
                db.execute("""INSERT INTO turns (id,conversation_id,position,question,method,response_json,created_at)
                    VALUES (?,?,?,?,?,?,?)""", (uuid4().hex, branch["id"], turn["position"], turn["question"],
                    turn["method"], json.dumps(turn["response"], ensure_ascii=False), turn["created_at"]))
            if original["summary_through"] <= turn_index:
                db.execute("UPDATE conversations SET summary_text=?,summary_through=? WHERE id=?",
                           (original["summary_text"], original["summary_through"], branch["id"]))
        return self.get(branch["id"])

    def append(self, identifier: str, question: str, method: str, response: dict):
        with self.connection() as db:
            row = db.execute("SELECT 1 FROM conversations WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            position = db.execute("SELECT COUNT(*) FROM turns WHERE conversation_id=?", (identifier,)).fetchone()[0]
            stamp = now()
            db.execute("""INSERT INTO turns (id,conversation_id,position,question,method,response_json,created_at)
                VALUES (?,?,?,?,?,?,?)""", (uuid4().hex, identifier, position, question, method,
                json.dumps(response, ensure_ascii=False), stamp))
            db.execute("""UPDATE conversations SET updated_at=?,
                title=CASE WHEN title='新对话' AND ?=0 THEN ? ELSE title END WHERE id=?""",
                (stamp, position, question.strip()[:28], identifier))
        return self.get(identifier)

    def set_summary(self, identifier: str, text: str, through: int):
        with self.connection() as db:
            updated = db.execute("UPDATE conversations SET summary_text=?,summary_through=? WHERE id=?",
                                 (text, through, identifier))
            if updated.rowcount == 0:
                raise KeyError(identifier)
        return self.get(identifier)
