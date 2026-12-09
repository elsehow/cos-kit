"""Declarative org chart management: agents, cells, models, local views, and warm bench."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .policy import PolicyError, assert_cell_allowed, assert_network_allowed, assert_repo_allowed

VALID_HARNESSES = ("codex", "claude", "antigravity")
# Reasoning-effort levels each CLI accepts. A harness that is not listed has no effort setting.
HARNESS_EFFORTS = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("low", "medium", "high", "xhigh", "max"),
    "antigravity": ("low", "medium", "high", "xhigh"),
}


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cos-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class OrgChart:
    def __init__(self, root: Path):
        self.root = root
        self.path = root / "org.json"
        if not self.path.exists():
            raise FileNotFoundError(f"missing org chart: {self.path}")
        self.data: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self) -> None:
        atomic_write_json(self.path, self.data)

    def agents(self) -> dict[str, dict[str, Any]]:
        return self.data.setdefault("agents", {})

    def get(self, agent_id: str) -> dict[str, Any]:
        agents = self.agents()
        if agent_id not in agents:
            raise KeyError(f"unknown agent {agent_id!r}; known: {sorted(agents)}")
        return agents[agent_id]

    def children_of(self, agent_id: str) -> list[str]:
        return sorted(
            aid for aid, spec in self.agents().items() if spec.get("parent") == agent_id
        )

    def local_view(self, agent_id: str) -> dict[str, Any]:
        """Return an agent's local org view: self, parent, and direct reports only."""
        me = self.get(agent_id)
        parent_id = me.get("parent")
        parent = (
            {
                "id": parent_id,
                "role": self.agents()[parent_id].get("role", ""),
                "cell": self.agents()[parent_id].get("cell"),
            }
            if parent_id and parent_id in self.agents()
            else None
        )
        children = []
        for cid in self.children_of(agent_id):
            c = self.agents()[cid]
            children.append(
                {
                    "id": cid,
                    "role": c.get("role", ""),
                    "cell": c.get("cell"),
                    "harness": c.get("harness"),
                    "model": c.get("model"),
                    "effort": c.get("effort"),
                    "status": c.get("status", "idle"),
                }
            )
        return {
            "self": {"id": agent_id, **me},
            "parent": parent,
            "direct_reports": children,
        }

    def set_model(
        self,
        agent_id: str,
        *,
        harness: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> dict[str, Any]:
        spec = self.get(agent_id)
        if harness is not None:
            if harness not in VALID_HARNESSES:
                raise ValueError(
                    f"invalid harness {harness!r}; expected one of {VALID_HARNESSES}"
                )
            spec["harness"] = harness
        if model is not None:
            spec["model"] = None if model in ("", "default", "none") else model
        if effort is not None:
            spec["effort"] = None if effort in ("", "default", "none") else effort
        allowed = HARNESS_EFFORTS.get(spec.get("harness") or "", ())
        if spec.get("effort") and spec["effort"] not in allowed:
            if effort is not None and effort not in ("", "default", "none"):
                raise ValueError(
                    f"{spec.get('harness')} has no effort level {effort!r}; expected one of {allowed or '(none)'}"
                )
            spec["effort"] = None  # carried over from another harness that had this level
        self.save()
        return spec

    def register_agent(
        self,
        agent_id: str,
        *,
        cell: str,
        role: str,
        parent: str = "cos",
        harness: str = "codex",
        model: str | None = None,
        kind: str = "department",
        repos: dict[str, str] | None = None,
        network: list[str] | None = None,
        zone: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if harness not in VALID_HARNESSES:
            raise ValueError(f"invalid harness {harness!r}")
        if zone is not None:
            assert_cell_allowed(zone, cell)
            for repo, r_role in (repos or {}).items():
                assert_repo_allowed(zone, repo, r_role)
            for ep in network or []:
                assert_network_allowed(zone, ep)
        if parent != "human" and parent not in self.agents():
            raise ValueError(f"unknown parent agent {parent!r}")
        spec = {
            "cell": cell,
            "role": role,
            "parent": parent,
            "harness": harness,
            "model": model,
            "kind": kind,
            "status": "idle",
            "grants": {
                "repos": repos or {},
                "network": network or [],
            },
            "checked_out_for": None,
        }
        self.agents()[agent_id] = spec
        self.save()
        return spec

    def find_idle_bench(self) -> tuple[str, dict[str, Any]] | None:
        for aid, spec in self.agents().items():
            if spec.get("kind") == "bench" and spec.get("status") == "idle":
                return aid, spec
        return None

    def mark_bench_checked_out(
        self,
        agent_id: str,
        *,
        task_label: str,
        repos: dict[str, str],
        network: list[str],
    ) -> dict[str, Any]:
        spec = self.get(agent_id)
        if spec.get("kind") != "bench":
            raise PolicyError(f"agent {agent_id!r} is not a warm-bench worker")
        if spec.get("status") != "idle":
            raise PolicyError(
                f"bench worker {agent_id!r} is currently busy ({spec.get('checked_out_for')})"
            )
        spec["status"] = "checked_out"
        spec["checked_out_for"] = task_label
        spec["grants"] = {"repos": dict(repos), "network": list(network)}
        self.save()
        return spec

    def mark_bench_released(self, agent_id: str) -> dict[str, Any]:
        spec = self.get(agent_id)
        if spec.get("kind") != "bench":
            raise PolicyError(f"agent {agent_id!r} is not a warm-bench worker")
        spec["status"] = "idle"
        spec["checked_out_for"] = None
        spec["grants"] = {"repos": {}, "network": []}
        self.save()
        return spec

    def render_tree(self, root_id: str = "cos", indent: int = 0) -> str:
        lines: list[str] = []
        spec = self.agents().get(root_id)
        if not spec:
            return "(empty org)"
        prefix = "  " * indent + ("└─ " if indent else "")
        model_str = (
            f"{spec.get('harness', '?')}"
            + (f"/{spec['model']}" if spec.get("model") else "")
            + (f" effort={spec['effort']}" if spec.get("effort") else "")
        )
        repos = spec.get("grants", {}).get("repos", {})
        repo_str = (
            ", ".join(f"{r}({role})" for r, role in sorted(repos.items()))
            if repos
            else "no repos"
        )
        status = spec.get("status", "idle")
        extra = f" [{spec['checked_out_for']}]" if spec.get("checked_out_for") else ""
        lines.append(
            f"{prefix}{root_id} (cell={spec.get('cell')}, {model_str}, {status}{extra}) "
            f"— {spec.get('role', '')} | {repo_str}"
        )
        for child_id in self.children_of(root_id):
            lines.append(self.render_tree(child_id, indent + 1))
        return "\n".join(lines)
