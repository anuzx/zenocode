"""The event inbox, outbox, timers and known projects.

    event_inbox   what to do: a message, timer or other wake-up
    outbox        what to say: the reply, waiting for a channel to pick it up
    timers        when to wake up: one-shot follow-ups and cron schedules
    projects      where zenocode has run, so the timer worker can dream there

The database is a single SQLite file. It lives outside the project so every
repo shares the same queue:

    ~/.agents/zeno.db

Set ZENO_DB_PATH to point somewhere else (a mounted Docker volume, a test
file, ...).
"""

import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from croniter import croniter

DB_PATH = Path(os.environ.get("ZENO_DB_PATH", "~/.agents/zeno.db")).expanduser()
DB_TIME = "%Y-%m-%d %H:%M:%S"  # the format SQLite's CURRENT_TIMESTAMP uses (UTC)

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

CREATE TABLE IF NOT EXISTS timers (
    id         INTEGER PRIMARY KEY,
    prompt     TEXT NOT NULL,                    -- what to enqueue when it fires
    due_at     TEXT NOT NULL,                    -- UTC, same format as CURRENT_TIMESTAMP
    cron       TEXT,                             -- set for a schedule: '0 3 * * *' (local time)
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending -> fired (a schedule stays pending)
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Projects zenocode has been opened in. The timer worker dreams over these,
-- because it runs outside any one project's working directory.
CREATE TABLE IF NOT EXISTS projects (
    path       TEXT PRIMARY KEY,
    last_seen  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_event_inbox_pending
    ON event_inbox(status, id);
CREATE INDEX IF NOT EXISTS idx_outbox_pending
    ON outbox(channel, status, id);
CREATE INDEX IF NOT EXISTS idx_timers_due
    ON timers(status, due_at);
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


def _source_filter(sources, column="source"):
    """SQL fragment and parameters for `column IN (...)`."""
    if not sources:
        return "", []
    marks = ",".join("?" * len(sources))
    return f" AND {column} IN ({marks})", list(sources)


def claim_next(sources=None):
    """Atomically take the oldest pending event, or None if the queue is empty.

    `sources` narrows the claim to one lane (for example, the TUI only takes
    'cli' and the timer worker only takes 'timer').
    """
    where, params = _source_filter(sources)
    return connect().execute(
        f"""
        UPDATE event_inbox SET status = 'processing'
        WHERE id = (SELECT id FROM event_inbox
                    WHERE status = 'pending'{where}
                    ORDER BY id LIMIT 1)
        RETURNING *
        """,
        params,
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


def recover(sources=None):
    """Put events left 'processing' by a dead process back in the queue.

    `sources` keeps one worker from resetting another worker's lane.
    """
    where, params = _source_filter(sources)
    return connect().execute(
        f"UPDATE event_inbox SET status = 'pending' "
        f"WHERE status = 'processing'{where}",
        params,
    ).rowcount


def next_run(cron):
    """The next time a cron expression matches, as a UTC db time.

    Counted from now, not from the previous run: after a long sleep a schedule
    fires once, not once for every run it missed.
    """
    local_now = datetime.now().astimezone()
    next_time = croniter(cron, local_now).get_next(datetime)
    return next_time.astimezone(timezone.utc).strftime(DB_TIME)


def seed_timer(prompt, cron):
    """Add a recurring timer, or update one whose schedule changed.

    Returns True if the timer is new.
    """
    connection = connect()
    connection.execute("BEGIN IMMEDIATE")
    try:
        existing = connection.execute(
            "SELECT id, cron FROM timers WHERE prompt = ? AND status = 'pending'",
            (prompt,),
        ).fetchone()
        if existing:
            if existing["cron"] != cron:
                connection.execute(
                    "UPDATE timers SET due_at = ?, cron = ? WHERE id = ?",
                    (next_run(cron), cron, existing["id"]),
                )
            connection.execute("COMMIT")
            return False
        connection.execute(
            "INSERT INTO timers (prompt, due_at, cron) VALUES (?, ?, ?)",
            (prompt, next_run(cron), cron),
        )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    return True


def register_project(path):
    """Remember that zenocode has run in this project.

    The timer worker dreams with cwd set to each registered project, so this
    is how a dream finds the sessions and memory folder that belong to it.
    """
    connect().execute(
        """
        INSERT INTO projects (path) VALUES (?)
        ON CONFLICT(path) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
        """,
        (str(path),),
    )


def projects():
    """Registered project paths, most recently used first."""
    return [
        row["path"]
        for row in connect().execute(
            "SELECT path FROM projects ORDER BY last_seen DESC, path"
        )
    ]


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
