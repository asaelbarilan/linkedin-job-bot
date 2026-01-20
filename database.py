import sqlite3
import os

class JobDatabase:
    def __init__(self, db_path="jobs.db"):
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    title TEXT,
                    company TEXT,
                    link TEXT,
                    date_found TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    applied BOOLEAN DEFAULT FALSE
                )
            ''')
            conn.commit()

    def is_job_new(self, job_id):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT 1 FROM jobs WHERE job_id = ?', (job_id,))
            return cursor.fetchone() is None

    def add_job(self, job_id, title, company, link):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT OR IGNORE INTO jobs (job_id, title, company, link)
                VALUES (?, ?, ?, ?)
            ''', (job_id, title, company, link))
            conn.commit()

    def mark_applied(self, job_id):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('UPDATE jobs SET applied = TRUE WHERE job_id = ?', (job_id,))
            conn.commit()



