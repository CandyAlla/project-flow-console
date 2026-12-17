"""Durable jobs and send intents. Never silently repeat an uncertain mutation."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
import uuid


ACTIVE = ('queued', 'conflict_submitting', 'conflict_running', 'prd_submitting',
          'prd_running', 'halted', 'uncertain')


class Store:
    def __init__(self, directory):
        self.root = Path(directory).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.root / 'state.sqlite3')
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS jobs (
            review_id TEXT PRIMARY KEY, message_id TEXT UNIQUE NOT NULL,
            chat_id TEXT NOT NULL, sender_id TEXT NOT NULL, version TEXT NOT NULL,
            state TEXT NOT NULL, conflict_issue TEXT, conflict_run TEXT,
            prd_issue TEXT, prd_run TEXT, conflict_result TEXT, prd_result TEXT,
            resume_state TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL
          );
          CREATE TABLE IF NOT EXISTS events (message_id TEXT PRIMARY KEY, review_id TEXT);
          CREATE TABLE IF NOT EXISTS notifications (
            key TEXT PRIMARY KEY, message_id TEXT NOT NULL, body TEXT NOT NULL,
            status TEXT NOT NULL, receipt TEXT, error TEXT
          );
        ''')
        self.db.commit()

    def get(self, review_id):
        row = self.db.execute('SELECT * FROM jobs WHERE review_id=?', (review_id,)).fetchone()
        return dict(row) if row else None

    def all(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM jobs ORDER BY created')]

    def accept(self, event, version):
        message_id = event['message_id']
        seen = self.db.execute('SELECT review_id FROM events WHERE message_id=?', (message_id,)).fetchone()
        if seen:
            return self.get(seen['review_id']), 'redelivery'
        placeholders = ','.join('?' for _ in ACTIVE)
        existing = self.db.execute(
            f'SELECT * FROM jobs WHERE version=? AND state IN ({placeholders}) ORDER BY created LIMIT 1',
            (version, *ACTIVE),
        ).fetchone()
        if existing:
            self.db.execute('INSERT INTO events VALUES (?,?)', (message_id, existing['review_id']))
            self.db.commit()
            return dict(existing), 'active_duplicate'
        review_id = 'prd-' + uuid.uuid4().hex
        now = time.time()
        self.db.execute('''INSERT INTO jobs
            (review_id,message_id,chat_id,sender_id,version,state,created,updated)
            VALUES (?,?,?,?,?,'queued',?,?)''',
            (review_id, message_id, event['chat_id'], event['sender_id'], version, now, now))
        self.db.execute('INSERT INTO events VALUES (?,?)', (message_id, review_id))
        self.db.commit()
        return self.get(review_id), 'created'

    def update(self, review_id, **values):
        allowed = {'state', 'conflict_issue', 'conflict_run', 'prd_issue', 'prd_run',
                   'conflict_result', 'prd_result', 'resume_state', 'error'}
        if not values.keys() <= allowed:
            raise ValueError('Unknown job column')
        values['updated'] = time.time()
        self.db.execute('UPDATE jobs SET ' + ','.join(f'{k}=?' for k in values) +
                        ' WHERE review_id=?', (*values.values(), review_id))
        self.db.commit()

    def recover(self):
        # The process may have died after a successful server write but before saving its ID.
        for job in self.all():
            if job['state'].endswith('_submitting'):
                self.update(job['review_id'], state='uncertain', resume_state=job['state'],
                            error='任务提交时进程退出，须核对远端工单后绑定，禁止自动重发。')
        self.db.execute("UPDATE notifications SET status='unknown' WHERE status='sending'")
        self.db.commit()

    def notify(self, key, message_id, body):
        self.db.execute('INSERT OR IGNORE INTO notifications (key,message_id,body,status) VALUES (?,?,?,?)',
                        (key, message_id, body, 'pending'))
        self.db.commit()

    def finish(self, review_id, result_path, notification_key, message_id, body):
        # Completion and its outbox item must commit together, including on crash.
        with self.db:
            self.db.execute("UPDATE jobs SET state='complete',prd_result=?,error=NULL,updated=? WHERE review_id=?",
                            (str(result_path), time.time(), review_id))
            self.db.execute('INSERT OR IGNORE INTO notifications (key,message_id,body,status) VALUES (?,?,?,?)',
                            (notification_key, message_id, body, 'pending'))

    def finish_empty_source(self, review_id, snapshot_path, notification_key, message_id, body):
        with self.db:
            self.db.execute("UPDATE jobs SET state='complete',conflict_result=?,error=NULL,updated=? WHERE review_id=?",
                            (str(snapshot_path), time.time(), review_id))
            self.db.execute('INSERT OR IGNORE INTO notifications (key,message_id,body,status) VALUES (?,?,?,?)',
                            (notification_key, message_id, body, 'pending'))

    def pending_notifications(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM notifications WHERE status='pending'")]

    def mark_notification(self, key, status, receipt=None, error=None):
        self.db.execute('UPDATE notifications SET status=?,receipt=?,error=? WHERE key=?',
                        (status, json.dumps(receipt, ensure_ascii=False) if receipt else None, error, key))
        self.db.commit()

    def close(self):
        self.db.close()
