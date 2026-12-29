"""Persist request IDs and their latest reply before publishing it."""

import json
import logging
from pathlib import Path
import sqlite3

from .protocol import response


class Journal:
    def __init__(self, path):
        if path != ':memory:':
            location = Path(path).expanduser()
            location.parent.mkdir(parents=True, exist_ok=True)
            path = str(location)
        self.volatile = {}
        self.db = sqlite3.connect(path, timeout=.05)
        with self.db:
            self.db.execute(
                'CREATE TABLE IF NOT EXISTS requests ('
                'id TEXT PRIMARY KEY, command TEXT NOT NULL, reply TEXT, state TEXT NOT NULL)'
            )
        self.restore_unfinished_requests()

    def get(self, key):
        if key in self.volatile:
            return self.volatile[key]
        row = self.db.execute('SELECT command, reply FROM requests WHERE id = ?', (key,)).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), json.loads(row[1]) if row[1] is not None else None

    def remember(self, key, command):
        if key in self.volatile:
            return False
        with self.db:
            cursor = self.db.execute(
                'INSERT OR IGNORE INTO requests (id, command, state) VALUES (?, ?, ?)',
                (key, json.dumps(command, ensure_ascii=False), 'PENDING'),
            )
        return cursor.rowcount == 1

    def remember_stop(self, key, command):
        try:
            if not self.remember(key, command):
                # A concurrent writer claimed the ID. Never overwrite its durable record.
                self.volatile[key] = command, None
        except sqlite3.Error as exc:
            logging.error("STOP journal unavailable, retaining confirmation in memory: %s", exc)
            self.volatile[key] = command, None

    def save_event(self, key, command, previous, state, code, message, result=None):
        sequence = previous['body']['eventSeq'] + 1 if previous is not None else 1
        event = response(command, sequence, state, code, message, result)
        if key in self.volatile:
            self.volatile[key] = command, event
            return event
        try:
            with self.db:
                self.db.execute(
                    'UPDATE requests SET reply = ?, state = ? WHERE id = ?',
                    (json.dumps(event, ensure_ascii=False), state, key),
                )
        except sqlite3.Error as exc:
            logging.error("Task reply stored in memory only: %s", exc)
            self.volatile[key] = command, event
        return event

    def restore_unfinished_requests(self):
        pending = self.db.execute(
            "SELECT id, command, reply, state FROM requests "
            "WHERE state IN ('PENDING', 'ACCEPTED', 'RUNNING', 'UNKNOWN')"
        ).fetchall()
        for key, raw, event, state in pending:
            command = json.loads(raw)
            previous = json.loads(event) if event is not None else None
            if command['body']['action'] == 'stop':
                # Include UNKNOWN rows from older gateways. Keep the ID for deduplication
                # and advance eventSeq only once, even across repeated restarts.
                if previous and previous['body']['code'] == 'STOP_SESSION_ENDED':
                    continue
                self.save_event(key, command, previous, 'UNKNOWN', 'STOP_SESSION_ENDED',
                                '网关已重启，上次停止结果未确认，请核实机械臂和夹爪状态')
            elif state != 'UNKNOWN':
                self.save_event(key, command, previous, 'UNKNOWN', 'OUTCOME_UNKNOWN',
                                '网关重启，等待本机执行结果')

    def close(self):
        self.db.close()
