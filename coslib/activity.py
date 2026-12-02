"""Live activity inspection for the Coordinator (cos-wake) and parallel workers."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from .db import Store


def _list_processes() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,etime=,args="],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    out: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        out.append({"pid": pid, "ppid": ppid, "etime": parts[2], "args": parts[3]})
    return out


def _descendant_leaf_command(root_pid: int, procs: list[dict[str, Any]]) -> str:
    by_ppid: dict[int, list[dict[str, Any]]] = {}
    for p in procs:
        by_ppid.setdefault(p["ppid"], []).append(p)
    # Walk down to find the most specific active child command (e.g. pytest, git, gh)
    leaves: list[dict[str, Any]] = []
    stack = list(by_ppid.get(root_pid, []))
    seen = {root_pid}
    while stack:
        cur = stack.pop()
        if cur["pid"] in seen:
            continue
        seen.add(cur["pid"])
        kids = by_ppid.get(cur["pid"], [])
        if kids:
            stack.extend(kids)
        else:
            leaves.append(cur)
    if not leaves:
        return ""
    # Prefer non-wrapper leaf command
    for lf in reversed(leaves):
        cmd = lf["args"]
        if any(k in cmd for k in ("pytest", "unittest", "git ", "gh ", "python", "npm", "node", "bash -c")):
            # Trim Claude's shell-snapshot boilerplate if present
            m = re.search(r"eval '(.+?)'", cmd)
            if m:
                return m.group(1)[:140]
            return cmd[:140]
    return leaves[-1]["args"][:140]


def parse_activity(procs: list[dict[str, Any]], running_runs: list[dict[str, Any]]) -> dict[str, Any]:
    coordinator: dict[str, Any] = {"state": "idle", "pid": None, "etime": None, "activity": "waiting on cos inbox"}
    workers: list[dict[str, Any]] = []

    for p in procs:
        args = p["args"]
        # Active coordinator wake turn
        if "bin/cos-wake" in args and "_wake_loop" not in args:
            leaf = _descendant_leaf_command(p["pid"], procs)
            coordinator = {
                "state": "working",
                "pid": p["pid"],
                "etime": p["etime"],
                "activity": leaf or "processing cos inbox",
            }
        # Dispatched parallel worker
        elif "coslib.cli" in args and " dispatch " in args:
            m_agent = re.search(r" dispatch (\S+)", args)
            m_task = re.search(r" --task (\d+)", args)
            agent = m_agent.group(1) if m_agent else "worker"
            task_id = int(m_task.group(1)) if m_task else None
            leaf = _descendant_leaf_command(p["pid"], procs)
            workers.append(
                {
                    "pid": p["pid"],
                    "agent": agent,
                    "task_id": task_id,
                    "etime": p["etime"],
                    "activity": leaf or "running turn",
                }
            )

    # Annotate workers with task titles / run IDs from DB when available
    runs_by_task = {r["task_id"]: r for r in running_runs if r.get("task_id") is not None}
    for w in workers:
        run = runs_by_task.get(w["task_id"])
        if run:
            w["run_id"] = run["id"]
            w["harness"] = run["harness"]
            w["chat"] = run["chat"]

    return {
        "coordinator": coordinator,
        "workers": workers,
        "running_count": (1 if coordinator["state"] == "working" else 0) + len(workers),
    }


def snapshot(root: Path) -> dict[str, Any]:
    procs = _list_processes()
    with Store(root / "state.db") as store:
        recent_runs = store.list_runs(limit=20)
        running_runs = [r for r in recent_runs if r.get("status") == "running"]
        human_unread = store.list_inbox(recipient="human", only_unread=True)
        cos_unread = store.list_inbox(recipient="cos", only_unread=True)
        in_progress_tasks = store.list_tasks(status="in_progress")
        tasks_by_id = {t["id"]: t for t in store.list_tasks(include_closed=True)}

    act = parse_activity(procs, running_runs)
    for w in act["workers"]:
        t = tasks_by_id.get(w.get("task_id"))
        if t:
            w["task_title"] = t["title"]
            w["project"] = t["project"]

    return {
        "ok": True,
        **act,
        "human_unread": len(human_unread),
        "cos_unread": len(cos_unread),
        "in_progress_tasks": [
            {"id": t["id"], "project": t["project"], "owner": t["owner"], "title": t["title"]}
            for t in in_progress_tasks
        ],
    }


def format_top(snap: dict[str, Any], zone_name: str = "main") -> str:
    coord = snap["coordinator"]
    workers = snap["workers"]
    lines = [
        f"[{zone_name}] Live Activity — active: {snap['running_count']} | "
        f"human inbox unread: {snap['human_unread']} | cos inbox unread: {snap['cos_unread']}"
    ]
    c_state = coord["state"].upper()
    c_time = f" ({coord['etime']})" if coord.get("etime") else ""
    lines.append(f"  COORDINATOR  [{c_state:<7}]{c_time}  {coord['activity']}")
    if workers:
        for w in workers:
            tid = f"#{w['task_id']}" if w.get("task_id") else "ad-hoc"
            title = f" — {w['task_title']}" if w.get("task_title") else ""
            harness = f"/{w['harness']}" if w.get("harness") else ""
            lines.append(
                f"  WORKER       [{w['agent']}{harness}] ({w['etime']}) task {tid}{title}"
            )
            lines.append(f"               ↳ {w['activity']}")
    else:
        lines.append("  WORKERS      (none running right now)")
    return "\n".join(lines)
