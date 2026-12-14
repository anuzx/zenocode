"""Dreaming: a headless batch job that turns sessions into memory.

    python -m src.dream        # or: zeno-dream

Reads what the user said in this project since the last dream, then updates
.zeno/memory/instructions.md, index.md and notes/. It is meant to run from
cron or a systemd timer, not from the chat: no TUI, no approvals, and only
memory files can be written.

The transcript stays the raw record; dreaming is the only thing that turns it
into distilled notes.
"""

import fcntl
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from src import memory, session
from src.main import call_llm
from src.tools import TOOL_SCHEMAS
from src.tools import str_replace as replace_in_file

EPOCH = "1970-01-01T00:00:00Z"
MAX_STEPS = 20

SESSION_DIR = session.SESSION_DIR
LAST_DREAM = SESSION_DIR / ".last-dream"
LOCK = SESSION_DIR / ".dream.lock"
LOG = Path.home() / ".agents" / "dream.log"

CLIP_USER = 4000  # characters of one user message
CLIP_AGENT = 1200  # characters of one final agent reply
CLIP_TOOL = 8000  # characters of one tool result

SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_memory",
        "description": (
            "Search every memory file for lines matching a regular expression. "
            "Use this before adding something, to find the note it belongs in."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Regular expression to search for",
                }
            },
            "required": ["pattern"],
        },
    },
}

# No bash, todos or subagents: a dream only reads and edits memory.
KEEP = {"read_file", "write_file", "str_replace"}
DREAM_TOOLS = [t for t in TOOL_SCHEMAS if t["function"]["name"] in KEEP]
DREAM_TOOLS.append(SEARCH_SCHEMA)

DREAM_PROMPT = f"""\
You are tidying this project's long-term memory, like a programmer working
through a codebase. Review what the user said since the last dream and update
memory to match. Do not talk to the user.

Memory lives in {memory.ROOT}:
- instructions.md: the user's standing orders (how they want work done)
- index.md: one line per note in notes/, pointing to the note file
- notes/<topic>.md: the details

instructions.md and index.md are already in your context below. Don't read
every note up front: search or read one when you need it.

Strategy:
1. Read the conversation below. For each message that tells you something
   lasting (a fact about the project or the user, a preference, a standing
   order, a correction, a decision, an ongoing piece of work):
   - Search memory first with search_memory, then read the matching note.
   - If a message is unclear on its own ("yes", "the second one"), use the
     AGENT lines around it for context.
2. Change memory with small edits.
   - Already there and still true: leave it.
   - Changed: edit just that line. Newer beats older.
   - No longer true: remove that line (and the note, if it is now empty).
   - New on an existing topic: add a line to that note.
   - New topic: write notes/<topic>.md and add one line for it to index.md.
   - Standing orders ("always...", "never...", "from now on...") go in
     instructions.md.
   Use str_replace for changes to existing files; use write_file only for a
   new note or a new file. Never rewrite a whole file to change part of it.
3. Tidy up: merge notes on the same topic and keep index.md to one short line
   per note. Keep instructions.md and index.md short - they are loaded into
   every session, so every character costs tokens.

Rules:
- Only what the user said counts. AGENT lines are context, not facts.
- Skip small talk, one-off requests, and anything that can be looked up again
  (for a file or repo, keep a pointer, not a copy).
- Never edit files outside the memory folder.
- Finish with a short summary of what you changed, or "Nothing new to remember."
"""


# ------------------------------------------------------------------ memory io


def _system():
    """The dream instructions plus the current always-loaded memory files."""
    return DREAM_PROMPT + "\n" + memory.files()


def _inside(raw, write=False):
    """Resolve a memory path, refusing anything outside the memory folder."""
    path = Path(raw)
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    root = memory.ROOT.resolve()

    if not path.is_relative_to(root):
        raise PermissionError(f"not inside the memory folder: {raw}")

    if write:
        allowed = {memory.INSTRUCTIONS.resolve(), memory.INDEX.resolve()}
        notes = memory.NOTES.resolve()
        if path not in allowed and not (notes in path.parents and path.suffix == ".md"):
            raise PermissionError(
                f"only instructions.md, index.md and notes/*.md can be changed: {raw}"
            )
    return path


