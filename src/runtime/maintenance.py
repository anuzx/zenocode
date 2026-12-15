"""The headless maintenance lane.

The TUI worker handles chat events. This worker handles timer events, so a
nightly dream can run while no chat is open: no UI, no approvals, no prompt to
collide with.

It only understands the harness's own commands. A timer is otherwise just an
inbox row; the scheduler never calls the agent directly.

A dream is per project: it reads that project's sessions and writes that
project's .zeno/memory. The worker runs outside any one project, so it dreams
in a subprocess with the registered project as its working directory.
"""

import os
import subprocess
import sys
from pathlib import Path

from src.runtime import db, worker

DREAM = "/dream"
ROOT = Path(__file__).resolve().parents[2]  # the directory that holds src/


def _dream(project):
    """Run one project's dream in its own process. Returns the exit code."""
    env = {**os.environ}
    path = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")]))
    env["PYTHONPATH"] = path

    print(f"worker: dreaming {project}", flush=True)
    result = subprocess.run(
        [sys.executable, "-m", "src.dream"],
        cwd=project,
        env=env,
    )
    return result.returncode


def handle(event):
    """Run one timer event. The dream log is the report, so the reply is empty."""
    text = (event["text"] or "").strip()
    if text != DREAM:
        raise RuntimeError(f"unknown timer prompt: {text!r}")

    failures = []
    projects = db.projects()
    if not projects:
        print("worker: no projects registered yet", flush=True)
        return ""

    for project in projects:
        if not Path(project).is_dir():
            print(f"worker: skipping missing project {project}", flush=True)
            continue
        if _dream(project) != 0:
            failures.append(project)

    if failures:
        raise RuntimeError("dream failed for: " + ", ".join(failures))
    return ""


def start(poll=0.2):
    """Start the timer lane in a background thread."""
    return worker.start(handle, channel="cli", poll=poll, sources=("timer",))


def main():
    """The zeno-worker service: run the timer lane until the process stops."""
    thread = start()
    print("worker: running", flush=True)
    # If the lane ever dies, let the process die too: Docker restarts it.
    thread.join()


if __name__ == "__main__":
    main()
