"""Turns due timers into inbox events.

    python -m src.runtime.scheduler      # or: zeno-scheduler

The scheduler never calls the agent. Like any other event source, it writes a
row into event_inbox and lets a worker lane do the work. The harness's own
nightly dream is seeded here; it is not a user command.

A cron schedule stays pending and moves to its next run, counted from now. If
the machine slept through several runs, it fires once, not once per missed run.
"""

import os
import time

from src.runtime import db

DREAM_PROMPT = "/dream"
DREAM_CRON = os.environ.get("DREAM_CRON", "0 3 * * *")


def seed():
    """Add the nightly dream, or move it if DREAM_CRON changed."""
    return db.seed_timer(DREAM_PROMPT, DREAM_CRON)


def fire():
    """Atomically enqueue every due timer. Returns how many fired."""
    connection = db.connect()
    connection.execute("BEGIN IMMEDIATE")
    try:
        due = connection.execute(
            """
            SELECT * FROM timers
            WHERE status = 'pending' AND due_at <= datetime('now')
            ORDER BY id
            """
        ).fetchall()

        for timer in due:
            if timer["cron"]:
                connection.execute(
                    "UPDATE timers SET due_at = ? WHERE id = ?",
                    (db.next_run(timer["cron"]), timer["id"]),
                )
            else:
                connection.execute(
                    "UPDATE timers SET status = 'fired' WHERE id = ?",
                    (timer["id"],),
                )
            connection.execute(
                "INSERT INTO event_inbox (source, text) VALUES ('timer', ?)",
                (timer["prompt"],),
            )
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    return len(due)


def run(poll=1):
    """Seed the schedule and fire timers forever.

    The worker is a separate service (zeno-worker), exactly like the harness
    in neural-agent: the scheduler only puts work in the inbox.
    """
    if seed():
        print(f"scheduler: seeded {DREAM_PROMPT!r} at {DREAM_CRON}", flush=True)
    else:
        print(f"scheduler: {DREAM_PROMPT!r} already scheduled", flush=True)
    print("scheduler: running", flush=True)

    while True:
        try:
            fired = fire()
        except Exception as error:  # one bad timer must not stop the scheduler
            print(
                f"scheduler: fire failed: {type(error).__name__}: {error}",
                flush=True,
            )
        else:
            if fired:
                print(f"scheduler: {fired} timer(s) -> inbox", flush=True)
        time.sleep(poll)


def main():
    run()


if __name__ == "__main__":
    main()
