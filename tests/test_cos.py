"""Unit and integration tests for cos-kit."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from coslib import activity, cli, db, dispatch, ingest, org, policy, scaffold, web


def load_script_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class CosKitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cos-kit-test-"))
        scaffold.init_workspace(self.tmp, zone="main", harness="claude")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_init_workspace_and_systemd_render(self) -> None:
        fresh = self.tmp / "fresh-zone"
        rc = cli.main(["init", str(fresh), "--zone", "work", "--harness", "codex"])
        self.assertEqual(rc, 0)
        self.assertTrue((fresh / "zone.json").is_file())
        self.assertTrue((fresh / "org.json").is_file())
        self.assertTrue((fresh / "AGENTS.md").is_file())
        self.assertTrue((fresh / "CLAUDE.md").is_symlink())
        self.assertEqual((fresh / "CLAUDE.md").resolve(), (fresh / "AGENTS.md").resolve())
        self.assertTrue((fresh / "state.db").is_file())

        # Re-running init without --force preserves existing files
        (fresh / "goals.md").write_text("# My custom goals\n", encoding="utf-8")
        res2 = scaffold.init_workspace(fresh, zone="work", harness="codex")
        self.assertIn("goals.md", res2["skipped"])
        self.assertEqual((fresh / "goals.md").read_text(encoding="utf-8"), "# My custom goals\n")

        # Systemd unit renderer outputs valid units tailored to target dir
        out_dir = self.tmp / "units"
        rc2 = cli.main(["--root", str(fresh), "systemd", "--out-dir", str(out_dir), "--user", "alice", "--all-agy"])
        self.assertEqual(rc2, 0)
        self.assertTrue((out_dir / "cos-web.service").is_file())
        self.assertTrue((out_dir / "cos-wake.service").is_file())
        self.assertIn("KillMode=process", (out_dir / "cos-wake.service").read_text(encoding="utf-8"))
        self.assertTrue((out_dir / "cos-log-ingest.timer").is_file())
        self.assertIn("User=alice", (out_dir / "cos-web.service").read_text(encoding="utf-8"))
        self.assertIn("--all-agy", (out_dir / "cos-log-ingest.service").read_text(encoding="utf-8"))

    def test_cos_services_restart_systemd(self) -> None:
        cs = load_script_module("cos_services", ROOT / "bin/cos-services")
        calls: list[tuple[str, ...]] = []

        def fake_systemctl(*args: str):
            calls.append(args)
            if args == ("is-active", "cos-wake.service"):
                return subprocess.CompletedProcess(["systemctl", *args], 0, stdout="active\n", stderr="")
            if args == ("show", "-p", "MainPID", "--value", "cos-wake.service"):
                return subprocess.CompletedProcess(["systemctl", *args], 0, stdout="4242\n", stderr="")
            return subprocess.CompletedProcess(["systemctl", *args], 0, stdout="", stderr="")

        with mock.patch.object(cs, "has_systemd_units", return_value=True), mock.patch.object(
            cs, "_systemctl", side_effect=fake_systemctl
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cs.main(["restart", "cos-wake"])
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["status"], "restarted")
            self.assertEqual(payload["pid"], 4242)
            self.assertIn(("enable", "cos-wake.service"), calls)
            self.assertIn(("restart", "cos-wake.service"), calls)
            self.assertNotIn(("disable", "--now", "cos-wake.service"), calls)

    def test_policy_enforces_zone_boundaries(self) -> None:
        z = {
            "version": 1,
            "zone": "work",
            "blocked_cells": ["personal", "prod-db"],
            "allowed_cells": ["local", "worker-main"],
            "allowed_cell_prefixes": ["worker-"],
            "allowed_repos": ["acme/*"],
            "blocked_repos": ["acme/secrets"],
            "blocked_network": ["prod.example.com:22"],
        }
        for blocked in ("personal", "prod-db"):
            with self.assertRaises(policy.PolicyError):
                policy.assert_cell_allowed(z, blocked)
        for ok in ("local", "worker-main", "worker-1"):
            policy.assert_cell_allowed(z, ok)

        with self.assertRaises(policy.PolicyError):
            policy.assert_repo_allowed(z, "acme/secrets", "read")
        with self.assertRaises(policy.PolicyError):
            policy.assert_repo_allowed(z, "other/repo", "read")
        policy.assert_repo_allowed(z, "acme/app", "develop")

        with self.assertRaises(policy.PolicyError):
            policy.assert_network_allowed(z, "prod.example.com:22")
        policy.assert_network_allowed(z, "api.github.com:443")

    def test_least_privilege_subset_attenuation(self) -> None:
        parent = {
            "repos": {"acme/app": "develop"},
            "network": ["api.github.com:443", "api.openai.com:443"],
        }
        policy.assert_subset_grants(
            parent,
            {"repos": {"acme/app": "read"}, "network": ["api.github.com:443"]},
        )
        with self.assertRaises(policy.PolicyError):
            policy.assert_subset_grants(
                {"repos": {"acme/app": "read"}, "network": []},
                {"repos": {"acme/app": "develop"}, "network": []},
            )
        with self.assertRaises(policy.PolicyError):
            policy.assert_subset_grants(
                parent,
                {"repos": {}, "network": ["evil.example.com:443"]},
            )

    def test_db_tasks_and_inbox_lifecycle(self) -> None:
        with db.Store(self.tmp / "state.db") as store:
            t = store.create_task("Triage PR #42", project="app", owner="engineer")
            self.assertEqual(t["status"], "todo")
            t2 = store.update_task(t["id"], status="waiting_human", notes="Needs decision")
            self.assertEqual(t2["status"], "waiting_human")

            m1 = store.post_inbox(
                recipient="human",
                sender="cos",
                kind="fyi",
                subject="Auto-merged docs PR",
            )
            m2 = store.post_inbox(
                recipient="human",
                sender="cos",
                kind="decision",
                subject="Approve API contract change",
                task_id=t["id"],
                links=["https://github.com/acme/app/pull/42"],
            )
            listed = store.list_inbox(recipient="human")
            self.assertEqual([i["id"] for i in listed], [m2["id"], m1["id"]])
            store.update_inbox_state(m1["id"], "archived", resolution="ok")
            listed2 = store.list_inbox(recipient="human")
            self.assertEqual([i["id"] for i in listed2], [m2["id"]])

    def test_org_model_switch_and_local_view(self) -> None:
        o = org.OrgChart(self.tmp)
        o.set_model("engineer", harness="codex", model="gpt-5-codex", effort="max")
        o2 = org.OrgChart(self.tmp)
        self.assertEqual(o2.get("engineer")["harness"], "codex")
        self.assertEqual(o2.get("engineer")["model"], "gpt-5-codex")
        self.assertEqual(o2.get("engineer")["effort"], "max")
        self.assertIn("effort=max", o2.render_tree())

        # Switching to antigravity clears unsupported 'max' effort; setting 'max' explicitly fails.
        o2.set_model("engineer", harness="antigravity")
        self.assertIsNone(o2.get("engineer")["effort"])
        with self.assertRaises(ValueError):
            o2.set_model("engineer", effort="max")
        o2.set_model("engineer", effort="xhigh")
        self.assertEqual(o2.get("engineer")["effort"], "xhigh")

        lv = o2.local_view("engineer")
        self.assertEqual(lv["parent"]["id"], "cos")
        self.assertEqual(lv["direct_reports"], [])

    def test_dispatch_sync_with_mock_worker_escalates_to_cos(self) -> None:
        with db.Store(self.tmp / "state.db") as store:
            task = store.create_task("Review PR #7", project="app", owner="engineer")
        fake_runner = self.tmp / "fake_runner.py"
        fake_runner.write_text(
            "import json, sys\n"
            "req = json.loads(sys.stdin.read())\n"
            "assert 'mem search' in req['prompt']\n"
            "reply = 'Checked diff.\\nSTATUS: waiting_human\\nSUMMARY: Needs API signoff\\nNEEDS_HUMAN: yes\\nLINKS: https://github.com/acme/app/pull/7'\n"
            "print(json.dumps({'ok': True, 'reply': reply, 'exit_code': 0}))\n",
            encoding="utf-8",
        )
        res = dispatch.dispatch_sync(
            self.tmp,
            agent_id="engineer",
            prompt="Review PR #7",
            task_id=task["id"],
            runner_cmd=[sys.executable, str(fake_runner)],
        )
        self.assertTrue(res["ok"])
        with db.Store(self.tmp / "state.db") as store:
            updated = store.get_task(task["id"])
            assert updated is not None
            self.assertEqual(updated["status"], "waiting_human")
            # Workers report only to cos (sole gatekeeper of human inbox)
            self.assertEqual(len(store.list_inbox(recipient="cos")), 1)
            self.assertEqual(len(store.list_inbox(recipient="human")), 0)

    def test_dispatch_passes_agent_effort_and_override(self) -> None:
        o = org.OrgChart(self.tmp)
        o.set_model("engineer", harness="claude", effort="max")
        seen_payloads: list[dict[str, object]] = []
        capture_file = self.tmp / "captured.jsonl"
        fake_runner = self.tmp / "fake_effort_runner.py"
        fake_runner.write_text(
            "import json, sys\n"
            f"p = {str(capture_file)!r}\n"
            "req = json.loads(sys.stdin.read())\n"
            "open(p, 'a', encoding='utf-8').write(json.dumps(req) + '\\n')\n"
            "print(json.dumps({'ok': True, 'reply': 'STATUS: done\\nSUMMARY: ok\\nNEEDS_HUMAN: no\\nLINKS: none'}))\n",
            encoding="utf-8",
        )
        # 1. Inherits effort from org.json
        res1 = dispatch.dispatch_sync(
            self.tmp, agent_id="engineer", prompt="Check", runner_cmd=[sys.executable, str(fake_runner)]
        )
        self.assertEqual(res1["effort"], "max")
        # 2. Explicit effort override
        res2 = dispatch.dispatch_sync(
            self.tmp, agent_id="engineer", prompt="Check", effort="low", runner_cmd=[sys.executable, str(fake_runner)]
        )
        self.assertEqual(res2["effort"], "low")
        # 3. Harness override to antigravity drops unsupported 'max' inherited from claude
        res3 = dispatch.dispatch_sync(
            self.tmp,
            agent_id="engineer",
            prompt="Check",
            harness="antigravity",
            runner_cmd=[sys.executable, str(fake_runner)],
        )
        self.assertIsNone(res3["effort"])
        # 4. Invalid explicit effort raises ValueError
        with self.assertRaises(ValueError):
            dispatch.dispatch_sync(self.tmp, agent_id="engineer", prompt="Check", harness="antigravity", effort="max", dry_run=True)

        seen_payloads = [json.loads(line) for line in capture_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([p.get("effort") for p in seen_payloads], ["max", "low", None])

    def test_pr_watcher_change_detection(self) -> None:
        pw = load_script_module("pr_watcher", ROOT / "bin/pr-watcher")
        prs1 = [{"number": 10, "headRefOid": "aaa", "isDraft": False, "reviewDecision": ""}]
        changed1, seen1 = pw.detect_changed_prs(prs1, {})
        self.assertEqual(len(changed1), 1)
        changed2, seen2 = pw.detect_changed_prs(prs1, seen1)
        self.assertEqual(changed2, [])
        prs2 = [{"number": 10, "headRefOid": "bbb", "isDraft": False, "reviewDecision": ""}]
        changed3, _ = pw.detect_changed_prs(prs2, seen2)
        self.assertEqual(len(changed3), 1)

    def test_granola_watcher_logs_verbatim_and_forwards_relevant(self) -> None:
        gw = load_script_module("granola_watcher", ROOT / "bin/granola-watcher")
        s = gw.poll_once(self.tmp, folder_id="fol_test123", folder_name="Team", seed_only=True, seed_ids=["old-1"])
        self.assertTrue(s["ok"])
        self.assertEqual(s["seeded"], 1)

        fake_runner = self.tmp / "fake_granola.py"
        fake_runner.write_text(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "assert 'fol_test123' in prompt\n"
            "payload = {'new_meetings': [\n"
            "  {'id': 'old-1', 'title': 'Old', 'date': '2026-11-20', 'relevance': 'action', 'summary': 'x', 'goal_updates': '', 'proposed_actions': ['skip'], 'transcript': 'old'},\n"
            "  {'id': 'm-noise', 'title': 'Coffee chat', 'date': '2026-11-30', 'relevance': 'none', 'summary': 'chat', 'goal_updates': '', 'proposed_actions': [], 'transcript': 'Mentioned Blue Bottle espresso in passing.'},\n"
            "  {'id': 'm-real', 'title': 'Roadmap sync', 'date': '2026-11-30', 'relevance': 'action', 'summary': 'Agreed on v1 cut', 'goal_updates': 'Ship Friday', 'proposed_actions': ['Cut release branch'], 'transcript': 'Alex: Let us cut the release branch on Friday.'}\n"
            "]}\n"
            "print(json.dumps({'result': json.dumps(payload)}))\n",
            encoding="utf-8",
        )
        res = gw.poll_once(
            self.tmp,
            folder_id="fol_test123",
            folder_name="Team",
            runner_cmd=[sys.executable, str(fake_runner)],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["forwarded_to_cos"]), 1)
        self.assertEqual(res["forwarded_to_cos"][0]["id"], "m-real")
        self.assertEqual(len(res["logged_events"]), 2)
        with db.Store(self.tmp / "state.db") as store:
            cos_items = store.list_inbox(recipient="cos")
            self.assertEqual(len(cos_items), 1)
            self.assertIn("ev#", cos_items[0]["body"])
            hits = store.search_events("Blue Bottle", source="granola")
            self.assertEqual(len(hits), 1)

    def test_staleness_check_pings_once_and_dedupes(self) -> None:
        sc = load_script_module("staleness_check", ROOT / "bin/staleness-check")
        (self.tmp / "goals.md").write_text(
            "# Goals\n\n## Ship v1\n\n### Core API\n- **Status:** Waiting.\n- **Updated:** 2026-11-01\n",
            encoding="utf-8",
        )
        rc1 = sc.main(["--root", str(self.tmp), "--as-of", "2026-12-01", "--days", "14"])
        self.assertEqual(rc1, 0)
        with db.Store(self.tmp / "state.db") as store:
            items = store.list_inbox(recipient="human")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["subject"], "Status check: Core API")
        # Second run does not duplicate while unread
        rc2 = sc.main(["--root", str(self.tmp), "--as-of", "2026-12-01", "--days", "14"])
        self.assertEqual(rc2, 0)
        with db.Store(self.tmp / "state.db") as store:
            self.assertEqual(len(store.list_inbox(recipient="human")), 1)

    def test_goals_markdown_parser_and_dashboard_rendering(self) -> None:
        (self.tmp / "goals.md").write_text(
            "# Goals\n\n"
            "## Ship v1 launch\n"
            "Get release ready.\n\n"
            "### API & Docs\n"
            "- **Status:** PR #12 merged.\n"
            "- **Next:** Tag v0.1.\n"
            "- **Project:** app\n",
            encoding="utf-8",
        )
        parsed = web.parse_goals_markdown((self.tmp / "goals.md").read_text(encoding="utf-8"))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["title"], "Ship v1 launch")
        self.assertEqual(parsed[0]["items"][0]["projects"], ["app"])
        rendered = web.render_briefing_html(self.tmp)
        self.assertIn("Areas", rendered)
        self.assertIn("Ship v1 launch", rendered)
        # Home lists the project; its conversations live on the project page.
        self.assertNotIn("PR #12 merged.", rendered)
        self.assertIn('data-href="/project?a=0&amp;p=0"', rendered)
        with db.Store(self.tmp / "state.db") as store:
            task = store.create_task("Tag release", project="app", owner="engineer")
            old = store.post_inbox(recipient="human", sender="cos", kind="decision", subject="Tag now?", body="Tag v0.1?", task_id=task["id"])
            store.post_inbox(recipient="human", sender="cos", subject="Docs drafted", body="Draft is up.", task_id=task["id"])
            store.post_inbox(recipient="human", sender="cos", subject="Unrelated", body="Not this project.")
            store.update_inbox_state(old["id"], "archived", resolution="yes")
            store.post_inbox(recipient="cos", sender="human", subject="Reply to: Tag now?", body="yes", reply_to=old["id"])
            threads = store.list_project_threads(["app"])
        # Most recently active conversation first, each with all of its messages.
        self.assertEqual([[m["subject"] for m in t] for t in threads], [["Tag now?", "Reply to: Tag now?"], ["Docs drafted"]])
        page = web.render_briefing_html(self.tmp, project_key="a=0&p=0")
        self.assertIn("Ship v1 launch › API &amp; Docs", page)
        self.assertNotIn('id="areas"', page)
        self.assertLess(page.index('data-subject="Tag now?"'), page.index('data-subject="Docs drafted"'))
        self.assertNotIn('data-subject="Unrelated"', page)
        self.assertIsNone(web.render_briefing_html(self.tmp, project_key="a=9&p=9"))
        self.assertEqual(web._back_to({"next": "/project?a=0&p=0"}, "Hi"), "/project?a=0&p=0&notice=Hi")
        self.assertEqual(web._back_to({"next": "//elsewhere.example"}), "/")

    def test_new_conversations_with_the_human_must_be_filed_under_a_project(self) -> None:
        (self.tmp / "goals.md").write_text("## Area\n### Thing\n- **Project:** app\n", encoding="utf-8")
        send = ["--root", str(self.tmp), "inbox", "send", "--to", "human", "--subject", "S", "--body", "B", "--json"]
        self.assertNotEqual(cli.main(send), 0)  # no project, task or reply-to
        self.assertNotEqual(cli.main(send + ["--project", "nope"]), 0)  # not a known slug
        self.assertEqual(cli.main(send + ["--project", "app"]), 0)
        self.assertEqual(cli.main(send + ["--project", "none"]), 0)
        self.assertEqual(cli.main(send + ["--reply-to", "1"]), 0)
        self.assertEqual(cli.main(["--root", str(self.tmp), "inbox", "send", "--to", "cos", "--subject", "S"]), 0)
        with db.Store(self.tmp / "state.db") as store:
            task = store.create_task("T", project="app", owner="engineer")
            via_task = store.post_inbox(recipient="human", sender="cos", subject="Via task", task_id=task["id"])
            items = {i["id"]: i for i in store.list_inbox(recipient="human")}
            threads = store.list_project_threads(["app"])
            evs = store.recent_events(limit=10, source="inbox", project="app")
        self.assertEqual([items[1]["project"], items[2]["project"], items[3]["project"]], ["app", None, "app"])
        self.assertEqual(via_task["project"], "app")
        self.assertEqual([[m["id"] for m in t] for t in threads], [[via_task["id"]], [1, 3]])
        self.assertGreaterEqual(len(evs), 3)

    def test_inbox_threads_follow_reply_to_and_render_in_thread_view(self) -> None:
        with db.Store(self.tmp / "state.db") as store:
            first = store.post_inbox(recipient="human", sender="cos", kind="decision", subject="Alias?", body="Keep the alias?")
            store.update_inbox_state(first["id"], "archived", resolution="yes")
            reply = store.post_inbox(
                recipient="cos", sender="human", kind="normal", subject="Reply to: Alias?",
                body=f"Human replied to inbox #{first['id']} (Alias?):\n\nYes, for one release.", reply_to=first["id"],
            )
            follow = store.post_inbox(
                recipient="human", sender="cos", kind="review", subject="Alias shipped", body="Done as asked.", reply_to=reply["id"],
            )
            other = store.post_inbox(recipient="human", sender="cos", subject="Unrelated", body="Separate topic.")
            self.assertEqual(reply["thread_id"], first["id"])
            self.assertEqual(follow["thread_id"], first["id"])
            self.assertIsNone(other["thread_id"])
            self.assertEqual([m["id"] for m in store.list_thread(follow["id"])], [first["id"], reply["id"], follow["id"]])
            self.assertEqual([m["id"] for m in store.list_thread(other["id"])], [other["id"]])
            with self.assertRaises(KeyError):
                store.post_inbox(recipient="human", sender="cos", subject="x", reply_to=9999)
        rendered = web.render_briefing_html(self.tmp)
        self.assertIn("Keep the alias?", rendered)
        self.assertIn("Yes, for one release.", rendered)
        self.assertNotIn("Human replied to inbox", rendered)

    def test_inbox_thread_column_is_added_to_existing_databases(self) -> None:
        import sqlite3

        old = self.tmp / "old.db"
        conn = sqlite3.connect(old)
        conn.execute(
            "CREATE TABLE inbox (id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT NOT NULL, sender TEXT NOT NULL, "
            "kind TEXT NOT NULL DEFAULT 'fyi', subject TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', task_id INTEGER, "
            "links_json TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'unread', resolution TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO inbox (recipient, sender, subject, created_at, updated_at) VALUES ('human','cos','Old','t','t')")
        conn.commit()
        conn.close()
        with db.Store(old) as store:
            self.assertIsNone(store.get_inbox_item(1)["thread_id"])
            new = store.post_inbox(recipient="human", sender="cos", subject="New", reply_to=1)
            self.assertEqual(new["thread_id"], 1)

    def test_activity_parser_detects_coordinator_and_parallel_workers(self) -> None:
        procs = [
            {"pid": 100, "ppid": 1, "etime": "00:12", "args": "python3 /opt/cos/bin/cos-wake --root /opt/cos"},
            {"pid": 200, "ppid": 1, "etime": "05:30", "args": "python3 -m coslib.cli --root /opt/cos dispatch engineer --task 6 --prompt fix"},
            {"pid": 201, "ppid": 200, "etime": "05:29", "args": "python3 /opt/cos/bin/worker-runner --stdin-json"},
            {"pid": 202, "ppid": 201, "etime": "01:10", "args": "bash -c eval 'pytest -q tests/'"},
            {"pid": 300, "ppid": 1, "etime": "02:00", "args": "python3 -m coslib.cli --root /opt/cos dispatch research --task 3 --prompt audit"},
        ]
        act = activity.parse_activity(procs, [])
        self.assertEqual(act["coordinator"]["state"], "working")
        self.assertEqual(len(act["workers"]), 2)
        self.assertEqual(act["running_count"], 3)
        self.assertEqual(act["workers"][0]["task_id"], 6)
        self.assertIn("pytest -q tests/", act["workers"][0]["activity"])

    def test_cos_wake_stateless_fallback_and_logging(self) -> None:
        cw = load_script_module("cos_wake", ROOT / "bin/cos-wake")
        res0 = cw.wake_once(self.tmp)
        self.assertTrue(res0["ok"])
        self.assertFalse(res0["woken"])

        with db.Store(self.tmp / "state.db") as store:
            msg = store.post_inbox(
                recipient="cos",
                sender="engineer",
                kind="fyi",
                subject="Completed API task",
                body="Opened PR #12",
            )
        fake_ok = self.tmp / "fake_cos_ok.py"
        fake_ok.write_text(
            "import json, sys\n"
            "req = json.loads(sys.stdin.read())\n"
            "assert req['stateless'] is True\n"
            "assert 'RECENT L2 EVENTS' in req['prompt']\n"
            "assert 'Completed API task' in req['prompt']\n"
            "print(json.dumps({'ok': True, 'reply': 'Updated projects/app.md'}))\n",
            encoding="utf-8",
        )
        res1 = cw.wake_once(self.tmp, runner_cmd=[sys.executable, str(fake_ok)])
        self.assertTrue(res1["ok"])
        self.assertTrue(res1["woken"])
        self.assertTrue(res1["stateless"])
        with db.Store(self.tmp / "state.db") as store:
            ev = store.get_event(res1["event_id"])
            assert ev is not None
            self.assertEqual(ev["source"], "cos_wake")

        # Fallback harness succeeds when preferred fails
        preferred_harnesses = cw.candidate_harnesses(org.OrgChart(self.tmp).get("cos"), policy.load_zone(self.tmp))
        with db.Store(self.tmp / "state.db") as store:
            msg_fb = store.post_inbox(recipient="cos", sender="engineer", kind="review", subject="PR #106")
        fake_fb = self.tmp / "fake_cos_fallback.py"
        fake_fb.write_text(
            "import json, sys\n"
            "req = json.loads(sys.stdin.read())\n"
            f"if req['harness'] == {preferred_harnesses[0]!r}:\n"
            "    print(json.dumps({'ok': False, 'error': 'not signed in'}))\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'ok': True, 'reply': 'Handled via ' + req['harness']}))\n",
            encoding="utf-8",
        )
        res_fb = cw.wake_once(self.tmp, runner_cmd=[sys.executable, str(fake_fb)])
        self.assertTrue(res_fb["ok"])
        self.assertEqual(res_fb["harness"], preferred_harnesses[1])
        self.assertEqual(res_fb["processed_ids"], [msg_fb["id"]])

    def test_l2_events_fts5_sql_and_backfill(self) -> None:
        with db.Store(self.tmp / "state.db") as store:
            t = store.create_task("Investigate prc_v2 migration", project="app", description="Check post-migration prices")
            store.update_task(t["id"], status="in_progress", notes="Found items_g2 table")
            m = store.post_inbox(
                recipient="human",
                sender="cos",
                kind="decision",
                subject="Switch to prc_v2?",
                body="Should we use prc_v2 for averages?",
                task_id=t["id"],
            )
            store.update_inbox_state(m["id"], "acked", resolution="Reply: yes, use prc_v2")
            r = store.start_run(
                task_id=t["id"],
                agent_id="engineer",
                cell="local",
                chat="task-1",
                harness="claude",
                model="opus",
                prompt="Verify items_g2 schema",
            )
            store.finish_run(
                r["id"],
                status="done",
                exit_code=0,
                summary="Confirmed prc_v2 in items_g2",
                raw_output="SELECT AVG(prc_v2)/100.0 FROM items_g2;",
            )

            desc = store.describe_events()
            self.assertGreaterEqual(desc["total_events"], 5)
            self.assertTrue(desc["fts5_enabled"])

            hits = store.search_events("prc_v2")
            self.assertGreaterEqual(len(hits), 3)
            self.assertIsInstance(store.search_events("PR #112 (prc_v2)"), list)

            read_res = store.read_event(hits[0]["id"], window=2)
            self.assertEqual(read_res["event"]["id"], hits[0]["id"])

            qres = store.query_sql_readonly("SELECT COUNT(*) AS n FROM events WHERE project = 'app'")
            self.assertGreaterEqual(qres["rows"][0]["n"], 5)
            with self.assertRaises(sqlite3.OperationalError):
                store.query_sql_readonly("DELETE FROM events")

            self.assertEqual(store.backfill_events(), {"tasks": 0, "inbox": 0, "runs": 0})
            store.conn.execute("DELETE FROM events")
            store.conn.commit()
            bf = store.backfill_events()
            self.assertEqual(bf, {"tasks": 1, "inbox": 2, "runs": 1})

        for argv in (
            ["--root", str(self.tmp), "digest"],
            ["--root", str(self.tmp), "mem", "describe"],
            ["--root", str(self.tmp), "mem", "search", "items_g2"],
            ["--root", str(self.tmp), "mem", "tail", "--limit", "5"],
            ["--root", str(self.tmp), "mem", "sql", "SELECT id, source FROM events LIMIT 3"],
            ["--root", str(self.tmp), "mem", "log", "--title", "Manual note", "--body", "Remember Lisbon timezone"],
        ):
            self.assertEqual(cli.main(argv), 0)

    def test_worker_runner_stateless_mode(self) -> None:
        wr = load_script_module("worker_runner", ROOT / "bin/worker-runner")
        fake_home = self.tmp / "fake_home"
        fake_home.mkdir()

        c_argv, _, c_sid = wr.build_claude_cmd(fake_home, "cos-inbox", "hi", "sonnet", stateless=True, effort="max")
        self.assertIn("--no-session-persistence", c_argv)
        self.assertEqual(c_argv[c_argv.index("--effort") + 1], "max")
        self.assertIsNone(c_sid)

        x_argv, _, x_sid = wr.build_codex_cmd(fake_home, "cos-inbox", "hi", None, stateless=True, effort="xhigh")
        self.assertNotIn("resume", x_argv)
        self.assertIn('model_reasoning_effort="xhigh"', x_argv)
        self.assertIsNone(x_sid)

        a_argv, _, a_sid = wr.build_antigravity_cmd(fake_home, "cos-inbox", "hi", None, stateless=True, effort="low")
        self.assertNotIn("--conversation", a_argv)
        self.assertEqual(a_argv[a_argv.index("--effort") + 1], "low")
        self.assertIsNone(a_sid)

    def test_multi_harness_interactive_chat_ingest(self) -> None:
        fake_home = self.tmp / "home"
        root_res = self.tmp.resolve()

        c_dir = fake_home / ".claude/projects" / str(root_res).replace("/", "-")
        c_dir.mkdir(parents=True)
        c_chat = c_dir / "sess-c1.jsonl"
        c_chat.write_text(
            json.dumps({"type": "user", "uuid": "u1", "sessionId": "sess-c1", "cwd": str(root_res), "timestamp": "2026-12-01T10:00:00Z", "message": {"role": "user", "content": "Let's rethink agent memory using SQLite FTS5."}}) + "\n"
            + json.dumps({"type": "assistant", "uuid": "a1", "sessionId": "sess-c1", "cwd": str(root_res), "timestamp": "2026-12-01T10:00:05Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "Append-only events + FTS5 beats lossy summaries."}]}}) + "\n",
            encoding="utf-8",
        )
        x_dir = fake_home / ".codex/sessions/2026/12/01"
        x_dir.mkdir(parents=True)
        (x_dir / "rollout-cos.jsonl").write_text(
            json.dumps({"type": "session_meta", "timestamp": "2026-12-01T11:00:00Z", "payload": {"id": "codex-1", "cwd": str(root_res)}}) + "\n"
            + json.dumps({"type": "response_item", "timestamp": "2026-12-01T11:00:02Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Check Tuesday's roadmap transcript."}]}}) + "\n"
            + json.dumps({"type": "response_item", "timestamp": "2026-12-01T11:00:08Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Found it in L2: release branch on Friday."}]}}) + "\n",
            encoding="utf-8",
        )
        a_dir = fake_home / ".gemini/antigravity-cli/brain/conv-agy-1/.system_generated/logs"
        a_dir.mkdir(parents=True)
        (a_dir / "transcript.jsonl").write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-01T12:00:00Z", "content": f"<USER_REQUEST>\nCheck status in {root_res}\n</USER_REQUEST>"}) + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": "2026-12-01T12:00:05Z", "content": "All builds are green."}) + "\n",
            encoding="utf-8",
        )

        res1 = ingest.ingest_all(root_res, home=fake_home)
        self.assertEqual(res1["added"], {"claude": 2, "codex": 2, "antigravity": 2})
        self.assertEqual(ingest.ingest_all(root_res, home=fake_home)["total_added"], 0)

        with db.Store(self.tmp / "state.db") as store:
            self.assertEqual(len(store.search_events("SQLite FTS5", source="chat_turn")), 1)
            self.assertEqual(len(store.search_events("release branch on Friday", source="chat_turn")), 1)
            self.assertEqual(len(store.search_events("All builds are green", source="chat_turn")), 1)

    def test_web_dashboard_and_upload_download_chip(self) -> None:
        up = self.tmp / "uploads"
        up.mkdir(parents=True, exist_ok=True)
        (up / "report.json").write_text('{"ok": true}\n', encoding="utf-8")
        (up / "evil.svg").write_text("<svg onload=alert(1)/>", encoding="utf-8")
        (up / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        with db.Store(self.tmp / "state.db") as store:
            store.post_inbox(
                recipient="human",
                sender="cos",
                kind="review",
                subject="File ready",
                body="Saved at `/uploads/report.json`",
            )
        srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(self.tmp))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"])

            conn = HTTPConnection("127.0.0.1", port)
            conn.request("GET", "/")
            page = conn.getresponse().read().decode("utf-8")
            self.assertIn('href="/uploads/report.json?download=1"', page)
            self.assertIn("↓ Download report.json", page)
            self.assertNotIn('href="javascript:', web._render_link_chip("javascript:alert(1)"))

            conn.request("GET", "/uploads/evil.svg")
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("Content-Security-Policy"), "sandbox")

            conn.request("GET", "/uploads/../AGENTS.md")
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 404)
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
