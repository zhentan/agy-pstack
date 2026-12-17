import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OVERLAY_ROOT = REPO_ROOT / "overlays" / "pstack"
POTETO_SWARM_SKILL = OVERLAY_ROOT / "skills" / "poteto-swarm" / "SKILL.md"
PLAYBOOKS_DIR = OVERLAY_ROOT / "skills" / "poteto-mode" / "playbooks"
WORKTREE_AUDIT = OVERLAY_ROOT / "skills" / "poteto-mode" / "scripts" / "worktree-audit.sh"

OVERLAID_PLAYBOOKS = [
    "autonomous-run.md",
    "autopilot-full.md",
    "autopilot-stack.md",
    "shipping.md",
    "pause-safely.md",
    "session-pickup.md",
]

FORBIDDEN_CURSOR_STRINGS = [
    "Cursor cloud agent",
    "/loop",
    "pstack-models.mdc",
    "control-ui",
    "control-cli",
    "cursor-team-kit",
    "~/.cursor/projects/",
    "claude-opus-5-5-xhigh-fast",
    "claude-fable-",
]


class TestSwarmOverlay(unittest.TestCase):
    def test_poteto_swarm_frontmatter_and_capabilities(self):
        raw = POTETO_SWARM_SKILL.read_text(encoding="utf-8")
        self.assertLess(len(raw.encode("utf-8")), 24000)
        fm_match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?", raw, re.DOTALL)
        self.assertIsNotNone(fm_match, "poteto-swarm/SKILL.md must have YAML frontmatter")
        fm = fm_match.group(1)
        self.assertIn("name: poteto-swarm", fm)
        self.assertNotIn("disable-model-invocation", fm)
        self.assertIn("description:", fm)

        for required in [
            "swarm",
            "Fan-Out",
            "Race",
            "Autonomous Run",
            "Autopilot-Stack",
            "Autopilot-Full",
            "swarm_pane",
            "swarm_monitor",
            "schedule",
            "/goal",
            "worker.md",
            "decisions.tsv",
            "show-me-your-work/scripts/log.sh",
            'swarm(action="model"',
            "/ketchup",
            "codex:<model>",
            "codex exec",
        ]:
            self.assertIn(required, raw, f"Missing required capability in poteto-swarm/SKILL.md: {required}")
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", raw)
        # Prevent hardcoded vendor example slugs in poteto-swarm/SKILL.md from leaking under zero-claude profiles
        self.assertNotIn("claude-opus-", raw)
        self.assertNotIn("claude-sonnet-", raw)

        for forbidden in FORBIDDEN_CURSOR_STRINGS:
            self.assertNotIn(forbidden, raw, f"Forbidden Cursor string in poteto-swarm/SKILL.md: {forbidden}")

    def test_overlaid_playbooks_free_of_cursor_isms(self):
        for name in OVERLAID_PLAYBOOKS:
            path = PLAYBOOKS_DIR / name
            self.assertTrue(path.is_file(), f"Missing overlaid playbook: {path}")
            raw = path.read_text(encoding="utf-8")
            self.assertLess(len(raw.encode("utf-8")), 24000)
            for forbidden in FORBIDDEN_CURSOR_STRINGS:
                self.assertNotIn(forbidden, raw, f"Forbidden Cursor string '{forbidden}' in {name}")

        pickup = (PLAYBOOKS_DIR / "session-pickup.md").read_text(encoding="utf-8")
        self.assertIn("ConversationService/ListConversations", pickup)
        self.assertIn("transcript.jsonl", pickup)

        autopilot = (PLAYBOOKS_DIR / "autopilot-full.md").read_text(encoding="utf-8")
        self.assertIn("git patch-id", autopilot)
        self.assertIn("never merges on its own verdict", autopilot.lower())

    def test_worktree_audit_conservative_without_ls_env(self):
        script_text = WORKTREE_AUDIT.read_text(encoding="utf-8")
        self.assertNotIn(".cursor/projects", script_text)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main_repo = root / "repo"
            wt_dir = root / "wt-merged"
            main_repo.mkdir()
            env = os.environ.copy()
            env.pop("ANTIGRAVITY_LS_ADDRESS", None)
            env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
            env.pop("ANTIGRAVITY_PROJECT_ID", None)
            env["GIT_AUTHOR_NAME"] = "Test"
            env["GIT_AUTHOR_EMAIL"] = "test@example.com"
            env["GIT_COMMITTER_NAME"] = "Test"
            env["GIT_COMMITTER_EMAIL"] = "test@example.com"

            subprocess.run(["git", "init", "-b", "main"], cwd=main_repo, env=env, check=True, capture_output=True)
            (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=main_repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, env=env, check=True, capture_output=True)
            subprocess.run(
                ["git", "worktree", "add", "-b", "done-branch", str(wt_dir), "main"],
                cwd=main_repo,
                env=env,
                check=True,
                capture_output=True,
            )

            proc = subprocess.run(
                ["bash", str(WORKTREE_AUDIT), "-b", "main", str(main_repo)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            data_lines = [
                line for line in proc.stdout.splitlines() if line and not line.startswith("#") and not line.startswith("SIZE\t")
            ]
            self.assertEqual(len(data_lines), 1, f"Expected 1 worktree row, got:\n{proc.stdout}")
            cols = data_lines[0].split("\t")
            self.assertEqual(len(cols), 9, f"Expected 9 TSV columns, got: {cols}")
            merged, dirty, last_chat, bucket = cols[2], cols[3], cols[6], cols[7]
            self.assertEqual(merged, "YES")
            self.assertEqual(dirty, "clean")
            self.assertEqual(last_chat, "unknown")
            self.assertEqual(bucket, "verify-recent-chat")

    def test_worktree_audit_help_flag(self):
        proc = subprocess.run(
            ["bash", str(WORKTREE_AUDIT), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Usage: worktree-audit.sh", proc.stdout)

    def test_worktree_audit_scans_child_conversations_and_escaped_json_delimiters(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main_repo = root / "repo"
            wt_dir = root / "wt-child-active"
            app_data = root / "app-data"
            main_repo.mkdir()

            env = os.environ.copy()
            env["GIT_AUTHOR_NAME"] = "Test"
            env["GIT_AUTHOR_EMAIL"] = "test@example.com"
            env["GIT_COMMITTER_NAME"] = "Test"
            env["GIT_COMMITTER_EMAIL"] = "test@example.com"
            subprocess.run(["git", "init", "-b", "main"], cwd=main_repo, env=env, check=True, capture_output=True)
            (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=main_repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, env=env, check=True, capture_output=True)
            subprocess.run(
                ["git", "worktree", "add", "-b", "child-active", str(wt_dir), "main"],
                cwd=main_repo,
                env=env,
                check=True,
                capture_output=True,
            )

            parent_id = "conv-parent-1"
            child_id = "conv-child-1"
            parent_t = app_data / "brain" / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
            child_t = app_data / "brain" / child_id / ".system_generated" / "logs" / "transcript.jsonl"
            parent_t.parent.mkdir(parents=True, exist_ok=True)
            child_t.parent.mkdir(parents=True, exist_ok=True)
            parent_t.write_text('{"text":"spawned worker"}\n', encoding="utf-8")
            child_t.write_text(
                json.dumps({"CommandLine": f'git -C "{wt_dir}" status'}) + "\n",
                encoding="utf-8",
            )

            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    if body.get("parentConversationId") == parent_id:
                        resp = {"conversations": [{"id": child_id}]}
                    elif "parentConversationId" in body:
                        resp = {"conversations": []}
                    else:
                        resp = {"conversations": [{"id": parent_id}]}
                    payload = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, format, *args):
                    return

            server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{port}"
                env["ANTIGRAVITY_CSRF_TOKEN"] = "test-token"
                env["ANTIGRAVITY_PROJECT_ID"] = "proj-1"
                env["ANTIGRAVITY_APP_DATA_DIR"] = str(app_data)

                proc = subprocess.run(
                    ["bash", str(WORKTREE_AUDIT), "-b", "main", str(main_repo)],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            data_lines = [
                line for line in proc.stdout.splitlines() if line and not line.startswith("#") and not line.startswith("SIZE\t")
            ]
            self.assertEqual(len(data_lines), 1, proc.stdout)
            cols = data_lines[0].split("\t")
            last_chat, bucket = cols[6], cols[7]
            self.assertRegex(last_chat, r"^\d{4}-\d{2}-\d{2}$", f"Expected dated LAST_CHAT from child transcript, got {last_chat}")
            self.assertEqual(bucket, "verify-recent-chat", f"Child-active worktree misclassified as {bucket}")

    def test_parallel_verifiers_require_isolated_workspaces_in_autopilot_and_shipping(self):
        for name in ("autopilot-full.md", "shipping.md"):
            raw = (PLAYBOOKS_DIR / name).read_text(encoding="utf-8")
            self.assertIn('workspace: "share"', raw, f"{name} must specify isolated share/branch workspace for parallel verifiers")
            self.assertIn('workspace: "branch"', raw, f"{name} must specify isolated share/branch workspace for parallel verifiers")


if __name__ == "__main__":
    unittest.main()
