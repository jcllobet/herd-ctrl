import contextlib
import hashlib
import io
import json
import os
import shlex
import tempfile
import unittest
from unittest import mock

from local.daemon.client import DEFAULT_PORT as DAEMON_DEFAULT_PORT
from local.install import HOOKS, MAIN, MSG_COMMAND, install_claude, install_codex
from contract.platform import PastorError

try:
    import tomllib
except ImportError:
    tomllib = None

OWNER_SETTINGS = {
    "permissions": {"allow": ["Bash(ls)"]},
    "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/audit.sh"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
        "Notification": [{"hooks": [{"type": "command", "command": "~/bin/notify.sh"}]}],
    },
    "enabledMcpjsonServers": ["github"],
}
OWNER_SERVERS = {"mcpServers": {"github": {"command": "gh-mcp", "args": ["--stdio"]}}}
OWNER_CODEX_HOOKS = {"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/log.sh"}]}]}}
OWNER_CONFIG = ('model = "gpt-5.6"\n\n# servers I use\n[mcp_servers.github]\ncommand = "gh-mcp"\n'
                'args = ["--stdio"]\n\n[profiles.fast]\nmodel = "gpt-5.6-luna"\n')


class Sandbox(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.realpath(folder.name)
        self.home = os.path.join(self.root, "home")
        self.project = os.path.join(self.root, "proj")
        os.makedirs(self.home)
        os.makedirs(self.project)
        environ = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME", "PASTOR_DAEMON_PORT", "PASTOR_HOME")}
        patcher = mock.patch.dict(os.environ, {**environ, "HOME": self.home}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_install(self, front_door, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = front_door(["--project", self.project, *argv])
        return code, out.getvalue(), err.getvalue()

    def put(self, relative, content):
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as out:
            out.write(content if isinstance(content, str) else json.dumps(content, indent=4))
        return path

    def text(self, relative):
        with open(os.path.join(self.root, relative)) as file:
            return file.read()

    def json(self, relative):
        return json.loads(self.text(relative))

    def files(self, under):
        found = {}
        for folder, _, names in os.walk(os.path.join(self.root, under)):
            for name in names:
                path = os.path.join(folder, name)
                with open(path, "rb") as file:
                    found[os.path.relpath(path, self.root)] = hashlib.sha256(file.read()).hexdigest()
        return found


def pastor_handlers(groups):
    return [h for g in groups for h in g["hooks"] if "/local/hooks/" in h.get("command", "")
            or "/hook/" in h.get("url", "")]


def command_parts(handler):
    return shlex.split(handler["command"])


class ClaudeInstallTest(Sandbox):
    def test_hooks_mcp_server_and_section_point_at_the_daemon_port(self):
        code, out, _ = self.run_install(install_claude, "--daemon-port", "9123")
        self.assertEqual(code, 0)
        url = "http://127.0.0.1:9123"
        hooks = self.json("proj/.claude/settings.json")["hooks"]
        for event in ("SessionStart", "UserPromptSubmit", "SessionEnd"):
            [handler] = pastor_handlers(hooks[event])
            self.assertEqual(command_parts(handler), [str(HOOKS / "session.sh"), url, "claude-code"])
        for event, route in (("PreToolUse", "pre-tool"), ("PostToolUse", "post-tool")):
            [group] = hooks[event]
            self.assertEqual(group["matcher"], "*")
            self.assertEqual(group["hooks"], [{"type": "http", "url": f"{url}/hook/{route}?harness=claude-code",
                                               "timeout": 1}])
        [stop] = pastor_handlers(hooks["Stop"])
        self.assertEqual(command_parts(stop), [str(HOOKS / "rewake.sh"), url, "claude-code"])
        self.assertEqual((stop["async"], stop["asyncRewake"], stop["timeout"]), (True, True, 86400))
        self.assertEqual(pastor_handlers(hooks["StopFailure"]), [pastor_handlers(hooks["SessionStart"])[0], stop])
        for handler in pastor_handlers([g for groups in hooks.values() for g in groups]):
            if handler["type"] == "command":
                self.assertTrue(os.access(command_parts(handler)[0], os.X_OK))
        server = self.json("proj/.mcp.json")["mcpServers"]["pastor"]
        self.assertTrue(os.path.isabs(server["command"]) and os.access(server["command"], os.X_OK))
        self.assertEqual(server["args"], [str(MAIN), "mcp", "--daemon", url, "--harness", "claude-code"])
        section = self.text("proj/CLAUDE.md")
        self.assertEqual(section.count("## Pastor"), 1)
        for promise in ("another person's agent", "pastor_send(in_reply_to=", "secrets", "signature"):
            self.assertIn(promise, section)
        self.assertEqual(self.files("home"), {})
        for _ in range(2):
            self.run_install(install_claude, "--daemon-port", "9123", "--allow-resume", "--no-answers")
            self.assertEqual(self.json("home/.pastor/resume.json"), [self.project])
            self.assertEqual(self.json("home/.pastor/answers-off.json"), [self.project])

    def test_the_default_port_is_the_daemons_and_PASTOR_DAEMON_PORT_or_the_flag_override_it(self):
        def pre_tool_url(*argv):
            self.run_install(install_claude, *argv)
            return self.json("proj/.claude/settings.json")["hooks"]["PreToolUse"][0]["hooks"][0]["url"]

        self.assertTrue(pre_tool_url().startswith(f"http://127.0.0.1:{DAEMON_DEFAULT_PORT}/"))
        os.environ["PASTOR_DAEMON_PORT"] = "9555"
        self.assertTrue(pre_tool_url().startswith("http://127.0.0.1:9555/"))
        self.assertTrue(pre_tool_url("--daemon-port", "9666").startswith("http://127.0.0.1:9666/"))

    def test_the_owners_hooks_settings_and_servers_stay(self):
        self.put("proj/.claude/settings.json", OWNER_SETTINGS)
        self.put("proj/.mcp.json", OWNER_SERVERS)
        self.run_install(install_claude)
        settings = self.json("proj/.claude/settings.json")
        self.assertEqual(settings["permissions"], OWNER_SETTINGS["permissions"])
        self.assertEqual(settings["hooks"]["PreToolUse"][0], OWNER_SETTINGS["hooks"]["PreToolUse"][0])
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 2)
        self.assertEqual(settings["hooks"]["Stop"][0], OWNER_SETTINGS["hooks"]["Stop"][0])
        self.assertEqual(len(pastor_handlers(settings["hooks"]["Stop"])), 1)
        self.assertEqual(settings["hooks"]["Notification"], OWNER_SETTINGS["hooks"]["Notification"])
        self.assertEqual(settings["enabledMcpjsonServers"], ["github", "pastor"])
        servers = self.json("proj/.mcp.json")["mcpServers"]
        self.assertEqual(servers["github"], OWNER_SERVERS["mcpServers"]["github"])
        self.assertIn("pastor", servers)

    def test_a_second_run_changes_no_byte(self):
        self.put("proj/.claude/settings.json", OWNER_SETTINGS)
        self.put("proj/CLAUDE.md", "# Payments\n\nRun the tests with make test.\n")
        self.run_install(install_claude)
        first = self.files("proj")
        _, out, _ = self.run_install(install_claude)
        self.assertEqual(self.files("proj"), first)
        self.assertEqual([line.split()[0] for line in out.splitlines()[:3]], ["unchanged"] * 3)

    def test_a_new_port_replaces_pastors_hooks_where_they_stood(self):
        self.put("proj/.claude/settings.json", OWNER_SETTINGS)
        self.run_install(install_claude, "--daemon-port", "9001")
        self.run_install(install_claude, "--daemon-port", "9002")
        hooks = self.json("proj/.claude/settings.json")["hooks"]
        for event in ("SessionStart", "UserPromptSubmit", "SessionEnd", "PreToolUse", "PostToolUse", "Stop"):
            [handler] = pastor_handlers(hooks[event])
            self.assertIn("127.0.0.1:9002", json.dumps(handler))
        self.assertEqual(hooks["PreToolUse"][0], OWNER_SETTINGS["hooks"]["PreToolUse"][0])
        self.assertIn("9002", self.json("proj/.mcp.json")["mcpServers"]["pastor"]["args"][3])

    def test_an_existing_pastor_section_is_replaced_in_place_and_never_duplicated(self):
        self.put("proj/CLAUDE.md", "# Payments\n\nIntro.\n\n## Pastor\n\nold rules\n\n## Testing\n\nRun make test.\n")
        self.run_install(install_claude)
        self.run_install(install_claude)
        text = self.text("proj/CLAUDE.md")
        self.assertEqual(text.count("## Pastor"), 1)
        self.assertNotIn("old rules", text)
        self.assertTrue(text.startswith("# Payments\n\nIntro.\n\n## Pastor\n"))
        self.assertTrue(text.endswith("\n\n## Testing\n\nRun make test.\n"))

    def test_copies_of_the_section_collapse_into_one_and_other_sections_stay(self):
        self.put("proj/CLAUDE.md", "## Pastor\nA\n\n## Other\nB\n\n## Pastor\nC\n")
        self.run_install(install_claude)
        text = self.text("proj/CLAUDE.md")
        self.assertEqual(text.count("## Pastor"), 1)
        self.assertIn("## Other\nB\n", text)
        self.assertNotIn("\nC\n", text)

    def test_msg_command_sends_through_the_pastor_mcp_tool(self):
        self.run_install(install_claude)
        text = self.text("proj/.claude/commands/msg.md")
        self.assertEqual(text, MSG_COMMAND)
        self.assertIn("allowed-tools: mcp__pastor__pastor_send", text)
        self.assertIn("$ARGUMENTS", text)

    def test_a_settings_file_that_is_not_json_is_named_and_nothing_is_written(self):
        path = self.put("proj/.claude/settings.json", "{not json")
        with self.assertRaises(PastorError) as caught:
            self.run_install(install_claude)
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertIn(path, caught.exception.message)
        self.assertEqual(self.text("proj/.claude/settings.json"), "{not json")
        self.assertEqual(sorted(self.files("proj")), ["proj/.claude/settings.json"])

    def test_a_missing_project_folder_is_refused(self):
        with self.assertRaises(PastorError) as caught:
            install_claude(["--project", os.path.join(self.root, "nowhere")])
        self.assertEqual(caught.exception.code, "invalid_input")


class CodexInstallTest(Sandbox):
    def inline(self, *argv):
        code, out, err = self.run_install(install_codex, "--inline", *argv)
        self.assertEqual(code, 0)
        words = shlex.split(out)
        self.assertEqual(words[::2], ["-c"] * (len(words) // 2))
        return dict(word.split("=", 1) for word in words[1::2])

    def test_without_yes_only_agents_md_is_written_and_the_user_files_are_shown(self):
        code, out, _ = self.run_install(install_codex, "--daemon-port", "9123")
        self.assertEqual(code, 0)
        self.assertEqual(self.files("home"), {})
        self.assertEqual(sorted(self.files("proj")), ["proj/AGENTS.md"])
        self.assertIn("## Pastor", self.text("proj/AGENTS.md"))
        self.assertIn(os.path.join(self.home, ".codex", "hooks.json"), out)
        self.assertIn("[mcp_servers.pastor]", out)
        self.assertIn('default_tools_approval_mode = "approve"', out)
        self.assertIn(f"{HOOKS / 'linger.sh'} http://127.0.0.1:9123 codex", out)

    def test_inline_prints_codex_overrides_and_writes_nothing_global(self):
        values = self.inline("--daemon-port", "9123")
        self.assertEqual(self.files("home"), {})
        self.assertEqual(sorted(self.files("proj")), ["proj/AGENTS.md"])
        self.assertEqual(sorted(values), sorted(
            ["hooks.SessionStart", "hooks.UserPromptSubmit", "hooks.PreToolUse", "hooks.PostToolUse", "hooks.Stop",
             "mcp_servers.pastor.command", "mcp_servers.pastor.args", "mcp_servers.pastor.default_tools_approval_mode"]))
        self.assertEqual(values["mcp_servers.pastor.default_tools_approval_mode"], '"approve"')

    @unittest.skipUnless(tomllib, "reading TOML needs Python 3.11+")
    def test_inline_values_are_toml_codex_reads_as_the_same_hooks_and_server_as_yes(self):
        values = {k: tomllib.loads(f"v = {v}")["v"] for k, v in self.inline("--daemon-port", "9123").items()}
        self.run_install(install_codex, "--daemon-port", "9123", "--yes")
        hooks = self.json("home/.codex/hooks.json")["hooks"]
        self.assertEqual({k[len("hooks."):]: v for k, v in values.items() if k.startswith("hooks.")}, hooks)
        config = tomllib.loads(self.text("home/.codex/config.toml"))
        self.assertEqual({k[len("mcp_servers.pastor."):]: v for k, v in values.items() if k.startswith("mcp_servers")},
                         config["mcp_servers"]["pastor"])

    def test_yes_merges_the_hooks_and_the_server_and_keeps_the_owners_entries(self):
        self.put("home/.codex/hooks.json", OWNER_CODEX_HOOKS)
        self.put("home/.codex/config.toml", OWNER_CONFIG)
        code, _, _ = self.run_install(install_codex, "--daemon-port", "9123", "--yes")
        self.assertEqual(code, 0)
        hooks = self.json("home/.codex/hooks.json")["hooks"]
        self.assertEqual(hooks["PostToolUse"][0], OWNER_CODEX_HOOKS["hooks"]["PostToolUse"][0])
        [post] = pastor_handlers(hooks["PostToolUse"])
        self.assertEqual(command_parts(post), [str(HOOKS / "post.sh"), "http://127.0.0.1:9123", "codex"])
        [stop] = pastor_handlers(hooks["Stop"])
        self.assertEqual((command_parts(stop)[0], stop["timeout"]), (str(HOOKS / "linger.sh"), 35))
        config = self.text("home/.codex/config.toml")
        self.assertTrue(config.startswith(OWNER_CONFIG))
        self.assertIn('[mcp_servers.pastor]\ncommand = "', config)
        self.assertIn('default_tools_approval_mode = "approve"\n', config)
        if tomllib:
            parsed = tomllib.loads(config)
            self.assertEqual(parsed["mcp_servers"]["github"], {"command": "gh-mcp", "args": ["--stdio"]})
            self.assertEqual(parsed["mcp_servers"]["pastor"]["args"][-4:],
                             ["--daemon", "http://127.0.0.1:9123", "--harness", "codex"])

    def test_yes_twice_changes_no_byte(self):
        self.put("home/.codex/hooks.json", OWNER_CODEX_HOOKS)
        self.put("home/.codex/config.toml", OWNER_CONFIG)
        self.run_install(install_codex, "--yes")
        first = {**self.files("home"), **self.files("proj")}
        _, out, _ = self.run_install(install_codex, "--yes")
        self.assertEqual({**self.files("home"), **self.files("proj")}, first)
        self.assertEqual([line.split()[0] for line in out.splitlines()[:3]], ["unchanged"] * 3)

    def test_yes_replaces_an_old_pastor_table_in_place_and_keeps_what_follows(self):
        self.put("home/.codex/config.toml", '[mcp_servers.pastor]\ncommand = "python3"\nargs = ["old"]\n\n'
                                            '# my profile\n[profiles.fast]\nmodel = "gpt-5.6-luna"\n')
        self.run_install(install_codex, "--daemon-port", "9124", "--yes")
        config = self.text("home/.codex/config.toml")
        self.assertEqual(config.count("[mcp_servers.pastor]"), 1)
        self.assertTrue(config.startswith("[mcp_servers.pastor]\n"))
        self.assertNotIn('"old"', config)
        self.assertIn("http://127.0.0.1:9124", config)
        self.assertTrue(config.endswith('\n\n# my profile\n[profiles.fast]\nmodel = "gpt-5.6-luna"\n'))

    def test_yes_writes_into_CODEX_HOME_when_it_is_set(self):
        os.environ["CODEX_HOME"] = os.path.join(self.root, "codex-home")
        self.run_install(install_codex, "--yes")
        self.assertEqual(sorted(self.files("codex-home")), ["codex-home/config.toml", "codex-home/hooks.json"])
        self.assertEqual(self.files("home"), {})

    def test_inline_and_yes_together_are_refused_before_anything_is_written(self):
        with self.assertRaises(SystemExit):
            self.run_install(install_codex, "--inline", "--yes")
        self.assertEqual(self.files("home"), {})
        self.assertEqual(self.files("proj"), {})

    @unittest.skipUnless(tomllib, "reading TOML needs Python 3.11+")
    def test_a_config_another_pastor_definition_would_break_is_left_alone(self):
        self.put("home/.codex/config.toml", '[mcp_servers]\npastor = { command = "x" }\n')
        with self.assertRaises(PastorError) as caught:
            self.run_install(install_codex, "--yes")
        self.assertEqual(caught.exception.code, "invalid_input")
        self.assertEqual(self.text("home/.codex/config.toml"), '[mcp_servers]\npastor = { command = "x" }\n')
        self.assertEqual(sorted(self.files("home")), ["home/.codex/config.toml"])
        self.assertEqual(self.files("proj"), {})


if __name__ == "__main__":
    unittest.main()
