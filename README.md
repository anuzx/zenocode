# Zenocode

**A self-improving, always-on personal coding agent.**

`zenocode` works in your terminal, in any project. It reads, searches, edits
and runs code, asks before anything risky, and remembers your standing orders
and each project's details in plain Markdown. A background scheduler and dream worker stay on to consolidate what it learned,
so it gets better at your codebase the more you use it.

No vector database. Memory is plain Markdown.

## Features

- **Agent loop with tools** — `bash`, `read_file`, `write_file`, `str_replace`.
- **Todo planning** — an explicit checklist for multi-step work.
- **Subagents** — read-only explorers with their own context window.
- **Sandboxed bash** — Seatbelt on macOS, bubblewrap on Linux; reads anywhere, writes only inside the project, no network by default.
- **Permission rules** — safe reads run silently, risky commands ask first, dangerous ones are denied.
- **Context management** — long tool output is trimmed, old results shrink, and history compacts automatically when the window fills.
- **Saved sessions** — JSONL per project, with `/rewind`, `/sessions` and `/compact`.
- **File-based memory** — standing orders, an index and topic notes in `.zeno/memory/`; notes load on demand.
- **Dreaming** — a nightly batch job, reviews recent sessions and updates memory.
- **Always-on background services** — Docker Compose runs the scheduler and dream worker, and catches up after downtime.
- **Event inbox and outbox** — a SQLite queue shared by chat, timers and future channels.

## How it works

`zenocode` is the agent you talk to. It runs on your machine, in the project
you are working in, with your files and tools.

The background half is two small services started by Docker Compose. The
scheduler checks for due timers and puts a `/dream` event into a SQLite queue
at 3 AM. The worker picks that event up and runs one dream for every project
`zenocode` has been opened in. Each dream reads that project's recent
sessions, updates its `.zeno/memory/`, and goes back to sleep.

Both containers mount your home directory at the same absolute path, so they
read and write exactly the same database, sessions and memory files as
`zenocode`.

## System architecture
<img width="4660" height="1885" alt="image" src="https://github.com/user-attachments/assets/ab69228d-1979-4b49-8d82-6cd8cdeb8aa4" />


## Quick start

Requirements: Docker, `uv`, and an OpenAI-compatible API.

```bash
git clone https://github.com/anuzx/zenocode.git ~/zeno
cd ~/zeno

cp .env.example .env
# set TZ, ZENO_UID and ZENO_GID (id -u / id -g)

mkdir -p ~/.agents
$EDITOR ~/.agents/env
# BASE_URL=...
# API_KEY=...
# MODEL=...

docker compose up -d --build
uv tool install .
```

Then, in any project under your home directory:

```bash
cd ~/code/my-project
zenocode
```

The first dream runs at 3 AM. To run one now, from the project:

```bash
zeno-dream
```

## Memory

Each project gets its own memory folder:

```text
.zeno/memory/
├── instructions.md   # standing orders: how you want work done
├── index.md          # one line per note: what is where
└── notes/<topic>.md  # details, read only when the index points to them
```

- `instructions.md` and `index.md` are loaded into every system prompt.
- Notes are read on demand; they cost nothing until the agent opens one.
- The agent updates memory during a turn when you tell it something lasting.
- Dreaming also updates memory from recent sessions, so corrections and
  decisions survive even when you did not say "remember this".
- Session JSONL stays the raw transcript. Dreaming never edits it.

## Dreaming

The scheduler seeds one `/dream` timer at `0 3 * * *`, then only enqueues:
it never runs the agent itself. The worker claims the timer event and runs
`src.dream` once for every project `zenocode` has been opened in.

A dream:

1. reads what you said since that project's `.last-dream`;
2. updates `instructions.md`, `index.md` and `notes/*.md`;
3. advances `.last-dream` only if the run finished.

Skipped on a quiet night. If the machine slept through several nights, it
fires once, not once per missed night. If the worker is stopped at 3 AM, the
event waits in the queue until it starts again.

Watch it:

```bash
docker compose logs -f scheduler worker
tail -f ~/.agents/dream.log
```

Force one dream for the current project:

```bash
zeno-dream
```

## Commands

```bash
docker compose up -d --build    # start, or rebuild after pulling new code
docker compose logs -f worker   # follow dream runs
docker compose up -d            # apply .env changes
docker compose down             # stop; data stays on disk

uv tool install --force .       # reinstall zenocode after updating the repo
```

Inside a chat:

```text
/rewind     jump back to an earlier point
/sessions   open a past chat
/compact    summarise history and free context
```

## Where state lives

| Path                            | What                                       |
| ------------------------------- | ------------------------------------------ |
| `~/.agents/zeno.db`             | inbox, outbox, timers, registered projects |
| `~/.agents/env`                 | `BASE_URL`, `API_KEY`, `MODEL`             |
| `~/.agents/sessions/<project>/` | JSONL transcripts and `.last-dream`        |
| `~/.agents/dream.log`           | dream summaries                            |
| `<project>/.zeno/memory/`       | the project's memory                       |

Everything is on the host; the containers hold no state.

## Running without Docker

`zenocode` and `zeno-dream` already work on the host after `uv tool install .`.
Docker is only the background scheduler and dream worker. If you prefer not to
use it, run the dream yourself from a project (`zeno-dream`) or from cron.
