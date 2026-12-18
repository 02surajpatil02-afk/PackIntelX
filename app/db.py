import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connect(path: Path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS gmail (
                customer TEXT PRIMARY KEY,
                google_sub TEXT UNIQUE NOT NULL,
                sender TEXT UNIQUE NOT NULL COLLATE NOCASE,
                encrypted_token BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS oauth (
                state_hash TEXT PRIMARY KEY,
                browser_hash TEXT NOT NULL,
                customer TEXT NOT NULL,
                verifier TEXT NOT NULL,
                expires REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                customer TEXT NOT NULL,
                created REAL NOT NULL,
                deadline REAL NOT NULL,
                request TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed')),
                processing INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                report TEXT,
                delivery TEXT NOT NULL DEFAULT 'not_requested',
                delivery_started REAL,
                delivery_error TEXT,
                sender TEXT,
                message_id TEXT
            );
            CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status,deadline);
        """)


def expire(db):
    """Expire outstanding work on reads and transitions, including after a restart."""
    now = time.time()
    db.execute(
        """
        UPDATE jobs SET status='failed', error=CASE status
            WHEN 'queued' THEN 'n8n did not claim the job. Check the published webhook and workflow credential.'
            ELSE 'Workflow timed out. Check the research nodes and evidence callback.' END
        WHERE status IN ('queued','running') AND deadline <= ?
    """,
        (now,),
    )
    db.execute(
        """
        UPDATE jobs SET delivery='unknown', delivery_error='Send interrupted. Check Gmail Sent before further action.'
        WHERE delivery='sending' AND delivery_started < ?
    """,
        (now - 180,),
    )


def job_for(db, job_id: str, customer: str):
    return db.execute("SELECT * FROM jobs WHERE id=? AND customer=?", (job_id, customer)).fetchone()


def account_for(db, customer: str):
    return db.execute("SELECT * FROM gmail WHERE customer=?", (customer,)).fetchone()


def fail(path, job_id, message, status):
    with connect(path) as db:
        db.execute(
            "UPDATE jobs SET status='failed', error=? WHERE id=? AND status=?",
            (message, job_id, status),
        )
