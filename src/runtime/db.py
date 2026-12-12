"""The event inbox and outbox.

Two tables, one worker:

    event_inbox   what to do: a message, timer or other wake-up
    outbox        what to say: the reply, waiting for a channel to pick it up

The database is a single SQLite file. It lives outside the project so every
repo shares the same queue:

    ~/.agents/zeno.db

Set ZENO_DB_PATH to point somewhere else (a mounted Docker volume, a test
file, ...).
"""

import os
import sqlite3
import threading
from pathlib import Path

DB_PATH = Path(os.environ.get("ZENO_DB_PATH", "~/.agents/zeno.db")).expanduser()

SCHEMA = """
CREATE TABLE IF NOT EXISTS event_inbox (
    id         INTEGER PRIMARY KEY,
    source     TEXT NOT NULL,                    
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending -> processing -> done | failed
    reply      TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY,
    channel    TEXT NOT NULL,                    
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending -> sent
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_event_inbox_pending
    ON event_inbox(status, id);
CREATE INDEX IF NOT EXISTS idx_outbox_pending
    ON outbox(channel, status, id);
"""

# One connection per thread. The TUI and the worker run in different threads,
# and one sqlite connection can't safely be used by both at once.
_local = threading.local()


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, isolation_level=None, timeout=60)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
    connection.executescript(SCHEMA)
    return connection


def connect():
    """This thread's connection, opened on first use."""
    connection = getattr(_local, "conn", None)
    if connection is None:
        connection = _local.conn = _connect()
    return connection


def enqueue(source, text):
    """Put a new event in the inbox. Returns its id."""
    cursor = connect().execute(
        "INSERT INTO event_inbox (source, text) VALUES (?, ?)", (source, text)
    )
    return cursor.lastrowid


def claim_next():
    """Atomically take the oldest pending event, or None if the queue is empty."""
    return connect().execute(
        """
        UPDATE event_inbox SET status = 'processing'
        WHERE id = (SELECT id FROM event_inbox
                    WHERE status = 'pending' ORDER BY id LIMIT 1)
        RETURNING *
        """
    ).fetchone()


def finish(event_id, reply):
    """Mark an event done and keep its reply for the record."""
    connect().execute(
        "UPDATE event_inbox SET status = 'done', reply = ? WHERE id = ?",
        (reply, event_id),
    )


def complete(event_id, channel, reply):
    """Mark an event done and queue its reply, atomically.

    A crash between the two writes would otherwise leave a finished event
    with no reply in the outbox.
    """
    connection = connect()
    connection.execute("BEGIN")
    try:
        connection.execute(
            "UPDATE event_inbox SET status = 'done', reply = ? WHERE id = ?",
            (reply, event_id),
        )
        if reply:
            connection.execute(
                "INSERT INTO outbox (channel, text) VALUES (?, ?)", (channel, reply)
            )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise


def fail(event_id, error):
    """Mark an event failed and keep the error for the record."""
    connect().execute(
        "UPDATE event_inbox SET status = 'failed', reply = ? WHERE id = ?",
        (error, event_id),
    )


def recover():
    """Put events left 'processing' by a dead process back in the queue."""
    return connect().execute(
        "UPDATE event_inbox SET status = 'pending' WHERE status = 'processing'"
    ).rowcount


def queue(channel, text):
    """Add a reply to the outbox for a channel to deliver."""
    cursor = connect().execute(
        "INSERT INTO outbox (channel, text) VALUES (?, ?)", (channel, text)
    )
    return cursor.lastrowid


def pending(channel):
    """Pending replies for one channel, oldest first."""
    return connect().execute(
        "SELECT * FROM outbox WHERE channel = ? AND status = 'pending' ORDER BY id",
        (channel,),
    ).fetchall()


def mark_sent(outbox_id):
    """Record that a channel delivered a reply."""
    connect().execute("UPDATE outbox SET status = 'sent' WHERE id = ?", (outbox_id,))


def get(event_id):
    """One event, or None."""
    return connect().execute(
        "SELECT * FROM event_inbox WHERE id = ?", (event_id,)
    ).fetchone()
