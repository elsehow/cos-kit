"""Calm, human-readable Chief of Staff briefing page.

Designed for thinking and quick decisions:
  - Needs you: only unread items actually waiting on the human, with Reply & Done
  - Projects: plain-English status per project, live green dot when active, readable notes
  - /debug: quiet secondary view for raw org chart, processes, and run history
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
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
from .org import OrgChart
from .policy import load_zone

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


def render_briefing_html(root: Path, notice: str = "") -> str:
    act = activity_snapshot(root)
    is_busy, status_text = _status_summary(act)
    active_by_project: dict[str, list[str]] = {}
    for w in act.get("workers") or []:
        proj = w.get("project") or "general"
        active_by_project.setdefault(proj, []).append(w.get("task_title") or f"Working on {proj}")

    with Store(root / "state.db") as store:
        unread_human = store.list_inbox(recipient="human", only_unread=True)
        open_tasks = store.list_tasks(include_closed=False)
    content_hash = _briefing_fingerprint(root, unread_human, open_tasks, act)

    # 1. Needs you (only unread human items)
    needs_cards: list[str] = []
    for item in unread_human:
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
                parts.append(f'<div class="rec"><span class="rec-label">Suggestion</span> {_inline_md(rec)}</div>')
            if extra:
                parts.append(f'<div class="extra">{"<br>".join(_inline_md(e) for e in extra)}</div>')
            body_html = "".join(parts)
        else:
            body_html = f'<div class="memo">{render_simple_markdown(raw_body)}</div>' if raw_body else ""
        kind_tag = (
            '<span class="pill pill-fyi">FYI</span>'
            if item["kind"] == "fyi"
            else '<span class="pill pill-ask">Needs decision</span>'
            if item["kind"] in ("decision", "urgent")
            else '<span class="pill pill-review">Review</span>'
        )
        needs_cards.append(
            f"""
            <article class="card">
              <div class="card-top">
                <h3>{_esc(item['subject'])}</h3>
                {kind_tag}
              </div>
              {body_html}
              {f'<div class="links">{links_html}</div>' if links_html else ''}
              <div class="card-actions">
                <form class="reply-form drop-zone" method="post" action="/inbox/{item['id']}/reply">
                  <div class="composer-col">
                    <div class="composer-row">
                      <textarea rows="1" name="reply" placeholder="Reply, paste an image, or drop files... (Shift+Enter for newline)" autocomplete="off"></textarea>
                      <button type="button" class="icon-btn attach-btn" title="Attach file or image">+</button>
                      <input type="file" class="file-picker" multiple hidden />
                      <input type="hidden" name="attachments" value="[]" />
                      <button type="submit">Send</button>
                    </div>
                    <div class="attach-list"></div>
                  </div>
                </form>
                <form method="post" action="/inbox/{item['id']}/archive">
                  <button type="submit" class="ghost">Done</button>
                </form>
              </div>
            </article>
            """
        )
    if not needs_cards:
        needs_section = '<p class="calm-empty">Nothing waiting on you right now.</p>'
    else:
        needs_section = "".join(needs_cards)

    # 2. Goals & Projects (prefers CoS-tended goals.md hierarchy; falls back to projects/*.md)
    project_notes = _load_project_notes(root)
    tasks_by_proj: dict[str, list[dict[str, Any]]] = {}
    for t in open_tasks:
        tasks_by_proj.setdefault(t.get("project") or "general", []).append(t)

    goals_path = root / "goals.md"
    parsed_goals = parse_goals_markdown(goals_path.read_text(encoding="utf-8", errors="replace")) if goals_path.exists() else []

    if parsed_goals:
        goals_heading = "Goals &amp; Projects"
        goal_blocks: list[str] = []
        for g in parsed_goals:
            item_blocks: list[str] = []
            for it in g["items"]:
                slugs = it["projects"]
                is_working = any(s in active_by_project for s in slugs)
                live_dot = '<span class="live-pill"><span class="dot"></span>Working</span>' if is_working else ""

                # Detail (Status, Next, Notes) stays tucked away unless clicked
                detail_parts = []
                if it["status"]:
                    detail_parts.append(f'<p class="ws-status">{_inline_md(it["status"])}</p>')
                if it["next"]:
                    detail_parts.append(f'<p class="ws-next"><strong>Next:</strong> {_inline_md(it["next"])}</p>')
                for ex in it["extra"]:
                    detail_parts.append(f'<p class="ws-status">{_inline_md(ex)}</p>')
                for slug in slugs:
                    raw_md = project_notes.get(slug, "")
                    if raw_md.strip():
                        if len(slugs) > 1:
                            detail_parts.append(f'<h5 class="note-subhead">{_esc(_pretty_project(slug))}</h5>')
                        detail_parts.append(f'<div class="md">{render_simple_markdown(raw_md)}</div>')

                if detail_parts:
                    item_blocks.append(
                        f"""
                        <details class="ws-row">
                          <summary><span class="ws-name">{_esc(it['title'])}</span>{live_dot}</summary>
                          <div class="ws-detail">{''.join(detail_parts)}</div>
                        </details>
                        """
                    )
                else:
                    item_blocks.append(
                        f'<div class="ws-plain"><span class="ws-name">{_esc(it["title"])}</span>{live_dot}</div>'
                    )
            goal_blocks.append(
                f"""
                <section class="goal-card">
                  <h3 class="goal-title">{_esc(g['title'])}</h3>
                  <div class="workstreams">{''.join(item_blocks)}</div>
                </section>
                """
            )
        projects_section_html = "".join(goal_blocks)
    else:
        goals_heading = "Projects"
        all_projects = sorted(
            set(tasks_by_proj.keys()) | set(project_notes.keys()) | set(active_by_project.keys()),
            key=lambda p: (
                0 if p in active_by_project else 1,
                0 if tasks_by_proj.get(p) else 1,
                p,
            ),
        )
        project_cards: list[str] = []
        status_labels = {
            "waiting_human": ("waiting on you", "tag-amber"),
            "in_progress": ("in progress", "tag-green"),
            "blocked": ("blocked", "tag-red"),
            "todo": ("up next", "tag-muted"),
            "backlog": ("later", "tag-muted"),
        }
        for proj in all_projects:
            if proj == "cell-readiness" and proj not in tasks_by_proj:
                continue
            p_tasks = tasks_by_proj.get(proj, [])
            p_active = active_by_project.get(proj, [])
            raw_md = project_notes.get(proj, "")
            live_pill = (
                '<span class="live-pill"><span class="dot"></span>Working now</span>'
                if p_active
                else ""
            )
            task_items = []
            for t in p_tasks:
                lbl, cls = status_labels.get(t["status"], (t["status"], "tag-muted"))
                note_snippet = ""
                if t.get("notes"):
                    first_sentence = t["notes"].strip().splitlines()[0]
                    if len(first_sentence) > 150:
                        first_sentence = first_sentence[:147] + "…"
                    note_snippet = f'<div class="task-note">{_esc(first_sentence)}</div>'
                task_items.append(
                    f'<li><span class="task-title">{_esc(t["title"])}</span> '
                    f'<span class="tag {cls}">{_esc(lbl)}</span>{note_snippet}</li>'
                )
            notes_block = (
                f'<details class="notes"><summary>Project notes</summary>'
                f'<div class="md">{render_simple_markdown(raw_md)}</div></details>'
                if raw_md.strip()
                else ""
            )
            project_cards.append(
                f"""
                <article class="project-card">
                  <div class="card-top">
                    <h3>{_esc(_pretty_project(proj))}</h3>
                    {live_pill}
                  </div>
                  {f'<ul class="task-list">{"".join(task_items)}</ul>' if task_items else '<p class="muted">No open tasks.</p>'}
                  {notes_block}
                </article>
                """
            )
        projects_section_html = "".join(project_cards) or '<p class="calm-empty">No projects yet.</p>'

    notice_html = f'<div class="notice">{_esc(notice)}</div>' if notice else ""
    dot_html = '<span class="dot"></span>' if is_busy else '<span class="dot dot-idle"></span>'

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Chief of Staff</title>
<style>
  :root {{
    --bg: #faf9f6;
    --surface: #ffffff;
    --border: #e7e5e0;
    --ink: #1c1917;
    --muted: #6b6760;
    --subtle: #f3f1ec;
    --accent: #1d4ed8;
    --green: #15803d;
    --green-bg: #ecfdf3;
    --amber: #b45309;
    --amber-bg: #fffbeb;
    --red: #b91c1c;
    --red-bg: #fef2f2;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
    font-size: 15px;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }}
  main {{ max-width: 720px; margin: 0 auto; padding: 36px 20px 64px; }}
  header {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    margin-bottom: 20px;
  }}
  .header-right {{ display: inline-flex; align-items: center; gap: 14px; }}
  .notify-btn {{
    font: inherit;
    font-size: 12px;
    color: var(--muted);
    background: transparent;
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 3px 10px;
    cursor: pointer;
  }}
  .notify-btn:hover {{ color: var(--ink); background: var(--subtle); }}
  .notify-on {{ font-size: 12px; color: var(--muted); }}
  .refresh-banner {{
    display: none;
    background: #eff6ff;
    color: var(--accent);
    border: 1px solid #bfdbfe;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 13px;
    margin-bottom: 16px;
    justify-content: space-between;
    align-items: center;
  }}
  .refresh-banner.show {{ display: flex; }}
  h1 {{ font-size: 22px; font-weight: 650; letter-spacing: -0.02em; margin: 0; }}
  .status-line {{ font-size: 13px; color: var(--muted); display: inline-flex; align-items: center; gap: 7px; }}
  .dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--green); display: inline-block; }}
  .dot-idle {{ background: #cbd5e1; }}
  .assign-form {{
    margin-bottom: 34px;
  }}
  .composer-col {{ display: flex; flex-direction: column; flex: 1; min-width: 0; }}
  .composer-row {{ display: flex; align-items: flex-end; gap: 8px; }}
  .drop-zone {{ border-radius: 10px; transition: box-shadow 0.12s ease, background 0.12s ease; }}
  .drop-zone.dragover {{ box-shadow: 0 0 0 2px var(--accent); background: #eff6ff; }}
  .icon-btn {{
    background: transparent;
    color: var(--muted);
    border: 1px solid var(--border);
    padding: 7px 11px;
    border-radius: 8px;
    font-size: 15px;
    line-height: 1.2;
  }}
  .icon-btn:hover {{ color: var(--ink); background: var(--subtle); }}
  .attach-list {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }}
  .attach-list:empty {{ display: none; }}
  .attach-chip {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    background: var(--subtle);
    border: 1px solid var(--border);
    border-radius: 7px;
    padding: 3px 8px;
    color: var(--ink);
  }}
  .attach-chip img {{ width: 24px; height: 24px; object-fit: cover; border-radius: 4px; }}
  .attach-chip button {{
    background: transparent;
    color: var(--muted);
    border: none;
    padding: 0 2px;
    font-size: 14px;
    line-height: 1;
  }}
  .attach-chip button:hover {{ color: var(--red); }}
  .assign-form textarea {{
    flex: 1;
    font: inherit;
    font-size: 14px;
    line-height: 1.45;
    padding: 10px 14px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--ink);
    resize: none;
    overflow-y: auto;
    max-height: 220px;
  }}
  .assign-form textarea:focus, .reply-form textarea:focus {{ outline: 2px solid #bfdbfe; border-color: var(--accent); }}
  button {{
    font: inherit;
    font-size: 13px;
    font-weight: 550;
    padding: 8px 14px;
    border-radius: 8px;
    border: 1px solid transparent;
    background: var(--ink);
    color: #fff;
    cursor: pointer;
  }}
  button:hover {{ opacity: 0.9; }}
  button.ghost {{ background: transparent; color: var(--muted); border-color: var(--border); }}
  button.ghost:hover {{ color: var(--ink); background: var(--subtle); }}
  .notice {{
    background: var(--green-bg);
    color: var(--green);
    border: 1px solid #bbf7d0;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 13px;
    margin-bottom: 18px;
  }}
  h2 {{
    font-size: 12px;
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    margin: 28px 0 12px;
  }}
  .card, .project-card, .goal-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 18px 20px;
    margin-bottom: 14px;
  }}
  .goal-title {{ font-size: 15px; font-weight: 650; letter-spacing: -0.01em; margin: 0 0 8px; color: var(--ink); }}
  .workstreams {{ display: flex; flex-direction: column; gap: 2px; }}
  .ws-row {{ border-top: 1px solid #f4f2ec; padding: 6px 0; }}
  .ws-row:first-child {{ border-top: none; padding-top: 2px; }}
  .ws-row summary {{
    cursor: pointer;
    list-style: none;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    font-size: 14.5px;
    color: #33302b;
  }}
  .ws-row summary::-webkit-details-marker {{ display: none; }}
  .ws-row summary:hover .ws-name {{ color: var(--accent); }}
  .ws-plain {{ display: flex; justify-content: space-between; align-items: center; padding: 6px 0; font-size: 14.5px; color: #33302b; }}
  .ws-detail {{ padding: 8px 0 4px 12px; border-left: 2px solid #eceae4; margin: 6px 0 4px 2px; }}
  .note-subhead {{ font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin: 12px 0 4px; }}
  .ws-status {{ font-size: 14px; color: #33302b; margin: 4px 0; }}
  .ws-next {{ font-size: 13.5px; color: var(--muted); margin: 3px 0 6px; }}
  .card-top {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    margin-bottom: 6px;
  }}
  h3 {{ font-size: 16px; font-weight: 620; margin: 0; line-height: 1.35; }}
  .ask {{ margin: 8px 0 10px; color: var(--ink); }}
  .rec {{
    background: var(--subtle);
    border-radius: 8px;
    padding: 9px 12px;
    font-size: 14px;
    color: #3f3c37;
    margin-bottom: 10px;
  }}
  .rec-label {{ font-weight: 620; color: var(--ink); margin-right: 4px; }}
  .extra {{ font-size: 14px; color: var(--muted); margin-bottom: 10px; }}
  .links {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 12px; }}
  .chip-link {{
    font-size: 13px;
    color: var(--accent);
    text-decoration: none;
    background: #eff6ff;
    padding: 3px 9px;
    border-radius: 6px;
  }}
  .chip-link:hover {{ text-decoration: underline; }}
  .chip-download {{
    color: #0f5132;
    background: #e8f5ee;
    font-weight: 560;
    border: 1px solid #cce7d8;
  }}
  .chip-download:hover {{ background: #dcf0e4; text-decoration: none; }}
  .card-actions {{
    display: flex;
    align-items: flex-end;
    gap: 8px;
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid #f1efe9;
  }}
  .reply-form {{ display: flex; align-items: flex-end; gap: 8px; flex: 1; }}
  .reply-form textarea {{
    flex: 1;
    font: inherit;
    font-size: 13px;
    line-height: 1.45;
    padding: 7px 11px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--ink);
    resize: none;
    overflow-y: auto;
    max-height: 200px;
  }}
  .pill {{ font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
  .pill-ask {{ background: var(--amber-bg); color: var(--amber); }}
  .pill-review {{ background: #eff6ff; color: var(--accent); }}
  .pill-fyi {{ background: var(--subtle); color: var(--muted); }}
  .live-pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    font-weight: 550;
    color: var(--green);
    background: var(--green-bg);
    padding: 2px 9px;
    border-radius: 999px;
    white-space: nowrap;
  }}
  .task-list {{ list-style: none; padding: 0; margin: 10px 0 4px; }}
  .task-list li {{ padding: 6px 0; border-top: 1px solid #f4f2ec; }}
  .task-list li:first-child {{ border-top: none; padding-top: 2px; }}
  .task-title {{ font-weight: 500; }}
  .task-note {{ font-size: 13px; color: var(--muted); margin-top: 2px; }}
  .tag {{ font-size: 11px; font-weight: 550; padding: 1px 7px; border-radius: 999px; margin-left: 6px; vertical-align: 1px; }}
  .tag-green {{ background: var(--green-bg); color: var(--green); }}
  .tag-amber {{ background: var(--amber-bg); color: var(--amber); }}
  .tag-red {{ background: var(--red-bg); color: var(--red); }}
  .tag-muted {{ background: var(--subtle); color: var(--muted); }}
  details.notes {{ margin-top: 10px; padding-top: 8px; border-top: 1px solid #f1efe9; }}
  details.notes summary {{ cursor: pointer; font-size: 13px; color: var(--muted); font-weight: 500; }}
  details.notes summary:hover {{ color: var(--ink); }}
  .md {{ font-size: 14px; color: #33302b; margin-top: 10px; }}
  .md h3, .md h4, .md h5 {{ font-size: 14px; font-weight: 650; margin: 12px 0 4px; }}
  .md p {{ margin: 6px 0; }}
  .md ul, .md ol {{ margin: 4px 0 8px; padding-left: 20px; }}
  .md li {{ margin: 3px 0; }}
  .memo {{ font-size: 14.5px; color: #292524; margin: 10px 0 6px; }}
  .memo p {{ margin: 8px 0; }}
  .memo ul, .memo ol {{ margin: 8px 0 10px; padding-left: 22px; }}
  .memo li {{ margin: 5px 0; }}
  .memo blockquote, .md blockquote {{
    margin: 10px 0;
    padding: 9px 13px;
    border-left: 3px solid #d6d3cd;
    background: var(--subtle);
    border-radius: 0 8px 8px 0;
    color: #3f3c37;
    font-size: 14px;
  }}
  .md code, .memo code, code {{ font-family: ui-monospace, SFMono-Regular, monospace; font-size: 12.5px; background: var(--subtle); padding: 1px 4px; border-radius: 4px; }}
  .calm-empty, .muted {{ color: var(--muted); font-size: 14px; margin: 6px 0; }}
  footer {{ margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--border); display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); }}
  footer a {{ color: var(--muted); text-decoration: none; }}
  footer a:hover {{ color: var(--ink); text-decoration: underline; }}
</style>
</head>
<body>
<main>
  <header>
    <h1>Chief of Staff</h1>
    <div class="header-right">
      <span id="notify-slot"></span>
      <div class="status-line" id="status-line">{dot_html}<span>{_esc(status_text)}</span></div>
    </div>
  </header>

  {notice_html}
  <div class="refresh-banner" id="refresh-banner">
    <span>Updates ready.</span>
    <button type="button" class="ghost" onclick="location.reload()">Refresh</button>
  </div>

  <form class="assign-form drop-zone" id="main-assign-form" method="post" action="/assign">
    <div class="composer-col">
      <div class="composer-row">
        <textarea rows="1" name="message" placeholder="Hand off a task, paste an image/Slack ask, or drop files... (Shift+Enter for newline)" autocomplete="off"></textarea>
        <button type="button" class="icon-btn attach-btn" title="Attach file or image">+</button>
        <input type="file" class="file-picker" multiple hidden />
        <input type="hidden" name="attachments" value="[]" />
        <button type="submit">Send</button>
      </div>
      <div class="attach-list"></div>
    </div>
  </form>

  <h2>Needs you</h2>
  {needs_section}

  <h2>{goals_heading}</h2>
  {projects_section_html}

  <footer>
    <span>Updates automatically in the background</span>
    <a href="/debug">System &amp; debug →</a>
  </footer>
</main>
<script>
  const knownIds = new Set({json.dumps([i["id"] for i in unread_human])});
  const currentHash = {json.dumps(content_hash)};

  // Restore scroll position after quiet auto-refresh
  const savedY = sessionStorage.getItem('cos_scroll_y');
  if (savedY !== null) {{
    sessionStorage.removeItem('cos_scroll_y');
    window.scrollTo(0, parseInt(savedY, 10) || 0);
  }}

  function isInteracting() {{
    const active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA')) return true;
    for (const inp of document.querySelectorAll('input[type="text"], textarea')) {{
      if (inp.value && inp.value.trim().length > 0) return true;
    }}
    for (const hid of document.querySelectorAll('input[name="attachments"]')) {{
      if (hid.value && hid.value !== '[]') return true;
    }}
    if (document.querySelector('details[open]')) return true;
    return false;
  }}

  function updateTitle(count) {{
    document.title = count > 0 ? `(${{count}}) Chief of Staff` : 'Chief of Staff';
  }}

  function renderNotifyControl() {{
    const slot = document.getElementById('notify-slot');
    if (!slot || !('Notification' in window)) return;
    if (Notification.permission === 'granted') {{
      slot.innerHTML = '<span class="notify-on">Notifications on</span>';
    }} else if (Notification.permission === 'denied') {{
      slot.innerHTML = '<span class="notify-on" title="Re-enable in browser site settings">Notifications blocked</span>';
    }} else {{
      slot.innerHTML = '<button type="button" class="notify-btn" id="enable-notify">Notify me</button>';
      document.getElementById('enable-notify').addEventListener('click', async () => {{
        try {{
          const res = await Notification.requestPermission();
          renderNotifyControl();
          if (res === 'granted') {{
            new Notification('Chief of Staff', {{ body: 'OS notifications enabled for Needs you items.' }});
          }}
        }} catch (_) {{}}
      }});
    }}
  }}

  async function pollStatus() {{
    try {{
      const r = await fetch('/api/activity');
      if (!r.ok) return;
      const d = await r.json();
      const busy = (d.running_count || 0) > 0;
      const el = document.getElementById('status-line');
      el.innerHTML = (busy ? '<span class="dot"></span>' : '<span class="dot dot-idle"></span>')
        + '<span>' + (d.status_text || (busy ? 'Working' : 'All quiet')) + '</span>';

      const items = d.unread_items || [];
      updateTitle(items.length);
      for (const item of items) {{
        if (!knownIds.has(item.id)) {{
          knownIds.add(item.id);
          if ('Notification' in window && Notification.permission === 'granted') {{
            const n = new Notification('Chief of Staff', {{
              body: item.subject,
              tag: 'cos-inbox-' + item.id,
            }});
            n.onclick = () => {{ window.focus(); location.reload(); }};
          }}
        }}
      }}

      if (d.content_hash && d.content_hash !== currentHash) {{
        if (!isInteracting()) {{
          sessionStorage.setItem('cos_scroll_y', String(window.scrollY));
          location.replace('/');
        }} else {{
          document.getElementById('refresh-banner').classList.add('show');
        }}
      }}
    }} catch (_) {{}}
  }}

  async function uploadFile(file) {{
    const name = file.name || ('pasted-' + Date.now() + '.' + ((file.type || 'image/png').split('/')[1] || 'bin'));
    const r = await fetch('/api/upload', {{
      method: 'POST',
      headers: {{
        'X-Filename': encodeURIComponent(name),
        'Content-Type': file.type || 'application/octet-stream',
      }},
      body: file,
    }});
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.error || 'upload failed');
    return d;
  }}

  function wireComposers() {{
    for (const form of document.querySelectorAll('form.drop-zone')) {{
      const ta = form.querySelector('textarea');
      const picker = form.querySelector('.file-picker');
      const attachBtn = form.querySelector('.attach-btn');
      const hidden = form.querySelector('input[name="attachments"]');
      const list = form.querySelector('.attach-list');
      const attached = [];

      const syncHidden = () => {{
        hidden.value = JSON.stringify(attached.map((a) => a.path));
      }};

      const renderChips = () => {{
        list.innerHTML = '';
        attached.forEach((a, idx) => {{
          const chip = document.createElement('span');
          chip.className = 'attach-chip';
          if (a.is_image) {{
            const img = document.createElement('img');
            img.src = a.url;
            img.alt = a.name;
            chip.appendChild(img);
          }}
          const label = document.createElement('span');
          label.textContent = a.name;
          chip.appendChild(label);
          const rm = document.createElement('button');
          rm.type = 'button';
          rm.textContent = '×';
          rm.title = 'Remove';
          rm.onclick = () => {{ attached.splice(idx, 1); syncHidden(); renderChips(); }};
          chip.appendChild(rm);
          list.appendChild(chip);
        }});
      }};

      const handleFiles = async (fileList) => {{
        const files = Array.from(fileList || []);
        if (!files.length) return;
        for (const f of files) {{
          const placeholder = document.createElement('span');
          placeholder.className = 'attach-chip';
          placeholder.textContent = 'Uploading ' + (f.name || 'image') + '…';
          list.appendChild(placeholder);
          try {{
            const uploaded = await uploadFile(f);
            attached.push(uploaded);
            syncHidden();
          }} catch (err) {{
            alert('Upload failed: ' + err.message);
          }} finally {{
            renderChips();
          }}
        }}
      }};

      if (attachBtn && picker) {{
        attachBtn.addEventListener('click', () => picker.click());
        picker.addEventListener('change', () => {{
          handleFiles(picker.files);
          picker.value = '';
        }});
      }}

      form.addEventListener('dragover', (e) => {{
        e.preventDefault();
        form.classList.add('dragover');
      }});
      form.addEventListener('dragleave', () => form.classList.remove('dragover'));
      form.addEventListener('drop', (e) => {{
        e.preventDefault();
        form.classList.remove('dragover');
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {{
          handleFiles(e.dataTransfer.files);
        }}
      }});

      form._handleFiles = handleFiles;

      if (ta) {{
        const grow = () => {{
          ta.style.height = 'auto';
          ta.style.height = Math.min(ta.scrollHeight, 220) + 'px';
        }};
        ta.addEventListener('input', grow);
        ta.addEventListener('paste', (e) => {{
          const items = e.clipboardData && e.clipboardData.items ? Array.from(e.clipboardData.items) : [];
          const files = items.filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean);
          if (files.length) {{
            e.preventDefault();
            handleFiles(files);
          }}
        }});
        ta.addEventListener('keydown', (e) => {{
          if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {{
            e.preventDefault();
            if ((ta.value.trim().length > 0 || attached.length > 0) && ta.form) {{
              ta.form.submit();
            }}
          }}
        }});
      }}
    }}

    // Allow pasting a screenshot anywhere on the page -> attaches to top assign box
    document.addEventListener('paste', (e) => {{
      if (e.target && e.target.tagName === 'TEXTAREA') return;
      const items = e.clipboardData && e.clipboardData.items ? Array.from(e.clipboardData.items) : [];
      const files = items.filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean);
      const mainForm = document.getElementById('main-assign-form');
      if (files.length && mainForm && mainForm._handleFiles) {{
        e.preventDefault();
        mainForm._handleFiles(files);
      }}
    }});
  }}

  wireComposers();
  updateTitle(knownIds.size);
  renderNotifyControl();
  setInterval(pollStatus, 8000);
</script>
</body>
</html>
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
<title>CoS — System &amp; Debug</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 900px; margin: 28px auto; padding: 0 20px; background: #faf9f6; color: #1c1917; font-size: 13px; }}
  pre {{ background: #fff; border: 1px solid #e7e5e0; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 12px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e7e5e0; border-radius: 8px; }}
  th, td {{ text-align: left; padding: 7px 10px; border-bottom: 1px solid #eee; }}
  a {{ color: #1d4ed8; }}
</style>
</head>
<body>
  <p><a href="/">← Back to briefing</a></p>
  <h1>System &amp; Debug (Zone: {_esc(zone.get('zone', 'main'))})</h1>
  <h2>Live Processes</h2>
  <pre>Coordinator: {_esc(act['coordinator']['state'])} ({_esc(act['coordinator']['activity'])})
{_esc(chr(10).join(worker_lines) or '(no active workers)')}</pre>
  <h2>Org Chart</h2>
  <pre>{_esc(org.render_tree())}</pre>
  <h2>Recent Worker Runs</h2>
  <table><thead><tr><th>Run</th><th>Agent</th><th>Harness</th><th>Status</th><th>Summary</th></tr></thead>
  <tbody>{run_rows or '<tr><td colspan="5">None</td></tr>'}</tbody></table>
  <h2>Inbox History</h2>
  <table><thead><tr><th>ID</th><th>State</th><th>Kind</th><th>Subject</th><th>Resolution</th></tr></thead>
  <tbody>{inbox_rows or '<tr><td colspan="5">None</td></tr>'}</tbody></table>
</body>
</html>
"""


def render_dashboard_html(root: Path) -> str:
    return render_briefing_html(root)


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
            raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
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
            if parsed.path == "/debug":
                self._send_html(render_debug_html(root))
                return
            if parsed.path in ("/", "/index.html"):
                qs = parse_qs(parsed.query)
                notice = qs.get("notice", [""])[0]
                self._send_html(render_briefing_html(root, notice=notice))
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
                                store.update_inbox_state(item_id, "archived", resolution=full_reply[:500])
                                store.post_inbox(
                                    recipient="cos",
                                    sender="human",
                                    kind="normal",
                                    subject=f"Reply to: {orig['subject'][:75]}",
                                    body=f"Human replied to inbox #{item_id} ({orig['subject']}):\n\n{full_reply}",
                                    task_id=orig.get("task_id"),
                                    links=orig.get("links") or [],
                                )
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/?notice=Reply+sent+to+Chief+of+Staff" if full_reply else "/")
                    self.end_headers()
                    return
                new_state = "acked" if parts[2] == "ack" else "archived"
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
                        )
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.end_headers()
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return Handler


def serve(root: Path, host: str = "0.0.0.0", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(root))
    print(f"CoS dashboard listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
