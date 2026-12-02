# cos-kit

`cos-kit` is a minimalist **HPMA** (highly persistent, multiple agent) toolkit.

Zero runtime dependencies. Pure Python 3.11+ standard library, SQLite FTS5, plain Markdown, and your existing agent CLIs (`claude`, `codex`, `antigravity`).

![Chief of Staff briefing UI](docs/briefing.png)

## How it works

```
Human  <--->  Inbox UI / CLI  <--->  cos (Chief of Staff)  --->  subagents (recursive)
                  (or BYO)               |      ^                   (claude/codex/agy)
                                         v      |
                              L0: AGENTS.md / goals.md / reminders.md
                              L1: projects/*.md  (slim index w/ ev# refs)
                              L2: state.db       (lossless SQLite + FTS5 log)
```

- **A persistent "chief of staff" (`cos`)**
  - Delegates to an arbitrary number of subagents, recursively (`org.json`, `cos dispatch ... --async`), with least-privilege zone boundaries (`zone.json`).
  - Minimal SQLite Kanban (`cos task` / `cos board`) — or bring your own.
  - Model- and harness-agnostic: swap any agent between `claude`, `codex`, and `agy` on the fly (`cos org set-model`), with automatic fallback on headless wakes (`cos-wake`).
- **Communicate via an inbox UI (or bring your own)**
  - `cos` is the sole gatekeeper of the human inbox — subagents report to their parent, never directly to you.
  - Built-in single-file stdlib web briefing UI (`Needs you` decision cards with inline reply and file uploads, `Goals & Projects` rendered from `goals.md`, live worker activity) plus CLI (`cos inbox`, `laptop/inbox`).
- **Run on [exe.dev](https://exe.dev) (or bring your own)**
  - Runs on an always-on Linux VM (`cos systemd` generates ready-to-enable units), locally on macOS/Linux (`cos-services`), or across SSH workers.
- **CoS uses [L2 memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory) (or bring your own)**
  - **L0 (hot cache, 0 hops):** `AGENTS.md` (with `CLAUDE.md -> AGENTS.md`), `goals.md`, `reminders.md`.
  - **L1 (index, 1 hop):** slim `projects/*.md` notes with `ev#<id>` pointers.
  - **L2 (lossless source of truth):** append-only SQLite + FTS5 `events` table (`state.db`) storing interactive chats across `claude` / `codex` / `agy`, inbox replies, task updates, worker runs, wakes, and optional meeting transcripts verbatim.

```sh
$ cos mem search "prc_v2"
ev#91 | 2026-12-02 18:04 | worker_run | engineer [api-v2] ch=run:engineer:pr-48
  title: Run #19 engineer (claude) [completed]: Confirmed prc_v2 in items_g2
  match: ...OUTPUT: SELECT AVG(prc_v2)/100.0 FROM >>>items_g2<<<;
ev#84 | 2026-12-02 15:10 | granola | granola-watcher ch=granola:fol_team
  title: Granola (Team): Roadmap sync (2026-12-02)
  match: ...Alex: if >>>prc_v2<<< is green we can cut the release branch Friday...
ev#72 | 2026-12-01 21:14 | chat_turn | human ch=chat:codex:01a22e55
  title: codex (human): Let's keep prc as a deprecated alias for one cycle
```

## Philosophy: stay out of the model's way

Most agent frameworks try to anticipate every workflow up front with DAG engines, plugin SDKs, and lossy memory extraction pipelines. `cos-kit` takes the opposite bet: **stay out of the model's way and let the models write the code they need when they need to write it.**

- **Plain files and SQLite, no magic.** Every piece of state is inspectable with `cat` and `sqlite3`. When you want a new watcher, integration, or view, your CoS can just write a small script in the workspace and schedule it.
- **Defer compression to query time.** Rather than guessing at ingest time which facts to embed or summarize into a wiki, everything lands verbatim in SQLite + FTS5. Stronger models write better SQL and FTS5 queries, so memory scales with model capability instead of framework complexity.
- **Stateless background wakes.** `cos-wake` runs fresh turns seeded with L0 + a 12-event tail + `cos mem` search. No growing context windows, no compaction amnesia, and switching between `claude`, `codex`, and `agy` mid-week is lossless.
- **One strong opinion: protect human attention.** Five parallel workers pinging you directly is chaos. Routing all worker output back to `cos` lets the coordinator fix routine snags, run tests, and surface only short decision cards when human judgment is genuinely needed.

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
cos inbox send --to human --kind decision --subject "Short title" --body "..."
cos inbox ack 14
cos board
cos task add "Implement feature X" --project app --owner engineer

# Org chart, workers & live status
cos org show
cos org set-model engineer --harness codex --model default
cos dispatch engineer --task 5 --prompt "Review PR #42 and run tests" --async
cos top
cos web --host 127.0.0.1 --port 8000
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
  web.py         # Single-file stdlib HTTP briefing UI + uploads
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
