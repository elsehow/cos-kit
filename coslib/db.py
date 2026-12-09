"""SQLite state store for Chief of Staff: Kanban tasks, inboxes, runs, and immutable L2 event log."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TASK_STATUSES = (
    "backlog",
    "todo",
    "in_progress",
    "waiting_human",
    "blocked",
    "done",
    "cancelled",
)
PRIORITIES = ("fyi", "normal", "review", "decision", "urgent")
INBOX_STATES = ("unread", "read", "acked", "archived")
EVENT_SOURCES = (
    "inbox",
    "inbox_resolution",
    "task_create",
    "task_update",
    "worker_run",
    "cos_wake",
    "granola",
    "chat_turn",
    "note",
)

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT 'general',
    owner TEXT NOT NULL DEFAULT 'cos',
    assigned_by TEXT NOT NULL DEFAULT 'human',
    status TEXT NOT NULL DEFAULT 'todo',
    priority TEXT NOT NULL DEFAULT 'normal',
    cell TEXT,
    chat TEXT,
    links_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient TEXT NOT NULL,
    sender TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'fyi',
    subject TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    thread_id INTEGER,  -- id of the first inbox item in the conversation; NULL = a thread of one
    project TEXT,       -- project slug the conversation is filed under; NULL = unfiled
    links_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'unread',
    resolution TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    agent_id TEXT NOT NULL,
    cell TEXT NOT NULL,
    chat TEXT NOT NULL,
    harness TEXT NOT NULL,
    model TEXT,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    exit_code INTEGER,
    summary TEXT NOT NULL DEFAULT '',
    raw_output TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT
);

CREATE INDEX IF NOT EXISTS idx_inbox_recipient_state ON inbox(recipient, state);
CREATE INDEX IF NOT EXISTS idx_tasks_status_owner ON tasks(status, owner);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_dedupe ON events(dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_source_ts ON events(source, ts);
CREATE INDEX IF NOT EXISTS idx_events_channel_id ON events(channel, id);
CREATE INDEX IF NOT EXISTS idx_events_project_id ON events(project, id);
CREATE INDEX IF NOT EXISTS idx_events_task_id ON events(task_id);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    title,
    body,
    source,
    channel,
    actor,
    project,
    content='events',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, title, body, source, channel, actor, project)
    VALUES (new.id, new.title, new.body, new.source, new.channel, new.actor, new.project);
END;

CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, title, body, source, channel, actor, project)
    VALUES ('delete', old.id, old.title, old.body, old.source, old.channel, old.actor, old.project);
END;

CREATE TRIGGER IF NOT EXISTS events_au AFTER UPDATE ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, title, body, source, channel, actor, project)
    VALUES ('delete', old.id, old.title, old.body, old.source, old.channel, old.actor, old.project);
    INSERT INTO events_fts(rowid, title, body, source, channel, actor, project)
    VALUES (new.id, new.title, new.body, new.source, new.channel, new.actor, new.project);
END;
"""


