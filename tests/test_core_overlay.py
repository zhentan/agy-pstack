import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OVERLAY_ROOT = REPO_ROOT / "overlays" / "pstack"
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build-pstack.py"
AGY_BIN = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")

ALLOWED_MANIFEST_KEYS = {
    "$schema",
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


def load_build_module():
    spec = importlib.util.spec_from_file_location("build_pstack_mod_t2", BUILD_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def parse_simple_yaml_frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text, re.DOTALL)
    if not m:
        raise AssertionError(f"Missing YAML frontmatter in {path}")
    fm_lines = m.group(1).splitlines()
    body = m.group(2)
    data: dict = {}
    current_list_key: str | None = None
    for line in fm_lines:
        if not line.strip():
            continue
        if current_list_key and re.match(r"^\s+-\s+(.*)$", line):
            item = re.match(r"^\s+-\s+(.*)$", line).group(1).strip().strip('"').strip("'")
            data[current_list_key].append(item)
            continue
        current_list_key = None
        kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not kv:
            continue
        key, val = kv.group(1), kv.group(2).strip()
        if val == "":
            data[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            data[key] = [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()]
        elif val in ("true", "false"):
            data[key] = val == "true"
        else:
            data[key] = val.strip('"').strip("'")
    return data, body


class TestCoreOverlay(unittest.TestCase):
    def test_plugin_json_schema_and_fields(self):
        manifest_path = OVERLAY_ROOT / "plugin.json"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        unknown = set(data.keys()) - ALLOWED_MANIFEST_KEYS
        self.assertEqual(unknown, set(), f"Unknown top-level manifest keys: {unknown}")
        self.assertEqual(data["name"], "pstack")
        self.assertEqual(data["logo"], "assets/logo.png")
        prompts = data.get("suggestedPrompts", [])
        self.assertEqual(len(prompts), 3)
        for p in prompts:
            self.assertIsInstance(p, str)
            self.assertTrue(p.strip())

    def test_rules_agents_md_size_and_mappings(self):
        rules_path = OVERLAY_ROOT / "rules" / "AGENTS.md"
        raw = rules_path.read_text(encoding="utf-8")
        self.assertLess(len(raw.encode("utf-8")), 4096, "rules/AGENTS.md must stay under 4 KB")
        self.assertFalse(raw.lstrip().startswith("---"), "rules/AGENTS.md must not have frontmatter")
        for required in [
            "invoke_subagent",
            "swarm",
            "ask_question",
            "update_steps",
            "schedule",
            "/goal",
            "~/.gemini/config/rules/pstack-models.md",
            "references/principles/",
            "/poteto-swarm",
            "/pstack-tdd",
            "/pstack-teach",
            "ConversationService/ListConversations",
            "ANTIGRAVITY_PROJECT_ID",
            "transcript.jsonl",
            "browser",
            "watch-pr",
            "gh",
            "codex:<model>",
            "codex exec",
        ]:
            self.assertIn(required, raw, f"Missing required mapping in rules/AGENTS.md: {required}")
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", raw)

    def test_custom_agents_frontmatter_and_paths(self):
        poteto_path = OVERLAY_ROOT / "agents" / "poteto-agent.md"
        poteto_fm, poteto_body = parse_simple_yaml_frontmatter(poteto_path)
        self.assertEqual(poteto_fm["name"], "poteto-agent")
        self.assertEqual(poteto_fm["model"], "inherit")
        self.assertIs(poteto_fm["subagent"], True)
        self.assertIs(poteto_fm["mainAgent"], False)
        self.assertEqual(poteto_fm["commandExecutionPolicy"], "auto")
        self.assertIs(poteto_fm["inheritMcp"], True)
        self.assertIs(poteto_fm["inheritCustomizations"], True)
        expected_tools = {
            "read_file",
            "edit_file",
            "write_file",
            "run_command",
            "manage_task",
            "search_web",
            "send_message",
            "invoke_subagent",
            "update_steps",
            "call_mcp_tool",
            "list_resources",
            "read_resource",
        }
        self.assertTrue(expected_tools.issubset(set(poteto_fm["tools"])))
        self.assertIn("~/.gemini/config/plugins/pstack/", poteto_body)
        self.assertNotIn("~/.cursor/plugins/", poteto_body)

        sicko_path = OVERLAY_ROOT / "agents" / "comment-sicko.md"
        sicko_fm, sicko_body = parse_simple_yaml_frontmatter(sicko_path)
        self.assertEqual(sicko_fm["name"], "comment-sicko")
        self.assertEqual(sicko_fm["model"], "inherit")
        self.assertIs(sicko_fm["subagent"], True)
        self.assertIs(sicko_fm["mainAgent"], False)
        self.assertEqual(sicko_fm["commandExecutionPolicy"], "sandbox")
        self.assertIs(sicko_fm["inheritMcp"], False)
        self.assertEqual(sicko_fm["tools"], ["read_file", "edit_file", "run_command", "send_message"])
        self.assertIn("Yes... Ha ha ha... Yes!", sicko_body)
        self.assertIn("MUST KILL", sicko_body)

    def test_real_build_passes_agy_plugin_validate_strict(self):
        mod = load_build_module()
        upstream = mod.discover_upstream_source()
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td) / "pstack"
            mod.build_pstack(source=upstream, dist_root=dist, overlay_root=OVERLAY_ROOT, validate=False)
            proc = subprocess.run(
                [AGY_BIN, "plugin", "validate", "--strict", str(dist)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"agy plugin validate --strict failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertIn("agents 2", proc.stdout)
            self.assertIn("rules 1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
