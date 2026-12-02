"""Zone policy guardrails: enforce hard cell isolation and least-privilege ceilings."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CELL_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ENDPOINT_RE = re.compile(r"^[A-Za-z0-9._\[\]:-]+:[1-9][0-9]{0,4}$")


class PolicyError(ValueError):
    """Raised when an operation violates zone boundaries or least-privilege ceilings."""


def load_zone(root: Path) -> dict[str, Any]:
    path = root / "zone.json"
    if not path.exists():
        raise PolicyError(f"missing zone policy file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise PolicyError("zone.json: unsupported version (expected 1)")
    return data


def _matches_pattern(value: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if pattern == "*":
            return True
        if pattern.endswith("/*"):
            prefix = pattern[:-1]
            if value.startswith(prefix):
                return True
        elif value == pattern:
            return True
    return False


def assert_cell_allowed(zone: dict[str, Any], cell: str) -> None:
    if not CELL_NAME_RE.match(cell) or cell.endswith("-"):
        raise PolicyError(f"invalid cell name: {cell!r}")
    blocked = set(zone.get("blocked_cells", []))
    if cell in blocked:
        raise PolicyError(
            f"cell {cell!r} is explicitly blocked in zone {zone.get('zone')!r} "
            f"(protected outside this zone's boundary)"
        )
    allowed_cells = zone.get("allowed_cells")
    if allowed_cells is not None and cell not in allowed_cells:
        prefixes = zone.get("allowed_cell_prefixes", [])
        if not any(cell.startswith(p) for p in prefixes):
            raise PolicyError(
                f"cell {cell!r} is not in zone {zone.get('zone')!r} allowlist "
                f"or allowed prefixes {prefixes}"
            )


def assert_repo_allowed(zone: dict[str, Any], repo: str, role: str = "read") -> None:
    if not REPO_RE.match(repo) or repo.endswith(".git"):
        raise PolicyError(f"invalid repository format (expected OWNER/REPO): {repo!r}")
    blocked = zone.get("blocked_repos", [])
    if _matches_pattern(repo, blocked):
        raise PolicyError(f"repository {repo!r} is blocked in zone {zone.get('zone')!r}")
    allowed = zone.get("allowed_repos", [])
    if allowed and not _matches_pattern(repo, allowed):
        raise PolicyError(
            f"repository {repo!r} is outside zone {zone.get('zone')!r} allowed_repos ceiling"
        )
    if role not in ("read", "develop"):
        raise PolicyError(f"invalid repo role {role!r} (expected 'read' or 'develop')")


def assert_network_allowed(zone: dict[str, Any], endpoint: str) -> None:
    if not ENDPOINT_RE.match(endpoint):
        raise PolicyError(f"invalid network endpoint (expected HOST:PORT): {endpoint!r}")
    blocked = set(zone.get("blocked_network", []))
    if endpoint in blocked:
        raise PolicyError(f"endpoint {endpoint!r} is blocked in zone {zone.get('zone')!r}")
    host = endpoint.rsplit(":", 1)[0]
    for b in blocked:
        if ":" not in b and host == b:
            raise PolicyError(f"host {host!r} is blocked in zone {zone.get('zone')!r}")
    allowed = zone.get("allowed_network")
    if allowed is not None and endpoint not in allowed and host not in allowed:
        raise PolicyError(
            f"endpoint {endpoint!r} is outside zone {zone.get('zone')!r} allowed_network ceiling"
        )


def assert_subset_grants(
    parent_grants: dict[str, Any], child_grants: dict[str, Any]
) -> None:
    """Enforce least-privilege attenuation: child grants must be a subset of parent grants."""
    parent_repos = parent_grants.get("repos", {})
    child_repos = child_grants.get("repos", {})
    rank = {"none": 0, "read": 1, "write": 2, "develop": 3}
    for repo, child_role in child_repos.items():
        if repo not in parent_repos:
            raise PolicyError(
                f"least-privilege violation: parent does not hold repo {repo!r}"
            )
        parent_role = parent_repos[repo]
        if rank.get(child_role, 99) > rank.get(parent_role, -1):
            raise PolicyError(
                f"least-privilege violation: child role {child_role!r} on {repo!r} "
                f"exceeds parent role {parent_role!r}"
            )
    parent_net = set(parent_grants.get("network", []))
    child_net = set(child_grants.get("network", []))
    extra_net = child_net - parent_net
    if extra_net:
        raise PolicyError(
            f"least-privilege violation: child network endpoints {sorted(extra_net)} "
            f"not held by parent"
        )