def _sanitize_fts_query(query: str) -> str:
    """Turn a free-form query into a safe quoted FTS5 query when raw syntax fails."""
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    if not tokens:
        return '""'
    return " ".join(f'"{t}"' for t in tokens)


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        # Additive migration for workspaces created before inbox threads existed.
        if "thread_id" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(inbox)")}:
            self.conn.execute("ALTER TABLE inbox ADD COLUMN thread_id INTEGER")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_inbox_thread ON inbox(thread_id)")
        if "project" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(inbox)")}:
            self.conn.execute("ALTER TABLE inbox ADD COLUMN project TEXT")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_inbox_project ON inbox(project)")
        self.conn.commit()
        self.has_fts5 = True
        try:
            self.conn.executescript(FTS_SCHEMA)
        except sqlite3.OperationalError:
            self.has_fts5 = False

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        if "links_json" in d:
            d["links"] = json.loads(d.pop("links_json") or "[]")
        if "meta_json" in d:
            d["meta"] = json.loads(d.pop("meta_json") or "{}")
        return d

    # --- Tasks (Kanban) ---

    def create_task(
        self,
        title: str,
        *,
        description: str = "",
        project: str = "general",
        owner: str = "cos",
        assigned_by: str = "human",
        status: str = "todo",
        priority: str = "normal",
        cell: str | None = None,
        chat: str | None = None,
        links: list[str] | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        if status not in TASK_STATUSES:
            raise ValueError(f"invalid task status {status!r}; expected one of {TASK_STATUSES}")
        if priority not in PRIORITIES:
            raise ValueError(f"invalid priority {priority!r}; expected one of {PRIORITIES}")
        now = utcnow()
        cur = self.conn.execute(
            """
            INSERT INTO tasks (
                title, description, project, owner, assigned_by,
                status, priority, cell, chat, links_json, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                description,
                project,
                owner,
                assigned_by,
                status,
                priority,
                cell,
                chat,
                json.dumps(links or []),
                notes,
                now,
                now,
            ),
        )
        self.conn.commit()
        created = self.get_task(int(cur.lastrowid))  # type: ignore[return-value]
        assert created is not None
        self.append_event(
            source="task_create",
            channel=f"task:{created['id']}",
            actor=assigned_by,
            project=project,
            task_id=created["id"],
            title=f"Task #{created['id']}: {title}",
            body=description or title,
            meta={
                "owner": owner,
                "status": status,
                "priority": priority,
                "links": links or [],
            },
            ts=now,
            dedupe_key=f"task_create:{created['id']}",
        )
        return created

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_dict(row)

    def list_tasks(
        self,
        *,
        project: str | None = None,
        owner: str | None = None,
        status: str | None = None,
        include_closed: bool = False,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if project:
            clauses.append("project = ?")
            params.append(project)
        if owner:
            clauses.append("owner = ?")
            params.append(owner)
        if status:
            clauses.append("status = ?")
            params.append(status)
        elif not include_closed:
            clauses.append("status NOT IN ('done', 'cancelled')")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM tasks {where} ORDER BY id DESC", params
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def update_task(self, task_id: int, **fields: Any) -> dict[str, Any]:
        existing = self.get_task(task_id)
        if existing is None:
            raise KeyError(f"task #{task_id} not found")
        allowed = {
            "title",
            "description",
            "project",
            "owner",
            "status",
            "priority",
            "cell",
            "chat",
            "links",
            "notes",
        }
        updates: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            if v is None or k not in allowed:
                continue
            if k == "status" and v not in TASK_STATUSES:
                raise ValueError(f"invalid status {v!r}")
            if k == "priority" and v not in PRIORITIES:
                raise ValueError(f"invalid priority {v!r}")
            if k == "links":
                updates.append("links_json = ?")
                params.append(json.dumps(v))
            else:
                updates.append(f"{k} = ?")
                params.append(v)
        if not updates:
            return existing
        updates.append("updated_at = ?")
        now = utcnow()
        params.append(now)
        params.append(task_id)
        self.conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params)
        self.conn.commit()
        updated = self.get_task(task_id)  # type: ignore[return-value]
        assert updated is not None
        diff_lines: list[str] = []
        changed: dict[str, Any] = {}
        for k in ("status", "owner", "project", "priority", "title", "notes", "cell", "chat", "links"):
            if k in fields and fields[k] is not None and existing.get(k) != updated.get(k):
                changed[k] = {"from": existing.get(k), "to": updated.get(k)}
                diff_lines.append(f"{k}: {existing.get(k)!r} -> {updated.get(k)!r}")
        if diff_lines:
            self.append_event(
                source="task_update",
                channel=f"task:{task_id}",
                actor=updated.get("owner") or "cos",
                project=updated.get("project") or "",
                task_id=task_id,
                title=f"Task #{task_id} updated: {updated['title']}",
                body="\n".join(diff_lines),
                meta={"changes": changed},
                ts=now,
            )
        return updated

    # --- Inbox (per-agent + human) ---

    def post_inbox(
        self,
        *,
        recipient: str,
        sender: str,
        subject: str,
        body: str = "",
        kind: str = "fyi",
        task_id: int | None = None,
        links: list[str] | None = None,
        supersede_task: bool = False,
        reply_to: int | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Post a message. A conversation is filed under one project, fixed by its first message:
        a reply inherits it; otherwise it is `project` if given, else the linked task's project."""
        if kind not in PRIORITIES:
            raise ValueError(f"invalid inbox kind {kind!r}; expected one of {PRIORITIES}")
        now = utcnow()
        thread_id: int | None = None
        if reply_to is not None:
            parent = self.get_inbox_item(reply_to)
            if parent is None:
                raise KeyError(f"inbox item #{reply_to} not found")
            thread_id = parent.get("thread_id") or parent["id"]
            project = parent.get("project")
        elif not project and task_id is not None:
            task = self.get_task(task_id)
            project = task.get("project") if task else None
        if supersede_task and task_id is not None:
            self.conn.execute(
                """
                UPDATE inbox
                SET state = 'archived', resolution = 'superseded by newer update', updated_at = ?
                WHERE recipient = ? AND task_id = ? AND state != 'archived'
                """,
                (now, recipient, task_id),
            )
        cur = self.conn.execute(
            """
            INSERT INTO inbox (
                recipient, sender, kind, subject, body, task_id, thread_id, project,
                links_json, state, resolution, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unread', '', ?, ?)
            """,
            (
                recipient,
                sender,
                kind,
                subject,
                body,
                task_id,
                thread_id,
                project or None,
                json.dumps(links or []),
                now,
                now,
            ),
        )
        self.conn.commit()
        item = self.get_inbox_item(int(cur.lastrowid))  # type: ignore[return-value]
        assert item is not None
        event_project = item.get("project") or ""
        if not event_project and task_id is not None:
            t = self.get_task(task_id)
            if t:
                event_project = t.get("project") or ""
        self.append_event(
            source="inbox",
            channel=f"inbox:{recipient}",
            actor=sender,
            project=event_project,
            task_id=task_id,
            title=subject,
            body=body,
            meta={
                "inbox_id": item["id"],
                "recipient": recipient,
                "kind": kind,
                "links": links or [],
            },
            ts=now,
            dedupe_key=f"inbox:{item['id']}",
        )
        return item

    def get_inbox_item(self, item_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM inbox WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_dict(row)

    def list_thread(self, item_id: int) -> list[dict[str, Any]]:
        """Every inbox item in the same conversation as item_id (any recipient, any state), oldest first."""
        item = self.get_inbox_item(item_id)
        if item is None:
            return []
        root = item.get("thread_id") or item["id"]
        rows = self.conn.execute(
            "SELECT * FROM inbox WHERE id = ? OR thread_id = ? ORDER BY id", (root, root)
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def list_project_threads(self, projects: list[str]) -> list[list[dict[str, Any]]]:
        """Conversations tied to any of these project slugs, most recently active first.

        A conversation belongs to the project it was filed under; ones that predate filing
        belong where any of their messages' tasks do. Each is its full message list, oldest first.
        """
        if not projects:
            return []
        marks = ",".join("?" * len(projects))
        roots = [
            r[0]
            for r in self.conn.execute(
                f"SELECT DISTINCT COALESCE(i.thread_id, i.id) FROM inbox i "
                f"LEFT JOIN tasks t ON t.id = i.task_id "
                f"WHERE i.project IN ({marks}) OR (i.project IS NULL AND t.project IN ({marks}))",
                list(projects) * 2,
            ).fetchall()
        ]
        threads = [t for t in (self.list_thread(r) for r in roots) if t]
        threads.sort(key=lambda msgs: (msgs[-1]["created_at"], msgs[-1]["id"]), reverse=True)
        return threads

    def list_inbox(
        self,
        *,
        recipient: str = "human",
        include_archived: bool = False,
        only_unread: bool = False,
    ) -> list[dict[str, Any]]:
        clauses = ["recipient = ?"]
        params: list[Any] = [recipient]
        if only_unread:
            clauses.append("state = 'unread'")
        elif not include_archived:
            clauses.append("state != 'archived'")
        rows = self.conn.execute(
            f"""
            SELECT * FROM inbox
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE kind
                    WHEN 'urgent' THEN 0
                    WHEN 'decision' THEN 1
                    WHEN 'review' THEN 2
                    WHEN 'normal' THEN 3
                    ELSE 4
                END,
                id DESC
            """,
            params,
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def update_inbox_state(
        self, item_id: int, state: str, resolution: str | None = None
    ) -> dict[str, Any]:
        if state not in INBOX_STATES:
            raise ValueError(f"invalid inbox state {state!r}")
        existing = self.get_inbox_item(item_id)
        if existing is None:
            raise KeyError(f"inbox item #{item_id} not found")
        now = utcnow()
        if resolution is not None:
            self.conn.execute(
                "UPDATE inbox SET state = ?, resolution = ?, updated_at = ? WHERE id = ?",
                (state, resolution, now, item_id),
            )
        else:
            self.conn.execute(
                "UPDATE inbox SET state = ?, updated_at = ? WHERE id = ?",
                (state, now, item_id),
            )
        self.conn.commit()
        updated = self.get_inbox_item(item_id)  # type: ignore[return-value]
        assert updated is not None
        if resolution or (state in ("acked", "archived") and existing.get("state") != state):
            project = updated.get("project") or ""
            if not project and updated.get("task_id"):
                t = self.get_task(int(updated["task_id"]))
                if t:
                    project = t.get("project") or ""
            self.append_event(
                source="inbox_resolution",
                channel=f"inbox:{updated['recipient']}",
                actor=updated["recipient"],
                project=project,
                task_id=updated.get("task_id"),
                title=f"Inbox #{item_id} {state}: {updated['subject']}",
                body=resolution or f"Marked {state}",
                meta={"inbox_id": item_id, "state": state, "sender": updated["sender"]},
                ts=now,
                dedupe_key=f"inbox_resolution:{item_id}:{state}",
            )
        return updated

    # --- Dispatch Runs ---

    def start_run(
        self,
        *,
        task_id: int | None,
        agent_id: str,
        cell: str,
        chat: str,
        harness: str,
        model: str | None,
        prompt: str,
    ) -> dict[str, Any]:
        now = utcnow()
        cur = self.conn.execute(
            """
            INSERT INTO runs (
                task_id, agent_id, cell, chat, harness, model, prompt,
                status, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)
            """,
            (task_id, agent_id, cell, chat, harness, model, prompt, now),
        )
        self.conn.commit()
        return self.get_run(int(cur.lastrowid))  # type: ignore[return-value]

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        exit_code: int,
        summary: str,
        raw_output: str,
    ) -> dict[str, Any]:
        now = utcnow()
        self.conn.execute(
            """
            UPDATE runs
            SET status = ?, exit_code = ?, summary = ?, raw_output = ?, finished_at = ?
            WHERE id = ?
            """,
            (status, exit_code, summary, raw_output, now, run_id),
        )
        self.conn.commit()
        run = self.get_run(run_id)  # type: ignore[return-value]
        assert run is not None
        project = ""
        if run.get("task_id"):
            t = self.get_task(int(run["task_id"]))
            if t:
                project = t.get("project") or ""
        body_parts = []
        if run.get("prompt"):
            body_parts.append(f"PROMPT:\n{run['prompt']}")
        if summary:
            body_parts.append(f"SUMMARY:\n{summary}")
        if raw_output:
            body_parts.append(f"OUTPUT:\n{raw_output}")
        self.append_event(
            source="worker_run",
            channel=f"run:{run['agent_id']}:{run['chat']}",
            actor=run["agent_id"],
            project=project,
            task_id=run.get("task_id"),
            title=f"Run #{run_id} {run['agent_id']} ({run['harness']}) [{status}]: {summary[:120]}",
            body="\n\n".join(body_parts),
            meta={
                "run_id": run_id,
                "cell": run["cell"],
                "chat": run["chat"],
                "harness": run["harness"],
                "model": run.get("model"),
                "status": status,
                "exit_code": exit_code,
            },
            ts=now,
            dedupe_key=f"run:{run_id}",
        )
        return run

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_dict(row)

    def list_runs(self, *, agent_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if agent_id:
            rows = self.conn.execute(
                "SELECT * FROM runs WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
                (agent_id, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    # --- Immutable L2 Event Log & Agentic Retrieval (FTS5 + read-only SQL) ---

    def append_event(
        self,
        *,
        source: str,
        body: str,
        title: str = "",
        channel: str = "",
        actor: str = "",
        project: str = "",
        task_id: int | None = None,
        meta: dict[str, Any] | None = None,
        ts: str | None = None,
        dedupe_key: str | None = None,
    ) -> dict[str, Any]:
        ts_val = ts or utcnow()
        if dedupe_key:
            existing = self.conn.execute(
                "SELECT * FROM events WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
            if existing is not None:
                return self._row_to_dict(existing)  # type: ignore[return-value]
        try:
            cur = self.conn.execute(
                """
                INSERT INTO events (
                    ts, source, channel, actor, project, task_id,
                    title, body, meta_json, dedupe_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts_val,
                    source,
                    channel,
                    actor,
                    project,
                    task_id,
                    title,
                    body,
                    json.dumps(meta or {}),
                    dedupe_key,
                ),
            )
            self.conn.commit()
            return self.get_event(int(cur.lastrowid))  # type: ignore[return-value]
        except sqlite3.IntegrityError:
            if dedupe_key:
                existing = self.conn.execute(
                    "SELECT * FROM events WHERE dedupe_key = ?", (dedupe_key,)
                ).fetchone()
                if existing is not None:
                    return self._row_to_dict(existing)  # type: ignore[return-value]
            raise

    def event_exists(self, dedupe_key: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM events WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
            is not None
        )

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._row_to_dict(row)

    def recent_events(
        self,
        *,
        limit: int = 15,
        source: str | None = None,
        project: str | None = None,
        channel: str | None = None,
        exclude_sources: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if source:
            clauses.append("source = ?")
            params.append(source)
        if project:
            clauses.append("project = ?")
            params.append(project)
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if exclude_sources:
            placeholders = ", ".join("?" for _ in exclude_sources)
            clauses.append(f"source NOT IN ({placeholders})")
            params.extend(exclude_sources)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self.conn.execute(
            f"SELECT * FROM events {where} ORDER BY ts DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def describe_events(self) -> dict[str, Any]:
        totals = self.conn.execute(
            "SELECT COUNT(*) AS n, MIN(ts) AS min_ts, MAX(ts) AS max_ts FROM events"
        ).fetchone()
        by_source = [
            dict(r)
            for r in self.conn.execute(
                """
                SELECT source, COUNT(*) AS count, MAX(ts) AS latest_ts
                FROM events
                GROUP BY source
                ORDER BY count DESC
                """
            ).fetchall()
        ]
        top_projects = [
            dict(r)
            for r in self.conn.execute(
                """
                SELECT project, COUNT(*) AS count, MAX(ts) AS latest_ts
                FROM events
                WHERE project != ''
                GROUP BY project
                ORDER BY count DESC
                LIMIT 15
                """
            ).fetchall()
        ]
        recent_channels = [
            dict(r)
            for r in self.conn.execute(
                """
                SELECT channel, source, COUNT(*) AS count, MAX(ts) AS latest_ts
                FROM events
                WHERE channel != ''
                GROUP BY channel, source
                ORDER BY latest_ts DESC
                LIMIT 15
                """
            ).fetchall()
        ]
        schemas: dict[str, list[str]] = {}
        for tbl in ("events", "tasks", "inbox", "runs"):
            cols = self.conn.execute(f"PRAGMA table_info({tbl})").fetchall()
            schemas[tbl] = [f"{c['name']} ({c['type']})" for c in cols]
        return {
            "total_events": int(totals["n"]) if totals else 0,
            "min_ts": totals["min_ts"] if totals else None,
            "max_ts": totals["max_ts"] if totals else None,
            "fts5_enabled": self.has_fts5,
            "by_source": by_source,
            "top_projects": top_projects,
            "recent_channels": recent_channels,
            "tables": schemas,
        }

    def search_events(
        self,
        query: str,
        *,
        source: str | None = None,
        project: str | None = None,
        actor: str | None = None,
        channel: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return self.recent_events(limit=limit, source=source, project=project, channel=channel)

        filters: list[str] = []
        filter_params: list[Any] = []
        if source:
            filters.append("e.source = ?")
            filter_params.append(source)
        if project:
            filters.append("e.project = ?")
            filter_params.append(project)
        if actor:
            filters.append("e.actor = ?")
            filter_params.append(actor)
        if channel:
            filters.append("e.channel = ?")
            filter_params.append(channel)
        if since:
            filters.append("e.ts >= ?")
            filter_params.append(since)
        if until:
            filters.append("e.ts <= ?")
            filter_params.append(until)
        extra_where = (" AND " + " AND ".join(filters)) if filters else ""

        if self.has_fts5:
            sql = f"""
                SELECT
                    e.id, e.ts, e.source, e.channel, e.actor, e.project, e.task_id,
                    e.title, e.meta_json,
                    bm25(events_fts) AS rank,
                    snippet(events_fts, 1, '>>>', '<<<', '...', 28) AS snippet
                FROM events_fts
                JOIN events e ON e.id = events_fts.rowid
                WHERE events_fts MATCH ?{extra_where}
                ORDER BY rank, e.ts DESC
                LIMIT ?
            """
            try:
                rows = self.conn.execute(sql, [query, *filter_params, limit]).fetchall()
            except sqlite3.OperationalError:
                safe_q = _sanitize_fts_query(query)
                rows = self.conn.execute(sql, [safe_q, *filter_params, limit]).fetchall()
            return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

        like = f"%{query}%"
        rows = self.conn.execute(
            f"""
            SELECT e.id, e.ts, e.source, e.channel, e.actor, e.project, e.task_id,
                   e.title, e.meta_json, substr(e.body, 1, 240) AS snippet
            FROM events e
            WHERE (e.title LIKE ? OR e.body LIKE ?){extra_where}
            ORDER BY e.ts DESC, e.id DESC
            LIMIT ?
            """,
            [like, like, *filter_params, limit],
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def read_event(
        self, event_id: int, *, window: int = 0, same_channel: bool = False
    ) -> dict[str, Any]:
        target = self.get_event(event_id)
        if target is None:
            raise KeyError(f"event #{event_id} not found")
        before: list[dict[str, Any]] = []
        after: list[dict[str, Any]] = []
        if window > 0:
            if same_channel and target.get("channel"):
                before_rows = self.conn.execute(
                    "SELECT * FROM events WHERE channel = ? AND id < ? ORDER BY id DESC LIMIT ?",
                    (target["channel"], event_id, window),
                ).fetchall()
                after_rows = self.conn.execute(
                    "SELECT * FROM events WHERE channel = ? AND id > ? ORDER BY id ASC LIMIT ?",
                    (target["channel"], event_id, window),
                ).fetchall()
            else:
                before_rows = self.conn.execute(
                    "SELECT * FROM events WHERE id < ? ORDER BY id DESC LIMIT ?",
                    (event_id, window),
                ).fetchall()
                after_rows = self.conn.execute(
                    "SELECT * FROM events WHERE id > ? ORDER BY id ASC LIMIT ?",
                    (event_id, window),
                ).fetchall()
            before = [self._row_to_dict(r) for r in reversed(before_rows)]  # type: ignore[misc]
            after = [self._row_to_dict(r) for r in after_rows]  # type: ignore[misc]
        return {"event": target, "before": before, "after": after}

    def read_channel(
        self,
        channel: str,
        *,
        from_id: int | None = None,
        to_id: int | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        clauses = ["channel = ?"]
        params: list[Any] = [channel]
        if from_id is not None:
            clauses.append("id >= ?")
            params.append(from_id)
        if to_id is not None:
            clauses.append("id <= ?")
            params.append(to_id)
        params.append(limit)
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_dict(r) for r in rows]  # type: ignore[misc]

    def query_sql_readonly(self, sql: str, *, limit: int = 100) -> dict[str, Any]:
        stmt = (sql or "").strip()
        if not stmt:
            raise ValueError("empty SQL query")
        ro = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=10.0)
        ro.row_factory = sqlite3.Row
        try:
            ro.execute("PRAGMA query_only = ON;")
            cur = ro.execute(stmt)
            cols = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchmany(limit + 1)
            truncated = len(fetched) > limit
            rows = [dict(r) for r in fetched[:limit]]
            return {"columns": cols, "rows": rows, "count": len(rows), "truncated": truncated}
        finally:
            ro.close()

    def backfill_events(self) -> dict[str, int]:
        """Idempotently backfill existing tasks, inbox items, and runs into events."""
        added = {"tasks": 0, "inbox": 0, "runs": 0}
        task_projects: dict[int, str] = {}

        for row in self.conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall():
            t = self._row_to_dict(row)
            assert t is not None
            task_projects[t["id"]] = t.get("project") or ""
            dk = f"task_create:{t['id']}"
            if self.conn.execute("SELECT 1 FROM events WHERE dedupe_key = ?", (dk,)).fetchone():
                continue
            self.append_event(
                source="task_create",
                channel=f"task:{t['id']}",
                actor=t.get("assigned_by") or "human",
                project=t.get("project") or "",
                task_id=t["id"],
                title=f"Task #{t['id']}: {t['title']}",
                body="\n".join(p for p in (t.get("description"), t.get("notes")) if p) or t["title"],
                meta={"owner": t["owner"], "status": t["status"], "priority": t["priority"], "links": t.get("links") or []},
                ts=t["created_at"],
                dedupe_key=dk,
            )
            added["tasks"] += 1

        for row in self.conn.execute("SELECT * FROM inbox ORDER BY id ASC").fetchall():
            item = self._row_to_dict(row)
            assert item is not None
            dk = f"inbox:{item['id']}"
            proj = task_projects.get(item["task_id"], "") if item.get("task_id") else ""
            if not self.conn.execute("SELECT 1 FROM events WHERE dedupe_key = ?", (dk,)).fetchone():
                self.append_event(
                    source="inbox",
                    channel=f"inbox:{item['recipient']}",
                    actor=item["sender"],
                    project=proj,
                    task_id=item.get("task_id"),
                    title=item["subject"],
                    body=item["body"],
                    meta={
                        "inbox_id": item["id"],
                        "recipient": item["recipient"],
                        "kind": item["kind"],
                        "links": item.get("links") or [],
                    },
                    ts=item["created_at"],
                    dedupe_key=dk,
                )
                added["inbox"] += 1
            if item.get("resolution"):
                rdk = f"inbox_resolution:{item['id']}:{item['state']}"
                if not self.conn.execute("SELECT 1 FROM events WHERE dedupe_key = ?", (rdk,)).fetchone():
                    self.append_event(
                        source="inbox_resolution",
                        channel=f"inbox:{item['recipient']}",
                        actor=item["recipient"],
                        project=proj,
                        task_id=item.get("task_id"),
                        title=f"Inbox #{item['id']} {item['state']}: {item['subject']}",
                        body=item["resolution"],
                        meta={"inbox_id": item["id"], "state": item["state"], "sender": item["sender"]},
                        ts=item["updated_at"],
                        dedupe_key=rdk,
                    )
                    added["inbox"] += 1

        for row in self.conn.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id ASC").fetchall():
            r = self._row_to_dict(row)
            assert r is not None
            dk = f"run:{r['id']}"
            if self.conn.execute("SELECT 1 FROM events WHERE dedupe_key = ?", (dk,)).fetchone():
                continue
            proj = task_projects.get(r["task_id"], "") if r.get("task_id") else ""
            parts = []
            if r.get("prompt"):
                parts.append(f"PROMPT:\n{r['prompt']}")
            if r.get("summary"):
                parts.append(f"SUMMARY:\n{r['summary']}")
            if r.get("raw_output"):
                parts.append(f"OUTPUT:\n{r['raw_output']}")
            self.append_event(
                source="worker_run",
                channel=f"run:{r['agent_id']}:{r['chat']}",
                actor=r["agent_id"],
                project=proj,
                task_id=r.get("task_id"),
                title=f"Run #{r['id']} {r['agent_id']} ({r['harness']}) [{r['status']}]: {(r.get('summary') or '')[:120]}",
                body="\n\n".join(parts),
                meta={
                    "run_id": r["id"],
                    "cell": r["cell"],
                    "chat": r["chat"],
                    "harness": r["harness"],
                    "model": r.get("model"),
                    "status": r["status"],
                    "exit_code": r.get("exit_code"),
                },
                ts=r["finished_at"] or r["started_at"],
                dedupe_key=dk,
            )
            added["runs"] += 1

        return added
