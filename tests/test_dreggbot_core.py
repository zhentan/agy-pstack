"""Unit tests for the dr-eggbot core plugin and its build/install script."""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import io
import json
import re
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = REPO_ROOT / "plugins" / "dr-eggbot"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-dreggbot.py"

NATIVE_AGENT_TOOLS = {
    "read_file",
    "edit_file",
    "write_file",
    "run_command",
    "manage_task",
    "search_web",
    "ask_question",
    "update_steps",
    "update_focus",
    "send_message",
    "invoke_subagent",
    "schedule",
    "call_mcp_tool",
    "list_resources",
    "read_resource",
}
ALLOWED_MANIFEST_FIELDS = {
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
}
FORBIDDEN_SKILL_TOKENS = [
    "command(*)",
    "read_file(*)",
    "read_file(/)",
    "write_file(*)",
    "write_file(/)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "allow(*)",
    "--dangerously-skip-permissions",
    "--yolo",
    "commandExecutionPolicy: eager",
]


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_dreggbot", BUILD_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_dreggbot"] = module
    spec.loader.exec_module(module)
    return module


def split_frontmatter(text: str) -> tuple[dict, str]:
    """Parse the flat YAML subset used by agent and skill frontmatter."""
    match = re.match(r"\A---\n(.*?)\n---\n(.*)\Z", text, re.S)
    if not match:
        raise AssertionError("missing YAML frontmatter")
    meta: dict = {}
    current_list: str | None = None
    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        item = re.match(r"^\s+-\s+(.*)$", line)
        if item and current_list:
            meta[current_list].append(item.group(1).strip())
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise AssertionError(f"unparseable frontmatter line: {line!r}")
        key, value = key.strip(), value.strip()
        if value == "":
            meta[key] = []
            current_list = key
        else:
            meta[key] = value.strip("\"'")
            current_list = None
    return meta, match.group(2)


def resolved_agy() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "agy"
    return str(fallback) if fallback.exists() else None


class PluginManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((PLUGIN_ROOT / "plugin.json").read_text())

    def test_manifest_core_fields(self):
        m = self.manifest
        self.assertEqual(m["name"], "dr-eggbot")
        self.assertEqual(m["displayName"], "Dr. Eggbot")
        self.assertEqual(m["version"], "0.1.0")
        self.assertEqual(m["logo"], "assets/logo.svg")
        self.assertEqual(m["author"], {"name": "zhentan"})
        self.assertEqual(m["license"], "MIT")
        self.assertTrue(m["description"].strip())
        self.assertLessEqual(len(m["description"]), 200)
        self.assertIsInstance(m["keywords"], list)
        self.assertTrue(m["keywords"])

    def test_manifest_has_only_known_fields(self):
        self.assertEqual(set(self.manifest) - ALLOWED_MANIFEST_FIELDS, set())

    def test_exactly_three_concrete_suggested_prompts(self):
        prompts = self.manifest["suggestedPrompts"]
        self.assertEqual(len(prompts), 3)
        joined = " ".join(prompts).lower()
        self.assertIn("/eggbot", joined)
        self.assertIn("/transcript-healthcheck", joined)
        self.assertIn("/routine-healthcheck", joined)
        for prompt in prompts:
            self.assertGreater(len(prompt.split()), 4, prompt)

    def test_logo_is_square_svg_with_margin(self):
        svg = (PLUGIN_ROOT / "assets" / "logo.svg").read_text()
        self.assertIn('xmlns="http://www.w3.org/2000/svg"', svg)
        self.assertIn('viewBox="0 0 128 128"', svg)
        self.assertNotIn("<script", svg.lower())

    def test_readme_covers_commands_and_philosophy(self):
        readme = (PLUGIN_ROOT / "README.md").read_text()
        for needle in (
            "/eggbot",
            "/transcript-healthcheck",
            "/routine-healthcheck",
            "/poteto-swarm",
            "One job",
            "Anti-jobs",
            "One voice",
            "Minimal tools",
        ):
            self.assertIn(needle, readme)

    def test_readme_points_pstack_install_to_antigravity_port(self):
        readme = (PLUGIN_ROOT / "README.md").read_text()
        self.assertIn("https://github.com/zhentan/agy-pstack", readme)
        self.assertNotIn("(https://github.com/cursor/plugins/tree/main/pstack)", readme)


