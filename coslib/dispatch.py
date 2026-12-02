"""Dispatch tasks to local, SSH, or sandboxed (optional Kuggis) worker agents."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .db import Store
from .org import OrgChart
from .policy import (
    PolicyError,
    assert_cell_allowed,
    assert_network_allowed,
    assert_repo_allowed,
    load_zone,
)

CHAT_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}$")


def sanitize_chat_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    if not slug or not slug[0].isalpha():
        slug = "t-" + slug
    slug = slug[:48].rstrip("-")
    if not CHAT_RE.match(slug):
        slug = "task"
    return slug


def find_kuggis_bin() -> str:
    found = shutil.which("kuggis")
    if found:
        return found
    for candidate in (
        Path.home() / ".local/bin/kuggis",
        Path.home() / ".config/kuggis/bin/kuggis",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FileNotFoundError("kuggis binary not found on PATH or in ~/.local/bin / ~/.config/kuggis/bin")


def run_kuggis(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = 120,
    kuggis_bin: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    binary = kuggis_bin or find_kuggis_bin()
    return subprocess.run(
        [binary, *args],
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )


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
    if transport == "kuggis":
        assert_cell_allowed(zone, cell)

    effective_harness = harness or spec.get("harness") or zone.get("default_harness", "codex")
    effective_model = model if model is not None else spec.get("model")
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
            local_runner = shutil.which("cos-worker-runner")
            if local_runner:
                runner_argv = [local_runner, "--stdin-json"]
            elif (Path.home() / ".local/bin/cos-worker-runner").exists():
                runner_argv = [str(Path.home() / ".local/bin/cos-worker-runner"), "--stdin-json"]
            elif (root / "bin/worker-runner").exists():
                runner_argv = [sys.executable, str(root / "bin/worker-runner"), "--stdin-json"]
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
            host = spec.get("host") or f"{cell}.exe.xyz"
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", host, "~/.local/bin/cos-worker-runner", "--stdin-json"],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
            )
        else:
            proc = run_kuggis(
                [
                    cell,
                    "--exec",
                    "--",
                    "/home/agent/.local/bin/cos-worker-runner",
                    "--stdin-json",
                ],
                input_bytes=json.dumps(payload).encode("utf-8"),
                timeout=timeout,
            )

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
        resume_hint = (
            f"kuggis {cell} {effective_chat}"
            if transport == "kuggis"
            else f"{transport}:{effective_chat}"
        )
        caller_msg = store.post_inbox(
            recipient=caller,
            sender=agent_id,
            kind=caller_kind,
            subject=f"{subject_prefix}{agent_id} ({run_status}): {summary[:90]}",
            body=(
                f"Worker: {agent_id} ({resume_hint})\n"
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
    caller: str = "cos",
) -> dict[str, Any]:
    """Spawn a detached background `cos dispatch` process so CoS returns immediately."""
    zone = load_zone(root)
    org = OrgChart(root)
    spec = org.get(agent_id)
    if spec.get("transport", "kuggis") == "kuggis":
        assert_cell_allowed(zone, spec["cell"])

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


def _broker_api(path: str, body: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    """Call the Kuggis GitHub broker over HTTPS using standard proxy env vars.

    Needed when `cos` runs inside a restricted-egress Kuggis cell where direct
    outbound TCP is blocked and all HTTPS must traverse HTTPS_PROXY.
    """
    ws_root = Path(os.environ.get("KUGGIS_STATE_DIR") or (Path.home() / ".config/kuggis/workspaces"))
    settings = json.loads((ws_root / "github-operator.json").read_text(encoding="utf-8"))
    url = settings["url"].rstrip("/") + path
    token = Path(settings["admin_token_file"]).read_text(encoding="utf-8").strip()
    req = urllib.request.Request(
        url,
        method="POST",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "cos-kit",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub broker HTTP {exc.code}: {detail}") from None


def _cell_broker_id(cell: str) -> str:
    ws_root = Path(os.environ.get("KUGGIS_STATE_DIR") or (Path.home() / ".config/kuggis/workspaces"))
    receipt = ws_root / cell / "workspace.json.github.json"
    if not receipt.exists():
        raise FileNotFoundError(f"cell {cell!r} has no GitHub broker receipt at {receipt}")
    return str(json.loads(receipt.read_text(encoding="utf-8"))["cell"])


def zone_grant(
    root: Path,
    *,
    cell: str,
    kind: str,
    target: str,
    role: str = "read",
    dry_run: bool = False,
) -> dict[str, Any]:
    zone = load_zone(root)
    assert_cell_allowed(zone, cell)
    if kind == "repo":
        assert_repo_allowed(zone, target, role)
        kuggis_args = [cell, "--grant", "repo", target, "--role", role, "--json"]
        if dry_run:
            return {"ok": True, "dry_run": True, "args": kuggis_args}
        if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
            res = _broker_api(
                "/admin/repos/add",
                {"cell": _cell_broker_id(cell), "repo": target, "role": role},
            )
            return {"ok": True, "cell": cell, "kind": "repo", "target": target, "role": role, **res}
    elif kind == "network":
        assert_network_allowed(zone, target)
        kuggis_args = [cell, "--grant", "network", target, "--json"]
        if dry_run:
            return {"ok": True, "dry_run": True, "args": kuggis_args}
    else:
        raise PolicyError(f"unsupported grant kind: {kind!r}")
    proc = run_kuggis(kuggis_args, timeout=120)
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(f"kuggis grant failed ({proc.returncode}): {out or err}")
    return json.loads(out) if out.startswith("{") else {"ok": True, "output": out}


def zone_revoke(
    root: Path,
    *,
    cell: str,
    kind: str,
    target: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    zone = load_zone(root)
    assert_cell_allowed(zone, cell)
    if kind == "repo":
        kuggis_args = [cell, "--revoke", "repo", target, "--json"]
        if dry_run:
            return {"ok": True, "dry_run": True, "args": kuggis_args}
        if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
            res = _broker_api(
                "/admin/repos/remove",
                {"cell": _cell_broker_id(cell), "repo": target},
            )
            return {"ok": True, "cell": cell, "kind": "repo", "target": target, **res}
    elif kind == "network":
        kuggis_args = [cell, "--revoke", "network", target, "--json"]
        if dry_run:
            return {"ok": True, "dry_run": True, "args": kuggis_args}
    else:
        raise PolicyError(f"unsupported revoke kind: {kind!r}")
    proc = run_kuggis(kuggis_args, timeout=120)
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        raise RuntimeError(f"kuggis revoke failed ({proc.returncode}): {out or err}")
    return json.loads(out) if out.startswith("{") else {"ok": True, "output": out}


def bench_checkout(
    root: Path,
    *,
    task_label: str,
    repos: dict[str, str],
    network: list[str],
    agent_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    zone = load_zone(root)
    org = OrgChart(root)
    if agent_id:
        spec = org.get(agent_id)
    else:
        found = org.find_idle_bench()
        if not found:
            raise PolicyError("no idle warm-bench workers available")
        agent_id, spec = found
    cell = spec["cell"]
    assert_cell_allowed(zone, cell)
    for repo, role in repos.items():
        assert_repo_allowed(zone, repo, role)
    for ep in network:
        assert_network_allowed(zone, ep)

    actions = []
    for repo, role in repos.items():
        actions.append(zone_grant(root, cell=cell, kind="repo", target=repo, role=role, dry_run=dry_run))
    for ep in network:
        actions.append(zone_grant(root, cell=cell, kind="network", target=ep, dry_run=dry_run))

    if not dry_run:
        org.mark_bench_checked_out(agent_id, task_label=task_label, repos=repos, network=network)
    return {"ok": True, "agent_id": agent_id, "cell": cell, "dry_run": dry_run, "actions": actions}


def bench_release(
    root: Path,
    *,
    agent_id: str,
    clean_workspace: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    zone = load_zone(root)
    org = OrgChart(root)
    spec = org.get(agent_id)
    if spec.get("kind") != "bench":
        raise PolicyError(f"agent {agent_id!r} is not a warm-bench worker")
    cell = spec["cell"]
    assert_cell_allowed(zone, cell)

    grants = spec.get("grants", {})
    actions = []
    for repo in list(grants.get("repos", {}).keys()):
        actions.append(zone_revoke(root, cell=cell, kind="repo", target=repo, dry_run=dry_run))
    for ep in list(grants.get("network", [])):
        actions.append(zone_revoke(root, cell=cell, kind="network", target=ep, dry_run=dry_run))

    if clean_workspace and not dry_run:
        # Clean scratch files in /home/agent/workspace/scratch if present
        run_kuggis(
            [cell, "--exec", "--", "sh", "-c", "rm -rf /home/agent/workspace/scratch/* 2>/dev/null || true"],
            timeout=60,
        )
    if not dry_run:
        org.mark_bench_released(agent_id)
    return {"ok": True, "agent_id": agent_id, "cell": cell, "dry_run": dry_run, "actions": actions}
