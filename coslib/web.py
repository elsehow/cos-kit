"""Low-stimulation Chief of Staff briefing page, designed for 1-bit e-paper.

  - Inbox: only unread items actually waiting on the human; open one, reply, or archive
  - Areas: priority areas and the active projects in each (from goals.md)
  - Writer: full-screen, vim-keyed composer for long replies (see webui.py)
  - /glance: static 800x480 summary for slow, polled e-paper panels
  - /debug: raw org chart, processes, and run history
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_FORM_BYTES = 2 * 1024 * 1024  # long prompts from the writer
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".svg"}
INLINE_SAFE_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic"}


def _safe_upload_name(raw_name: str, content_type: str = "") -> str:
    base = Path(unquote(raw_name or "")).name
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not base:
        ext = mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or ".bin"
        base = "pasted" + ext
    if len(base) > 80:
        stem, suf = Path(base).stem[:64], Path(base).suffix[:16]
        base = stem + suf
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(4)}-{base}"


def save_upload(root: Path, raw_name: str, data: bytes, content_type: str = "") -> dict[str, Any]:
    if not data:
        raise ValueError("empty upload")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"file exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit")
    up_dir = root / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    stored = _safe_upload_name(raw_name, content_type)
    dest = up_dir / stored
    fd, tmp = tempfile.mkstemp(prefix=".up-", dir=up_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return {
        "ok": True,
        "name": Path(unquote(raw_name or stored)).name or stored,
        "stored": stored,
        "path": str(dest.resolve()),
        "url": f"/uploads/{stored}",
        "size": len(data),
        "is_image": dest.suffix.lower() in IMAGE_EXTS,
    }


def _append_attachments(text: str, raw_attachments: str) -> str:
    try:
        paths = json.loads(raw_attachments or "[]")
    except json.JSONDecodeError:
        paths = []
    clean = [str(p).strip() for p in paths if isinstance(p, str) and str(p).strip()]
    if not clean:
        return text
    block = "Attached files (saved on this VM — read/inspect directly):\n" + "\n".join(
        f"- {p}" for p in clean
    )
    return (text + "\n\n" + block).strip() if text else block

from .activity import snapshot as activity_snapshot
from .db import Store
from .org import HARNESS_EFFORTS, OrgChart, VALID_HARNESSES
from .policy import load_zone
from .scaffold import detect_harnesses
from .webui import CSS, FONT_STACK, JS, THEME_JS

PKG_DIR = Path(__file__).resolve().parent


def _source_stamp() -> tuple[tuple[str, int], ...]:
    """(name, mtime_ns) of every module in this package: changes whenever the code on disk does."""
    out = []
    for p in sorted(PKG_DIR.glob("*.py")):
        try:
            out.append((p.name, p.stat().st_mtime_ns))
        except OSError:
            pass
    return tuple(out)


# The code this process is running. Part of the page fingerprint, so open pages refresh after a restart.
BUILD_STAMP = _source_stamp()
BUILD_ID = hashlib.sha256(repr(BUILD_STAMP).encode()).hexdigest()[:12]

PROJECT_TITLES = {
    "general": "General",
}


def _esc(s: Any) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def _pretty_project(slug: str) -> str:
    if slug in PROJECT_TITLES:
        return PROJECT_TITLES[slug]
    return slug.replace("-", " ").replace("_", " ").title()


def _upload_relpath(url: str) -> str | None:
    parsed = urlparse(url.strip())
    if parsed.netloc and not (
        parsed.netloc.endswith(".exe.xyz") or parsed.netloc.startswith(("localhost", "127.0.0.1"))
    ):
        return None
    if not parsed.path.startswith("/uploads/"):
        return None
    raw = unquote(parsed.path[len("/uploads/") :]).strip("/")
    if not raw:
        return None
    parts = Path(raw).parts
    if any(p in ("", ".", "..") or "/" in p or "\\" in p for p in parts):
        return None
    return "/".join(parts)


def _extract_body_upload_links(root: Path, body: str, existing_links: list[str]) -> list[str]:
    if not body:
        return []
    up_root = (root / "uploads").resolve()
    seen = {r for u in existing_links if (r := _upload_relpath(u))}
    found: list[str] = []
    pat = re.compile(
        r"(?:(?:/home/[^/\s`'()]+|~)/(?:cos/)?uploads/|(?<![A-Za-z0-9_.-])/uploads/)([^\s`'(),;>]+)"
    )
    for m in pat.finditer(body):
        cand = m.group(1).rstrip(".,:;!?)")
        rel = _upload_relpath("/uploads/" + cand)
        if not rel or rel in seen:
            continue
        target = (up_root / rel).resolve()
        if target.is_relative_to(up_root) and target.is_file():
            seen.add(rel)
            found.append("/uploads/" + rel)
    return found


def _render_link_chip(url: str) -> str:
    rel = _upload_relpath(url)
    if rel:
        name = Path(rel).name
        href = "/uploads/" + quote(rel, safe="/") + "?download=1"
        return (
            f'<a class="chip-link chip-download" href="{_esc(href)}" '
            f'download="{_esc(name)}">↓ Download {_esc(name)}</a>'
        )
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return f'<span class="chip-link">{_esc(url)}</span>'
    return (
        f'<a class="chip-link" href="{_esc(url)}" target="_blank" rel="noopener">'
        f"{_esc(_pretty_link_label(url))} ↗</a>"
    )


def _pretty_link_label(url: str) -> str:
    m = re.search(r"github\.com/[^/]+/([^/]+)/pull/(\d+)", url)
    if m:
        return f"PR #{m.group(2)} ({m.group(1)})"
    m = re.search(r"github\.com/[^/]+/([^/]+)/issues/(\d+)", url)
    if m:
        return f"Issue #{m.group(2)} ({m.group(1)})"
    m = re.search(r"github\.com/[^/]+/([^/]+)/compare/(.+)", url)
    if m:
        return f"Compare {m.group(2)}"
    parsed = urlparse(url)
    return parsed.netloc or url


def _parse_inbox_body(body: str) -> tuple[str, str, list[str]]:
    """Split a CoS inbox item into (action, recommendation, extra_lines)."""
    action = ""
    rec = ""
    extra: list[str] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("ACTION:"):
            action = line[len("ACTION:") :].strip()
        elif line.startswith("REC:"):
            rec = line[len("REC:") :].strip()
        elif line.startswith("Details:"):
            # Project notes are already shown right below; keep terse
            continue
        else:
            extra.append(line)
    if not action and extra:
        action = extra.pop(0)
    return action, rec, extra


def _inline_md(text: str) -> str:
    s = _esc(text)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(
        r"\[([^\]]+)\]\((https?://[^)]+)\)",
        r'<a href="\2" target="_blank" rel="noopener">\1</a>',
        s,
    )
    return s


def render_simple_markdown(md_text: str) -> str:
    """Minimal, safe Markdown-to-HTML renderer for inbox memos and projects/*.md."""
    out: list[str] = []
    in_ul = False
    in_ol = False

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    for raw in md_text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            close_lists()
            continue
        if stripped.startswith("#"):
            close_lists()
            level = min(len(stripped) - len(stripped.lstrip("#")), 4)
            heading = stripped[level:].strip()
            tag = f"h{min(level + 2, 5)}"
            out.append(f"<{tag}>{_inline_md(heading)}</{tag}>")
        elif stripped.startswith("> "):
            close_lists()
            out.append(f"<blockquote>{_inline_md(stripped[2:])}</blockquote>")
        elif stripped.startswith(("- ", "* ")):
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline_md(stripped[2:])}</li>")
        elif re.match(r"^\d+\.\s+", stripped):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            item = re.sub(r"^\d+\.\s+", "", stripped)
            out.append(f"<li>{_inline_md(item)}</li>")
        else:
            close_lists()
            out.append(f"<p>{_inline_md(stripped)}</p>")
    close_lists()
    return "\n".join(out)


def _status_summary(act: dict[str, Any]) -> tuple[bool, str]:
    workers = act.get("workers") or []
    coord_working = act.get("coordinator", {}).get("state") == "working"
    if workers:
        n = len(workers)
        return True, f"Working on {n} task{'s' if n != 1 else ''}"
    if coord_working:
        return True, "Coordinating updates"
    return False, "All quiet"


def _load_project_notes(root: Path) -> dict[str, str]:
    notes: dict[str, str] = {}
    pdir = root / "projects"
    if pdir.exists():
        for p in sorted(pdir.glob("*.md")):
            if p.name.startswith("._"):
                continue
            notes[p.stem] = p.read_text(encoding="utf-8", errors="replace")
    return notes


def known_project_slugs(root: Path, store: Store) -> list[str]:
    """Every project slug a conversation can be filed under: goals.md, projects/*.md, and tasks."""
    slugs = set(_load_project_notes(root))
    goals_path = root / "goals.md"
    if goals_path.exists():
        for g in parse_goals_markdown(goals_path.read_text(encoding="utf-8", errors="replace")):
            for it in g["items"]:
                slugs.update(it["projects"])
    slugs.update(t["project"] for t in store.list_tasks(include_closed=True) if t.get("project"))
    return sorted(slugs)


def _briefing_fingerprint(
    root: Path,
    unread_human: list[dict[str, Any]],
    open_tasks: list[dict[str, Any]],
    act: dict[str, Any],
) -> str:
    goals_path = root / "goals.md"
    goals_sig = (
        hashlib.sha256(goals_path.read_bytes()).hexdigest()[:12]
        if goals_path.exists()
        else ""
    )
    payload = {
        "build": BUILD_ID,
        "goals": goals_sig,
        "inbox": [(i["id"], i["state"], i["updated_at"]) for i in unread_human],
        "tasks": [(t["id"], t["status"], t["updated_at"]) for t in open_tasks],
        "workers": sorted((w.get("project") or "", w.get("task_id") or 0) for w in (act.get("workers") or [])),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def parse_goals_markdown(md_text: str) -> list[dict[str, Any]]:
    """Parse goals.md into a hierarchy: [{title, description, items: [{title, status, next, projects, extra}]}]."""
    goals: list[dict[str, Any]] = []
    cur_goal: dict[str, Any] | None = None
    cur_item: dict[str, Any] | None = None

    for raw in md_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("# "):
            continue
        if line.startswith("## "):
            cur_goal = {"title": line[3:].strip(), "description": [], "items": []}
            goals.append(cur_goal)
            cur_item = None
            continue
        if line.startswith("### "):
            if cur_goal is None:
                cur_goal = {"title": "Active Goals", "description": [], "items": []}
                goals.append(cur_goal)
            cur_item = {"title": line[4:].strip(), "status": "", "next": "", "projects": [], "extra": []}
            cur_goal["items"].append(cur_item)
            continue
        if cur_item is not None:
            m = re.match(r"^[-*]\s+\*\*(Status|Next|Project|Projects)\s*:?\*\*:?\s*(.+)$", line, re.IGNORECASE)
            if m:
                key = m.group(1).lower()
                val = m.group(2).strip()
                if key == "status":
                    cur_item["status"] = val
                elif key == "next":
                    cur_item["next"] = val
                elif key in ("project", "projects"):
                    cur_item["projects"] = [s.strip().strip("`") for s in val.split(",") if s.strip()]
            else:
                cleaned = re.sub(r"^[-*]\s+", "", line)
                cur_item["extra"].append(cleaned)
        elif cur_goal is not None:
            cur_goal["description"].append(line)

    for g in goals:
        g["description"] = " ".join(g["description"]).strip()
    return goals


def _mark(busy: bool) -> str:
    return f'<span class="mark{" busy" if busy else ""}"></span>'


_KIND_LABELS = {"fyi": ("FYI", "kind-fyi"), "decision": ("Decide", "kind-ask"), "urgent": ("Urgent", "kind-ask")}
_TASK_STATUS_LABELS = {
    "waiting_human": "waiting on you",
    "in_progress": "in progress",
    "blocked": "blocked",
    "todo": "up next",
    "backlog": "later",
}


_HUMAN_REPLY_PREFIX = re.compile(r"^Human replied to inbox #\d+ \(.*?\):\n\n", re.S)


def _render_thread_message(msg: dict[str, Any]) -> str:
    """One earlier message in a thread, shown in full above the latest one in the thread view."""
    who = "You" if msg["sender"] == "human" else msg["sender"]
    when = (msg.get("created_at") or "")[:16].replace("T", " ")
    body = (msg.get("body") or "").strip()
    if msg["sender"] == "human" and msg["subject"].startswith("Marked done:"):
        return f'<div class="msg"><div class="msg-head">{_esc(who)} · {_esc(when)} · archived</div></div>'
    if msg["sender"] == "human":
        body = _HUMAN_REPLY_PREFIX.sub("", body)
    return (
        f'<div class="msg"><div class="msg-head">{_esc(who)} · {_esc(when)}</div>'
        f"{render_simple_markdown(body)}</div>"
    )


def _message_html(root: Path, item: dict[str, Any]) -> str:
    """A message from the Chief of Staff in full: body, then its links and downloads."""
    raw_body = (item.get("body") or "").strip()
    item_links = list(item.get("links") or [])
    item_links.extend(_extract_body_upload_links(root, raw_body, item_links))
    links_html = "".join(_render_link_chip(u) for u in item_links)
    # Render rich Markdown memos directly; still format legacy ACTION:/REC: cleanly
    if raw_body.startswith(("ACTION:", "REC:")):
        action, rec, extra = _parse_inbox_body(raw_body)
        parts = []
        if action:
            parts.append(f'<p class="ask">{_inline_md(action)}</p>')
        if rec:
            parts.append(f'<div class="rec"><span class="rec-label">Suggestion:</span> {_inline_md(rec)}</div>')
        if extra:
            parts.append(f'<p class="extra">{"<br>".join(_inline_md(e) for e in extra)}</p>')
        body_html = "".join(parts)
    else:
        body_html = render_simple_markdown(raw_body)
    return body_html + (f'<div class="links">{links_html}</div>' if links_html else "")


def _render_item_row(
    n: int, item_id: int, subject: str, tag_html: str, thread_html: str, memo_html: str, *, cls: str = "", archivable: bool = True
) -> str:
    """One title row in a list of conversations. The conversation itself stays hidden until opened."""
    memo = f'<div class="memo">{memo_html}</div>' if memo_html else ""
    form = f'<form class="js-archive" method="post" action="/inbox/{item_id}/archive"></form>' if archivable else ""
    return f"""
    <div class="item{cls}" data-id="{item_id}" data-subject="{_esc(subject)}">
      <div class="row" tabindex="0"><span class="n">{n}</span><span class="subj">{_esc(subject)}</span>{tag_html}</div>
      <div hidden>
        <div class="thread">{thread_html}</div>
        {memo}
        {form}
      </div>
    </div>"""


def _kind_tag(kind: str) -> str:
    label, cls = _KIND_LABELS.get(kind, ("Review", "kind-review"))
    return f'<span class="kind {cls}">{label}</span>'


def _render_inbox_item(root: Path, n: int, item: dict[str, Any], earlier: list[dict[str, Any]] | None = None) -> str:
    return _render_item_row(
        n,
        item["id"],
        item["subject"],
        _kind_tag(item["kind"]),
        "".join(_render_thread_message(m) for m in (earlier or [])),
        _message_html(root, item),
        cls=" fyi" if item["kind"] == "fyi" else "",
    )


def _render_project_thread(root: Path, n: int, msgs: list[dict[str, Any]]) -> str:
    """A conversation on a project page: titled by its first message, opened at its latest."""
    to_human = [m for m in msgs if m["recipient"] == "human"]
    waiting = [m for m in to_human if m["state"] == "unread"]
    # Replies and archiving act on the latest message addressed to the human, when there is one.
    anchor = (waiting or to_human or msgs)[-1]
    last = msgs[-1]
    if last["sender"] == "human":
        thread_html, memo_html = "".join(_render_thread_message(m) for m in msgs), ""
    else:
        thread_html, memo_html = "".join(_render_thread_message(m) for m in msgs[:-1]), _message_html(root, last)
    when = (last.get("created_at") or "")[:10]
    tag = _kind_tag(waiting[-1]["kind"]) if waiting else f'<span class="when">{_esc(when)}</span>'
    return _render_item_row(
        n, anchor["id"], msgs[0]["subject"], tag, thread_html, memo_html,
        cls="" if waiting else " read", archivable=bool(waiting),
    )


def _render_project_row(proj: dict[str, Any]) -> str:
    live = f'<span class="live">{_mark(True)}</span>' if proj["working"] else ""
    cls = " working" if proj["working"] else ""
    return (
        f'<div class="proj{cls}"><div class="row" tabindex="0" data-href="/project?{_esc(proj["key"])}">'
        f'<span class="subj">{_esc(proj["title"])}</span>{live}</div></div>'
    )


def _render_areas(areas: list[tuple[str, list[dict[str, Any]]]]) -> str:
    return "".join(
        f'<h3 class="area">{_esc(title)}</h3>' + "".join(_render_project_row(p) for p in projs)
        for title, projs in areas
    )


def _build_areas(
    root: Path, open_tasks: list[dict[str, Any]], active_by_project: dict[str, list[str]]
) -> list[tuple[str, list[dict[str, Any]]]]:
    """Priority areas -> projects ({title, key, slugs, working, detail_html}). Prefers the goals.md hierarchy; falls back to projects/*.md + open tasks."""
    project_notes = _load_project_notes(root)
    goals_path = root / "goals.md"
    parsed_goals = (
        parse_goals_markdown(goals_path.read_text(encoding="utf-8", errors="replace")) if goals_path.exists() else []
    )
    areas: list[tuple[str, list[dict[str, Any]]]] = []
    if parsed_goals:
        for gi, g in enumerate(parsed_goals):
            rows: list[dict[str, Any]] = []
            for ii, it in enumerate(g["items"]):
                slugs = it["projects"]
                parts = []
                if it["status"]:
                    parts.append(f"<p>{_inline_md(it['status'])}</p>")
                if it["next"]:
                    parts.append(f"<p><strong>Next:</strong> {_inline_md(it['next'])}</p>")
                for ex in it["extra"]:
                    parts.append(f"<p>{_inline_md(ex)}</p>")
                for slug in slugs:
                    raw_md = project_notes.get(slug, "")
                    if raw_md.strip():
                        if len(slugs) > 1:
                            parts.append(f"<h5>{_esc(_pretty_project(slug))}</h5>")
                        parts.append(render_simple_markdown(raw_md))
                rows.append(
                    {
                        "title": it["title"],
                        "key": f"a={gi}&p={ii}",
                        "slugs": slugs,
                        "working": any(s in active_by_project for s in slugs),
                        "detail_html": "".join(parts),
                    }
                )
            areas.append((g["title"], rows))
        return areas

    tasks_by_proj: dict[str, list[dict[str, Any]]] = {}
    for t in open_tasks:
        tasks_by_proj.setdefault(t.get("project") or "general", []).append(t)
    all_projects = sorted(
        set(tasks_by_proj) | set(project_notes) | set(active_by_project),
        key=lambda p: (0 if p in active_by_project else 1, 0 if tasks_by_proj.get(p) else 1, p),
    )
    rows = []
    for proj in all_projects:
        if proj == "cell-readiness" and proj not in tasks_by_proj:
            continue
        parts = []
        task_items = []
        for t in tasks_by_proj.get(proj, []):
            lbl = _TASK_STATUS_LABELS.get(t["status"], t["status"])
            note = ""
            if t.get("notes"):
                first = t["notes"].strip().splitlines()[0]
                note = "<br>" + _esc(first[:147] + "…" if len(first) > 150 else first)
            task_items.append(f'<li>{_esc(t["title"])} <span class="task-status">— {_esc(lbl)}</span>{note}</li>')
        if task_items:
            parts.append(f'<ul class="task-list">{"".join(task_items)}</ul>')
        raw_md = project_notes.get(proj, "")
        if raw_md.strip():
            parts.append(render_simple_markdown(raw_md))
        rows.append(
            {
                "title": _pretty_project(proj),
                "key": "slug=" + quote(proj),
                "slugs": [proj],
                "working": proj in active_by_project,
                "detail_html": "".join(parts),
            }
        )
    if rows:
        areas.append(("Projects", rows))
    return areas


def _briefing_data(root: Path) -> dict[str, Any]:
    act = activity_snapshot(root)
    is_busy, status_text = _status_summary(act)
    active_by_project: dict[str, list[str]] = {}
    for w in act.get("workers") or []:
        proj = w.get("project") or "general"
        active_by_project.setdefault(proj, []).append(w.get("task_title") or f"Working on {proj}")
    with Store(root / "state.db") as store:
        unread_human = store.list_inbox(recipient="human", only_unread=True)
        open_tasks = store.list_tasks(include_closed=False)
        earlier = {
            i["id"]: [m for m in store.list_thread(i["id"]) if m["id"] < i["id"]] for i in unread_human
        }
    return {
        "earlier": earlier,
        "act": act,
        "is_busy": is_busy,
        "status_text": status_text,
        "active_by_project": active_by_project,
        "unread": unread_human,
        "open_tasks": open_tasks,
        "hash": _briefing_fingerprint(root, unread_human, open_tasks, act),
    }


def _render_driver(root: Path) -> str:
    """Header: which harness/model drives the Chief of Staff, with one-click switching among installed CLIs."""
    try:
        spec = OrgChart(root).get("cos")
    except Exception:
        return "<span></span>"
    current = spec.get("harness") or ""
    options = [h for h in detect_harnesses() if h in VALID_HARNESSES]
    if current and current not in options:
        options.insert(0, current)
    names = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity"}
    cur_attr = ' aria-current="true"'
    buttons = "".join(
        f'<button type="submit" name="harness" value="{_esc(h)}"{cur_attr if h == current else ""}>{_esc(names.get(h, h))}</button>'
        for h in options
    )
    # Effort levels belong to the CLI in use; one that has none shows no effort section.
    effort = spec.get("effort") or ""
    levels = HARNESS_EFFORTS.get(current, ())
    effort_buttons = "".join(
        f'<button type="submit" name="effort" value="{_esc(v)}"{cur_attr if v == (effort or "default") else ""}>{_esc(v)}</button>'
        for v in ("default", *levels)
    ) if levels else ""
    primary = spec.get("model") or names.get(current, current)
    setting = (effort or "default") if levels else ""
    return (
        f'<details class="driver" id="driver"><summary><b>{_esc(primary)}</b> '
        f'<span>{"· " + _esc(setting) + " " if setting else ""}▾</span></summary>'
        f'<form method="post" action="/org/cos/harness">{buttons}'
        f'{"<h4>Effort</h4>" + effort_buttons if effort_buttons else ""}</form></details>'
    )


def render_briefing_html(root: Path, notice: str = "", project_key: str | None = None) -> str | None:
    """E-paper-first briefing: an inbox to clear, the areas/projects outline, and a full-screen writer.

    With project_key the left column lists that project's conversations instead of the inbox
    (None is returned when no such project exists).
    """
    d = _briefing_data(root)
    unread = d["unread"]
    areas = _build_areas(root, d["open_tasks"], d["active_by_project"])
    back_attr = ""
    if project_key is None:
        heading, count = "Inbox", len(unread)
        list_html = (
            "".join(_render_inbox_item(root, n, item, d["earlier"].get(item["id"])) for n, item in enumerate(unread, 1))
            # Focusable, so h still has somewhere to land when the inbox is empty.
            or '<p class="empty row" tabindex="0">Nothing waiting on you.</p>'
        )
    else:
        found = next(((t, p) for t, projs in areas for p in projs if p["key"] == project_key), None)
        if found is None:
            return None
        area_title, proj = found
        with Store(root / "state.db") as store:
            threads = store.list_project_threads(proj["slugs"])
        heading, count = f"{area_title} › {proj['title']}", len(threads)
        empty = (
            "No conversations in this project yet."
            if proj["slugs"]
            else "This project has no Project: line in goals.md, so nothing can be filed under it."
        )
        list_html = (
            "".join(_render_project_thread(root, n, msgs) for n, msgs in enumerate(threads, 1))
            or f'<p class="empty">{empty}</p>'
        )
        back_attr = ' data-back="/"'
    solo = project_key is not None  # a project page is its conversations and nothing else
    areas_html = _render_areas(areas) or '<p class="empty">No projects yet.</p>'
    header_html = (
        ""
        if solo
        else f'''<header>
    {_render_driver(root)}
    <div class="status" id="status">{_mark(d['is_busy'])}<span>{_esc(d['status_text'])}</span></div>
  </header>'''
    )
    areas_section = (
        ""
        if solo
        else f'<section id="areas"><h2><span>Areas</span></h2>{areas_html}</section>'
    )
    notice_html = (
        f'<div class="notice" id="notice"><span>{_esc(notice)}</span>'
        f'<button type="button" id="notice-x">Dismiss<kbd>esc</kbd></button></div>'
        if notice
        else ""
    )
    title = f"({len(unread)}) Chief of Staff" if unread else "Chief of Staff"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title}</title>
<script>{THEME_JS}</script>
<style>{CSS}</style>
</head>
<body data-hash="{_esc(d['hash'])}"{back_attr}>
<main>
  {header_html}
  {notice_html}
  <div class="banner" id="banner" hidden>
    <span>Updates ready.</span>
    <button type="button" onclick="location.reload()">Refresh</button>
  </div>
  <div class="cols{' solo' if solo else ''}">
    <section id="inbox">
      <h2><span>{_esc(heading)}</span><span>{count or ''}</span></h2>
      {list_html}
    </section>
    {areas_section}
  </div>
  <footer>
    <span><b>j/k</b> move · <b>1–9</b> jump · <b>enter</b> open · {'<b>esc</b> back' if solo else '<b>h/l</b> column'}<span id="item-hints" hidden> · <b>r</b> reply<span id="archive-hint"> · <b>e</b> archive</span></span></span>
    <span><a href="/debug">System</a></span>
  </footer>
</main>

<div id="writer" hidden>
  <div class="w-scroll" id="w-scroll">
    <div class="w-col">
      <div class="w-top" id="w-top">
        <div class="w-head"><span id="w-subject"></span><span id="w-n"></span></div>
        <div class="w-up" id="w-up"></div>
      </div>
      <div class="w-context" id="w-context" hidden></div>
      <div class="w-label">Your reply</div>
      <div class="w-wrap">
        <textarea class="sheet" id="w-text" rows="1" spellcheck="true" autocomplete="off" autocapitalize="sentences"></textarea>
        <div class="sheet w-mirror" id="w-mirror" aria-hidden="true"></div>
        <div id="w-block" hidden></div>
      </div>
      <div class="w-attach" id="w-attach"></div>
    </div>
  </div>
  <div class="w-status">
    <span id="w-mode">INSERT</span>
    <input id="w-cmd" type="text" autocomplete="off" spellcheck="false" hidden />
    <span id="w-msg"></span>
    <span id="w-count"></span>
    <button type="button" id="w-archive" hidden>Archive<kbd>e</kbd></button>
    <button type="button" id="w-send" hidden>Send<kbd>shift-enter</kbd></button>
  </div>
  <input type="file" id="w-picker" multiple hidden />
</div>
<script>{JS}</script>
</body>
</html>
"""


def render_glance_html(root: Path, ink: str = "mono") -> str:
    """Static, script-free 800x480 summary for slow e-paper (polled / screenshotted, never interacted with)."""
    d = _briefing_data(root)
    unread = d["unread"]
    accent = "#c00" if ink == "bwry" else "#000"
    shown = unread[:6]
    items = "".join(
        f'<li class="{"ask" if i["kind"] in ("decision", "urgent") else ""}">{_esc(i["subject"])}</li>' for i in shown
    )
    if len(unread) > len(shown):
        items += f"<li>+ {len(unread) - len(shown)} more</li>"
    areas = _build_areas(root, d["open_tasks"], d["active_by_project"])
    areas_html = "".join(
        f"<h3>{_esc(title)}</h3><p>{len(rows)} project{'s' if len(rows) != 1 else ''}</p>" for title, rows in areas[:5]
    )
    headline = f"{len(unread)} waiting on you" if unread else "Nothing waiting on you"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><meta http-equiv="refresh" content="300" />
<title>Chief of Staff — glance</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; width: 800px; height: 480px; overflow: hidden; background: #fff; color: #000;
         font-family: {FONT_STACK}; font-weight: 500; font-size: 19px; line-height: 1.4; }}
  .wrap {{ display: grid; grid-template-columns: 1.7fr 1fr; height: 100%; }}
  .l {{ padding: 26px 28px; }} .r {{ padding: 26px 24px; border-left: 3px solid #000; }}
  h1 {{ font-size: 30px; margin: 0 0 16px; }}
  h2 {{ font-size: 13px; text-transform: uppercase; letter-spacing: .1em; margin: 0 0 14px; }}
  h3 {{ font-size: 19px; margin: 12px 0 0; }} p {{ margin: 0; font-size: 15px; }}
  ul {{ list-style: none; margin: 0; padding: 0; }}
  li {{ padding: 5px 0 5px 14px; border-left: 6px solid transparent; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  li.ask {{ border-left-color: {accent}; font-weight: 700; }}
</style></head>
<body><div class="wrap">
  <div class="l"><h1>{_esc(headline)}</h1><ul>{items}</ul></div>
  <div class="r"><h2>{_esc(d['status_text'])}</h2>{areas_html}</div>
</div></body></html>
"""


def render_debug_html(root: Path) -> str:
    zone = load_zone(root)
    org = OrgChart(root)
    act = activity_snapshot(root)
    with Store(root / "state.db") as store:
        all_inbox = store.list_inbox(recipient="human", include_archived=True)[:25]
        runs = store.list_runs(limit=25)

    worker_lines = []
    for w in act.get("workers") or []:
        worker_lines.append(
            f"pid={w['pid']} agent={w['agent']} task=#{w.get('task_id')} ({w['etime']})\n  {w['activity']}"
        )
    run_rows = "".join(
        f"<tr><td>#{r['id']}</td><td>{_esc(r['agent_id'])}</td><td>{_esc(r['harness'])}</td>"
        f"<td>{_esc(r['status'])}</td><td>{_esc(r['summary'][:140])}</td></tr>"
        for r in runs
    )
    inbox_rows = "".join(
        f"<tr><td>#{i['id']}</td><td>{_esc(i['state'])}</td><td>{_esc(i['kind'])}</td>"
        f"<td>{_esc(i['subject'])}</td><td>{_esc(i['resolution'][:100])}</td></tr>"
        for i in all_inbox
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>System — Chief of Staff</title>
<script>{THEME_JS}</script>
<style>{CSS}</style>
</head>
<body>
<main class="sys">
  <header>
    <a href="/">← Back</a>
    <span class="status">Zone: {_esc(zone.get('zone', 'main'))}</span>
  </header>
  <h2><span>Display</span></h2>
  <div class="toggle" id="ink-toggle">
    <button type="button" data-ink="mono">E-paper</button>
    <button type="button" data-ink="regular">Regular</button>
  </div>
  <h2><span>Live processes</span></h2>
  <pre>Coordinator: {_esc(act['coordinator']['state'])} ({_esc(act['coordinator']['activity'])})
{_esc(chr(10).join(worker_lines) or '(no active workers)')}</pre>
  <h2><span>Org chart</span></h2>
  <pre>{_esc(org.render_tree())}</pre>
  <h2><span>Recent worker runs</span></h2>
  <table><thead><tr><th>Run</th><th>Agent</th><th>Harness</th><th>Status</th><th>Summary</th></tr></thead>
  <tbody>{run_rows or '<tr><td colspan="5">None</td></tr>'}</tbody></table>
  <h2><span>Inbox history</span></h2>
  <table><thead><tr><th>ID</th><th>State</th><th>Kind</th><th>Subject</th><th>Resolution</th></tr></thead>
  <tbody>{inbox_rows or '<tr><td colspan="5">None</td></tr>'}</tbody></table>
</main>
<script>
(function () {{
  var box = document.getElementById('ink-toggle');
  function paint() {{
    var cur = document.documentElement.dataset.ink || 'mono';
    box.querySelectorAll('button').forEach(function (b) {{ b.className = b.dataset.ink === cur ? 'primary' : ''; }});
  }}
  box.addEventListener('click', function (e) {{
    var ink = e.target && e.target.dataset && e.target.dataset.ink;
    if (!ink) return;
    try {{ localStorage.setItem('cos_ink', ink); }} catch (_) {{}}
    if (ink === 'mono') delete document.documentElement.dataset.ink; else document.documentElement.dataset.ink = ink;
    paint();
  }});
  paint();
}})();
</script>
</body>
</html>
"""


def render_dashboard_html(root: Path) -> str:
    return render_briefing_html(root)


def _back_to(form: dict[str, str], notice: str = "") -> str:
    """Where to land after a form post: the project page it came from, otherwise home."""
    nxt = form.get("next") or ""
    base = nxt if re.fullmatch(r"/project\?[A-Za-z0-9=&%._~-]+", nxt) else "/"
    if not notice:
        return base
    return f"{base}{'&' if '?' in base else '?'}notice={notice}"


def make_handler(root: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = 200) -> None:
            data = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_html(self, body: str, status: int = 200) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_form(self) -> dict[str, str]:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(min(length, MAX_FORM_BYTES)).decode("utf-8", errors="replace")
            parsed = parse_qs(raw)
            return {k: v[0] for k, v in parsed.items() if v}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/activity":
                act = activity_snapshot(root)
                _, status_text = _status_summary(act)
                with Store(root / "state.db") as store:
                    unread = store.list_inbox(recipient="human", only_unread=True)
                    open_tasks = store.list_tasks(include_closed=False)
                unread_items = [
                    {"id": i["id"], "kind": i["kind"], "subject": i["subject"]}
                    for i in unread
                ]
                content_hash = _briefing_fingerprint(root, unread, open_tasks, act)
                self._send_json(
                    {
                        **act,
                        "status_text": status_text,
                        "unread_items": unread_items,
                        "content_hash": content_hash,
                    }
                )
                return
            if parsed.path == "/api/state":
                zone = load_zone(root)
                org = OrgChart(root)
                act = activity_snapshot(root)
                with Store(root / "state.db") as store:
                    self._send_json(
                        {
                            "ok": True,
                            "zone": zone.get("zone"),
                            "activity": act,
                            "human_inbox": store.list_inbox(recipient="human"),
                            "tasks": store.list_tasks(),
                            "org": org.agents(),
                            "runs": store.list_runs(limit=15),
                        }
                    )
                return
            if parsed.path.startswith("/uploads/"):
                rel = _upload_relpath(parsed.path)
                up_root = (root / "uploads").resolve()
                target = (up_root / rel).resolve() if rel else None
                if not target or not target.is_relative_to(up_root) or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                data = target.read_bytes()
                qs = parse_qs(parsed.query)
                force_download = ("download" in qs) or (
                    target.suffix.lower() not in INLINE_SAFE_IMAGE_EXTS
                )
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Content-Type-Options", "nosniff")
                if force_download:
                    safe_disp = re.sub(r'[^A-Za-z0-9._ -]+', "_", target.name).strip() or "download"
                    self.send_header(
                        "Content-Disposition", f'attachment; filename="{safe_disp}"'
                    )
                    self.send_header("Content-Security-Policy", "sandbox")
                self.end_headers()
                self.wfile.write(data)
                return
            if parsed.path == "/glance":
                ink = parse_qs(parsed.query).get("ink", ["mono"])[0]
                self._send_html(render_glance_html(root, ink=ink))
                return
            if parsed.path == "/debug":
                self._send_html(render_debug_html(root))
                return
            if parsed.path in ("/", "/index.html"):
                qs = parse_qs(parsed.query)
                notice = qs.get("notice", [""])[0]
                self._send_html(render_briefing_html(root, notice=notice))
                return
            if parsed.path == "/project":
                qs = parse_qs(parsed.query)
                key = "&".join(f"{k}={quote(qs[k][0])}" for k in ("a", "p", "slug") if k in qs)
                page = render_briefing_html(root, notice=qs.get("notice", [""])[0], project_key=key)
                if page is None:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._send_html(page)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]

            if parsed.path == "/api/upload":
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json({"ok": False, "error": "invalid Content-Length"}, status=400)
                    return
                if length <= 0 or length > MAX_UPLOAD_BYTES:
                    self._send_json({"ok": False, "error": "invalid upload size"}, status=400)
                    return
                raw = self.rfile.read(length)
                fname = self.headers.get("X-Filename") or "upload.bin"
                ctype = self.headers.get("Content-Type") or ""
                try:
                    res = save_upload(root, fname, raw, content_type=ctype)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return
                self._send_json(res, status=200)
                return

            if parsed.path == "/org/cos/harness":
                form = self._read_form()
                harness = (form.get("harness") or "").strip()
                effort = (form.get("effort") or "").strip()
                notice = ""
                if harness in VALID_HARNESSES:
                    # Model names are harness-specific, so switching harness resets to that harness's default.
                    OrgChart(root).set_model("cos", harness=harness, model="default")
                    notice = f"?notice=Chief+of+Staff+now+runs+on+{quote(harness)}"
                elif effort:
                    try:
                        OrgChart(root).set_model("cos", effort=effort)
                        notice = f"?notice=Effort+set+to+{quote(effort)}"
                    except ValueError:
                        pass
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/" + notice)
                self.end_headers()
                return

            if parsed.path == "/assign":
                form = self._read_form()
                msg = (form.get("message") or "").strip()
                raw_att = form.get("attachments") or "[]"
                full_msg = _append_attachments(msg, raw_att)
                if full_msg:
                    subject = (msg.splitlines()[0][:90] if msg else "Shared file(s) with Chief of Staff")
                    with Store(root / "state.db") as store:
                        store.post_inbox(
                            recipient="cos",
                            sender="human",
                            kind="normal",
                            subject=subject,
                            body=full_msg,
                        )
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/?notice=Sent+to+Chief+of+Staff" if full_msg else "/")
                self.end_headers()
                return

            if len(parts) == 3 and parts[0] == "inbox" and parts[2] in ("ack", "archive", "reply"):
                try:
                    item_id = int(parts[1])
                except ValueError:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                if parts[2] == "reply":
                    form = self._read_form()
                    reply_text = (form.get("reply") or "").strip()
                    full_reply = _append_attachments(reply_text, form.get("attachments") or "[]")
                    if full_reply:
                        with Store(root / "state.db") as store:
                            orig = store.get_inbox_item(item_id)
                            if orig:
                                if orig["recipient"] == "human":
                                    store.update_inbox_state(item_id, "archived", resolution=full_reply[:500])
                                store.post_inbox(
                                    recipient="cos",
                                    sender="human",
                                    kind="normal",
                                    subject=f"Reply to: {orig['subject'][:75]}",
                                    body=f"Human replied to inbox #{item_id} ({orig['subject']}):\n\n{full_reply}",
                                    task_id=orig.get("task_id"),
                                    links=orig.get("links") or [],
                                    reply_to=item_id,
                                )
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", _back_to(form, "Reply+sent+to+Chief+of+Staff" if full_reply else ""))
                    self.end_headers()
                    return
                new_state = "acked" if parts[2] == "ack" else "archived"
                form = self._read_form()
                with Store(root / "state.db") as store:
                    orig = store.get_inbox_item(item_id)
                    store.update_inbox_state(item_id, new_state, resolution="marked done by human" if new_state == "archived" else None)
                    if new_state == "archived" and orig and orig.get("task_id"):
                        task = store.get_task(int(orig["task_id"]))
                        if task and task.get("status") == "waiting_human":
                            store.update_task(
                                int(orig["task_id"]),
                                status="done",
                                notes=f"Human marked '{orig['subject']}' done.",
                            )
                        store.post_inbox(
                            recipient="cos",
                            sender="human",
                            kind="fyi",
                            subject=f"Marked done: {orig['subject'][:75]}",
                            body=f"Human clicked Done on inbox #{item_id} ({orig['subject']}). Update project notes if needed; no reply needed unless there is a remaining follow-up.",
                            task_id=orig.get("task_id"),
                            reply_to=item_id,
                        )
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", _back_to(form))
                self.end_headers()
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return Handler


def _watch_and_restart(server: ThreadingHTTPServer, interval: float = 1.0) -> None:
    """Restart this process in place when the package's source changes on disk.

    The UI's HTML, CSS and JS live in Python modules, so without this an edit is invisible
    until someone remembers to restart. A file that does not compile is reported and skipped,
    so a half-saved edit never takes the server down.
    """
    reported: tuple[tuple[str, int], ...] | None = None
    while True:
        time.sleep(interval)
        stamp = _source_stamp()
        if stamp == BUILD_STAMP or stamp == reported:
            continue
        try:
            for name, _ in stamp:
                path = PKG_DIR / name
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except (SyntaxError, OSError, ValueError) as exc:
            print(f"Source changed but does not compile; still serving the old code: {exc}", flush=True)
            reported = stamp
            continue
        print("Source changed; restarting.", flush=True)
        server.shutdown()
        server.server_close()
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


def serve(root: Path, host: str = "0.0.0.0", port: int = 8000, reload: bool = True) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(root))
    print(f"CoS dashboard listening on http://{host}:{port}", flush=True)
    if reload:
        threading.Thread(target=_watch_and_restart, args=(server,), daemon=True).start()
    try:
        server.serve_forever()
        # serve_forever only returns here when the watcher shut it down; wait for it to exec.
        while reload:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
