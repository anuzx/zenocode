# Zeno

A coding agent for your terminal that remembers your projects.

You run `zenocode` inside any project. It reads, searches, edits and runs code,
asking before anything risky. Between sessions, a background worker turns what
you said into file-based memory, so the next session starts with your standing
orders and the project's details already in context.

No vector database. Memory is plain Markdown.

## How it works

```text
your terminal                     docker compose
┌──────────────┐                 ┌──────────────────────────────┐
│   zenocode   │── cli events ──►│ scheduler  03:00 → /dream     │
│ agent loop   │   SQLite queue  │ worker     runs each dream    │
└──────────────┘◄─ replies ──────└──────────────────────────────┘
        │                                     │
        └──────────► ~/.agents/zeno.db ◄──────┘
                     sessions, projects, timers
```

- **zenocode** runs on the host, in your project, with your files and tools.
- **scheduler** only turns due timers into queue events.
- **worker** claims timer events and runs one dream per registered project.
- Both container services mount your home at the same absolute path, so they
  read and write the same database, sessions and `.zeno/memory` as `zenocode`.

## Quick start

Requirements: Docker, `uv`, and an OpenAI-compatible API.

```bash
git clone https://github.com/anuzx/zeno.git ~/zeno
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

| Path | What |
|---|---|
| `~/.agents/zeno.db` | inbox, outbox, timers, registered projects |
| `~/.agents/env` | `BASE_URL`, `API_KEY`, `MODEL` |
| `~/.agents/sessions/<project>/` | JSONL transcripts and `.last-dream` |
| `~/.agents/dream.log` | dream summaries |
| `<project>/.zeno/memory/` | the project's memory |

Everything is on the host; the containers hold no state.


## Running without Docker

`zenocode` and `zeno-dream` already work on the host after `uv tool install .`.
Docker is only the background scheduler and dream worker. If you prefer not to
use it, run the dream yourself from a project (`zeno-dream`) or from cron.

## Limits

- Projects must live under `$HOME` so the worker can reach them. For another
  root, add a bind mount to `compose.yaml`.
- If your user is not UID/GID 1000, set `ZENO_UID` and `ZENO_GID` in `.env`.
- `zenocode` works with the scheduler stopped; only background dreaming stops.
- Only the terminal channel is implemented. Timers, Telegram and webhooks are
  not user-facing features yet.
