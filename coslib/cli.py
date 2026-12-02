"""Command-line interface for Chief of Staff (used by both the human and the CoS agent)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .activity import format_top, snapshot as activity_snapshot
from .db import INBOX_STATES, PRIORITIES, Store, TASK_STATUSES
from .ingest import ingest_all
from .dispatch import (
    bench_checkout,
    bench_release,
    dispatch_async,
    dispatch_sync,
    zone_grant,
    zone_revoke,
)
from .org import OrgChart, VALID_HARNESSES
from .policy import PolicyError, load_zone
from .scaffold import init_workspace, render_systemd_units
from .web import serve


def resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env_root = os.environ.get("COS_ROOT")
    if env_root:
        return Path(env_root).resolve()
    cwd = Path.cwd()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "zone.json").exists() and (candidate / "org.json").exists():
            return candidate
    return Path(__file__).resolve().parent.parent


def _print(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        print(data)


def format_inbox_human(zone_name: str, items: list[dict[str, Any]], recipient: str) -> str:
    waiting = [i for i in items if i["kind"] in ("urgent", "decision", "review") and i["state"] == "unread"]
    fyi = [i for i in items if i["kind"] in ("fyi", "normal") and i["state"] == "unread"]
    header = f"[{zone_name}] {recipient} inbox: {len(waiting)} waiting, {len(fyi)} FYI ({len(items)} active)"
    if not items:
        return header + "\n  (empty)"
    lines = [header]
    for item in items:
        mark = "*" if item["state"] == "unread" else " "
        tag = item["kind"].upper()
        lines.append(f" {mark} #{item['id']:<3} [{tag:<8}] {item['subject']}")
        # Show ACTION / REC lines inline so the actual ask is immediately scannable
        body_lines = [ln.strip() for ln in (item.get("body") or "").splitlines() if ln.strip()]
        action_lines = [ln for ln in body_lines if ln.startswith(("ACTION:", "REC:"))]
        for al in action_lines[:2]:
            lines.append(f"                {al}")
        if not action_lines and body_lines:
            lines.append(f"                {body_lines[0][:120]}")
        for link in (item.get("links") or [])[:3]:
            lines.append(f"                {link}")
        if len(item.get("links") or []) > 3:
            lines.append(f"                (+{len(item['links']) - 3} more links — run `inbox show {item['id']}`)")
    return "\n".join(lines)


def format_board(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        return "(no active tasks)"
    order = ["waiting_human", "in_progress", "blocked", "todo", "backlog", "done", "cancelled"]
    lines: list[str] = []
    for st in order:
        group = [t for t in tasks if t["status"] == st]
        if not group:
            continue
        lines.append(f"== {st.upper()} ({len(group)}) ==")
        for t in group:
            resume = f" | {t['cell']}/{t['chat']}" if t.get("cell") and t.get("chat") else ""
            lines.append(
                f"  #{t['id']:<3} [{t['project']}] {t['title']} (owner={t['owner']}, {t['priority']}{resume})"
            )
            if t.get("notes"):
                lines.append(f"       ↳ {t['notes'][:140]}")
    return "\n".join(lines)


def format_event_tail(events: list[dict[str, Any]], *, max_title: int = 96) -> str:
    if not events:
        return "(no recent events)"
    lines = ["== RECENT EVENTS (L2 memory — search with `./bin/cos mem search|read|sql`) =="]
    for ev in events:
        ts = (ev.get("ts") or "")[:16].replace("T", " ")
        proj = f" [{ev['project']}]" if ev.get("project") else ""
        actor = f" ({ev['actor']})" if ev.get("actor") else ""
        label = (ev.get("title") or "").strip() or (ev.get("body") or "").strip().splitlines()[0] if (ev.get("title") or ev.get("body")) else ""
        label = label.replace("\n", " ")[:max_title]
        lines.append(f"  ev#{ev['id']:<4} {ts} {ev['source']:<16}{actor}{proj}: {label}")
    return "\n".join(lines)


def format_mem_describe(info: dict[str, Any]) -> str:
    lines = [
        f"Events: {info['total_events']} (FTS5={'on' if info['fts5_enabled'] else 'off'}, "
        f"range={info['min_ts'] or '-'} .. {info['max_ts'] or '-'})",
    ]
    if info["by_source"]:
        lines.append("\nBy source:")
        for r in info["by_source"]:
            lines.append(f"  {r['source']:<18} {r['count']:>5}  latest={r['latest_ts']}")
    if info["top_projects"]:
        lines.append("\nTop projects:")
        for r in info["top_projects"]:
            lines.append(f"  {r['project']:<24} {r['count']:>5}  latest={r['latest_ts']}")
    if info["recent_channels"]:
        lines.append("\nRecent channels:")
        for r in info["recent_channels"]:
            lines.append(f"  {r['channel']:<36} ({r['source']}, {r['count']} ev, latest={r['latest_ts']})")
    lines.append("\nTables (queryable via `./bin/cos mem sql`):")
    for tbl, cols in info["tables"].items():
        lines.append(f"  {tbl}: {', '.join(cols)}")
    return "\n".join(lines)


def format_mem_search(hits: list[dict[str, Any]]) -> str:
    if not hits:
        return "(no matching events)"
    lines: list[str] = []
    for h in hits:
        ts = (h.get("ts") or "")[:16].replace("T", " ")
        proj = f" [{h['project']}]" if h.get("project") else ""
        ch = f" ch={h['channel']}" if h.get("channel") else ""
        lines.append(f"ev#{h['id']} | {ts} | {h['source']} | {h.get('actor') or '-'}{proj}{ch}")
        if h.get("title"):
            lines.append(f"  title: {h['title']}")
        snip = (h.get("snippet") or h.get("body") or "").strip().replace("\n", " ")
        if snip:
            lines.append(f"  match: {snip[:240]}")
    return "\n".join(lines)


def format_mem_event(ev: dict[str, Any]) -> str:
    lines = [
        f"=== ev#{ev['id']} | {ev['ts']} | {ev['source']} ===",
        f"actor={ev.get('actor') or '-'} | channel={ev.get('channel') or '-'} | project={ev.get('project') or '-'} | task_id={ev.get('task_id')}",
    ]
    if ev.get("title"):
        lines.append(f"title: {ev['title']}")
    if ev.get("meta"):
        lines.append(f"meta: {json.dumps(ev['meta'])}")
    lines.append("")
    lines.append(ev.get("body") or "")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cos", description="Chief of Staff CLI (model-agnostic HPMA framework)")
    p.add_argument("--root", help="Path to CoS zone directory (defaults to COS_ROOT or cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)

    # init
    s_init = sub.add_parser("init", help="Initialize a new Chief of Staff workspace directory")
    s_init.add_argument("directory", nargs="?", default=".", help="Target directory (default: current directory)")
    s_init.add_argument("--zone", default="main", help="Zone name (default: main)")
    s_init.add_argument("--harness", choices=VALID_HARNESSES, default=None, help="Preferred CLI harness")
    s_init.add_argument("--model", default=None, help="Optional model name")
    s_init.add_argument("--web-url", default="http://localhost:8000", help="Dashboard URL shown in AGENTS.md")
    s_init.add_argument("--force", action="store_true", help="Overwrite existing config files")
    s_init.add_argument("--json", action="store_true")

    # systemd
    s_sys = sub.add_parser("systemd", help="Render systemd unit files for this workspace")
    s_sys.add_argument("--out-dir", default=None, help="Write unit files to directory (default: print to stdout)")
    s_sys.add_argument("--user", default=None, help="Linux user to run services as")
    s_sys.add_argument("--host", default="127.0.0.1", help="Web dashboard bind host")
    s_sys.add_argument("--port", type=int, default=8000, help="Web dashboard port")
    s_sys.add_argument("--all-agy", action="store_true", help="Pass --all-agy to log-ingest on dedicated VMs")
    s_sys.add_argument("--json", action="store_true")

    # digest
    s = sub.add_parser("digest", help="Concise startup briefing for human or CoS chat")
    s.add_argument("--no-ingest", action="store_true", help="Skip incremental chat transcript ingest")
    s.add_argument("--json", action="store_true")

    # inbox
    s_in = sub.add_parser("inbox", help="View, send, ack, or archive inbox messages")
    in_sub = s_in.add_subparsers(dest="inbox_cmd")
    s_in.add_argument("--for", dest="recipient", default="human")
    s_in.add_argument("--all", action="store_true", help="Include archived items")
    s_in.add_argument("--unread", action="store_true", help="Only unread items")
    s_in.add_argument("--json", action="store_true")

    in_list = in_sub.add_parser("list", help="List inbox items")
    in_list.add_argument("--for", dest="recipient", default="human")
    in_list.add_argument("--all", action="store_true")
    in_list.add_argument("--unread", action="store_true")
    in_list.add_argument("--json", action="store_true")

    in_show = in_sub.add_parser("show", help="Show full body of an inbox item")
    in_show.add_argument("id", type=int)
    in_show.add_argument("--json", action="store_true")

    in_send = in_sub.add_parser("send", help="Deliver a message to an agent or human inbox")
    in_send.add_argument("--to", required=True)
    in_send.add_argument("--from", dest="sender", default="cos")
    in_send.add_argument("--kind", choices=PRIORITIES, default="fyi")
    in_send.add_argument("--subject", required=True)
    in_send.add_argument("--action", default="", help="1-line human action item (prepended as ACTION:)")
    in_send.add_argument("--rec", default="", help="1-line CoS recommendation (prepended as REC:)")
    in_send.add_argument("--body", default="")
    in_send.add_argument("--task", type=int)
    in_send.add_argument("--link", action="append", default=[])
    in_send.add_argument("--no-supersede", action="store_true", help="Do not archive earlier inbox items for the same task")
    in_send.add_argument("--json", action="store_true")

    for verb in ("read", "ack", "archive"):
        v = in_sub.add_parser(verb, help=f"Mark inbox item as {verb}")
        v.add_argument("ids", type=int, nargs="+")
        v.add_argument("--note", default=None)
        v.add_argument("--json", action="store_true")

    # board
    s_b = sub.add_parser("board", help="Show Kanban board")
    s_b.add_argument("--project")
    s_b.add_argument("--owner")
    s_b.add_argument("--status", choices=TASK_STATUSES)
    s_b.add_argument("--all", action="store_true", help="Include done/cancelled tasks")
    s_b.add_argument("--json", action="store_true")

    # task
    s_t = sub.add_parser("task", help="Create or update Kanban tasks")
    t_sub = s_t.add_subparsers(dest="task_cmd", required=True)
    t_add = t_sub.add_parser("add", help="Create a task")
    t_add.add_argument("title")
    t_add.add_argument("--project", default="general")
    t_add.add_argument("--owner", default="cos")
    t_add.add_argument("--assigned-by", default="human")
    t_add.add_argument("--status", choices=TASK_STATUSES, default="todo")
    t_add.add_argument("--priority", choices=PRIORITIES, default="normal")
    t_add.add_argument("--description", default="")
    t_add.add_argument("--link", action="append", default=[])
    t_add.add_argument("--json", action="store_true")

    t_upd = t_sub.add_parser("update", help="Update a task")
    t_upd.add_argument("id", type=int)
    t_upd.add_argument("--status", choices=TASK_STATUSES)
    t_upd.add_argument("--owner")
    t_upd.add_argument("--project")
    t_upd.add_argument("--priority", choices=PRIORITIES)
    t_upd.add_argument("--notes")
    t_upd.add_argument("--cell")
    t_upd.add_argument("--chat")
    t_upd.add_argument("--json", action="store_true")

    t_show = t_sub.add_parser("show", help="Show task details")
    t_show.add_argument("id", type=int)
    t_show.add_argument("--json", action="store_true")

    # org
    s_o = sub.add_parser("org", help="Inspect or update org chart and agent models")
    o_sub = s_o.add_subparsers(dest="org_cmd")
    s_o.add_argument("--json", action="store_true")

    o_show = o_sub.add_parser("show", help="Print org chart")
    o_show.add_argument("--local-for", help="Show local view for one agent")
    o_show.add_argument("--json", action="store_true")

    o_model = o_sub.add_parser("set-model", help="Switch harness and/or model for an agent")
    o_model.add_argument("agent_id")
    o_model.add_argument("--harness", choices=VALID_HARNESSES)
    o_model.add_argument("--model", help="Model name or 'default' to clear")
    o_model.add_argument("--json", action="store_true")

    o_reg = o_sub.add_parser("register", help="Register a new agent/cell in the org chart")
    o_reg.add_argument("agent_id")
    o_reg.add_argument("--cell", required=True)
    o_reg.add_argument("--role", required=True)
    o_reg.add_argument("--parent", default="cos")
    o_reg.add_argument("--harness", choices=VALID_HARNESSES, default="codex")
    o_reg.add_argument("--model")
    o_reg.add_argument("--kind", choices=("department", "bench", "watcher"), default="department")
    o_reg.add_argument("--json", action="store_true")

    # dispatch
    s_d = sub.add_parser("dispatch", help="Send a task turn to a worker cell headlessly")
    s_d.add_argument("agent_id")
    s_d.add_argument("--prompt", required=True)
    s_d.add_argument("--task", type=int)
    s_d.add_argument("--chat")
    s_d.add_argument("--harness", choices=VALID_HARNESSES)
    s_d.add_argument("--model")
    s_d.add_argument("--caller", default="cos")
    s_d.add_argument("--async", dest="is_async", action="store_true")
    s_d.add_argument("--timeout", type=int, default=3600)
    s_d.add_argument("--dry-run", action="store_true")
    s_d.add_argument("--json", action="store_true")

    # bench
    s_bn = sub.add_parser("bench", help="Check out or release a warm-bench worker cell")
    bn_sub = s_bn.add_subparsers(dest="bench_cmd", required=True)
    bn_co = bn_sub.add_parser("checkout", help="Grant least-privilege access to an idle bench worker")
    bn_co.add_argument("--for", dest="task_label", required=True)
    bn_co.add_argument("--agent", dest="agent_id")
    bn_co.add_argument("--repo", action="append", default=[], help="OWNER/REPO:read|develop")
    bn_co.add_argument("--network", action="append", default=[], help="HOST:PORT")
    bn_co.add_argument("--dry-run", action="store_true")
    bn_co.add_argument("--json", action="store_true")

    bn_rel = bn_sub.add_parser("release", help="Revoke grants and return bench worker to idle")
    bn_rel.add_argument("agent_id")
    bn_rel.add_argument("--keep-workspace", action="store_true")
    bn_rel.add_argument("--dry-run", action="store_true")
    bn_rel.add_argument("--json", action="store_true")

    # grant / revoke (zone-guarded wrappers around kuggis)
    s_g = sub.add_parser("grant", help="Zone-guarded kuggis grant on a worker cell")
    s_g.add_argument("cell")
    s_g.add_argument("kind", choices=("repo", "network"))
    s_g.add_argument("target")
    s_g.add_argument("--role", choices=("read", "develop"), default="read")
    s_g.add_argument("--dry-run", action="store_true")
    s_g.add_argument("--json", action="store_true")

    s_r = sub.add_parser("revoke", help="Zone-guarded kuggis revoke on a worker cell")
    s_r.add_argument("cell")
    s_r.add_argument("kind", choices=("repo", "network"))
    s_r.add_argument("target")
    s_r.add_argument("--dry-run", action="store_true")
    s_r.add_argument("--json", action="store_true")

    # runs
    s_runs = sub.add_parser("runs", help="List recent worker dispatches")
    s_runs.add_argument("--agent")
    s_runs.add_argument("--limit", type=int, default=15)
    s_runs.add_argument("--json", action="store_true")

    # top (live coordinator & parallel workers)
    s_top = sub.add_parser("top", help="Show live coordinator and parallel worker activity")
    s_top.add_argument("--json", action="store_true")

    # web
    s_w = sub.add_parser("web", help="Serve private Inbox + Kanban + Org web dashboard")
    s_w.add_argument("--host", default="0.0.0.0")
    s_w.add_argument("--port", type=int, default=8000)

    # mem (L2 immutable event log + FTS5 + read-only SQL)
    s_m = sub.add_parser("mem", help="Query and manage the lossless L2 event log (FTS5 + SQL)")
    m_sub = s_m.add_subparsers(dest="mem_cmd", required=True)

    m_desc = m_sub.add_parser("describe", help="Show event log schema, sources, counts, and active channels")
    m_desc.add_argument("--json", action="store_true")

    m_srch = m_sub.add_parser("search", help="Full-text search (FTS5) across all events")
    m_srch.add_argument("query", help="FTS5 search query (phrases, boolean ops, or plain keywords)")
    m_srch.add_argument("--source", help="Filter by event source (granola, chat_turn, inbox, worker_run, cos_wake, ...)")
    m_srch.add_argument("--project", help="Filter by project slug")
    m_srch.add_argument("--actor", help="Filter by actor")
    m_srch.add_argument("--channel", help="Filter by channel")
    m_srch.add_argument("--since", help="Lower bound ISO timestamp/date (e.g. 2026-11-01)")
    m_srch.add_argument("--until", help="Upper bound ISO timestamp/date")
    m_srch.add_argument("--limit", type=int, default=20)
    m_srch.add_argument("--json", action="store_true")

    m_read = m_sub.add_parser("read", help="Read full verbatim event (with optional surrounding window)")
    m_read.add_argument("id", type=int)
    m_read.add_argument("--window", type=int, default=0, help="Include N events before and after")
    m_read.add_argument("--same-channel", action="store_true", help="Restrict --window to the same channel")
    m_read.add_argument("--json", action="store_true")

    m_ch = m_sub.add_parser("channel", help="Read verbatim events from a single channel/session")
    m_ch.add_argument("channel")
    m_ch.add_argument("--from-id", type=int)
    m_ch.add_argument("--to-id", type=int)
    m_ch.add_argument("--limit", type=int, default=40)
    m_ch.add_argument("--json", action="store_true")

    m_tail = m_sub.add_parser("tail", help="Show most recent events across all sources")
    m_tail.add_argument("--limit", type=int, default=15)
    m_tail.add_argument("--source")
    m_tail.add_argument("--project")
    m_tail.add_argument("--channel")
    m_tail.add_argument("--json", action="store_true")

    m_sql = m_sub.add_parser("sql", help="Run a read-only SQL query against state.db")
    m_sql.add_argument("query")
    m_sql.add_argument("--limit", type=int, default=100)
    m_sql.add_argument("--json", action="store_true")

    m_log = m_sub.add_parser("log", help="Append a durable event to the L2 event log")
    m_log.add_argument("--source", default="note")
    m_log.add_argument("--channel", default="")
    m_log.add_argument("--actor", default="cos")
    m_log.add_argument("--project", default="")
    m_log.add_argument("--task", type=int)
    m_log.add_argument("--title", default="")
    m_log.add_argument("--body", required=True)
    m_log.add_argument("--json", action="store_true")

    m_bf = m_sub.add_parser("backfill", help="Idempotently backfill existing tasks, inbox, and runs into events")
    m_bf.add_argument("--json", action="store_true")

    m_ing = m_sub.add_parser("ingest", help="Incrementally ingest interactive Claude/Codex/Antigravity chats into events")
    m_ing.add_argument("--home", default=None, help="Override home directory")
    m_ing.add_argument("--all-agy", action="store_true", help="Ingest all Antigravity conversations under ~/.gemini")
    m_ing.add_argument("--json", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = resolve_root(args.root)
    as_json = bool(getattr(args, "json", False))

    try:
        if args.cmd == "init":
            res = init_workspace(
                Path(args.directory),
                zone=args.zone,
                harness=args.harness,
                model=args.model,
                web_url=args.web_url,
                force=args.force,
            )
            if as_json:
                _print(res, True)
            else:
                print(f"Initialized CoS workspace at {res['root']} (zone={res['zone']}, harness={res['harness']})")
                if res["created"]:
                    print("Created: " + ", ".join(res["created"]))
                if res["skipped"]:
                    print("Skipped (already exist): " + ", ".join(res["skipped"]))
                print("\nNext steps:")
                print(f"  cd {res['root']}")
                print("  cos digest      # inspect inbox, board, and L2 memory")
                print("  cos web         # launch local briefing UI on http://127.0.0.1:8000")
            return 0

        if args.cmd == "systemd":
            units = render_systemd_units(
                root,
                user=args.user,
                host=args.host,
                port=args.port,
                all_agy=args.all_agy,
            )
            if args.out_dir:
                out_dir = Path(args.out_dir).expanduser().resolve()
                out_dir.mkdir(parents=True, exist_ok=True)
                for name, text in units.items():
                    (out_dir / name).write_text(text, encoding="utf-8")
                _print(
                    {"ok": True, "out_dir": str(out_dir), "units": sorted(units)}
                    if as_json
                    else f"Wrote {len(units)} systemd units to {out_dir}",
                    as_json,
                )
            elif as_json:
                _print({"ok": True, "units": units}, True)
            else:
                for name, text in units.items():
                    print(f"### {name}\n{text}")
            return 0

        zone = load_zone(root)
        zone_name = zone.get("zone", "main")

        if args.cmd == "digest":
            if not getattr(args, "no_ingest", False):
                try:
                    ingest_all(root)
                except Exception:
                    pass
            with Store(root / "state.db") as store:
                human_items = store.list_inbox(recipient="human", include_archived=False)
                cos_items = store.list_inbox(recipient="cos", only_unread=True)
                tasks = store.list_tasks(include_closed=False)
                recent = store.recent_events(limit=8)
            payload = {
                "ok": True,
                "zone": zone_name,
                "human_inbox": human_items,
                "cos_unread_count": len(cos_items),
                "open_tasks": tasks,
                "recent_events": [
                    {k: ev[k] for k in ("id", "ts", "source", "channel", "actor", "project", "task_id", "title")}
                    for ev in recent
                ],
            }
            if as_json:
                _print(payload, True)
            else:
                print(format_inbox_human(zone_name, human_items, "human"))
                if cos_items:
                    print(f"\n[cos unread: {len(cos_items)} message(s) from subagents]")
                print("\n" + format_board(tasks))
                if recent:
                    print("\n" + format_event_tail(recent))
                print(f"\n[L2 memory: {root} — search with `./bin/cos mem describe|search|read|sql`]")
            return 0

        if args.cmd == "inbox":
            icmd = args.inbox_cmd or "list"
            with Store(root / "state.db") as store:
                if icmd == "list":
                    items = store.list_inbox(
                        recipient=args.recipient,
                        include_archived=args.all,
                        only_unread=args.unread,
                    )
                    if as_json:
                        _print({"ok": True, "zone": zone_name, "recipient": args.recipient, "items": items}, True)
                    else:
                        print(format_inbox_human(zone_name, items, args.recipient))
                elif icmd == "show":
                    item = store.get_inbox_item(args.id)
                    if not item:
                        raise KeyError(f"inbox item #{args.id} not found")
                    if as_json:
                        _print({"ok": True, "item": item}, True)
                    else:
                        print(f"#{item['id']} [{item['kind'].upper()}] {item['subject']}")
                        print(f"From: {item['sender']} -> {item['recipient']} | State: {item['state']} | {item['created_at']}")
                        if item.get("links"):
                            print("Links: " + ", ".join(item["links"]))
                        print("\n" + item["body"])
                elif icmd == "send":
                    parts = []
                    if args.action:
                        parts.append(f"ACTION: {args.action.strip()}")
                    if args.rec:
                        parts.append(f"REC: {args.rec.strip()}")
                    if args.body:
                        parts.append(args.body.strip())
                    full_body = "\n".join(parts)
                    item = store.post_inbox(
                        recipient=args.to,
                        sender=args.sender,
                        kind=args.kind,
                        subject=args.subject,
                        body=full_body,
                        task_id=args.task,
                        links=args.link,
                        supersede_task=(args.to == "human" and not args.no_supersede),
                    )
                    _print({"ok": True, "item": item} if as_json else f"Sent inbox #{item['id']} to {args.to}", as_json)
                elif icmd in ("read", "ack", "archive"):
                    state_map = {"read": "read", "ack": "acked", "archive": "archived"}
                    updated = [
                        store.update_inbox_state(i, state_map[icmd], resolution=args.note)
                        for i in args.ids
                    ]
                    _print(
                        {"ok": True, "items": updated}
                        if as_json
                        else f"Updated {len(updated)} inbox item(s) -> {state_map[icmd]}",
                        as_json,
                    )
            return 0

        if args.cmd == "board":
            with Store(root / "state.db") as store:
                tasks = store.list_tasks(
                    project=args.project,
                    owner=args.owner,
                    status=args.status,
                    include_closed=args.all,
                )
            _print({"ok": True, "tasks": tasks} if as_json else format_board(tasks), as_json)
            return 0

        if args.cmd == "task":
            with Store(root / "state.db") as store:
                if args.task_cmd == "add":
                    t = store.create_task(
                        args.title,
                        description=args.description,
                        project=args.project,
                        owner=args.owner,
                        assigned_by=args.assigned_by,
                        status=args.status,
                        priority=args.priority,
                        links=args.link,
                    )
                    _print({"ok": True, "task": t} if as_json else f"Created task #{t['id']}: {t['title']}", as_json)
                elif args.task_cmd == "update":
                    t = store.update_task(
                        args.id,
                        status=args.status,
                        owner=args.owner,
                        project=args.project,
                        priority=args.priority,
                        notes=args.notes,
                        cell=args.cell,
                        chat=args.chat,
                    )
                    _print({"ok": True, "task": t} if as_json else f"Updated task #{t['id']} -> {t['status']}", as_json)
                elif args.task_cmd == "show":
                    t = store.get_task(args.id)
                    if not t:
                        raise KeyError(f"task #{args.id} not found")
                    _print({"ok": True, "task": t} if as_json else json.dumps(t, indent=2), as_json)
            return 0

        if args.cmd == "org":
            org = OrgChart(root)
            ocmd = args.org_cmd or "show"
            if ocmd == "show":
                local_for = getattr(args, "local_for", None)
                if local_for:
                    view = org.local_view(local_for)
                    _print({"ok": True, **view} if as_json else json.dumps(view, indent=2), as_json)
                else:
                    _print({"ok": True, "agents": org.agents()} if as_json else org.render_tree(), as_json)
            elif ocmd == "set-model":
                spec = org.set_model(args.agent_id, harness=args.harness, model=args.model)
                _print(
                    {"ok": True, "agent_id": args.agent_id, "spec": spec}
                    if as_json
                    else f"Updated {args.agent_id}: harness={spec['harness']} model={spec.get('model') or 'default'}",
                    as_json,
                )
            elif ocmd == "register":
                spec = org.register_agent(
                    args.agent_id,
                    cell=args.cell,
                    role=args.role,
                    parent=args.parent,
                    harness=args.harness,
                    model=args.model,
                    kind=args.kind,
                    zone=zone,
                )
                _print({"ok": True, "agent_id": args.agent_id, "spec": spec} if as_json else f"Registered {args.agent_id}", as_json)
            return 0

        if args.cmd == "dispatch":
            if args.is_async:
                res = dispatch_async(
                    root,
                    agent_id=args.agent_id,
                    prompt=args.prompt,
                    task_id=args.task,
                    chat=args.chat,
                    harness=args.harness,
                    model=args.model,
                    caller=args.caller,
                )
            else:
                res = dispatch_sync(
                    root,
                    agent_id=args.agent_id,
                    prompt=args.prompt,
                    task_id=args.task,
                    chat=args.chat,
                    harness=args.harness,
                    model=args.model,
                    caller=args.caller,
                    timeout=args.timeout,
                    dry_run=args.dry_run,
                )
            _print(res if as_json else json.dumps(res, indent=2), as_json)
            return 0 if res.get("ok") else 1

        if args.cmd == "bench":
            if args.bench_cmd == "checkout":
                repos: dict[str, str] = {}
                for spec in args.repo:
                    if ":" in spec:
                        r, role = spec.rsplit(":", 1)
                    else:
                        r, role = spec, "read"
                    repos[r] = role
                res = bench_checkout(
                    root,
                    task_label=args.task_label,
                    repos=repos,
                    network=args.network,
                    agent_id=args.agent_id,
                    dry_run=args.dry_run,
                )
                _print(res if as_json else f"Checked out {res['agent_id']} (cell={res['cell']})", as_json)
            elif args.bench_cmd == "release":
                res = bench_release(
                    root,
                    agent_id=args.agent_id,
                    clean_workspace=not args.keep_workspace,
                    dry_run=args.dry_run,
                )
                _print(res if as_json else f"Released {res['agent_id']} back to idle", as_json)
            return 0

        if args.cmd == "grant":
            res = zone_grant(root, cell=args.cell, kind=args.kind, target=args.target, role=args.role, dry_run=args.dry_run)
            _print(res if as_json else json.dumps(res, indent=2), as_json)
            return 0

        if args.cmd == "revoke":
            res = zone_revoke(root, cell=args.cell, kind=args.kind, target=args.target, dry_run=args.dry_run)
            _print(res if as_json else json.dumps(res, indent=2), as_json)
            return 0

        if args.cmd == "runs":
            with Store(root / "state.db") as store:
                runs = store.list_runs(agent_id=args.agent, limit=args.limit)
            if as_json:
                _print({"ok": True, "runs": runs}, True)
            else:
                for r in runs:
                    print(f"#{r['id']:<3} {r['agent_id']} ({r['cell']}/{r['harness']}) [{r['status']}] {r['summary'][:100]}")
            return 0

        if args.cmd == "top":
            snap = activity_snapshot(root)
            _print(snap if as_json else format_top(snap, zone_name=zone_name), as_json)
            return 0

        if args.cmd == "web":
            serve(root, host=args.host, port=args.port)
            return 0

        if args.cmd == "mem":
            mcmd = args.mem_cmd
            if mcmd == "ingest":
                res = ingest_all(
                    root,
                    home=Path(args.home).resolve() if args.home else None,
                    all_agy=args.all_agy,
                )
                _print(
                    res
                    if as_json
                    else f"Ingested {res.get('total_added', 0)} new chat turns ({res.get('added')})",
                    as_json,
                )
                return 0
            with Store(root / "state.db") as store:
                if mcmd == "describe":
                    info = store.describe_events()
                    _print({"ok": True, **info} if as_json else format_mem_describe(info), as_json)
                elif mcmd == "search":
                    hits = store.search_events(
                        args.query,
                        source=args.source,
                        project=args.project,
                        actor=args.actor,
                        channel=args.channel,
                        since=args.since,
                        until=args.until,
                        limit=args.limit,
                    )
                    _print({"ok": True, "hits": hits} if as_json else format_mem_search(hits), as_json)
                elif mcmd == "read":
                    res = store.read_event(
                        args.id, window=args.window, same_channel=args.same_channel
                    )
                    if as_json:
                        _print({"ok": True, **res}, True)
                    else:
                        blocks = [
                            *[format_mem_event(e) for e in res["before"]],
                            format_mem_event(res["event"]),
                            *[format_mem_event(e) for e in res["after"]],
                        ]
                        print("\n\n".join(blocks))
                elif mcmd == "channel":
                    evs = store.read_channel(
                        args.channel, from_id=args.from_id, to_id=args.to_id, limit=args.limit
                    )
                    if as_json:
                        _print({"ok": True, "channel": args.channel, "events": evs}, True)
                    else:
                        print("\n\n".join(format_mem_event(e) for e in evs) or "(no events in channel)")
                elif mcmd == "tail":
                    evs = store.recent_events(
                        limit=args.limit,
                        source=args.source,
                        project=args.project,
                        channel=args.channel,
                    )
                    _print({"ok": True, "events": evs} if as_json else format_event_tail(evs), as_json)
                elif mcmd == "sql":
                    res = store.query_sql_readonly(args.query, limit=args.limit)
                    if as_json:
                        _print({"ok": True, **res}, True)
                    else:
                        if not res["rows"]:
                            print("(0 rows)")
                        else:
                            print(json.dumps(res["rows"], indent=2))
                            if res["truncated"]:
                                print(f"(truncated at {args.limit} rows — pass --limit or refine SQL)")
                elif mcmd == "log":
                    ev = store.append_event(
                        source=args.source,
                        channel=args.channel,
                        actor=args.actor,
                        project=args.project,
                        task_id=args.task,
                        title=args.title,
                        body=args.body,
                    )
                    _print({"ok": True, "event": ev} if as_json else f"Logged ev#{ev['id']} ({ev['source']})", as_json)
                elif mcmd == "backfill":
                    added = store.backfill_events()
                    _print({"ok": True, "added": added} if as_json else f"Backfilled events: {added}", as_json)
            return 0

        return 0
    except (PolicyError, KeyError, ValueError, FileNotFoundError, RuntimeError) as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
