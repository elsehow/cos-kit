"""Incremental, idempotent ingestor of interactive chat transcripts across Claude, Codex, and Antigravity.

Captures verbatim human + assistant turns from interactive `cos` sessions into the shared
SQLite + FTS5 L2 `events` table (`source='chat_turn'`), strictly scoped to the CoS zone
directory and deduplicated so switching between `agy`, `claude`, `codex`, and `cos-wake`
shares one lossless episodic memory.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path
from typing import Any

from .db import Store, utcnow

# Headless prompts already logged cleanly under cos_wake / granola / worker_run
HEADLESS_MARKERS = (
    "--- UNREAD COS INBOX MESSAGES ---",
    "You are a strictly scoped Granola watcher.",
    "You are the **Coordinator (`cos`)**",
    "You are subagent `",
)

AGY_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
AGY_META_STRIP_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_NOTIFICATION)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_NOTIFICATION)>",
    re.DOTALL,
)
CODEX_SKIP_PREFIXES = (
    "<environment_context>",
    "<INSTRUCTIONS>",
    "# AGENTS.md instructions",
)


def _is_headless_prompt(text: str) -> bool:
    head = text[:1200]
    return any(m in head for m in HEADLESS_MARKERS)


def _path_in_root(cwd_str: str | None, root: Path) -> bool:
    if not cwd_str:
        return False
    try:
        cand = Path(cwd_str).resolve()
        r = root.resolve()
        return cand == r or cand.is_relative_to(r)
    except Exception:
        return cwd_str.rstrip("/") == str(root).rstrip("/")


def _claude_dir_matches_root(dirname: str, root: Path) -> bool:
    raw = str(root.resolve())
    enc1 = raw.replace("/", "-")
    enc2 = re.sub(r"[^A-Za-z0-9-]", "-", raw)
    return dirname in (enc1, enc2)


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for blk in content:
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            if btype in ("text", "input_text", "output_text"):
                txt = blk.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n\n".join(parts).strip()
    return ""


def _clean_agy_user_text(raw: str) -> str:
    m = AGY_USER_REQ_RE.search(raw)
    if m:
        return m.group(1).strip()
    cleaned = AGY_META_STRIP_RE.sub("", raw).strip()
    return cleaned


def _title_for(harness: str, actor: str, text: str) -> str:
    first = ""
    for ln in text.splitlines():
        s = ln.strip()
        if s:
            first = s
            break
    return f"{harness} ({actor}): {first[:100]}"


def _load_state(state_path: Path) -> dict[str, Any]:
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return data
        except Exception:
            pass
    return {"version": 1, "files": {}}


def _save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)


def _read_new_lines(path: Path, offset: int) -> tuple[list[str], int]:
    size = path.stat().st_size
    if size < offset:
        offset = 0
    with path.open("rb") as f:
        f.seek(offset)
        raw = f.read()
        new_offset = f.tell()
    if not raw:
        return [], new_offset
    # Only advance past complete newline-terminated lines to avoid partial-write JSON errors
    last_nl = raw.rfind(b"\n")
    if last_nl == -1:
        # Handle single-line file without trailing newline if it's valid JSON
        try:
            json.loads(raw.decode("utf-8", errors="replace"))
            return [raw.decode("utf-8", errors="replace")], new_offset
        except json.JSONDecodeError:
            return [], offset
    chunk = raw[: last_nl + 1]
    advanced_offset = offset + len(chunk)
    return chunk.decode("utf-8", errors="replace").splitlines(), advanced_offset


def _ingest_claude_file(
    store: Store,
    path: Path,
    root: Path,
    file_state: dict[str, Any],
    *,
    dir_matched: bool,
) -> tuple[int, dict[str, Any]]:
    st = path.stat()
    if (
        file_state.get("mtime_ns") == st.st_mtime_ns
        and file_state.get("size") == st.st_size
    ):
        return 0, file_state

    offset = int(file_state.get("offset", 0))
    line_no = int(file_state.get("line_no", 0))
    matched_root = bool(file_state.get("matched_root", dir_matched))
    skip_headless = bool(file_state.get("skip_headless", False))
    seen_first_user = bool(file_state.get("seen_first_user", False))
    session_id = str(file_state.get("session_id") or path.stem)

    lines, new_offset = _read_new_lines(path, offset)
    added = 0

    for raw_line in lines:
        line_no += 1
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("sessionId"):
            session_id = str(rec["sessionId"])
        if not matched_root and _path_in_root(rec.get("cwd"), root):
            matched_root = True
        if not matched_root or skip_headless:
            continue
        if rec.get("isMeta") or rec.get("isSidechain"):
            continue
        rtype = rec.get("type")
        if rtype not in ("user", "assistant"):
            continue
        msg = rec.get("message") or {}
        if not isinstance(msg, dict):
            continue
        text = _extract_text_blocks(msg.get("content"))
        if not text:
            continue
        if rtype == "user" and not seen_first_user:
            seen_first_user = True
            if _is_headless_prompt(text):
                skip_headless = True
                continue
        actor = "human" if rtype == "user" else "cos"
        turn_id = str(rec.get("uuid") or f"L{line_no}")
        dk = f"chat:claude:{session_id}:{turn_id}"
        if store.event_exists(dk):
            continue
        ts = str(rec.get("timestamp") or utcnow())
        store.append_event(
            source="chat_turn",
            channel=f"chat:claude:{session_id}",
            actor=actor,
            title=_title_for("claude", actor, text),
            body=text,
            meta={
                "harness": "claude",
                "session_id": session_id,
                "model": msg.get("model"),
                "uuid": rec.get("uuid"),
            },
            ts=ts,
            dedupe_key=dk,
        )
        added += 1

    return added, {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "offset": new_offset,
        "line_no": line_no,
        "matched_root": matched_root,
        "skip_headless": skip_headless,
        "seen_first_user": seen_first_user,
        "session_id": session_id,
    }


def _ingest_codex_file(
    store: Store,
    path: Path,
    root: Path,
    file_state: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    st = path.stat()
    if (
        file_state.get("mtime_ns") == st.st_mtime_ns
        and file_state.get("size") == st.st_size
    ):
        return 0, file_state

    offset = int(file_state.get("offset", 0))
    line_no = int(file_state.get("line_no", 0))
    matched_root = file_state.get("matched_root")
    skip_headless = bool(file_state.get("skip_headless", False))
    seen_first_user = bool(file_state.get("seen_first_user", False))
    session_id = str(file_state.get("session_id") or path.stem)
    uses_response_items = bool(file_state.get("uses_response_items", False))

    lines, new_offset = _read_new_lines(path, offset)
    added = 0

    for raw_line in lines:
        line_no += 1
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")
        payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}

        if rtype == "session_meta":
            if payload.get("id"):
                session_id = str(payload["id"])
            matched_root = _path_in_root(payload.get("cwd"), root)
            continue

        if matched_root is False or skip_headless:
            continue
        if matched_root is None:
            # Wait until session_meta confirms cwd belongs to this zone
            continue

        role: str | None = None
        text = ""
        if rtype == "response_item" and payload.get("type") == "message":
            r = payload.get("role")
            if r in ("user", "assistant"):
                uses_response_items = True
                text = _extract_text_blocks(payload.get("content"))
                if r == "user" and any(text.startswith(p) for p in CODEX_SKIP_PREFIXES):
                    text = ""
                else:
                    role = r
        elif rtype == "event_msg" and not uses_response_items:
            et = payload.get("type")
            if et == "user_message":
                role = "user"
                text = str(payload.get("message") or "").strip()
            elif et == "agent_message":
                role = "assistant"
                text = str(payload.get("message") or "").strip()

        if not role or not text:
            continue
        if role == "user" and not seen_first_user:
            seen_first_user = True
            if _is_headless_prompt(text):
                skip_headless = True
                continue

        actor = "human" if role == "user" else "cos"
        dk = f"chat:codex:{session_id}:L{line_no}"
        if store.event_exists(dk):
            continue
        ts = str(rec.get("timestamp") or utcnow())
        store.append_event(
            source="chat_turn",
            channel=f"chat:codex:{session_id}",
            actor=actor,
            title=_title_for("codex", actor, text),
            body=text,
            meta={
                "harness": "codex",
                "session_id": session_id,
            },
            ts=ts,
            dedupe_key=dk,
        )
        added += 1

    return added, {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "offset": new_offset,
        "line_no": line_no,
        "matched_root": matched_root,
        "skip_headless": skip_headless,
        "seen_first_user": seen_first_user,
        "session_id": session_id,
        "uses_response_items": uses_response_items,
    }


def _bound_agy_conversations(home: Path) -> set[str]:
    bound: set[str] = set()
    base = home / ".kuggis/agents/antigravity"
    if not base.exists():
        return bound
    for f in base.glob("*/conversation"):
        try:
            cid = f.read_text(encoding="utf-8").strip()
            if cid:
                bound.add(cid)
        except OSError:
            pass
    return bound


def _agy_transcript_matches_root(path: Path, root: Path) -> bool:
    root_str = str(root.resolve())
    try:
        # Read up to 256KB to check if this conversation operates on this exact cos root
        with path.open("r", encoding="utf-8", errors="replace") as f:
            sample = f.read(262144)
        return root_str in sample
    except OSError:
        return False


def _ingest_agy_file(
    store: Store,
    path: Path,
    conv_id: str,
    root: Path,
    file_state: dict[str, Any],
    *,
    force_match: bool = False,
) -> tuple[int, dict[str, Any]]:
    st = path.stat()
    if (
        file_state.get("mtime_ns") == st.st_mtime_ns
        and file_state.get("size") == st.st_size
    ):
        return 0, file_state

    matched_root = file_state.get("matched_root")
    if force_match:
        matched_root = True
    elif not matched_root:
        matched_root = _agy_transcript_matches_root(path, root)

    if not matched_root:
        return 0, {
            "mtime_ns": st.st_mtime_ns,
            "size": st.st_size,
            "offset": 0,
            "line_no": 0,
            "matched_root": False,
            "skip_headless": False,
            "seen_first_user": False,
        }

    offset = int(file_state.get("offset", 0))
    line_no = int(file_state.get("line_no", 0))
    skip_headless = bool(file_state.get("skip_headless", False))
    seen_first_user = bool(file_state.get("seen_first_user", False))

    lines, new_offset = _read_new_lines(path, offset)
    added = 0

    for raw_line in lines:
        line_no += 1
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            rec = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        if skip_headless:
            continue

        rtype = rec.get("type")
        actor: str | None = None
        text = ""
        if rtype == "USER_INPUT":
            raw_content = rec.get("content")
            if isinstance(raw_content, str):
                text = _clean_agy_user_text(raw_content)
                if text:
                    actor = "human"
        elif rtype == "PLANNER_RESPONSE":
            raw_content = rec.get("content")
            if isinstance(raw_content, str) and raw_content.strip():
                text = raw_content.strip()
                actor = "cos"

        if not actor or not text:
            continue
        if actor == "human" and not seen_first_user:
            seen_first_user = True
            if _is_headless_prompt(text):
                skip_headless = True
                continue

        step_idx = rec.get("step_index", line_no)
        dk = f"chat:antigravity:{conv_id}:{step_idx}"
        if store.event_exists(dk):
            continue
        ts = str(rec.get("created_at") or utcnow())
        store.append_event(
            source="chat_turn",
            channel=f"chat:antigravity:{conv_id}",
            actor=actor,
            title=_title_for("antigravity", actor, text),
            body=text,
            meta={
                "harness": "antigravity",
                "conversation_id": conv_id,
                "step_index": step_idx,
                "model": rec.get("model"),
            },
            ts=ts,
            dedupe_key=dk,
        )
        added += 1

    return added, {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "offset": new_offset,
        "line_no": line_no,
        "matched_root": True,
        "skip_headless": skip_headless,
        "seen_first_user": seen_first_user,
    }


def ingest_all(
    root: Path,
    *,
    home: Path | None = None,
    all_agy: bool = False,
) -> dict[str, Any]:
    """Incrementally ingest Claude, Codex, and Antigravity transcripts for `root` into L2."""
    root = root.resolve()
    home = (home or Path.home()).resolve()
    state_dir = root / ".cos-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "log-ingest.lock"
    state_path = state_dir / "log-ingest.json"

    with lock_path.open("a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"ok": True, "skipped": "already_locked", "added": {}}

        state = _load_state(state_path)
        files_state: dict[str, Any] = state.setdefault("files", {})
        counts = {"claude": 0, "codex": 0, "antigravity": 0}
        scanned = {"claude": 0, "codex": 0, "antigravity": 0}

        with Store(root / "state.db") as store:
            # 1. Claude Code transcripts
            claude_root = home / ".claude/projects"
            if claude_root.is_dir():
                for proj_dir in sorted(claude_root.iterdir()):
                    if not proj_dir.is_dir():
                        continue
                    dir_matched = _claude_dir_matches_root(proj_dir.name, root)
                    if not dir_matched:
                        continue
                    for jf in sorted(proj_dir.glob("*.jsonl")):
                        scanned["claude"] += 1
                        key = str(jf)
                        added, new_st = _ingest_claude_file(
                            store, jf, root, files_state.get(key, {}), dir_matched=True
                        )
                        files_state[key] = new_st
                        counts["claude"] += added

            # 2. Codex transcripts
            codex_dirs = [home / ".codex/sessions", home / ".codex/archived_sessions"]
            for cdir in codex_dirs:
                if not cdir.is_dir():
                    continue
                for jf in sorted(cdir.rglob("*.jsonl")):
                    scanned["codex"] += 1
                    key = str(jf)
                    added, new_st = _ingest_codex_file(
                        store, jf, root, files_state.get(key, {})
                    )
                    files_state[key] = new_st
                    counts["codex"] += added

            # 3. Antigravity transcripts (prefer transcript_full.jsonl if present, else transcript.jsonl)
            bound_agy = _bound_agy_conversations(home)
            agy_roots = [
                home / ".gemini/antigravity-cli/brain",
                home / ".gemini/antigravity/brain",
            ]
            seen_convs: set[str] = set()
            for aroot in agy_roots:
                if not aroot.is_dir():
                    continue
                for conv_dir in sorted(aroot.iterdir()):
                    if not conv_dir.is_dir() or conv_dir.name in seen_convs:
                        continue
                    logs_dir = conv_dir / ".system_generated/logs"
                    tfile = logs_dir / "transcript_full.jsonl"
                    if not tfile.is_file():
                        tfile = logs_dir / "transcript.jsonl"
                    if not tfile.is_file():
                        continue
                    seen_convs.add(conv_dir.name)
                    scanned["antigravity"] += 1
                    key = str(tfile)
                    force = all_agy or (conv_dir.name in bound_agy)
                    added, new_st = _ingest_agy_file(
                        store,
                        tfile,
                        conv_dir.name,
                        root,
                        files_state.get(key, {}),
                        force_match=force,
                    )
                    files_state[key] = new_st
                    counts["antigravity"] += added

        _save_state(state_path, state)
        return {
            "ok": True,
            "added": counts,
            "total_added": sum(counts.values()),
            "scanned": scanned,
        }
