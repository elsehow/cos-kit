# cos-kit

`cos-kit` is a minimalist **HPMA** (highly persistent, multiple agent) toolkit.

Zero runtime dependencies. Pure Python 3.11+ standard library, SQLite FTS5, plain Markdown, and your existing agent CLIs (`claude`, `codex`, `antigravity`).

![Chief of Staff briefing UI](docs/briefing.png)

## My philosophy

Models are getting a *lot* more capable. I’m learning to stay out of the models' way as much as I can. They will write the code they need, and often, they don't need much code at all.

That said, I have a few priors, which this toolkit embodies:

- **Plain files and SQLite.** Easy to inspect, easy to port.
- **Learn every [bitter lesson](http://incompleteideas.net/IncIdeas/BitterLesson.html).** I just learned one about [memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory), and this toolkit is a thin wrapper on top of it.
- **Be stateless when you can.** Our memory, conveniently, allows stateless runs, which makes agent decisions more reproducible (and avoids all manner of compaction amnesia, markdown editing drift, etc).

## How it works

```
Human  <--->  Inbox UI / CLI  <--->  cos (Chief of Staff)  --->  subagents (recursive)
                  (or BYO)               |      ^                   (claude/codex/agy)
                                         v      |
                            L2: state.db  (lossless SQLite + FTS5 event log — source of truth)
                            L0/L1 (optional): AGENTS.md, goals.md, projects/*.md (disposable caches)
```

- **A persistent "chief of staff" (`cos`)**
  - Delegates to an arbitrary number of subagents, recursively (`org.json`, `cos dispatch ... --async`), with least-privilege zone boundaries (`zone.json`).
  - Minimal SQLite Kanban (`cos task` / `cos board`) — or bring your own.
  - Model- and harness-agnostic: swap any agent between `claude`, `codex`, and `agy` on the fly (`cos org set-model`), with automatic fallback on headless wakes (`cos-wake`).
- **Communicate via an inbox UI (or bring your own)**
  - Built-in stdlib web briefing UI plus CLI (`cos inbox`, `laptop/inbox`). The UI is designed for 1-bit e-paper: pure black on white, keyboard-first, nothing moves unless you press a key.
    - **Inbox** (items waiting on you) and **Areas** (priority areas and their projects, from `goals.md`). `j`/`k` move, `1`–`9` jump, `enter` opens the thread to read, `r` opens it ready to reply, `e` archive. `enter` on a project opens its conversations full screen, most recent first; `esc` goes back. The header shows which CLI drives the Chief of Staff; click another to switch.
    - **Writer:** a full-screen, single-column composer for long replies with vim keybindings (`esc`, motions, `d`/`c`/`y`, visual mode, `u`; `:w` saves the draft, `:q` goes back, Shift+Enter sends). Paste or drop files to attach.
    - **`/glance`:** a static 800x480 summary for slow, polled panels (`?ink=bwry` adds red for decisions).
    - Uses the iA Writer fonts if installed, otherwise the system monospace.
- **Run on [exe.dev](https://exe.dev) (or bring your own)**
  - Runs on an always-on Linux VM (`cos systemd` generates ready-to-enable units), locally on macOS/Linux (`cos-services`), or across SSH workers.
- **CoS uses [L2 memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory) (or bring your own)**
  - **L2 (`state.db`, source of truth):** append-only SQLite + FTS5 `events` table storing interactive chats (`claude` / `codex` / `agy`), inbox replies, task updates, worker runs, wakes, and optional meeting transcripts verbatim.
  - **Optional L0/L1 caches (`AGENTS.md`, `goals.md`, `projects/*.md`):** small, disposable files for quick orientation and letting you steer priorities directly. Everything detailed stays in L2 and gets searched on demand with `cos mem`.
  - Background wakes (`cos-wake`) start fresh each turn and query L2 when they need older context.

## Security model

`cos-kit` is designed to run inside an **isolated VM or sandbox** (such as an `exe.dev` VM), not bare on a laptop holding unrelated production credentials:

- `cos web` binds to `127.0.0.1:8000` by default and has **no built-in authentication**. When running on a VM, bind behind `exe.dev`, Tailscale, or an authenticating reverse proxy.
- Headless workers invoke the native CLIs in unattended mode (`--dangerously-skip-permissions` / `--dangerously-bypass-approvals-and-sandbox`), scoped by your VM and `zone.json` guardrails.
- `cos mem sql` always opens SQLite read-only (`mode=ro` + `PRAGMA query_only = ON`).

## Quickstart

### Install as a CLI (`pip` / `uv`)
```sh
git clone https://github.com/elsehow/cos-kit.git && cd cos-kit
pip install -e .              # or: uv tool install .
cos init ~/my-cos
cd ~/my-cos
cos digest
cos web                       # http://127.0.0.1:8000
```

### Or run directly from a clone (no install)
```sh
git clone https://github.com/elsehow/cos-kit.git && cd cos-kit
./bin/cos init ~/my-cos
cd ~/my-cos
../cos-kit/bin/cos digest
../cos-kit/bin/cos web
```

Open an interactive chat in `~/my-cos` with whichever CLI you want (`claude`, `codex`, or `agy`). It loads `AGENTS.md` / `CLAUDE.md`, runs `cos digest`, and shares the same L2 event log with every other CLI and background worker.

## Day-to-day commands

```sh
# Briefing & L2 memory (shared across claude / codex / agy)
cos digest
cos mem describe
cos mem search "query" [--source chat_turn|inbox|worker_run|cos_wake|granola] [--project slug]
cos mem read <event_id> [--window 3] [--same-channel]
cos mem channel <channel>
cos mem sql "SELECT id, ts, source, title FROM events ORDER BY id DESC LIMIT 10"
cos mem ingest                # pull latest interactive claude/codex/agy turns into L2
cos mem backfill              # idempotently backfill existing tasks/inbox/runs into L2

# Human inbox & Kanban
cos inbox list --for human
cos inbox send --to human --kind decision --task 5 --subject "Short title" --body "..."
cos inbox send --to human --reply-to 14 --subject "..." --body "..."   # same thread as inbox #14
cos inbox send --to human --project app --subject "..." --body "..."   # new thread: name its project (or --task)
cos inbox ack 14
cos board
cos task add "Implement feature X" --project app --owner engineer

# Org chart, workers & live status
cos org show
cos org set-model engineer --harness codex --model default
cos dispatch engineer --task 5 --prompt "Review PR #42 and run tests" --async
cos top
cos web --host 127.0.0.1 --port 8000   # restarts itself when the cos-kit source changes (--no-reload to disable)
```

## Running always-on

On a Linux VM (e.g. `exe.dev`), generate `systemd` units tailored to your user and workspace:
```sh
cos systemd --out-dir ./systemd-units --host 127.0.0.1 --port 8000
sudo cp ./systemd-units/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cos-web.service cos-wake.service cos-log-ingest.timer cos-daily-review.timer
```

On macOS or local dev machines, use the built-in PID manager:
```sh
cos-services start web
cos-services start cos-wake
cos-services start log-ingest
cos-services status
```

## Optional extras

Everything outside core `cos` is opt-in and replaceable:
- **`bin/pr-watcher`:** zero-token GitHub PR poller (`gh`) that only wakes a worker when a PR's head SHA, draft status, or review state changes.
- **`bin/granola-watcher`:** polls a single opt-in Granola folder (`--folder-id` or `granola.folder_id` in `zone.json`), archives full raw transcripts to L2, and forwards relevant meetings to `cos`.
- **`bin/staleness-check`:** zero-token weekday check that sends a single `Status check:` card for any `goals.md` workstream or `ideas.md` item untouched for ≥14 days.
- **`laptop/cos` & `laptop/inbox`:** aggregate human inboxes and attach to persistent tmux chats across multiple isolated zones via `~/.config/cos/zones.json`.

## Code layout

```
coslib/
  db.py          # SQLite Kanban, inbox, runs, and immutable L2 events + FTS5
  cli.py         # `cos` CLI (init, systemd, digest, mem, inbox, board, task, org, dispatch, web)
  ingest.py      # Incremental claude / codex / antigravity chat transcript ingestor
  dispatch.py    # Sync & async multi-harness worker dispatch
  web.py         # Stdlib HTTP briefing UI + uploads
  webui.py       # CSS + JS for the e-paper UI (home keys, vim writer)
  org.py         # Declarative org chart & model/harness switching
  policy.py      # Zone isolation & least-privilege grant checks
  activity.py    # Live coordinator + parallel worker inspector (`cos top`)
  scaffold.py    # `cos init` workspace generator & `cos systemd` renderer
bin/             # Standalone executables & optional watchers
laptop/          # Optional remote SSH wrappers (`cos`, `inbox`)
templates/       # Reference `zone.json` and `org.json`
tests/           # Stdlib unittest suite
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT
