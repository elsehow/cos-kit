"""Dispatch tasks synchronously or asynchronously to local or SSH worker agents."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .db import Store
from .org import HARNESS_EFFORTS, OrgChart
from .policy import assert_cell_allowed, load_zone

CHAT_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")


def sanitize_chat_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    if not slug or not slug[0].isalpha():
        slug = "t-" + slug
    slug = slug[:48].rstrip("-")
    if not CHAT_RE.match(slug):
        slug = "task"
    return slug


def build_worker_prompt(
    *,
    agent_id: str,
    task: dict[str, Any] | None,
    prompt: str,
    local_org: dict[str, Any],
    scoped_tasks: list[dict[str, Any]],
    cos_root: Path | None = None,
) -> str:
    header = [
        f"You are subagent `{agent_id}` reporting to `{local_org.get('parent', {}).get('id', 'cos') if local_org.get('parent') else 'cos'}`.",
        "Operate strictly within your cell's granted repositories and network endpoints.",
        "If you lack a needed permission or need a human decision, do NOT try to work around it—report it clearly as a blocker.",
    ]
    if cos_root is not None:
        cos_bin = cos_root / "bin/cos"
        cli_prefix = f"{cos_bin} --root {cos_root}" if cos_bin.exists() else f"cos --root {cos_root}"
        header.append(
            f"\nShared read-only L2 memory (past runs, meeting transcripts, chats, and decisions): "
            f"`{cli_prefix} mem search \"<query>\"`, "
            f"`{cli_prefix} mem read <id>`, or "
            f"`{cli_prefix} mem sql \"SELECT ...\"`."
        )
    if task:
        header.append(
            f"\nAssigned Kanban Task #{task['id']} [{task['project']}] ({task['status']}): {task['title']}"
        )
        if task.get("description"):
            header.append(f"Task context: {task['description']}")
    if scoped_tasks:
        lines = [
            f"- #{t['id']} [{t['status']}] {t['title']}" for t in scoped_tasks[:12]
        ]
        header.append("\nYour current scoped Kanban view:\n" + "\n".join(lines))
    header.append(
        "\nAt the end of your response, include a concise structured block:\n"
        "STATUS: done | waiting_human | blocked | in_progress\n"
        "SUMMARY: <1-3 sentence outcome>\n"
        "NEEDS_HUMAN: yes | no\n"
        "LINKS: <comma-separated URLs or none>\n"
    )
    header.append("\n---\nTASK INSTRUCTIONS:\n" + prompt.strip())
    return "\n".join(header)


def parse_worker_structured_tail(text: str) -> dict[str, Any]:
    """Extract optional STATUS/SUMMARY/NEEDS_HUMAN/LINKS markers from worker prose."""
    result: dict[str, Any] = {
        "status": None,
        "summary": "",
        "needs_human": False,
        "links": [],
    }
    for line in text.splitlines():
        m = re.match(r"^\s*(STATUS|SUMMARY|NEEDS_HUMAN|LINKS)\s*:\s*(.+?)\s*$", line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if key == "STATUS":
            norm = val.lower().strip()
            if norm in ("done", "waiting_human", "blocked", "in_progress"):
                result["status"] = norm
        elif key == "SUMMARY":
            result["summary"] = val
        elif key == "NEEDS_HUMAN":
            result["needs_human"] = val.lower() in ("yes", "true", "1")
        elif key == "LINKS":
            if val.lower() != "none":
                result["links"] = [u.strip() for u in val.split(",") if u.strip()]
    if not result["summary"]:
        non_empty = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
        result["summary"] = " ".join(non_empty[-3:])[:400] if non_empty else "(no output)"
    return result


def dispatch_sync(
    root: Path,
    *,
    agent_id: str,
    prompt: str,
    task_id: int | None = None,
    chat: str | None = None,
    harness: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    caller: str = "cos",
    timeout: int = 3600,
    dry_run: bool = False,
    runner_cmd: list[str] | None = None,
) -> dict[str, Any]:
    zone = load_zone(root)
    org = OrgChart(root)
    spec = org.get(agent_id)
    transport = spec.get("transport", "local")
    cell = spec.get("cell") or agent_id
    assert_cell_allowed(zone, cell)

    effective_harness = harness or spec.get("harness") or zone.get("default_harness", "codex")
    effective_model = model if model is not None else spec.get("model")
    allowed_efforts = HARNESS_EFFORTS.get(effective_harness, ())
    if effort is not None:
        effective_effort = None if effort in ("", "default", "none") else effort
        if effective_effort and effective_effort not in allowed_efforts:
            raise ValueError(
                f"{effective_harness} has no effort level {effort!r}; expected one of {allowed_efforts or '(none)'}"
            )
    else:
        spec_effort = spec.get("effort")
        effective_effort = spec_effort if (spec_effort and spec_effort in allowed_efforts) else None
    workdir = spec.get("workdir")

    with Store(root / "state.db") as store:
        task = store.get_task(task_id) if task_id is not None else None
        if task_id is not None and task is None:
            raise KeyError(f"task #{task_id} not found")
        effective_chat = sanitize_chat_name(
            chat or (f"task-{task_id}" if task_id else f"{agent_id}-work")
        )
        scoped_tasks = store.list_tasks(owner=agent_id)
        local_org = org.local_view(agent_id)
        full_prompt = build_worker_prompt(
            agent_id=agent_id,
            task=task,
            prompt=prompt,
            local_org=local_org,
            scoped_tasks=scoped_tasks,
            cos_root=root if transport == "local" else None,
        )

        payload: dict[str, Any] = {
            "chat": effective_chat,
            "harness": effective_harness,
            "model": effective_model,
            "effort": effective_effort,
            "prompt": full_prompt,
        }
        if workdir:
            payload["cwd"] = workdir

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "agent_id": agent_id,
                "transport": transport,
                "cell": cell,
                "chat": effective_chat,
                "harness": effective_harness,
                "model": effective_model,
                "effort": effective_effort,
                "cwd": workdir,
                "prompt_preview": full_prompt[:400],
            }

        if task_id is not None:
            store.update_task(
                task_id,
                owner=agent_id,
                status="in_progress",
                cell=cell,
                chat=effective_chat,
            )

        run = store.start_run(
            task_id=task_id,
            agent_id=agent_id,
            cell=cell,
            chat=effective_chat,
            harness=effective_harness,
            model=effective_model,
            prompt=prompt,
        )
        run_id = run["id"]

        if runner_cmd is not None:
            proc = subprocess.run(
                runner_cmd,
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
            )
        elif transport == "local":
            venv_runner = Path(sys.executable).resolve().parent / "worker-runner"
            on_path = shutil.which("cos-worker-runner") or shutil.which("worker-runner")
            if (root / "bin/worker-runner").exists():
                runner_argv = [sys.executable, str(root / "bin/worker-runner"), "--stdin-json"]
            elif venv_runner.exists():
                runner_argv = [sys.executable, str(venv_runner), "--stdin-json"]
            elif on_path:
                runner_argv = [on_path, "--stdin-json"]
            elif (Path.home() / ".local/bin/cos-worker-runner").exists():
                runner_argv = [str(Path.home() / ".local/bin/cos-worker-runner"), "--stdin-json"]
            else:
                pkg_runner = Path(__file__).resolve().parent.parent / "bin/worker-runner"
                runner_argv = [sys.executable, str(pkg_runner), "--stdin-json"]
            proc = subprocess.run(
                runner_argv,
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
            )
        elif transport == "ssh":
            host = spec.get("host") or cell
            remote_runner = spec.get("runner") or "cos-worker-runner"
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", host, remote_runner, "--stdin-json"],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
            )
        else:
            raise ValueError(f"unsupported transport {transport!r} for agent {agent_id!r} (expected 'local' or 'ssh')")

        stdout_text = proc.stdout.decode("utf-8", errors="replace").strip()
        stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()

        worker_result: dict[str, Any] = {}
        if stdout_text:
            for line in reversed(stdout_text.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        worker_result = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        pass

        reply_text = worker_result.get("reply") or stdout_text or stderr_text
        parsed = parse_worker_structured_tail(reply_text)
        ok = proc.returncode == 0 and worker_result.get("ok", proc.returncode == 0)

        run_status = "completed" if ok else "failed"
        summary = parsed["summary"] if ok else (worker_result.get("error") or stderr_text or "worker failed")[:400]
        store.finish_run(
            run_id,
            status=run_status,
            exit_code=proc.returncode,
            summary=summary,
            raw_output=(stdout_text + ("\nSTDERR:\n" + stderr_text if stderr_text else ""))[:20000],
        )

        # Update Kanban task status based on worker outcome
        if task_id is not None:
            new_status = parsed["status"] or ("done" if ok else "blocked")
            if parsed["needs_human"] and new_status == "done":
                new_status = "waiting_human"
            existing_links = task["links"] if task else []
            merged_links = list(dict.fromkeys([*existing_links, *parsed["links"]]))
            store.update_task(
                task_id,
                status=new_status,
                links=merged_links,
                notes=summary,
            )

        # Deliver completion message ONLY to caller's inbox (e.g. cos).
        # Subagents never post directly to `human`; CoS (via cos-wake or chat)
        # thinks one step deeper, solves what it can, and writes short action cards
        # for `human` only when genuine human input is needed.
        subject_prefix = f"[task #{task_id}] " if task_id else ""
        caller_kind = "review" if (not ok or parsed["needs_human"]) else "fyi"
        caller_msg = store.post_inbox(
            recipient=caller,
            sender=agent_id,
            kind=caller_kind,
            subject=f"{subject_prefix}{agent_id} ({run_status}): {summary[:90]}",
            body=(
                f"Worker: {agent_id} ({transport}:{effective_chat})\n"
                f"Needs human flag from worker: {'yes' if parsed['needs_human'] else 'no'}\n"
                f"Summary: {summary}\n\n"
                f"{reply_text[:4000]}"
            ),
            task_id=task_id,
            links=parsed["links"],
        )

        return {
            "ok": ok,
            "run_id": run_id,
            "agent_id": agent_id,
            "cell": cell,
            "chat": effective_chat,
            "harness": effective_harness,
            "model": effective_model,
            "effort": effective_effort,
            "summary": summary,
            "needs_human": parsed["needs_human"],
            "links": parsed["links"],
            "caller_inbox_id": caller_msg["id"],
            "human_inbox_id": None,
        }


def dispatch_async(
    root: Path,
    *,
    agent_id: str,
    prompt: str,
    task_id: int | None = None,
    chat: str | None = None,
    harness: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    caller: str = "cos",
) -> dict[str, Any]:
    """Spawn a detached background `cos dispatch` process so CoS returns immediately."""
    zone = load_zone(root)
    org = OrgChart(root)
    spec = org.get(agent_id)
    assert_cell_allowed(zone, spec.get("cell") or agent_id)

    log_dir = root / ".cos-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "coslib.cli",
        "--root",
        str(root),
        "dispatch",
        agent_id,
        "--prompt",
        prompt,
        "--caller",
        caller,
        "--json",
    ]
    if task_id is not None:
        cmd += ["--task", str(task_id)]
    if chat:
        cmd += ["--chat", chat]
    if harness:
        cmd += ["--harness", harness]
    if model is not None:
        cmd += ["--model", model]
    if effort is not None:
        cmd += ["--effort", effort]

    log_file = log_dir / f"dispatch-{agent_id}-{task_id or 'ad-hoc'}.log"
    with log_file.open("ab") as lf:
        proc = subprocess.Popen(
            cmd,
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return {
        "ok": True,
        "async": True,
        "pid": proc.pid,
        "agent_id": agent_id,
        "cell": spec["cell"],
        "log": str(log_file),
    }