class AgentTests(unittest.TestCase):
    def setUp(self):
        text = (PLUGIN_ROOT / "agents" / "dr-eggbot.md").read_text()
        self.meta, self.body = split_frontmatter(text)

    def test_frontmatter_flags(self):
        m = self.meta
        self.assertEqual(m["name"], "dr-eggbot")
        self.assertTrue(m["description"])
        self.assertEqual(m["model"], "inherit")
        self.assertEqual(m["mainAgent"], "true")
        self.assertEqual(m["subagent"], "true")
        self.assertEqual(m["commandExecutionPolicy"], "sandbox")
        self.assertEqual(m["inheritMcp"], "true")
        self.assertEqual(m["inheritCustomizations"], "true")

    def test_tools_are_explicit_native_names(self):
        tools = self.meta["tools"]
        self.assertEqual(
            set(tools),
            {
                "read_file",
                "edit_file",
                "write_file",
                "run_command",
                "search_web",
                "ask_question",
                "update_steps",
                "send_message",
            },
        )
        self.assertEqual(len(tools), len(set(tools)))
        self.assertLessEqual(set(tools), NATIVE_AGENT_TOOLS)

    def test_prompt_references_bundled_skills_and_laws(self):
        for needle in (
            "eggbot",
            "transcript-healthcheck",
            "routine-healthcheck",
            "One job",
            "Anti-jobs",
            "Minimal tools",
        ):
            self.assertIn(needle, self.body)


