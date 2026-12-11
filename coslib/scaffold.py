"""Workspace scaffolding (`cos init`) and systemd unit rendering for cos-kit."""
from __future__ import annotations

import getpass
import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Any

from .db import Store
from .org import VALID_HARNESSES


def detect_harnesses() -> list[str]:
    """Return installed agent CLIs in preferred fallback order."""
    found: list[str] = []
    home = Path.home()
    checks = (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy"))
    for harness, binary in checks:
        if shutil.which(binary) or (home / ".local/bin" / binary).exists():
            found.append(harness)
    return found or ["claude", "codex", "antigravity"]


def build_default_zone(
    *, zone: str = "main", harness: str = "claude", web_url: str = "http://localhost:8000"
) -> dict[str, Any]:
    return {
        "version": 1,
        "zone": zone,
        "description": f"Chief of Staff zone ({zone})",
        "default_harness": harness,
        "web_url": web_url,
        "blocked_cells": [],
        "allowed_cells": ["local"],
        "allowed_cell_prefixes": ["worker-"],
        "allowed_repos": ["*"],
        "blocked_repos": [],
        "blocked_network": [],
    }


def build_default_org(
    *,
    root: Path,
    zone: str = "main",
    harness: str = "claude",
    fallback_harnesses: list[str] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    fallbacks = fallback_harnesses or [harness, *[h for h in VALID_HARNESSES if h != harness]]
    return {
        "version": 1,
        "zone": zone,
        "agents": {
            "cos": {
                "transport": "local",
                "cell": "local",
                "workdir": str(root),
                "role": "Chief of Staff — coordinates goals, delegates to workers, keeps Kanban and short human inbox",
                "parent": "human",
                "harness": harness,
                "fallback_harnesses": fallbacks,
                "model": model,
                "kind": "coordinator",
                "status": "active",
                "grants": {"repos": {}, "network": []},
                "checked_out_for": None,
            },
            "engineer": {
                "transport": "local",
                "cell": "local",
                "workdir": str(root),
                "role": "Coding, testing, PR reviews, and git worktree tasks",
                "parent": "cos",
                "harness": harness,
                "model": model,
                "kind": "department",
                "status": "idle",
                "grants": {"repos": {}, "network": []},
                "checked_out_for": None,
            },
            "research": {
                "transport": "local",
                "cell": "local",
                "workdir": str(root),
                "role": "Deep research, architecture writeups, and synthesis",
                "parent": "cos",
                "harness": harness,
                "model": model,
                "kind": "department",
                "status": "idle",
                "grants": {"repos": {}, "network": []},
                "checked_out_for": None,
            },
        },
    }


def build_default_agents_md(*, zone: str = "main", web_url: str = "http://localhost:8000") -> str:
    return f"""# Chief of Staff (Zone: `{zone}`)

You are the user's **Chief of Staff** — the fast coordinator who tracks goals,
delegates deep work to background workers, maintains a lossless event log, and
acts as the **sole gatekeeper** of the human's inbox.

## First thing in every conversation

Run `cos digest` (or `./bin/cos digest`) before responding to a fresh session so
you have the current human inbox, unread subagent replies, Kanban board, and
recent L2 events in context. Give a brief 3-line summary if anything is waiting.

## Memory architecture (L0 / L1 / L2)

- **L0 hot cache (zero hops):** `AGENTS.md` (preferences), `goals.md` (rendered on
  `{web_url}`), and `reminders.md`.
- **L1 high-scent index (one hop):** `projects/*.md` — keep slim (current state,
  open questions, and `ev#<id>` / `task #<id>` pointers back into L2).
- **L2 lossless event log:** `state.db` (`events` + SQLite FTS5) capturing
  interactive chats (`claude`/`codex`/`agy`), inbox replies, task updates,
  worker runs, wakes, and optional meeting transcripts verbatim.

Common commands:
```sh
cos digest
cos mem describe
cos mem search "query" [--source chat_turn|inbox|worker_run|cos_wake|granola] [--project slug]
cos mem read <event_id> [--window 3] [--same-channel]
cos mem sql "SELECT id, ts, source, title FROM events ORDER BY id DESC LIMIT 10"
cos mem ingest
cos inbox list --for human
cos inbox send --to human --kind decision --task 5 \\
  --subject "Short title" --body "Context, numbered options, (Recommended), reply line."
cos inbox send --to human --reply-to 14 --subject "..." --body "..."   # answer inbox #14 in the same thread
cos inbox send --to human --project app --subject "..." --body "..."   # new thread with no task: name its project
cos inbox ack 14
cos board
cos task add "Title" --project general --owner engineer
cos org show
cos org set-model engineer --harness claude --model default
cos dispatch engineer --task 5 --prompt "..." --async
```

## Working style

1. **Think one step deeper before escalating.** Fix tooling snags, run tests,
   and resolve routine work via workers instead of interrupting the human.
2. **Write `human` inbox cards like a real Chief of Staff:** short, plain English,
   one decision per card, concrete numbered options with a **(Recommended)** choice,
   and an exact reply line.
3. **Search L2 memory instead of guessing.** Whenever a question touches earlier
   chats, meetings, decisions, or past runs, query `cos mem search|read|sql`
   directly rather than relying on compressed summaries.
4. **Keep `goals.md`, `ideas.md`, and `reminders.md` tidy:**
   - Update `goals.md` (`## Goal` -> `### Workstream` with `- **Status:**`,
     `- **Next:**`, `- **Updated:** YYYY-MM-DD`, `- **Project:** <slug>`).
   - Park non-urgent ideas in `ideas.md` and dated reminders (`- [ ] YYYY-MM-DD — ...`)
     in `reminders.md`.
5. **Persist standing feedback** under `## Human preferences` below (optionally
   citing `(ev#<id>)`) so it carries across chats and model switches.

## Human preferences
- Keep inbox cards and drafts short and written in plain human phrasing.
- Stay on topic and fix obvious bugs directly instead of asking permission.
"""


def build_default_goals_md() -> str:
    today = date.today().isoformat()
    return f"""# Goals

## Ship my current priorities
Keep the highest-leverage projects moving without dropping threads.

### Example workstream
- **Status:** Initialized Chief of Staff workspace.
- **Next:** Replace this placeholder with your real goals or tell `cos` what you're working on.
- **Updated:** {today}
- **Project:** general
"""


def build_default_ideas_md() -> str:
    today = date.today().isoformat()
    return f"""# Ideas (Parking Lot)

Ideas parked for later — kept out of active `goals.md` until ready.

## Future projects
- **Example parked idea** — Replace or remove this line. ({today})
"""


def build_default_reminders_md() -> str:
    return """# Reminders

Date-based reminders checked during daily reviews (`- [ ] YYYY-MM-DD — ...`).
"""


def build_default_pr_policy_md() -> str:
    return """# PR Triage Policy

For every ready-for-review PR with new commits:
1. Check out the PR branch in an isolated git worktree (`../wt-pr-<num>`), inspect the diff, and run the test suite.
2. If tests pass and changes are low-risk, post a concise review comment (or approve/merge per repo norms).
3. If there is a bug, failing test, or genuine product/security tradeoff, do NOT merge — escalate to `cos` with `STATUS: waiting_human`, `NEEDS_HUMAN: yes`, and a 1-sentence decision needed.
"""


def build_default_gitignore() -> str:
    return """state.db
state.db-wal
state.db-shm
.cos-state/
.cos-logs/
uploads/
__pycache__/
*.pyc
"""


def init_workspace(
    target_dir: Path,
    *,
    zone: str = "main",
    harness: str | None = None,
    model: str | None = None,
    web_url: str = "http://localhost:8000",
    force: bool = False,
) -> dict[str, Any]:
    """Initialize a fresh Chief of Staff workspace directory."""
    root = target_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "projects").mkdir(exist_ok=True)
    (root / "policies").mkdir(exist_ok=True)
    (root / "uploads").mkdir(exist_ok=True)

    detected = detect_harnesses()
    chosen_harness = harness or detected[0]
    if chosen_harness not in VALID_HARNESSES:
        raise ValueError(f"invalid harness {chosen_harness!r}; expected one of {VALID_HARNESSES}")
    fallbacks = [chosen_harness, *[h for h in detected if h != chosen_harness]]
    for h in VALID_HARNESSES:
        if h not in fallbacks:
            fallbacks.append(h)

    files: dict[str, str] = {
        "zone.json": json.dumps(
            build_default_zone(zone=zone, harness=chosen_harness, web_url=web_url), indent=2
        )
        + "\n",
        "org.json": json.dumps(
            build_default_org(
                root=root,
                zone=zone,
                harness=chosen_harness,
                fallback_harnesses=fallbacks,
                model=model,
            ),
            indent=2,
        )
        + "\n",
        "AGENTS.md": build_default_agents_md(zone=zone, web_url=web_url),
        "goals.md": build_default_goals_md(),
        "ideas.md": build_default_ideas_md(),
        "reminders.md": build_default_reminders_md(),
        "policies/pr-triage.md": build_default_pr_policy_md(),
        ".gitignore": build_default_gitignore(),
    }

    created: list[str] = []
    skipped: list[str] = []
    for rel, content in files.items():
        path = root / rel
        if path.exists() and not force:
            skipped.append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        created.append(rel)

    claude_link = root / "CLAUDE.md"
    if not claude_link.exists() and not claude_link.is_symlink():
        claude_link.symlink_to("AGENTS.md")
        created.append("CLAUDE.md")
    else:
        skipped.append("CLAUDE.md")

    with Store(root / "state.db"):
        pass
    if "state.db" not in skipped:
        created.append("state.db")

    return {
        "ok": True,
        "root": str(root),
        "zone": zone,
        "harness": chosen_harness,
        "fallback_harnesses": fallbacks,
        "created": created,
        "skipped": skipped,
    }


def render_systemd_units(
    root: Path,
    *,
    user: str | None = None,
    python_bin: str | None = None,
    port: int = 8000,
    host: str = "127.0.0.1",
    all_agy: bool = False,
) -> dict[str, str]:
    """Generate ready-to-install systemd unit files for Linux hosts/VMs."""
    root = root.resolve()
    usr = user or getpass.getuser()
    home = Path(os.path.expanduser(f"~{usr}"))
    py = python_bin or sys.executable
    pkg_root = Path(__file__).resolve().parent.parent
    py_bin_dir = Path(py).resolve().parent

    def _resolve_exec(name: str) -> str:
        for cand in (root / "bin" / name, py_bin_dir / name, pkg_root / "bin" / name):
            if cand.exists():
                return f"{py} {cand}"
        found = shutil.which(name)
        return found if found else f"{py} {pkg_root / 'bin' / name}"

    cos_bin = (
        str(root / "bin/cos")
        if (root / "bin/cos").exists()
        else (
            str(py_bin_dir / "cos")
            if (py_bin_dir / "cos").exists()
            else (shutil.which("cos") or f"{py} -m coslib.cli")
        )
    )
    wake_cmd = f"{_resolve_exec('cos-wake')} --root {root}"
    ingest_cmd = f"{_resolve_exec('log-ingest')} --root {root}"
    if all_agy:
        ingest_cmd += " --all-agy"
    stale_cmd = f"{_resolve_exec('staleness-check')} --root {root}"
    env_block = (
        f"User={usr}\n"
        f"WorkingDirectory={root}\n"
        f"Environment=HOME={home}\n"
        f"Environment=COS_ROOT={root}\n"
        f"Environment=PATH={home}/.local/bin:/usr/local/bin:/usr/bin:/bin\n"
    )
    web_exec = (
        f"{cos_bin} --root {root} web --host {host} --port {port}"
        if " " not in cos_bin
        else f"{cos_bin} --root {root} web --host {host} --port {port}"
    )
    return {
        "cos-web.service": (
            "[Unit]\n"
            "Description=Chief of Staff Web Briefing Dashboard\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            "Type=simple\n"
            f"{env_block}"
            f"ExecStart={web_exec}\n"
            "Restart=always\n"
            "RestartSec=3\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        ),
        "cos-wake.service": (
            "[Unit]\n"
            "Description=Chief of Staff Stateless Inbox Wake Loop\n"
            "After=network-online.target\n\n"
            "[Service]\n"
            "Type=simple\n"
            f"{env_block}"
            f"ExecStart=/bin/sh -c 'while true; do {wake_cmd}; sleep 15; done'\n"
            "KillMode=process\n"
            "Restart=always\n"
            "RestartSec=5\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        ),
        "cos-log-ingest.service": (
            "[Unit]\n"
            "Description=Chief of Staff Multi-Harness Chat Transcript Ingest (L2)\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"{env_block}"
            f"ExecStart={ingest_cmd}\n"
        ),
        "cos-log-ingest.timer": (
            "[Unit]\n"
            "Description=Ingest interactive Claude/Codex/Antigravity chats every minute\n\n"
            "[Timer]\n"
            "OnBootSec=30s\n"
            "OnUnitActiveSec=1min\n"
            "Unit=cos-log-ingest.service\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        ),
        "cos-daily-review.service": (
            "[Unit]\n"
            "Description=Chief of Staff Weekday Staleness Check\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"{env_block}"
            f"ExecStart={stale_cmd}\n"
        ),
        "cos-daily-review.timer": (
            "[Unit]\n"
            "Description=Run Chief of Staff weekday staleness check at 08:30\n\n"
            "[Timer]\n"
            "OnCalendar=Mon..Fri *-*-* 08:30:00\n"
            "Persistent=true\n"
            "Unit=cos-daily-review.service\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        ),
    }
