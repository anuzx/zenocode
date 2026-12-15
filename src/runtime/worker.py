"""The worker: one event at a time, from the inbox to the outbox.

The handler is injected instead of imported so this module doesn't depend on
the TUI. The TUI passes a handler that runs its existing agent loop; a future
daemon can pass a headless one without changing anything here.
"""

import threading
import time

from src.runtime import db


def start(handler, channel="cli", poll=0.2, sources=None):
    """Recover crashed events and start the worker in a background thread.

    handler(event_row) -> str: run one event to completion, return the reply.
    `sources` keeps separate workers on separate lanes (the TUI takes 'cli',
    the scheduler takes 'timer').
    """
    db.recover(sources)
    thread = threading.Thread(
        target=_loop,
        args=(handler, channel, poll, sources),
        name="zeno-worker",
        daemon=True,
    )
    thread.start()
    return thread


def _loop(handler, channel, poll, sources):
    while True:
        try:
            event = db.claim_next(sources)
        except Exception:  # transient database problem: retry rather than die
            time.sleep(poll)
            continue

        if event is None:
            time.sleep(poll)
            continue

        try:
            reply = handler(event)
            db.complete(event["id"], channel, reply or "")
        except Exception as error:  # noqa: BLE001 - one bad run must not kill the worker
            message = f"{type(error).__name__}: {error}"
            try:
                db.fail(event["id"], message)
                db.queue(channel, f"error: {message}")
            except Exception:  # noqa: BLE001 - if the database is gone, keep retrying
                pass