def _search(pattern):
    """Line matches across memory, like grep for the dream agent."""
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error as error:
        return f"Error: invalid regular expression: {error}"

    matches = []
    for path in sorted(memory.ROOT.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if regex.search(line):
                name = path.relative_to(memory.ROOT)
                matches.append(f"{name}:{number}: {line[:200]}")
                if len(matches) >= 50:
                    return "\n".join(matches) + "\n[more matches not shown]"
    return "\n".join(matches) or "No matches."


def _run_tool(name, args):
    """Execute one memory-only tool call. Errors go back to the model."""
    try:
        if name == "search_memory":
            return _search(args["pattern"])

        path = _inside(args["path"], write=name in ("write_file", "str_replace"))

        if name == "read_file":
            if not path.is_file():
                return f"Error: {path} does not exist or is not a file."
            return path.read_text(errors="replace")[:CLIP_TOOL]

        if name == "write_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["content"])
            return f"Wrote {path}"

        if name == "str_replace":
            return replace_in_file(
                str(path),
                args["old_str"],
                args["new_str"],
                args.get("allow_multi_edit", False),
            )
    except Exception as error:  # noqa: BLE001 - the model gets the error back
        return f"Error: {type(error).__name__}: {error}"
    return f"Error: unknown tool {name}"


# ------------------------------------------------------------------ the agent


def _agent(system, task):
    """Run one headless tool loop, no UI and no approvals."""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": task},
    ]

    for _ in range(MAX_STEPS):
        reply, _usage = call_llm(messages, tools=DREAM_TOOLS)
        messages.append(reply.model_dump(exclude_none=True))

        if not reply.tool_calls:
            return reply.content or ""

        for call in reply.tool_calls:
            try:
                args = json.loads(call.function.arguments)
            except json.JSONDecodeError as error:
                result = f"Error: arguments were not valid JSON ({error})"
            else:
                result = _run_tool(call.function.name, args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": str(result)[:CLIP_TOOL],
                }
            )

    # Not a final answer: the run did not finish, so the caller must not
    # advance .last-dream and pretend these messages were processed.
    raise RuntimeError(f"stopped after {MAX_STEPS} steps without a final answer")


# ------------------------------------------------------------------- transcript


def _session_start(path):
    """Fallback time for messages saved before session.py wrote _ts."""
    try:
        local = datetime.strptime(path.stem, "%Y%m%d-%H%M%S").astimezone()
        return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit] + " ...[truncated]"


def transcript_since(since):
    """User messages and final agent replies newer than `since`, oldest first.

    Only message text: tool calls, tool results and rewind/compaction control
    entries are skipped. AGENT lines are context, never facts.
    """
    if not SESSION_DIR.exists():
        return ""

    rows = []
    for path in SESSION_DIR.glob("*.jsonl"):
        fallback = _session_start(path)
        for line, raw in enumerate(path.read_text().splitlines()):
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                continue

            role = entry.get("role")
            if role == "assistant" and entry.get("tool_calls"):
                continue  # mid-turn narration; the final reply has no tool_calls
            if role not in ("user", "assistant"):
                continue

            content = entry.get("content")
            if not isinstance(content, str) or not content.strip():
                continue

            stamp = entry.get("_ts") or fallback
            if stamp <= since:
                continue
            rows.append((stamp, path.stem, line, role, content))

    if not rows:
        return ""

    rows.sort()
    parts = []
    for stamp, session_id, _line, role, content in rows:
        who = "USER" if role == "user" else "AGENT"
        limit = CLIP_USER if role == "user" else CLIP_AGENT
        parts.append(f"[{stamp}] [{session_id}] {who}: {_clip(content.strip(), limit)}")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ run + state


def last_dream():
    try:
        return LAST_DREAM.read_text().strip() or EPOCH
    except OSError:
        return EPOCH


def _write_last_dream(stamp):
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    LAST_DREAM.write_text(stamp + "\n")


def _log(text):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as file:
        file.write(f"{session.now()} [{Path.cwd()}] {text}\n")


def _cleanup(problems):
    task = (
        "[System check] " + "; ".join(problems) + ". These files are loaded into "
        "every session, so get them under the limit with small edits: move "
        "detailed or rarely needed orders out of instructions.md into a note "
        "(with a line in index.md), merge notes on related topics into one, and "
        "shorten index lines. Don't lose information, move it. Finish with a "
        "short summary of what you changed."
    )
    return _agent(_system(), task)


def dream():
    """One dream run. Returns a process exit code."""
    since = last_dream()
    started = session.now()
    transcript = transcript_since(since)
    if not transcript:
        problems = memory.oversized()
        if not problems:
            print("dream: nothing new")
            return 0
        # No new conversation, but the always-loaded files are too big. That
        # still needs a cleanup pass, even on a quiet night.
        result = _cleanup(problems)
        _log(result)
        print(result)
        return 0

    task = (
        f"Time to dream. Review what the user said since {since} and update "
        "memory to match. Only the conversation below is new.\n\n"
        f"<transcript>\n{transcript}\n</transcript>"
    )
    result = _agent(_system(), task)

    # Only advance the marker after a run that finished. Messages that arrive
    # while this one runs have a later timestamp and are picked up next time.
    _write_last_dream(started)

    problems = memory.oversized()
    if problems:
        try:
            result += "\n\nCleanup: " + _cleanup(problems)
        except Exception as error:  # noqa: BLE001 - the dream itself succeeded
            result += f"\n\nCleanup failed: {type(error).__name__}: {error}"
        remaining = memory.oversized()
        if remaining:
            result += "\n\n(Still over the limit: " + "; ".join(remaining) + ")"

    _log(result)
    print(result)
    return 0


def main():
    memory.ensure()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)

    with LOCK.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("dream: another dream is already running for this project")
            return 0

        try:
            return dream()
        except Exception as error:  # noqa: BLE001 - a batch job reports, never crashes silent
            message = f"dream failed: {type(error).__name__}: {error}"
            _log(message)
            print(message, file=sys.stderr)
            return 1
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


if __name__ == "__main__":
    sys.exit(main())
