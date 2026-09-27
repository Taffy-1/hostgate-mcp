from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

from .session import AgentSession, ProjectInstructionLoader


class AgentSessionStore:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path).resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        db = sqlite3.connect(self.database_path)
        db.row_factory = sqlite3.Row
        return db

    def _init(self):
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS agent_sessions (
                session_id TEXT PRIMARY KEY,
                workspace TEXT NOT NULL,
                goal TEXT NOT NULL,
                instructions_json TEXT NOT NULL,
                task_id TEXT,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at TEXT NOT NULL
            )""")

    def create(self, workspace: str | Path, goal: str) -> AgentSession:
        instructions = ProjectInstructionLoader().load(workspace)
        session = AgentSession(
            session_id=str(uuid4()),
            workspace=Path(workspace).resolve(),
            goal=goal,
            instructions=instructions,
        )
        with self._connect() as db:
            db.execute("INSERT INTO agent_sessions VALUES (?, ?, ?, ?, ?, ?, ?)", (
                session.session_id,
                str(session.workspace),
                session.goal,
                repr(session.instructions),
                None,
                'ACTIVE',
                session.created_at.isoformat(),
            ))
        return session

    def get(self, session_id: str):
        with self._connect() as db:
            row = db.execute("SELECT * FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            return None
        return row

    def bind_task(self, session_id: str, task_id: str):
        with self._connect() as db:
            db.execute("UPDATE agent_sessions SET task_id=? WHERE session_id=?", (task_id, session_id))

    def get_task_id(self, session_id: str):
        row = self.get(session_id)
        return None if row is None else row["task_id"]
