"""File-based memory: standing orders, an index and topic notes.

    <project>/.zeno/memory/
    ├── instructions.md   # standing orders (how the user wants work done)
    ├── index.md          # one line per note: what is where
    └── notes/<topic>.md  # details, read only when the index points to them

Only instructions.md and index.md are loaded into the system prompt. Notes
cost nothing until the agent opens one.
"""

from pathlib import Path

ROOT = Path.cwd().resolve() / ".zeno" / "memory"
INSTRUCTIONS = ROOT / "instructions.md"
INDEX = ROOT / "index.md"
NOTES = ROOT / "notes"

# Characters, roughly 4 per token. These two files are paid for on every turn.
LIMITS = {"instructions.md": 2000, "index.md": 3000}

SEEDS = {
    INSTRUCTIONS: "# Standing orders\n",
    INDEX: "# Memory index\n",
}


def ensure():
    """Create the memory folder and seed the two always-loaded files."""
    NOTES.mkdir(parents=True, exist_ok=True)
    for path, heading in SEEDS.items():
        if not path.exists():
            path.write_text(heading)


def _read(path):
    try:
        return path.read_text().strip()
    except OSError:  # missing, unreadable, or not a regular file
        return ""


def files():
    """The two always-loaded files, wrapped for a system prompt."""
    return f"""<instructions>
{_read(INSTRUCTIONS)}
</instructions>

<memory_index>
{_read(INDEX)}
</memory_index>"""


def block():
    """The memory section to append to the system prompt.

    Includes the instructions and the index, never the notes themselves.
    """
    return f"""
## Memory

Your memory for this project lives in {ROOT}.
- instructions.md: the user's standing orders - follow them.
- index.md: one line per note in notes/. Read a note when the index says it
  is relevant.
- notes/<topic>.md: the details.

Both instructions.md and index.md are included below. Keep them short: every
character is paid for on every turn.

When the user asks you to remember something, or tells you a lasting
preference, correction or decision, update memory during the turn:
- standing orders ("always...", "never...", "from now on...") go in
  instructions.md;
- facts and project details go in the matching note in notes/, or a new note
  plus one line in index.md.
Make small edits with str_replace rather than rewriting files. If a note turns
out to be wrong, fix it. Don't save what you can look up again - save a
pointer instead.

{files()}
"""


def oversized():
    """Problems with the always-loaded files, for the dreaming job to fix."""
    problems = []
    for name, limit in LIMITS.items():
        path = ROOT / name
        if path.exists():
            size = len(path.read_text())
            if size > limit:
                problems.append(f"{path} is {size} characters, the limit is {limit}")
    return problems