class EggbotSkillTests(unittest.TestCase):
    def setUp(self):
        self.path = PLUGIN_ROOT / "skills" / "eggbot" / "SKILL.md"
        self.text = self.path.read_text()
        self.meta, self.body = split_frontmatter(self.text)

    def test_frontmatter_is_model_invocable_with_negative_trigger(self):
        self.assertEqual(self.meta["name"], "eggbot")
        self.assertNotIn("disable-model-invocation", self.meta)
        desc = self.meta["description"]
        self.assertIn("Don't use for one-off coding tasks", desc)
        self.assertIn("/eggbot", desc)

    def test_size_budget(self):
        self.assertLess(self.path.stat().st_size, 24000)

    def test_five_stages_in_order(self):
        headings = [
            "Stage 1: Clarify the end goal",
            "Stage 2: Brain-dump, restate, critique",
            "Stage 3: Edge-case interview",
            "Stage 4: Enforce the five laws",
            "Stage 5: Generate the artifacts",
        ]
        positions = [self.body.find(h) for h in headings]
        self.assertNotIn(-1, positions, positions)
        self.assertEqual(positions, sorted(positions))

    def test_five_laws_present(self):
        for law in (
            "One Job",
            "Explicit Anti-Jobs",
            "One Distinct Voice",
            "Minimal Tool Allowlist",
            "Feedback & Consistent IDs",
        ):
            self.assertIn(law, self.body)

    def test_agent_template_sections(self):
        for needle in (
            "~/.gemini/config/agents/<bot-slug>.md",
            "mainAgent: true",
            "subagent: false",
            "model: inherit",
            "commandExecutionPolicy:",
            "## Job",
            "## Anti-Jobs",
            "## Decision Rules",
            "## Verification & Feedback",
        ):
            self.assertIn(needle, self.body)

    def test_sidecar_guidance(self):
        for needle in (
            "~/.gemini/config/sidecars/<bot-slug>/sidecar.json",
            "CRON_TZ=",
            "--reuse-conversation",
            "sidecar://dashboard",
            "/poteto-swarm",
            "config.json",
        ):
            self.assertIn(needle, self.body)

    def test_sidecar_json_examples_match_schema(self):
        blocks = re.findall(r"```json\n(.*?)```", self.body, re.S)
        sidecars = [json.loads(b) for b in blocks]
        sidecars = [s for s in sidecars if s.get("builtin") == "schedule"]
        self.assertTrue(sidecars, "expected at least one schedule sidecar example")
        for sc in sidecars:
            for key in sc:
                self.assertRegex(key, r"^[a-z_]+$")
            self.assertEqual(sc["restart_policy"], "always")
            self.assertTrue(sc["display_name"])
            self.assertTrue(sc["description"])
            args = sc["args"]
            self.assertTrue(args[0].startswith("CRON_TZ="))
            self.assertIn("agentapi", args)
            self.assertEqual(args[args.index("agentapi") + 1], "new-conversation")
            self.assertEqual(args[-2], "--")
            perms = sc["agent_permissions"]
            for uri in perms.get("workspace_uris", []):
                self.assertTrue(uri.startswith("file:///"))
                self.assertNotEqual(uri, "file:///")
            self.assertTrue(perms["access_grants"])
            for grant in perms["access_grants"]:
                self.assertNotIn("*", grant)
                self.assertNotRegex(grant, r"\(/\)$")

    def test_inbox_example_grants_are_file_scoped(self):
        blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", self.body, re.S)]
        example = next(b for b in blocks if b.get("display_name") == "Inbox Triage")
        perms = example["agent_permissions"]
        self.assertNotIn("workspace_uris", perms)
        self.assertEqual(
            set(perms["access_grants"]),
            {
                "read_file(/home/alice/notes/inbox-rules.md)",
                "read_file(/home/alice/.gemini/config/agents/inbox-triage.md)",
                "command(/home/alice/.gemini/config/sidecars/inbox-triage/log.sh)",
                "mcp(gmail/list_messages)",
            },
        )
        self.assertIn("only the mail tool you actually verified in Stage 2", self.body)

    def test_checks_config_json_for_orphaned_routine_ids(self):
        stage5 = self.stage5()
        self.assertNotIn("grep -n", stage5)
        self.assertIn("orphaned", stage5)
        self.assertIn("read-only", stage5)
        blocks = [b for b in re.findall(r"```bash\n(.*?)```", stage5, re.S) if "config.json" in b and "orphaned" in b]
        self.assertEqual(len(blocks), 1)
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home}

            def check(slug: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    ["bash", "-c", blocks[0].replace("<bot-slug>", slug)], env=env, capture_output=True, text=True
                )

            missing = check("my-bot")
            self.assertEqual((missing.returncode, missing.stdout.strip()), (0, "unused"), missing.stderr)
            config = Path(home) / ".gemini" / "config" / "config.json"
            config.parent.mkdir(parents=True)
            config.write_text(
                '{"apiToken":"sk-supersecret12345","sidecars":{"my\\u002dbot":{"enabled":true}},"note":"my-bot"}'
            )
            found = check("my-bot")
            self.assertEqual((found.returncode, found.stdout.strip()), (0, "orphaned"), found.stderr)
            other = check("other-bot")
            self.assertEqual((other.returncode, other.stdout.strip()), (0, "unused"), other.stderr)
            for proc in (found, other):
                self.assertNotIn("sk-supersecret12345", proc.stdout + proc.stderr)

    def test_no_wildcards_or_unsafe_flags(self):
        for token in FORBIDDEN_SKILL_TOKENS:
            self.assertNotIn(token, self.text, token)

    def stage5(self) -> str:
        return self.body[self.body.index("Stage 5: Generate the artifacts"):]

    def test_refuses_to_overwrite_existing_bots_or_write_through_symlinks(self):
        stage5 = self.stage5()
        self.assertIn('[ -e "$p" ] || [ -L "$p" ]', stage5)
        self.assertIn("Never write through a symlink", stage5)
        self.assertIn("unused `<bot-slug>`", stage5)
        for path in (
            "~/.gemini/config/agents/<bot-slug>.md",
            "~/.gemini/config/sidecars/<bot-slug>/log.sh",
            "~/.gemini/config/sidecars/<bot-slug>/sidecar.json",
        ):
            self.assertIn(path, stage5)

    def test_states_the_real_scheduled_run_permission_boundary(self):
        stage5 = self.stage5()
        self.assertIn("does not activate", stage5)
        self.assertIn("inherits your global permissions and presets", stage5)
        self.assertIn("only the delegated step", stage5)
        self.assertNotIn("enforced permission boundary", stage5)
        self.assertIn("invoke_subagent", stage5)
        self.assertIn("subagent: true", stage5)
        self.assertIn("first real scheduled run", stage5)
        self.assertNotIn("to lock in verified permissions", stage5)

    def test_healthcheck_promise_is_accurate(self):
        self.assertIn("`/routine-healthcheck` reads Antigravity's sidecar `logs/` and `events/`", self.body)
        self.assertIn("`/transcript-healthcheck` reads Antigravity conversation transcripts", self.body)
        self.assertIn("private local audit log", self.body)

    def write_logger(self, tmp: str) -> Path:
        blocks = [b for b in re.findall(r"```bash\n(.*?)```", self.body, re.S) if "runs.jsonl" in b]
        self.assertEqual(len(blocks), 1)
        script_text = blocks[0].replace("<bot-slug>", "test-bot")
        for needle in ("umask 077", "O_DIRECTORY", "dir_fd=", "os.fchmod(state_fd, 0o700)", "json.dumps", "O_NOFOLLOW", "os.fchmod(fd, 0o600)"):
            self.assertIn(needle, script_text)
        self.assertNotIn(">>", script_text)
        script = Path(tmp) / "log.sh"
        script.write_text(script_text)
        script.chmod(0o755)
        return script

    def test_logger_script_writes_safe_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = self.write_logger(tmp)
            env = {**os.environ, "XDG_STATE_HOME": tmp}
            hostile = 'he said "hi"\n{"injected": true}\\'
            ok = subprocess.run([str(script), "test-bot-1", 'ok"x', "3", hostile], env=env, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            for bad_count in ("-1", "3; rm -rf /", "1.5", ""):
                bad = subprocess.run([str(script), "test-bot-2", "ok", bad_count], env=env, capture_output=True, text=True)
                self.assertNotEqual(bad.returncode, 0, bad_count)
            log = Path(tmp) / "eggbots" / "test-bot" / "runs.jsonl"
            lines = log.read_text().splitlines()
            self.assertEqual(len(lines), 1)
            record = json.loads(lines[0])
            self.assertEqual(record["run_id"], "test-bot-1")
            self.assertEqual(record["result"], 'ok"x')
            self.assertEqual(record["items"], 3)
            self.assertEqual(record["note"], hostile)
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(log.parent.stat().st_mode), 0o700)

    def test_logger_tightens_existing_state_and_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = self.write_logger(tmp)
            env = {**os.environ, "XDG_STATE_HOME": tmp}
            state = Path(tmp) / "eggbots" / "test-bot"
            state.mkdir(parents=True)
            state.chmod(0o755)
            log = state / "runs.jsonl"
            log.write_text("")
            log.chmod(0o644)
            run = subprocess.run([str(script), "r1", "ok", "0"], env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)

            target = Path(tmp) / "victim.txt"
            target.write_text("untouched")
            target.chmod(0o644)
            log.unlink()
            log.symlink_to(target)
            run = subprocess.run([str(script), "r2", "ok", "1"], env=env, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(target.read_text(), "untouched")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    def test_logger_refuses_symlinked_state_dirs(self):
        for linked in ("eggbots", "eggbots/test-bot"):
            with self.subTest(linked=linked), tempfile.TemporaryDirectory() as tmp:
                script = self.write_logger(tmp)
                env = {**os.environ, "XDG_STATE_HOME": tmp}
                elsewhere = Path(tmp) / "elsewhere"
                elsewhere.mkdir()
                elsewhere.chmod(0o755)
                (elsewhere / "keep.txt").write_text("untouched")
                link = Path(tmp) / linked
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(elsewhere)
                run = subprocess.run([str(script), "r1", "ok", "0"], env=env, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(sorted(p.name for p in elsewhere.iterdir()), ["keep.txt"])
                self.assertEqual((elsewhere / "keep.txt").read_text(), "untouched")
                self.assertEqual(stat.S_IMODE(elsewhere.stat().st_mode), 0o755)

    def test_pstack_link_points_to_antigravity_port(self):
        self.assertIn("https://github.com/zhentan/agy-pstack", self.body)
        self.assertNotIn("github.com/cursor/plugins", self.body)


class BuildScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_build_module()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.source = self.tmp / "src" / "dr-eggbot"
        self.make_source(self.source)
        self.dist = self.tmp / "dist" / "dr-eggbot"
        self.install = self.tmp / "config" / "plugins" / "dr-eggbot"

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def make_source(root: Path) -> None:
        (root / "skills" / "eggbot").mkdir(parents=True)
        (root / "skills" / "probe" / "scripts").mkdir(parents=True)
        (root / "plugin.json").write_text(json.dumps({"name": "dr-eggbot", "version": "0.1.0"}))
        (root / "skills" / "eggbot" / "SKILL.md").write_text("---\nname: eggbot\ndescription: x\n---\n")
        sh = root / "skills" / "probe" / "scripts" / "run.sh"
        py = root / "skills" / "probe" / "scripts" / "scan.py"
        sh.write_text("#!/bin/sh\necho ok\n")
        py.write_text("print('ok')\n")
        sh.chmod(0o644)
        py.chmod(0o600)
        (root / "skills" / "probe" / "__pycache__").mkdir()
        (root / "skills" / "probe" / "__pycache__" / "x.pyc").write_bytes(b"\0")

    def make_owned_install(self, version: str = "0.0.1") -> None:
        self.install.mkdir(parents=True)
        (self.install / "plugin.json").write_text(json.dumps({"name": "dr-eggbot", "version": version}))

    def installed_version(self, root: Path | None = None) -> str:
        return json.loads(((root or self.install) / "plugin.json").read_text())["version"]

    def staging_leftovers(self) -> list[Path]:
        return [p for p in self.install.parent.parent.iterdir() if p.name.startswith(".dr-eggbot-staging-")]

    def failing_replace(self, fail_on: dict):
        real_replace = os.replace
        calls = {"n": 0}

        def fake(src, dst):
            calls["n"] += 1
            exc = fail_on.get(calls["n"])
            if exc is not None:
                raise exc
            return real_replace(src, dst)

        return mock.patch.object(self.mod.os, "replace", side_effect=fake)

    @staticmethod
    def snapshot(root: Path) -> dict:
        return {
            p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
            for p in sorted(root.rglob("*"))
        }

    def test_script_is_owner_executable_and_not_world_writable(self):
        mode = stat.S_IMODE(BUILD_SCRIPT.stat().st_mode)
        self.assertTrue(mode & 0o100, oct(mode))
        self.assertFalse(mode & 0o002, oct(mode))

    def test_resolve_agy_bin_falls_back_to_local_bin(self):
        resolved = self.mod.resolve_agy_bin()
        self.assertTrue(resolved == shutil.which("agy") or resolved.endswith("/.local/bin/agy"))

    def test_build_copies_sets_modes_and_is_idempotent(self):
        report = self.mod.build_dreggbot(self.source, self.dist, validate=False)
        self.assertEqual(report.dist_root, self.dist)
        self.assertEqual(report.version, "0.1.0")
        self.assertIn("eggbot", report.skills)
        for rel in ("skills/probe/scripts/run.sh", "skills/probe/scripts/scan.py"):
            self.assertEqual(stat.S_IMODE((self.dist / rel).stat().st_mode), 0o755, rel)
        self.assertFalse((self.dist / "skills" / "probe" / "__pycache__").exists())
        (self.dist / "stale.txt").write_text("ghost")
        before = sorted(p.relative_to(self.dist) for p in self.dist.rglob("*") if p.name != "stale.txt")
        self.mod.build_dreggbot(self.source, self.dist, validate=False)
        after = sorted(p.relative_to(self.dist) for p in self.dist.rglob("*"))
        self.assertEqual(before, after)
        self.assertFalse((self.dist / "stale.txt").exists())

    def test_build_rejects_out_equal_to_source(self):
        with self.assertRaises(ValueError):
            self.mod.build_dreggbot(self.source, self.source, validate=False)

    def test_install_removes_ghost_files_and_is_idempotent(self):
        self.make_owned_install()
        ghost = self.install / "skills" / "ghost-skill" / "SKILL.md"
        ghost.parent.mkdir(parents=True)
        ghost.write_text("stale")
        self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertFalse(ghost.parent.exists())
        self.assertTrue((self.install / "skills" / "eggbot" / "SKILL.md").exists())
        self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertTrue((self.install / "plugin.json").exists())
        self.assertEqual(sorted(p.name for p in self.install.parent.iterdir()), ["dr-eggbot"])
        leftovers = [p for p in self.install.parent.parent.iterdir() if p.name.startswith(".dr-eggbot-staging-")]
        self.assertEqual(leftovers, [])

    def test_wrong_plugin_source_is_rejected_even_without_validation(self):
        self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        dist_before, install_before = self.snapshot(self.dist), self.snapshot(self.install)
        other = self.tmp / "other" / "not-eggbot"
        self.make_source(other)
        for manifest in ({"name": "not-eggbot"}, ["dr-eggbot"], {}):
            (other / "plugin.json").write_text(json.dumps(manifest))
            with self.subTest(manifest=manifest):
                with self.assertRaises(ValueError):
                    self.mod.build_dreggbot(other, self.dist, install_dir=self.install, validate=False)
                with self.assertRaises(ValueError):
                    self.mod.install_plugin(other, self.install, validate=False)
        self.assertEqual(self.snapshot(self.dist), dist_before)
        self.assertEqual(self.snapshot(self.install), install_before)

    def test_first_rename_failure_leaves_target_and_cleans_staging(self):
        self.make_owned_install()
        with self.failing_replace({1: OSError("busy")}):
            with self.assertRaises(OSError):
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(self.installed_version(), "0.0.1")
        self.assertEqual(self.staging_leftovers(), [])

    def test_competing_writer_during_rename_gap_preserves_previous(self):
        self.make_owned_install()
        real_replace = os.replace
        calls = {"n": 0}

        def fake(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                Path(dst).mkdir()
                (Path(dst) / "competitor.txt").write_text("theirs")
                raise OSError("target appeared")
            return real_replace(src, dst)

        with mock.patch.object(self.mod.os, "replace", side_effect=fake):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual((self.install / "competitor.txt").read_text(), "theirs")
        leftovers = self.staging_leftovers()
        self.assertEqual(len(leftovers), 1)
        previous = leftovers[0] / "previous"
        self.assertEqual(self.installed_version(previous), "0.0.1")
        self.assertIn(str(previous), str(ctx.exception))
        self.assertIn(str(self.install), str(ctx.exception))

    def test_swap_takes_exclusive_lock_and_rechecks_ownership(self):
        self.make_owned_install()
        real_check = self.mod._check_owned_destination
        seen = []

        def spy(target):
            lock = self.install.parent.parent / ".dr-eggbot-swap.lock"
            if lock.exists():
                fd = os.open(lock, os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    seen.append("unlocked")
                except BlockingIOError:
                    seen.append("locked")
                finally:
                    os.close(fd)
            else:
                seen.append("no-lock")
            return real_check(target)

        with mock.patch.object(self.mod, "_check_owned_destination", side_effect=spy):
            self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(seen[-1], "locked")
        self.assertEqual(self.installed_version(), "0.1.0")

    def test_uncooperative_writer_before_first_rename_is_restored_not_deleted(self):
        self.make_owned_install()
        real_replace = os.replace
        calls = {"n": 0}

        def fake(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                shutil.rmtree(self.install)
                self.install.mkdir()
                (self.install / "foreign.txt").write_text("not ours")
            return real_replace(src, dst)

        with mock.patch.object(self.mod.os, "replace", side_effect=fake):
            with self.assertRaises(ValueError):
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(sorted(p.name for p in self.install.iterdir()), ["foreign.txt"])
        self.assertEqual((self.install / "foreign.txt").read_text(), "not ours")
        self.assertEqual(self.staging_leftovers(), [])

    def test_uncooperative_writer_with_competing_target_preserves_foreign_previous(self):
        self.make_owned_install()
        real_replace = os.replace
        calls = {"n": 0}

        def fake(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                shutil.rmtree(self.install)
                self.install.mkdir()
                (self.install / "foreign.txt").write_text("not ours")
                real_replace(src, dst)
                self.install.mkdir()
                (self.install / "second.txt").write_text("also not ours")
                return None
            return real_replace(src, dst)

        with mock.patch.object(self.mod.os, "replace", side_effect=fake):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(sorted(p.name for p in self.install.iterdir()), ["second.txt"])
        leftovers = self.staging_leftovers()
        self.assertEqual(len(leftovers), 1)
        previous = leftovers[0] / "previous"
        self.assertEqual((previous / "foreign.txt").read_text(), "not ours")
        self.assertIn(str(previous), str(ctx.exception))

    def test_rollback_regular_file_never_overwrites_competing_file(self):
        self.make_owned_install()
        real_replace = os.replace
        real_lexists = os.path.lexists
        calls = {"replace": 0, "checked_gap": False}

        def fake_replace(src, dst):
            calls["replace"] += 1
            if calls["replace"] == 1:
                shutil.rmtree(self.install)
                self.install.write_text("displaced foreign file")
            return real_replace(src, dst)

        def fake_lexists(path):
            exists = real_lexists(path)
            if not exists and Path(path) == self.install and calls["replace"] >= 1 and not calls["checked_gap"]:
                calls["checked_gap"] = True
                # Competing writer drops a file AFTER the existence check and BEFORE rollback.
                self.install.write_text("competing file")
            return exists

        with mock.patch.object(self.mod.os, "replace", side_effect=fake_replace), mock.patch.object(
            self.mod.os.path, "lexists", side_effect=fake_lexists
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertTrue(self.install.is_file())
        self.assertEqual(self.install.read_text(), "competing file")
        leftovers = self.staging_leftovers()
        self.assertEqual(len(leftovers), 1)
        previous = leftovers[0] / "previous"
        self.assertTrue(previous.is_file())
        self.assertEqual(previous.read_text(), "displaced foreign file")
        self.assertIn(str(previous), str(ctx.exception))

    def test_rollback_directory_never_overwrites_competing_empty_dir(self):
        self.make_owned_install()
        real_replace = os.replace
        real_lexists = os.path.lexists
        calls = {"replace": 0, "checked_gap": False}

        def fake_replace(src, dst):
            calls["replace"] += 1
            if calls["replace"] == 2:
                raise OSError("disk full")
            return real_replace(src, dst)

        def fake_lexists(path):
            exists = real_lexists(path)
            if not exists and Path(path) == self.install and calls["replace"] >= 2 and not calls["checked_gap"]:
                calls["checked_gap"] = True
                # Competing writer creates an empty directory AFTER lexists() and BEFORE rollback.
                self.install.mkdir()
            return exists

        with mock.patch.object(self.mod.os, "replace", side_effect=fake_replace), mock.patch.object(
            self.mod.os.path, "lexists", side_effect=fake_lexists
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertTrue(self.install.is_dir())
        self.assertEqual(list(self.install.iterdir()), [])
        leftovers = self.staging_leftovers()
        self.assertEqual(len(leftovers), 1)
        previous = leftovers[0] / "previous"
        self.assertEqual(self.installed_version(previous), "0.0.1")
        self.assertIn(str(previous), str(ctx.exception))

    def test_copier_never_uses_pathname_copytree(self):
        with mock.patch.object(self.mod.shutil, "copytree", side_effect=AssertionError("pathname copytree used")):
            self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertTrue((self.install / "skills" / "probe" / "scripts" / "run.sh").is_file())
        self.assertFalse((self.install / "skills" / "probe" / "__pycache__").exists())

    def test_copier_rejects_symlink_swapped_in_after_lstat(self):
        external = self.tmp / "external-secret.txt"
        external.write_text("external secret")
        link = self.source / "skills" / "probe" / "scripts" / "evil.sh"
        link.symlink_to(external)
        real_stat = os.stat
        regular = real_stat(self.source / "plugin.json")

        def stale_stat(path, *args, **kwargs):
            if path == "evil.sh" and kwargs.get("dir_fd") is not None:
                return regular
            return real_stat(path, *args, **kwargs)

        dst = self.tmp / "copy"
        with mock.patch.object(self.mod.os, "stat", side_effect=stale_stat):
            with self.assertRaises(ValueError):
                self.mod._copy_tree_nofollow(self.source, dst)
        copied = dst / "skills" / "probe" / "scripts" / "evil.sh"
        self.assertFalse(copied.exists() and copied.read_bytes() == b"external secret")

    def test_install_rejects_wrong_manifest_in_staging_before_any_rename(self):
        self.make_owned_install()
        real_copy = self.mod._copy_tree_nofollow

        def mutating_copy(src, dst):
            real_copy(src, dst)
            (Path(dst) / "plugin.json").write_text(json.dumps({"name": "impostor"}))

        replace_spy = mock.MagicMock(side_effect=os.replace)
        with mock.patch.object(self.mod, "_copy_tree_nofollow", side_effect=mutating_copy), mock.patch.object(
            self.mod.os, "replace", replace_spy
        ):
            with self.assertRaises(ValueError):
                self.mod.install_plugin(self.source, self.install, validate=False)
        replace_spy.assert_not_called()
        self.assertEqual(self.installed_version(), "0.0.1")
        self.assertEqual(self.staging_leftovers(), [])

    def test_destination_replaced_after_precheck_is_rechecked_under_lock(self):
        self.make_owned_install()
        real_validate = self.mod.validate_plugin

        def swap_in_foreign(staged, agy_bin=None):
            shutil.rmtree(self.install)
            self.install.mkdir()
            (self.install / "important.txt").write_text("keep me")

        with mock.patch.object(self.mod, "validate_plugin", side_effect=swap_in_foreign):
            with self.assertRaises(ValueError):
                self.mod.install_plugin(self.source, self.install, validate=True)
        self.assertEqual((self.install / "important.txt").read_text(), "keep me")
        self.assertEqual(self.staging_leftovers(), [])
        self.assertIs(self.mod.validate_plugin, real_validate)

    def test_symlink_appearing_in_staging_is_rejected_before_chmod(self):
        external = self.tmp / "external-secret.sh"
        external.write_text("secret")
        external.chmod(0o600)
        real_copy = self.mod._copy_tree_nofollow

        def racing_copy(src, dst):
            real_copy(src, dst)
            (Path(dst) / "skills" / "probe" / "scripts" / "evil.sh").symlink_to(external)

        with mock.patch.object(self.mod, "_copy_tree_nofollow", side_effect=racing_copy):
            with self.assertRaises(ValueError):
                self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertEqual(stat.S_IMODE(external.stat().st_mode), 0o600)
        self.assertFalse(self.dist.exists())
        self.assertFalse(self.install.exists())
        self.assertEqual([p for p in self.dist.parent.iterdir() if p.name.startswith(".dr-eggbot-staging-")], [])

    def test_validation_failure_preserves_existing_install_and_dist(self):
        self.mod.build_dreggbot(self.source, self.dist, validate=False)
        (self.dist / "marker.txt").write_text("previous build")
        dist_before = self.snapshot(self.dist)
        self.make_owned_install()
        marker = self.install / "plugin.json"
        with self.assertRaises(RuntimeError):
            self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=True, agy_bin="/bin/false")
        self.assertEqual(self.snapshot(self.dist), dist_before)
        self.assertEqual(json.loads(marker.read_text())["version"], "0.0.1")
        self.assertFalse((self.install / "skills").exists())
        self.assertEqual(sorted(p.name for p in self.install.parent.iterdir()), ["dr-eggbot"])
        leftovers = [p for p in self.install.parent.parent.iterdir() if p.name.startswith(".dr-eggbot-staging-")]
        self.assertEqual(leftovers, [])

    def test_validation_failure_without_existing_install_leaves_nothing(self):
        with self.assertRaises(RuntimeError):
            self.mod.install_plugin(self.source, self.install, validate=True, agy_bin="/bin/false")
        self.assertFalse(self.install.exists())

    def test_out_equal_to_install_dir_is_rejected_without_deleting_install(self):
        self.make_owned_install()
        before = self.snapshot(self.install)
        with self.assertRaises(ValueError):
            self.mod.build_dreggbot(self.source, self.install, install_dir=self.install, validate=False)
        self.assertEqual(self.snapshot(self.install), before)

    def test_overlapping_paths_are_rejected(self):
        cases = [
            (self.dist, self.dist / "nested"),
            (self.install / "nested", self.install),
            (self.dist, self.source / "installed"),
            (self.dist, self.source.parent),
        ]
        for dist_root, install_dir in cases:
            with self.subTest(dist_root=dist_root, install_dir=install_dir):
                with self.assertRaises(ValueError):
                    self.mod.build_dreggbot(self.source, dist_root, install_dir=install_dir, validate=False)
        self.assertFalse(self.dist.exists())
        self.assertFalse(self.install.exists())

    def test_unrelated_existing_out_is_rejected_untouched(self):
        self.dist.mkdir(parents=True)
        (self.dist / "important.txt").write_text("keep me")
        with self.assertRaises(ValueError):
            self.mod.build_dreggbot(self.source, self.dist, validate=False)
        self.assertEqual((self.dist / "important.txt").read_text(), "keep me")

    def test_unrelated_existing_install_dir_is_rejected_untouched(self):
        self.install.mkdir(parents=True)
        (self.install / "plugin.json").write_text(json.dumps({"name": "someone-else"}))
        (self.install / "important.txt").write_text("keep me")
        before = self.snapshot(self.install)
        with self.assertRaises(ValueError):
            self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertEqual(self.snapshot(self.install), before)
        self.assertFalse(self.dist.exists())

    def test_symlinked_install_dir_is_rejected(self):
        real = self.tmp / "elsewhere"
        real.mkdir()
        (real / "plugin.json").write_text(json.dumps({"name": "dr-eggbot"}))
        self.install.parent.mkdir(parents=True)
        self.install.symlink_to(real)
        with self.assertRaises(ValueError):
            self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertTrue(self.install.is_symlink())
        self.assertEqual(sorted(p.name for p in real.iterdir()), ["plugin.json"])

    def test_empty_existing_dirs_are_accepted(self):
        self.dist.mkdir(parents=True)
        self.install.mkdir(parents=True)
        self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        self.assertEqual(self.installed_version(), "0.1.0")
        self.assertEqual(self.installed_version(self.dist), "0.1.0")

    def test_symlinks_in_source_are_rejected(self):
        scripts = self.source / "skills" / "probe" / "scripts"
        for name, target in (("escape", "/etc/passwd"), ("broken", str(self.tmp / "missing"))):
            link = scripts / name
            link.symlink_to(target)
            with self.subTest(link=name):
                with self.assertRaises(ValueError):
                    self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
                self.assertFalse(self.dist.exists())
                self.assertFalse(self.install.exists())
            link.unlink()

    def test_built_and_installed_modes_are_normalized(self):
        for path in [self.source, *self.source.rglob("*")]:
            path.chmod(0o775 if path.is_dir() else 0o664)
        self.mod.build_dreggbot(self.source, self.dist, install_dir=self.install, validate=False)
        scripts = {"skills/probe/scripts/run.sh", "skills/probe/scripts/scan.py"}
        for root in (self.dist, self.install):
            for path in [root, *root.rglob("*")]:
                rel = path.relative_to(root).as_posix()
                mode = stat.S_IMODE(path.stat().st_mode)
                expected = 0o755 if path.is_dir() or rel in scripts else 0o644
                self.assertEqual(mode, expected, f"{root.name}:{rel} {oct(mode)}")

    def test_interrupt_after_first_rename_restores_previous_install(self):
        self.make_owned_install()
        with self.failing_replace({2: KeyboardInterrupt()}):
            with self.assertRaises(KeyboardInterrupt):
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(self.installed_version(), "0.0.1")
        self.assertEqual(self.staging_leftovers(), [])

    def test_second_rename_failure_restores_previous_install(self):
        self.make_owned_install()
        with self.failing_replace({2: OSError("disk full")}):
            with self.assertRaises(OSError):
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertEqual(self.installed_version(), "0.0.1")
        self.assertEqual(self.staging_leftovers(), [])

    def test_failed_rollback_keeps_previous_and_reports_recovery_path(self):
        self.make_owned_install()
        with self.failing_replace({2: OSError("disk full")}), mock.patch.object(
            self.mod, "_rename_noreplace", side_effect=OSError("still full")
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.install_plugin(self.source, self.install, validate=False)
        self.assertFalse(self.install.exists())
        leftovers = self.staging_leftovers()
        self.assertEqual(len(leftovers), 1)
        previous = leftovers[0] / "previous"
        self.assertEqual(self.installed_version(previous), "0.0.1")
        self.assertIn(str(previous), str(ctx.exception))
        self.assertIn(str(self.install), str(ctx.exception))

    def test_cli_reports_rejection_on_stderr(self):
        self.dist.mkdir(parents=True)
        (self.dist / "important.txt").write_text("keep me")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = self.mod.main(["--source", str(self.source), "--out", str(self.dist), "--no-validate"])
        self.assertEqual(rc, 1)
        self.assertIn("not a dr-eggbot plugin", err.getvalue())

    def test_cli_no_validate_build(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.mod.main(["--source", str(self.source), "--out", str(self.dist), "--no-validate"])
        self.assertEqual(rc, 0)
        self.assertIn("validated: skipped", out.getvalue())
        self.assertTrue((self.dist / "plugin.json").exists())

    @unittest.skipUnless(resolved_agy(), "agy CLI not installed")
    def test_live_strict_validation_of_real_plugin(self):
        report = self.mod.build_dreggbot(PLUGIN_ROOT, self.dist, install_dir=self.install, validate=True, agy_bin=resolved_agy())
        self.assertTrue(report.validated)
        self.assertTrue((self.install / "agents" / "dr-eggbot.md").exists())
        self.assertTrue((self.install / "skills" / "eggbot" / "SKILL.md").exists())


if __name__ == "__main__":
    unittest.main()
