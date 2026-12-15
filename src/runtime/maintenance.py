"""The headless maintenance lane.

The TUI worker handles chat events. This worker handles timer events, so a
nightly dream can run while no chat is open: no UI, no approvals, no prompt to
collide with.

It only understands the harness's own commands. A timer is otherwise just an
inbox row; the scheduler never calls the agent directly.
"""

from src import dream
from src.runtime import worker

DREAM = "/dream"


def handle(event):
    """Run one timer event. The dream log is the report, so the reply is empty."""
    text = (event["text"] or "").strip()
    if text != DREAM:
        raise RuntimeError(f"unknown timer prompt: {text!r}")
    if dream.main() != 0:
        raise RuntimeError("dream exited with an error")
    return ""


def start(poll=0.2):
    """Start the timer lane in a background thread."""
    return worker.start(handle, channel="cli", poll=poll, sources=("timer",))
