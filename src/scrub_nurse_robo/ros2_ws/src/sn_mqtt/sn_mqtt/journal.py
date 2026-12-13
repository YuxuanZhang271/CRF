"""Persist request IDs and their latest reply before publishing it."""

import json
from pathlib import Path
import sqlite3

from .protocol import response


class Journal:
    def __init__(self, path):
        if path != ':memory:':
            location = Path(path).expanduser()
            location.parent.mkdir(parents=True, exist_ok=True)
            path = str(location)
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute(
                'CREATE TABLE IF NOT EXISTS requests ('
                'id TEXT PRIMARY KEY, command TEXT NOT NULL, reply TEXT, state TEXT NOT NULL)'
            )
        self.restore_unfinished_requests()

    def get(self, key):
        row = self.db.execute('SELECT command, reply FROM requests WHERE id = ?', (key,)).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), json.loads(row[1]) if row[1] is not None else None

    def remember(self, key, command):
        with self.db:
            cursor = self.db.execute(
                'INSERT OR IGNORE INTO requests (id, command, state) VALUES (?, ?, ?)',
                (key, json.dumps(command, ensure_ascii=False), 'PENDING'),
            )
        return cursor.rowcount == 1

    def save_event(self, key, command, previous, state, code, message, result=None):
        sequence = previous['body']['eventSeq'] + 1 if previous is not None else 1
        event = response(command, sequence, state, code, message, result)
        with self.db:
            self.db.execute(
                'UPDATE requests SET reply = ?, state = ? WHERE id = ?',
                (json.dumps(event, ensure_ascii=False), state, key),
            )
        return event

    def restore_unfinished_requests(self):
        pending = self.db.execute(
            "SELECT id, command, reply FROM requests WHERE state IN ('PENDING', 'ACCEPTED', 'RUNNING')"
        ).fetchall()
        for key, command, event in pending:
            self.save_event(
                key, json.loads(command), json.loads(event) if event is not None else None,
                'UNKNOWN', 'OUTCOME_UNKNOWN', '网关重启，等待本机执行结果',
            )

    def close(self):
        self.db.close()
