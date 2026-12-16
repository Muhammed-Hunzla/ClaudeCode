import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# The stub runtime: `selftest` answers like the real one (exit 0 and "ok": true), else exit 0.
STUB_RUNTIME = '#!/bin/sh\n[ "$1" = selftest ] && printf \'{"ok": true, "cases": []}\'\nexit 0\n'


class InstallationTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "installer", ROOT / "scripts/install-environment.py"
        )
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile = Path(self.tmp.name) / "profile"
        self.profile.mkdir()
        # The installer resolves --profile-root (macOS /var -> /private/var); match it.
        self.profile = self.profile.resolve()
        self.external = Path(self.tmp.name) / "external"
        for capability in (
            ".understand-anything/repo/understand-anything-plugin/skills/understand/SKILL.md",
            ".understand-anything/repo/understand-anything-plugin/skills/understand-knowledge/SKILL.md",
            ".codex/plugins/cache/openai-curated/superpowers/test/skills/using-superpowers/SKILL.md",
            ".claude/plugins/cache/ui-ux-pro-max-skill/ui-ux-pro-max/test/.claude/skills/ui-ux-pro-max/scripts/search.py",
        ):
            target = self.external / capability
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fixture")
        self.binary = self.profile / "bin/project-context"
        self.binary.parent.mkdir()
        self.binary.write_text(STUB_RUNTIME)
        self.binary.chmod(0o755)
        self.launchctl = []

        def fake_launchctl(args):
            self.launchctl.append(list(args))
            return 0, ""

        self.fake_launchctl = fake_launchctl
        # Belt and braces: real launchd is never reachable from a test. The env stub covers
        # the real `_launchctl` and child processes; the guard fails any launchctl spawn.
        self.launchctl_stub = Path(self.tmp.name) / "launchctl-stub.log"
        env = patch.dict(os.environ, {self.mod.LAUNCHCTL_STUB_ENV: str(self.launchctl_stub)})
        env.start()
        self.addCleanup(env.stop)
        self.real_launchctl_calls = []
        self.addCleanup(lambda: self.assertEqual(self.real_launchctl_calls, []))
        real_run = subprocess.run

        def guarded_run(command, *args, **kwargs):
            argv = command if isinstance(command, (list, tuple)) else shlex.split(str(command))
            if argv and os.path.basename(str(argv[0])) == "launchctl":
                self.real_launchctl_calls.append(list(argv))
                raise AssertionError("a test reached the real launchctl: " + repr(argv))
            return real_run(command, *args, **kwargs)

        guard = patch.object(subprocess, "run", guarded_run)
        guard.start()
        self.addCleanup(guard.stop)
        self.real_launchctl = self.mod._launchctl
        patcher = patch.object(self.mod, "_launchctl", side_effect=fake_launchctl)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_install(self, *args):
        return self.mod.main(
            [
                "--profile-root",
                str(self.profile),
                "--capability-root",
                str(self.external),
                "--runtime-command",
                str(self.binary),
                *args,
            ]
        )

    def doc_hook_env(self, runtime=None):
        """Doc hooks call the project-context runtime; point them at a stub or at nothing."""
        return dict(
            os.environ, PROJECT_CONTEXT_BIN=str(runtime or self.profile / "no-runtime")
        )

    def runtime_stub(self):
        stub = self.profile / "bin/project-context-stub"
        stub.write_text('#!/bin/sh\necho "STUB $*"\nexit 1\n')
        stub.chmod(0o755)
        return stub

    def owned_commands(self, relative):
        hooks = json.loads((self.profile / relative).read_text())["hooks"]
        return {
            h["command"]
            for groups in hooks.values()
            for g in groups
            for h in g["hooks"]
            if h.get("statusMessage") == self.mod.OWNER
        }

    def test_hook_command_strings_are_pinned(self):
        # Codex trust is hash-based: these strings must never change.
        self.assertEqual(
            self.mod.hook_command(Path("/opt/pc bin/project-context"), "codex"),
            "'/opt/pc bin/project-context' hook --client codex",
        )
        self.assertEqual(
            self.mod.hook_command(Path("/usr/local/bin/project-context"), "claude-code"),
            "/usr/local/bin/project-context hook --client claude-code",
        )
        script = shlex.quote(str(ROOT / "home/hooks/client-governance.sh"))
        self.assertEqual(
            self.mod.governance_command("SessionStart"), "bash " + script + " SessionStart"
        )
        self.run_install()
        for client, relative in (
            ("claude-code", ".claude/settings.json"),
            ("codex", ".codex/hooks.json"),
        ):
            self.assertEqual(
                self.owned_commands(relative),
                {
                    shlex.quote(str(self.binary)) + " hook --client " + client,
                    "bash " + script + " SessionStart",
                    "bash " + script + " PostToolUse",
                },
            )

    def test_post_compact_is_registered_and_removable(self):
        self.run_install()
        for relative in (".claude/settings.json", ".codex/hooks.json"):
            self.assertIn("PostCompact", json.loads((self.profile / relative).read_text())["hooks"])
        self.run_install("--unlink")
        for relative in (".claude/settings.json", ".codex/hooks.json"):
            hooks = json.loads((self.profile / relative).read_text())["hooks"]
            self.assertNotIn("PostCompact", hooks)

    def test_journal_records_hook_metadata(self):
        self.run_install()
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(journal["owner"], self.mod.OWNER)
        self.assertEqual(
            journal["installer"], str((ROOT / "scripts/install-environment.py").resolve())
        )
        codex = journal["hooks"]["codex"]
        self.assertEqual(codex["command"], self.mod.hook_command(self.binary.absolute(), "codex"))
        self.assertEqual(codex["config"], str(self.profile.resolve() / ".codex/hooks.json"))
        self.assertIn("PostCompact", codex["events"])
        self.run_install("--unlink")
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(journal["hooks"], {})

    def test_hook_journal_is_idempotent_and_stores_no_config_values(self):
        claude = self.profile / ".claude"
        claude.mkdir()
        # Built from pieces so no secret-looking literal sits in the source.
        fake_key = "sk-" + "live" + "-" + "Q7x" * 8
        (claude / "settings.json").write_text(
            json.dumps({"env": {"EXAMPLE_API_KEY": fake_key}, "theme": "personal"})
        )
        self.assertEqual(self.run_install(), 0)
        journal_path = self.profile / self.mod.JOURNAL_NAME
        first_journal = journal_path.read_bytes()
        first_settings = (claude / "settings.json").read_bytes()
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(first_journal, journal_path.read_bytes())
        self.assertEqual(first_settings, (claude / "settings.json").read_bytes())
        self.assertNotIn(fake_key, first_journal.decode())
        self.assertNotIn("EXAMPLE_API_KEY", first_journal.decode())
        journal = json.loads(first_journal)
        self.assertEqual(set(journal["hooks"]), {"claude-code", "codex"})
        for entry in journal["hooks"].values():
            self.assertEqual(set(entry), {"config", "command", "events"})
        hooks = json.loads(first_settings)["hooks"]
        for event, groups in hooks.items():
            owned = [
                h["command"]
                for g in groups
                for h in g["hooks"]
                if h.get("statusMessage") == self.mod.OWNER
            ]
            self.assertEqual(len(owned), len(set(owned)), event)

    def test_extraction_permissions_are_scoped_and_removable(self):
        self.run_install()
        settings = json.loads((self.profile / ".claude/settings.json").read_text())
        self.assertIn(
            "mcp__project-context__claim_extraction", settings["permissions"]["allow"]
        )
        self.assertNotIn("mcp__project-context__*", settings["permissions"]["allow"])
        text = (self.profile / ".codex/config.toml").read_text()
        self.assertIn("[mcp_servers.project-context.tools.complete_extraction]", text)
        self.assertIn('approval_mode = "approve"', text)
        self.run_install("--unlink")
        settings = json.loads((self.profile / ".claude/settings.json").read_text())
        self.assertNotIn(
            "mcp__project-context__claim_extraction", settings.get("permissions", {}).get("allow", [])
        )
        self.assertNotIn(
            "tools.complete_extraction",
            (self.profile / ".codex/config.toml").read_text(),
        )

    def test_default_both_idempotent_preserves_unrelated(self):
        claude = self.profile / ".claude"
        codex = self.profile / ".codex"
        claude.mkdir()
        codex.mkdir()
        (claude / "settings.json").write_text(
            json.dumps(
                {
                    "theme": "personal",
                    "hooks": {
                        "Stop": [{"hooks": [{"type": "command", "command": "my-hook"}]}]
                    },
                }
            )
        )
        (codex / "AGENTS.md").write_text("Personal rules\n")
        self.assertEqual(self.run_install(), 0)
        first = (claude / "settings.json").read_bytes()
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(first, (claude / "settings.json").read_bytes())
        settings = json.loads(first)
        self.assertEqual(settings["theme"], "personal")
        self.assertEqual(settings["hooks"]["Stop"][0]["hooks"][0]["command"], "my-hook")
        self.assertTrue(
            (codex / "AGENTS.md").read_text().startswith("Personal rules\n")
        )
        self.assertTrue((self.profile / ".agents/skills/project-context").is_symlink())

    def test_selectors(self):
        self.assertEqual(self.run_install("--client", "codex"), 0)
        self.assertFalse((self.profile / ".claude").exists())
        self.assertTrue((self.profile / ".codex/hooks.json").exists())

    def test_dry_run_and_check_do_not_mutate(self):
        before = sorted(str(p) for p in self.profile.rglob("*"))
        self.run_install("--dry-run")
        self.run_install("--check")
        self.assertEqual(before, sorted(str(p) for p in self.profile.rglob("*")))

    def test_chunked_hash_matches_whole_file_hash(self):
        big = Path(self.tmp.name) / "big.bin"
        big.write_bytes(os.urandom(3 * 1024 * 1024 + 17))
        with patch.object(self.mod, "HASH_CHUNK", 4096):
            self.assertEqual(
                self.mod.file_sha256(big), hashlib.sha256(big.read_bytes()).hexdigest()
            )

    def test_classify_dangling_and_source_changed_links(self):
        source = Path(self.tmp.name) / "source"
        source.mkdir()
        (source / "a.md").write_text("one")
        link = self.profile / "link"
        link.symlink_to(source, target_is_directory=True)
        entry = {
            "kind": "symlink",
            "target": str(source),
            "source_sha256": self.mod.tree_sha256(source),
        }
        self.assertIsNone(self.mod.classify(link, entry, {}))
        (source / "a.md").write_text("two")
        self.assertEqual(self.mod.classify(link, entry, {}), "source-changed")
        shutil.move(str(source), str(source) + "-moved")
        self.assertEqual(self.mod.classify(link, entry, {}), "dangling")
        self.assertEqual(
            set(self.mod.DRIFT_CLASSES),
            {"missing", "retargeted", "replaced-by-file", "dangling", "source-changed",
             "user-edited", "unreadable", "owned-removed"},
        )
        self.assertEqual(self.mod.INFO_DRIFT, ("source-changed",))

    def test_manifest_is_recorded_and_classifies_install_drift(self):
        self.run_install()
        journal_path = self.profile / self.mod.JOURNAL_NAME
        journal = json.loads(journal_path.read_text())
        self.assertEqual(set(journal["manifest"]), {"claude-code", "codex", "shared"})
        rules = self.profile.resolve() / ".claude/rules"
        self.assertEqual(journal["manifest"]["claude-code"][str(rules)]["kind"], "symlink")
        self.assertEqual(self.mod.manifest_drift(journal), [])
        rules.unlink()
        agents = self.profile.resolve() / ".claude/agents"
        agents.unlink()
        agents.mkdir()
        commands = self.profile.resolve() / ".claude/commands"
        commands.unlink()
        commands.symlink_to(self.tmp.name, target_is_directory=True)
        config = self.profile.resolve() / ".codex/config.toml"
        config.write_text(
            config.read_text().replace('approval_mode = "approve"', 'approval_mode = "prompt"', 1)
        )
        drift = {item["path"]: item["drift"] for item in self.mod.manifest_drift(journal)}
        self.assertEqual(drift[str(rules)], "missing")
        self.assertEqual(drift[str(agents)], "replaced-by-file")
        self.assertEqual(drift[str(commands)], "retargeted")
        self.assertEqual(drift[str(config)], "user-edited")
        out = io.StringIO()
        with redirect_stdout(out):
            self.run_install("--check")
        self.assertIn("Drift (missing): " + str(rules), out.getvalue())
        self.run_install("--unlink")
        self.assertNotIn("manifest", json.loads(journal_path.read_text()))

    def test_user_edit_of_owned_settings_entry_is_user_edited(self):
        self.run_install()
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        settings = self.profile.resolve() / ".claude/settings.json"
        data = json.loads(settings.read_text())
        data["permissions"]["deny"].remove("Read(.env)")
        settings.write_text(json.dumps(data))
        drift = {item["path"]: item["drift"] for item in self.mod.manifest_drift(journal)}
        self.assertEqual(drift[str(settings)], "user-edited")

    def test_reinstall_leaves_no_drift_and_user_text_outside_blocks_is_not_drift(self):
        codex = self.profile / ".codex"
        codex.mkdir()
        (codex / "config.toml").write_text('model = "x"\n\n\n[tui]\nnotifications = true\n')
        self.assertEqual(self.run_install(), 0)
        self.assertEqual(self.run_install(), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(self.mod.manifest_drift(journal), [])
        self.assertEqual(self.run_install(), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(self.mod.manifest_drift(journal), [])
        config = codex / "config.toml"
        config.write_text(config.read_text() + "\n# my note\n")
        self.assertEqual(self.mod.manifest_drift(journal), [])

    def test_space_profiles_block_in_main_codex_config_is_not_client_drift(self):
        self.run_install()
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        config = self.profile / ".codex/config.toml"
        config.write_text(
            config.read_text()
            + "\n# project-context:space-profiles:start\n[profiles.space-acme]\n"
            + "# project-context:space-profiles:end\n"
        )
        self.assertEqual(self.mod.manifest_drift(journal), [])

    def journal(self):
        return json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())

    def launch_plist(self):
        return self.profile / "Library/LaunchAgents" / (self.mod.LAUNCH_LABEL + ".plist")

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_launch_agent_is_owned_loaded_and_removed(self):
        self.run_install()
        label = self.mod.LAUNCH_LABEL
        plist = self.profile.resolve() / "Library/LaunchAgents" / (label + ".plist")
        data = plistlib.loads(plist.read_bytes())
        self.assertEqual(data["Label"], label)
        # The network-enabled run: health refreshes network_checked_at from it. --any-space:
        # launchd starts it in /, which the CLI refuses while walls exist; the user's own
        # installer (not an agent) grants the cross-space run.
        self.assertEqual(
            data["ProgramArguments"], [str(self.binary.absolute()), "doctor", "--any-space"]
        )
        self.assertEqual(set(data["StartCalendarInterval"]), {"Hour", "Minute"})
        self.assertIs(data["RunAtLoad"], True)
        self.assertEqual(data["ProcessType"], "Background")
        self.assertEqual(set(data["EnvironmentVariables"]), {"PATH", "HOME"})
        self.assertEqual(data["EnvironmentVariables"]["HOME"], str(self.profile))
        self.assertIn("/usr/bin", data["EnvironmentVariables"]["PATH"].split(":"))
        state = self.profile / ".project-context"
        for key in ("StandardOutPath", "StandardErrorPath"):
            self.assertTrue(Path(data[key]).is_absolute())
            self.assertEqual(Path(data[key]).parent.parent, state)
        domain = "gui/" + str(os.getuid())
        bootout = ["bootout", domain + "/" + label]
        bootstrap = ["bootstrap", domain, str(plist)]
        self.assertLess(self.launchctl.index(bootout), self.launchctl.index(bootstrap))
        self.assertFalse(any(call[0] in ("disable", "enable") for call in self.launchctl))
        self.assertEqual(
            self.journal()["launch_agent"],
            {"label": label, "path": str(plist), "sha256": self.mod.file_sha256(plist)},
        )
        self.launchctl.clear()
        self.run_install("--unlink")
        self.assertFalse(plist.exists())
        self.assertIn(bootout, self.launchctl)
        self.assertFalse(any(call[0] in ("disable", "enable") for call in self.launchctl))
        self.assertNotIn("launch_agent", self.journal())

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_unlink_keeps_a_user_edited_launch_agent(self):
        self.run_install()
        plist = Path(self.journal()["launch_agent"]["path"])
        plist.write_bytes(plist.read_bytes() + b"\n")
        err = io.StringIO()
        with redirect_stderr(err):
            self.run_install("--unlink")
        self.assertTrue(plist.exists())
        self.assertIn("left in place", err.getvalue())
        self.assertNotIn("launch_agent", self.journal())

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_disabled_launch_agent_is_reported_not_re_enabled(self):
        label = self.mod.LAUNCH_LABEL

        def disabled(args):
            self.launchctl.append(list(args))
            if args[0] == "print-disabled":
                return 0, '\t"' + label + '" => disabled\n'
            return 0, ""

        out = io.StringIO()
        with patch.object(self.mod, "_launchctl", side_effect=disabled), redirect_stdout(out):
            self.assertEqual(self.run_install(), 0)
        self.assertIn("turned off in System Settings", out.getvalue())
        self.assertFalse(
            any(call[0] in ("bootstrap", "enable", "disable") for call in self.launchctl)
        )
        self.assertIn("launch_agent", self.journal())

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_reinstall_does_not_rewrite_or_reload_an_unchanged_launch_agent(self):
        self.run_install()
        plist = self.launch_plist()
        before = plist.stat()
        self.launchctl.clear()
        self.assertEqual(self.run_install(), 0)
        after = plist.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertFalse(
            any(call[0] in ("bootout", "bootstrap", "enable", "disable") for call in self.launchctl)
        )

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_reinstall_bootstraps_an_unchanged_but_unloaded_launch_agent(self):
        self.run_install()
        self.launchctl.clear()

        def unloaded(args):
            self.launchctl.append(list(args))
            return (113, "Could not find service") if args[0] == "print" else (0, "")

        with patch.object(self.mod, "_launchctl", side_effect=unloaded):
            self.run_install()
        self.assertEqual([call[0] for call in self.launchctl][-1], "bootstrap")
        self.assertNotIn("bootout", [call[0] for call in self.launchctl])

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_reinstall_keeps_a_user_edited_launch_agent_and_reports_drift(self):
        self.run_install()
        journal = self.journal()
        plist = self.launch_plist()
        self.assertEqual(self.mod.manifest_drift(journal), [])
        self.assertEqual(
            journal["manifest"]["shared"],
            {str(plist): {"kind": "file", "sha256": journal["launch_agent"]["sha256"]}},
        )
        edited = plist.read_bytes().replace(b"<integer>30</integer>", b"<integer>45</integer>")
        plist.write_bytes(edited)
        drift = {item["path"]: item["drift"] for item in self.mod.manifest_drift(journal)}
        self.assertEqual(drift, {str(plist): "user-edited"})
        self.launchctl.clear()
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.run_install(), 0)
        self.assertIn("keeping your version", err.getvalue())
        self.assertEqual(plist.read_bytes(), edited)
        self.assertFalse(any(call[0] in ("bootout", "bootstrap") for call in self.launchctl))
        drift = {item["path"]: item["drift"] for item in self.mod.manifest_drift(self.journal())}
        self.assertEqual(drift, {str(plist): "user-edited"})

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_existing_unowned_launch_agent_is_left_alone(self):
        plist = self.launch_plist()
        plist.parent.mkdir(parents=True)
        plist.write_bytes(b"mine")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.run_install(), 0)
        self.assertEqual(plist.read_bytes(), b"mine")
        self.assertIn("not owned", err.getvalue())
        self.assertNotIn("launch_agent", self.journal())
        self.assertFalse(any(call[0] == "bootstrap" for call in self.launchctl))

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_dry_run_and_check_change_no_launch_agent(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.run_install("--dry-run")
            self.run_install("--check")
        self.assertIn("launch agent: daily health check " + self.mod.LAUNCH_LABEL, out.getvalue())
        self.assertFalse((self.profile / "Library").exists())
        self.assertEqual(self.launchctl, [])

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_partial_unlink_keeps_the_launch_agent(self):
        self.run_install()
        self.launchctl.clear()
        self.run_install("--unlink", "--client", "codex")
        self.assertTrue(self.launch_plist().exists())
        self.assertIn("launch_agent", self.journal())
        self.assertEqual(self.launchctl, [])

    def test_launch_agent_skipped_off_macos(self):
        out = io.StringIO()
        with patch.object(self.mod.sys, "platform", "linux"), redirect_stdout(out):
            self.run_install()
        self.assertIn("launch agent: skipped (macOS only)", out.getvalue())
        self.assertFalse((self.profile / "Library").exists())
        self.assertNotIn("launch_agent", self.journal())
        self.assertEqual(self.launchctl, [])

    def test_launchctl_stub_records_calls(self):
        log = Path(self.tmp.name) / "launchctl.log"
        with patch.dict(os.environ, {"PROJECT_CONTEXT_LAUNCHCTL_STUB": str(log)}):
            self.assertEqual(self.real_launchctl(["print", "gui/1/x"]), (0, ""))
        self.assertEqual(log.read_text(), "print gui/1/x\n")

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_whole_launch_agent_flow_with_the_real_wrapper_never_spawns_launchctl(self):
        with patch.object(self.mod, "_launchctl", self.real_launchctl):
            self.assertEqual(self.run_install(), 0)
            self.assertEqual(self.run_install(), 0)
            self.assertFalse(self.mod.launch_agent_disabled())
            self.assertTrue(self.mod.launch_agent_loaded())
            self.assertEqual(self.run_install("--unlink"), 0)
        self.assertEqual(self.real_launchctl_calls, [])
        calls = self.launchctl_stub.read_text().splitlines()
        self.assertTrue(any(line.startswith("bootstrap ") for line in calls))
        self.assertTrue(any(line.startswith("bootout ") for line in calls))
        self.assertFalse(self.launch_plist().exists())

    def test_real_launchctl_spawn_is_caught_by_the_test_guard(self):
        with patch.dict(os.environ):
            os.environ.pop(self.mod.LAUNCHCTL_STUB_ENV)
            with self.assertRaises(AssertionError):
                self.real_launchctl(["print", "gui/1/x"])
        self.assertEqual(self.real_launchctl_calls, [["launchctl", "print", "gui/1/x"]])
        self.real_launchctl_calls.clear()

    def test_launch_agent_probes_never_raise_and_time_out(self):
        def boom(*args, **kwargs):
            raise RuntimeError("unexpected")

        with patch.object(self.mod, "_launchctl", side_effect=boom):
            self.assertIs(self.mod.launch_agent_disabled(), False)
            self.assertIs(self.mod.launch_agent_loaded(), False)
        seen = {}

        def timed_out(argv, **kwargs):
            seen.update(kwargs)
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        with patch.dict(os.environ), patch.object(self.mod.subprocess, "run", timed_out):
            os.environ.pop(self.mod.LAUNCHCTL_STUB_ENV)
            code, _ = self.real_launchctl(["print", "gui/1/x"])
        self.assertNotEqual(code, 0)
        self.assertTrue(seen["capture_output"])
        self.assertGreater(seen["timeout"], 0)

        def missing(argv, **kwargs):
            raise FileNotFoundError(2, "No such file", "launchctl")

        with patch.dict(os.environ), patch.object(self.mod.subprocess, "run", missing):
            os.environ.pop(self.mod.LAUNCHCTL_STUB_ENV)
            self.assertEqual(self.real_launchctl(["print", "x"])[0], 1)
            with patch.object(self.mod, "_launchctl", self.real_launchctl):
                self.assertIs(self.mod.launch_agent_loaded(), False)
                self.assertIs(self.mod.launch_agent_disabled(), False)

    def test_launch_agent_state_tells_not_loaded_from_unknown(self):
        for result, state in (
            ((0, "state = running"), "loaded"),
            ((113, 'Could not find service "x" in domain'), "not-loaded"),
            ((1, "timed out after 30 seconds"), "unknown"),
            ((5, "Input/output error"), "unknown"),
        ):
            with patch.object(self.mod, "_launchctl", return_value=result):
                self.assertEqual(self.mod.launch_agent_state(), state)
                self.assertIs(self.mod.launch_agent_loaded(), state == "loaded")
        with patch.object(self.mod, "_launchctl", side_effect=RuntimeError("x")):
            self.assertEqual(self.mod.launch_agent_state(), "unknown")

        def timed_out(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        with patch.dict(os.environ), patch.object(self.mod.subprocess, "run", timed_out):
            os.environ.pop(self.mod.LAUNCHCTL_STUB_ENV)
            with patch.object(self.mod, "_launchctl", self.real_launchctl):
                self.assertEqual(self.mod.launch_agent_state(), "unknown")

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_launch_agent_is_loaded_only_after_the_final_journal_write(self):
        seen = []
        journal_path = self.profile / self.mod.JOURNAL_NAME

        def observe(args):
            self.launchctl.append(list(args))
            if args[0] == "bootstrap":
                journal = json.loads(journal_path.read_text()) if journal_path.exists() else {}
                seen.append(journal)
            return 0, ""

        with patch.object(self.mod, "_launchctl", side_effect=observe):
            self.assertEqual(self.run_install(), 0)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get("launch_agent"), self.journal()["launch_agent"])
        self.assertIn("shared", seen[0]["manifest"])
        self.assertEqual(seen[0], self.journal())

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_launch_agent_path_covers_registered_commands_and_is_stable(self):
        tools = Path(self.tmp.name) / "node tools/bin"
        tools.mkdir(parents=True)
        for name in ("npx", "direnv"):  # an MCP command, and the one check_cabinets needs
            command = tools / name
            command.write_text("#!/bin/sh\nexit 0\n")
            command.chmod(0o755)
        local_bin = self.profile / ".local/bin"
        local_bin.mkdir(parents=True)
        path = str(tools) + os.pathsep + os.environ.get("PATH", "")
        with patch.dict(os.environ, {"PATH": path}):
            self.assertEqual(self.run_install("--mcp", "playwright"), 0)
            plist = self.launch_plist()
            first = plist.read_bytes()
            env = plistlib.loads(first)["EnvironmentVariables"]
            self.assertEqual(set(env), {"PATH", "HOME"})
            entries = env["PATH"].split(":")
            self.assertEqual(len(entries), len(set(entries)))
            self.assertEqual(
                entries[:3], [str(self.binary.parent), str(local_bin), str(tools)]
            )
            self.assertEqual(entries[3:], [
                entry for entry in self.mod.LAUNCH_PATH.split(":") if entry not in entries[:3]
            ])
            self.assertTrue(all(Path(entry).is_absolute() for entry in entries))
            self.launchctl.clear()
            self.assertEqual(self.run_install(), 0)  # --mcp is remembered in the journal
        self.assertEqual(plist.read_bytes(), first)
        self.assertFalse(any(call[0] in ("bootout", "bootstrap") for call in self.launchctl))

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_launch_agent_logs_are_private_and_recreated_every_run(self):
        self.run_install()
        logs = self.profile / ".project-context/logs"
        data = plistlib.loads(self.launch_plist().read_bytes())
        for _ in range(2):
            self.assertEqual(logs.stat().st_mode & 0o777, 0o700)
            for key in ("StandardOutPath", "StandardErrorPath"):
                self.assertEqual(Path(data[key]).parent, logs)
                self.assertEqual(Path(data[key]).stat().st_mode & 0o777, 0o600)
            shutil.rmtree(logs)
            self.run_install()  # the plist is unchanged; the logs still come back
        (logs / "health.out.log").write_text("kept")
        self.run_install()
        self.assertEqual((logs / "health.out.log").read_text(), "kept")

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS only")
    def test_unlink_of_edited_launch_agent_explains_next_login_and_removal(self):
        self.run_install()
        plist = self.launch_plist()
        plist.write_bytes(plist.read_bytes() + b"\n")
        err = io.StringIO()
        with redirect_stderr(err):
            self.run_install("--unlink")
        message = err.getvalue()
        self.assertIn("next login", message)
        self.assertIn("launchctl bootout gui/" + str(os.getuid()) + "/" + self.mod.LAUNCH_LABEL, message)
        self.assertIn("rm " + shlex.quote(str(plist)), message)

    def test_launch_agent_location_follows_the_profile_at_call_time(self):
        other = Path(self.tmp.name) / "other-home"
        self.assertEqual(
            self.mod.launch_agent_path(other),
            other / "Library/LaunchAgents" / (self.mod.LAUNCH_LABEL + ".plist"),
        )

    def test_tree_hash_never_follows_links_and_skips_secret_files(self):
        tree = Path(self.tmp.name) / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "a.md").write_text("one")
        (tree / "sub/loop").symlink_to(tree, target_is_directory=True)
        (tree / "self").symlink_to("self")  # a link to itself
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / ".env").write_text("TOKEN=" + "v" * 12)
        (tree / "cfg").symlink_to(outside / ".env")
        (tree / ".env").write_text("TOKEN=" + "w" * 12)
        (tree / "server.pem").write_text("pem")
        (tree / ".git").mkdir()
        (tree / ".git/config").write_text("x")
        first = self.mod.tree_sha256(tree)
        # Secret file content, a link's target content and .git never reach the hash.
        (outside / ".env").write_text("TOKEN=" + "z" * 12)
        (tree / ".env").write_text("TOKEN=" + "y" * 12)
        (tree / "server.pem").write_text("other")
        (tree / ".git/config").write_text("y")
        self.assertEqual(self.mod.tree_sha256(tree), first)
        # The link target string is hashed, so retargeting a link is a change.
        (tree / "cfg").unlink()
        (tree / "cfg").symlink_to(outside / "elsewhere")
        self.assertNotEqual(self.mod.tree_sha256(tree), first)
        (tree / "a.md").write_text("two")
        self.assertNotEqual(self.mod.tree_sha256(tree), first)

    def test_manifest_holds_only_paths_and_hashes_and_no_secret_file(self):
        skill = (
            self.external
            / ".understand-anything/repo/understand-anything-plugin/skills/understand"
        )
        secret_value = "sk-" + "live" + "-" + "Q7x" * 8
        (skill / ".env").write_text("KEY=" + secret_value + "\n")
        claude = self.profile / ".claude"
        claude.mkdir()
        (claude / "settings.json").write_text(
            json.dumps({"env": {"EXAMPLE_API_KEY": secret_value}})
        )
        self.assertEqual(self.run_install(), 0)
        raw = (self.profile / self.mod.JOURNAL_NAME).read_text()
        self.assertNotIn(secret_value, raw)
        self.assertNotIn("EXAMPLE_API_KEY", raw)
        journal = json.loads(raw)
        hexdigest = re.compile(r"^[0-9a-f]{64}$")
        for group in journal["manifest"].values():
            for path, entry in group.items():
                self.assertFalse(self.mod.secret_file(path), path)
                self.assertNotIn(".env", path)
                self.assertLessEqual(set(entry), {"kind", "target", "sha256", "source_sha256"})
                for key in ("sha256", "source_sha256"):
                    if key in entry:
                        self.assertRegex(entry[key], hexdigest)
        # The secret file was never hashed: changing it is not drift.
        (skill / ".env").write_text("KEY=changed\n")
        self.assertEqual(self.mod.manifest_drift(journal), [])

    def _installed_journal(self):
        self.assertEqual(self.run_install(), 0)
        return json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())

    def _drift(self, journal):
        return {item["path"]: item["drift"] for item in self.mod.manifest_drift(journal)}

    @unittest.skipIf(os.geteuid() == 0, "root reads mode-000 files")
    def test_unreadable_owned_file_is_unreadable_drift(self):
        journal = self._installed_journal()
        settings = self.profile / ".claude/settings.json"
        settings.chmod(0)
        self.addCleanup(settings.chmod, 0o644)
        self.assertEqual(self._drift(journal)[str(settings)], "unreadable")

    def test_undecodable_owned_file_is_unreadable_drift(self):
        journal = self._installed_journal()
        settings = self.profile / ".claude/settings.json"
        settings.write_bytes(b"\xff\xfe" + settings.read_bytes())
        self.assertEqual(self._drift(journal)[str(settings)], "unreadable")

    def test_unparseable_owned_json_is_unreadable_drift(self):
        journal = self._installed_journal()
        hooks = self.profile / ".codex/hooks.json"
        hooks.write_text(hooks.read_text()[:-5])
        self.assertEqual(self._drift(journal)[str(hooks)], "unreadable")
        hooks.write_text("[1, 2]")
        self.assertEqual(self._drift(journal)[str(hooks)], "unreadable")

    def test_markdown_end_before_start_is_unreadable_drift(self):
        journal = self._installed_journal()
        agents = self.profile / ".codex/AGENTS.md"
        text = agents.read_text()
        swapped = (
            text.replace(self.mod.START, "@@S@@")
            .replace(self.mod.END, self.mod.START)
            .replace("@@S@@", self.mod.END)
        )
        agents.write_text(swapped)
        self.assertEqual(self._drift(journal)[str(agents)], "unreadable")

    def test_deleted_file_and_removed_owned_entries_are_distinct(self):
        journal = self._installed_journal()
        agents = self.profile / ".codex/AGENTS.md"
        agents.write_text("only mine\n")
        hooks = self.profile / ".codex/hooks.json"
        hooks.unlink()
        drift = self._drift(journal)
        self.assertEqual(drift[str(agents)], "owned-removed")
        self.assertEqual(drift[str(hooks)], "missing")

    def test_classify_never_raises(self):
        weird = {"kind": "symlink", "target": "x", "source_sha256": "y"}
        with patch.object(self.mod, "tree_sha256", side_effect=RuntimeError("loop")):
            link = self.profile / "l"
            link.symlink_to("x")
            (self.profile / "x").mkdir()
            self.assertEqual(self.mod.classify(link, weird, {}), "unreadable")
        self.assertIn("unreadable", self.mod.DRIFT_CLASSES)
        self.assertNotIn("unreadable", self.mod.INFO_DRIFT)

    def test_failed_client_manifest_drops_stale_entries_and_marks_error(self):
        journal = self._installed_journal()
        self.assertIn("codex", journal["manifest"])
        original = self.mod.client_manifest

        def failing(client, *args):
            if client == "codex":
                raise RuntimeError("boom " + str(self.profile))
            return original(client, *args)

        with patch.object(self.mod, "client_manifest", side_effect=failing):
            self.assertEqual(self.run_install(), 0)
        raw = (self.profile / self.mod.JOURNAL_NAME).read_text()
        journal = json.loads(raw)
        self.assertNotIn("codex", journal["manifest"])
        self.assertTrue(journal["manifest"]["claude-code"])
        self.assertEqual(journal["manifest_error"], {"codex": "RuntimeError"})
        self.assertNotIn("boom", raw)
        out = io.StringIO()
        with redirect_stdout(out):
            self.run_install("--check")
        self.assertIn("Manifest error (codex): RuntimeError", out.getvalue())
        self.assertEqual(self.run_install(), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertNotIn("manifest_error", journal)
        self.assertIn("codex", journal["manifest"])

    def test_journal_is_written_even_if_manifest_step_raises(self):
        with patch.object(self.mod, "update_manifest", side_effect=TypeError("bad")):
            self.assertEqual(self.run_install(), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(journal["owner"], self.mod.OWNER)
        self.assertEqual(journal["manifest_error"], {"all": "TypeError"})

    def test_check_with_client_reports_only_that_client_and_shared(self):
        journal = self._installed_journal()
        (self.profile / ".claude/rules").unlink()
        (self.profile / ".codex/hooks.json").unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            self.run_install("--check", "--client", "codex")
        self.assertIn("Drift (missing): " + str(self.profile / ".codex/hooks.json"), out.getvalue())
        self.assertNotIn(".claude/rules", out.getvalue())
        self.assertEqual(len(self.mod.manifest_drift(journal)), 2)
        self.assertEqual(len(self.mod.manifest_drift(journal, ["codex", "shared"])), 1)

    def test_manifest_follows_client_homes(self):
        codex_home = self.profile / "codex-home"
        original = self.mod.client_home

        def homes(client, profile):
            return codex_home if client == "codex" else original(client, profile)

        with patch.object(self.mod, "client_home", side_effect=homes):
            self.assertEqual(self.run_install("--client", "codex"), 0)
            journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
            self.assertIn(str(codex_home / "hooks.json"), journal["manifest"]["codex"])
            self.assertIn(str(codex_home / "config.toml"), journal["manifest"]["codex"])
            self.assertEqual(self.mod.manifest_drift(journal), [])

    def test_collision_reported_without_overwrite(self):
        collision = self.profile / ".agents/skills/debug-helper"
        collision.mkdir(parents=True)
        (collision / "mine").write_text("keep")
        self.assertNotEqual(self.run_install("--client", "codex"), 0)
        self.assertEqual((collision / "mine").read_text(), "keep")

    def test_unlink_owned_only_and_archive_preserved(self):
        self.run_install()
        archive = self.profile / "project/.project-memory/data"
        archive.parent.mkdir(parents=True)
        archive.write_text("keep")
        self.assertEqual(self.run_install("--unlink"), 0)
        self.assertEqual(archive.read_text(), "keep")
        self.assertFalse((self.profile / ".agents/skills/project-context").exists())
        self.assertEqual(
            json.loads((self.profile / ".claude/settings.json").read_text())["hooks"],
            {},
        )

    def test_unlink_preserves_preexisting_canonical_link(self):
        link = self.profile / ".claude/rules"
        link.parent.mkdir(parents=True)
        link.symlink_to(ROOT / "home/rules", target_is_directory=True)
        self.run_install("--client", "claude-code")
        self.run_install("--client", "claude-code", "--unlink")
        self.assertTrue(link.is_symlink())

    def test_missing_client_blocks_activation(self):
        original = self.mod.shutil.which
        with patch.object(
            self.mod.shutil,
            "which",
            side_effect=lambda name: None if name == "codex" else original(name),
        ):
            self.assertNotEqual(self.run_install(), 0)
        self.assertFalse((self.profile / ".claude").exists())

    def test_claude_only_does_not_touch_codex(self):
        self.assertEqual(self.run_install("--client", "claude-code"), 0)
        self.assertFalse((self.profile / ".codex").exists())
        self.assertTrue((self.profile / ".claude/templates").is_symlink())

    def test_existing_skill_directory_is_a_preserved_collision(self):
        # No adoption of hand-written copies: an existing directory blocks activation.
        target = self.profile / ".agents/skills/debug-helper"
        shutil.copytree(ROOT / "home/skills/debug-helper", target)
        original = (target / "SKILL.md").read_bytes()
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install("--client", "codex"), 1)
        self.assertIn("Collision; preserved existing path: " + str(target), err.getvalue())
        self.assertFalse(target.is_symlink())
        self.assertEqual((target / "SKILL.md").read_bytes(), original)

    # --- stale owned links (a skill removed from the repository) ----------------------

    def stale_link(self, relative):
        """An owned link, recorded in the journal, whose source has since been removed."""
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install(), 0)
        source = Path(self.tmp.name) / "removed-skill"
        source.mkdir()
        link = self.profile / relative
        link.symlink_to(source, target_is_directory=True)
        journal_path = self.profile / self.mod.JOURNAL_NAME
        journal = json.loads(journal_path.read_text())
        journal["links"][str(link)] = str(source)
        journal_path.write_text(json.dumps(journal))
        source.rmdir()
        return link, journal_path

    def test_install_moves_aside_owned_links_whose_source_is_gone(self):
        for relative in (".agents/skills/doc-keeper", ".claude/skills/claude-mem-coexistence"):
            with self.subTest(relative=relative):
                link, journal_path = self.stale_link(relative)
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(self.run_install(), 0)
                self.assertFalse(link.is_symlink())
                self.assertIn("Moved aside stale owned link: " + str(link), out.getvalue())
                self.assertNotIn(str(link), json.loads(journal_path.read_text())["links"])
                aside = list((self.profile / ".project-context-backups").glob("*/" + link.name))
                self.assertEqual(len(aside), 1)
                self.assertTrue(aside[0].is_symlink())

    def test_check_reports_stale_owned_links_without_moving_them(self):
        link, journal_path = self.stale_link(".agents/skills/doc-keeper")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.run_install("--check")
        self.assertIn(
            "Stale owned link (source removed; install moves it aside): " + str(link),
            out.getvalue(),
        )
        self.assertTrue(link.is_symlink())
        self.assertIn(str(link), json.loads(journal_path.read_text())["links"])

    def test_dangling_links_the_installer_does_not_own_are_left_alone(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install(), 0)
        source = Path(self.tmp.name) / "users-own"
        source.mkdir()
        link = self.profile / ".agents/skills/users-own"
        link.symlink_to(source, target_is_directory=True)
        source.rmdir()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install(), 0)
        self.assertTrue(link.is_symlink())
        self.assertFalse((self.profile / ".project-context-backups").exists())

    def test_owned_link_repointed_by_the_user_is_not_pruned(self):
        link, _ = self.stale_link(".agents/skills/doc-keeper")
        link.unlink()
        elsewhere = Path(self.tmp.name) / "elsewhere"
        link.symlink_to(elsewhere, target_is_directory=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install(), 0)
        self.assertEqual(os.readlink(link), str(elsewhere))

    def test_cabinet_links_whose_source_is_gone_are_moved_aside(self):
        source = Path(self.tmp.name) / "gone"
        source.mkdir()
        link = self.profile / "cabinet/skills/gone"
        link.parent.mkdir(parents=True)
        link.symlink_to(source, target_is_directory=True)
        owned = {str(link): str(source)}
        source.rmdir()
        moved = self.mod.sync_links([], owned, profile=self.profile)
        self.assertFalse(link.is_symlink())
        self.assertEqual(owned, {})
        (aside,) = list((self.profile / ".project-context-backups").glob("*/gone"))
        self.assertTrue(aside.is_symlink())
        self.assertEqual(os.readlink(aside), str(source))
        self.assertEqual(moved, [(link, aside)])

    def test_moved_aside_links_never_collide(self):
        source = Path(self.tmp.name) / "gone"
        links = [
            self.profile / ".claude/skills/doc-keeper",
            self.profile / ".agents/skills/doc-keeper",
            self.profile / "cabinet/skills/doc-keeper",
        ]
        for link in links:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(source, target_is_directory=True)
        owned = {str(link): str(source) for link in links}
        with patch.object(self.mod.time, "time_ns", return_value=1):
            moved = self.mod.prune_stale_links(links[:2], self.profile, owned, {})
            moved += self.mod.prune_stale_links(links[2:], self.profile, owned, {})
        asides = [aside for _, aside in moved]
        self.assertEqual(len(set(asides)), 3)
        self.assertTrue(all(aside.is_symlink() for aside in asides))
        self.assertFalse(any(link.is_symlink() for link in links))
        self.assertEqual(owned, {})

    # --- capability manifest: derived from disk plus hand-written entries ---------------

    def test_manifest_covers_every_rule_skill_and_template_on_disk(self):
        manifest = self.mod.capability_manifest()
        sources = {item["id"]: item["source"] for item in manifest["capabilities"]}
        expected = {
            "rule." + p.stem: "home/rules/" + p.name for p in (ROOT / "home/rules").glob("*.md")
        }
        for path in (ROOT / "home/skills").glob("*/SKILL.md"):
            expected["skill." + path.parent.name] = path.relative_to(ROOT).as_posix()
        templates = ROOT / "templates"
        for path in templates.rglob("*"):
            if path.is_file():
                name = path.relative_to(templates).as_posix().replace("/", ".")
                expected["template." + name] = path.relative_to(ROOT).as_posix()
        self.assertIn("skill.browser-tools", expected)
        for identifier, source in expected.items():
            self.assertEqual(sources.get(identifier), source, identifier)
        for item in manifest["capabilities"]:
            self.assertTrue((ROOT / item["source"]).exists(), item["id"])
            self.assertEqual(set(item["clients"]), {"claude-code", "codex"}, item["id"])
            self.assertTrue(item["behavior"], item["id"])
        ids = [item["id"] for item in manifest["capabilities"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_hand_written_manifest_lists_only_what_cannot_be_derived(self):
        listed = json.loads(self.mod.CAPABILITY_MANIFEST.read_text())["capabilities"]
        derived = {item["id"]: item for item in self.mod.derived_capabilities()}
        for item in listed:
            if item["id"].split(".", 1)[0] in self.mod.DERIVED_KINDS:
                # Only a genuine override of a file still on disk.
                self.assertIn(item["id"], derived, item["id"])
                generated = derived[item["id"]]
                self.assertNotEqual(
                    (item["clients"], item["tested_status"]),
                    (generated["clients"], generated["tested_status"]),
                    item["id"],
                )
            self.assertTrue((ROOT / item["source"]).exists(), item["id"])

    def test_check_fails_on_a_stale_hand_written_entry(self):
        manifest = Path(self.tmp.name) / "capabilities.json"
        entry = {
            "id": "skill.removed",
            "source": "home/skills/removed/SKILL.md",
            "clients": {"claude-code": "x", "codex": "x"},
        }
        manifest.write_text(json.dumps({"capabilities": [entry]}))
        err = io.StringIO()
        with patch.object(self.mod, "CAPABILITY_MANIFEST", manifest), redirect_stderr(
            err
        ), redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install("--check"), 1)
        self.assertIn("Missing canonical capability: skill.removed", err.getvalue())

    def test_claude_settings_symlink_target_is_not_modified(self):
        target = self.profile / "canonical-settings.json"
        target.write_text('{"theme":"mine"}')
        settings = self.profile / ".claude/settings.json"
        settings.parent.mkdir()
        settings.symlink_to(target)
        self.run_install("--client", "claude-code")
        self.assertEqual(target.read_text(), '{"theme":"mine"}')
        self.assertFalse(settings.is_symlink())

    def test_governance_and_selected_mcp_are_bound(self):
        self.run_install("--client", "codex", "--mcp", "playwright")
        hooks = json.loads((self.profile / ".codex/hooks.json").read_text())["hooks"]
        self.assertTrue(
            any(
                "client-governance.sh" in h["command"]
                for group in hooks["SessionStart"]
                for h in group["hooks"]
            )
        )
        config = (self.profile / ".codex/config.toml").read_text()
        self.assertIn("[mcp_servers.playwright]", config)
        self.assertNotIn("[mcp_servers.firecrawl]", config)

    def test_selected_mcp_uninstall_preserves_foreign_registrations(self):
        config = self.profile / ".claude.json"
        original = {
            "mcpServers": {"my-server": {"command": "mine", "args": []}},
            "theme": "keep",
        }
        config.write_text(json.dumps(original))
        self.run_install("--client", "claude-code", "--mcp", "playwright")
        data = json.loads(config.read_text())
        self.assertIn("project-context", data["mcpServers"])
        self.assertIn("playwright", data["mcpServers"])
        self.run_install("--client", "claude-code", "--unlink")
        self.assertEqual(json.loads(config.read_text()), original)

    def test_codex_config_preserves_personal_settings_across_repeat(self):
        folder = self.profile / ".codex"
        folder.mkdir()
        config = folder / "config.toml"
        config.write_text(
            'model = "personal"\n[features]\nhooks = true\n[mcp_servers.mine]\ncommand = "mine"\n'
        )
        self.run_install("--client", "codex", "--mcp", "playwright")
        self.run_install("--client", "codex")
        text = config.read_text()
        self.assertEqual(text.count("[mcp_servers.project-context]"), 1)
        self.assertEqual(text.count("[mcp_servers.playwright]"), 1)
        self.assertEqual(text.count("[features]"), 1)
        self.assertIn('model = "personal"', text)
        self.assertIn("[mcp_servers.mine]", text)
        try:
            import tomllib
        except ImportError:
            return
        self.assertTrue(tomllib.loads(text)["features"]["hooks"])

    def test_governance_precise_ignores_and_preserves_user_blanket(self):
        project = self.profile / "git-project"
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        guard = ROOT / "home/hooks/gitignore-guard.sh"
        subprocess.run(
            ["bash", str(guard)], cwd=project, check=True, capture_output=True
        )
        ignore = project / ".gitignore"
        lines = ignore.read_text().splitlines()
        self.assertNotIn(".claude/", lines)
        self.assertIn(".project-memory/", lines)
        self.assertIn(".claude/settings.local.json", lines)
        ignore.write_text(ignore.read_text() + ".claude/\n")
        subprocess.run(
            ["bash", str(guard)], cwd=project, check=True, capture_output=True
        )
        self.assertIn(".claude/", ignore.read_text().splitlines())

    def test_governance_handles_git_directory_file(self):
        project = self.profile / "separate-project"
        subprocess.run(
            [
                "git",
                "init",
                "--separate-git-dir",
                str(self.profile / "control"),
                str(project),
            ],
            check=True,
            capture_output=True,
        )
        self.assertTrue((project / ".git").is_file())
        subprocess.run(
            ["bash", str(ROOT / "home/hooks/client-governance.sh"), "SessionStart"],
            cwd=project,
            check=True,
            capture_output=True,
        )
        self.assertIn(".project-memory/", (project / ".gitignore").read_text())

    def test_existing_runtime_symlink_keeps_stable_entrypoint(self):
        internal = self.profile / "uv-tool/bin/project-context"
        internal.parent.mkdir(parents=True)
        internal.write_text("#!/bin/sh\nexit 0\n")
        internal.chmod(0o755)
        self.binary.unlink()
        self.binary.symlink_to(internal)
        calls = []
        original = self.mod.subprocess.run

        def execute(command, **kwargs):
            if command[0] == "uv":
                calls.append(kwargs)
                return subprocess.CompletedProcess(command, 0)
            return original(command, **kwargs)

        with patch.object(self.mod.subprocess, "run", side_effect=execute):
            self.assertEqual(
                self.run_install("--client", "codex", "--install-runtime"), 0
            )
        self.assertEqual(calls[0]["env"]["UV_TOOL_BIN_DIR"], str(self.binary.parent))
        hooks = (self.profile / ".codex/hooks.json").read_text()
        self.assertIn(str(self.binary), hooks)
        self.assertNotIn(str(internal), hooks)
        self.assertIn(
            str(self.binary), (self.profile / ".codex/config.toml").read_text()
        )

    def test_governance_honors_existing_documentation_layout_and_prunes_state(self):
        project = self.profile / "documented-project"
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        for name in (
            "README.md",
            "AGENTS.md",
            "CHANGELOG.md",
            "docs/DECISIONS.md",
            "docs/ROADMAP.md",
            "docs/KNOWN_ISSUES.md",
        ):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("current documentation")
            os.utime(path, (1000, 1000))
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(),
        )
        self.assertEqual(check.stdout, "")
        for name in (
            ".project-memory/generated.py",
            ".venv/generated.py",
            "node_modules/generated.js",
        ):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("generated state")
            os.utime(path, (2000, 2000))
        stale = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-staleness.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(stale.stdout, "")
        (project / "source.py").write_text("real source")
        stale = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-staleness.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("[DOCS]", stale.stdout)

    def test_governance_accepts_adr_directory_for_decisions(self):
        project = self.profile / "adr-project"
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        for name in (
            "README.md",
            "AGENTS.md",
            "CHANGELOG.md",
            "docs/decisions/0001-first.md",
            "docs/ROADMAP.md",
            "docs/KNOWN_ISSUES.md",
        ):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("current documentation")
            os.utime(path, (1000, 1000))
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(),
        )
        self.assertEqual(check.stdout, "")
        source = project / "source.py"
        source.write_text("real source")
        os.utime(source, (2000, 2000))
        adr = project / "docs/decisions/0002-later.md"
        adr.write_text("a newer decision")
        os.utime(adr, (3000, 3000))
        stale = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-staleness.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(stale.stdout, "")

    def test_rewritten_private_configs_keep_their_mode(self):
        claude = self.profile / ".claude.json"
        claude.write_text("{}\n")
        claude.chmod(0o600)
        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('model = "x"\n')
        codex.chmod(0o600)
        self.run_install()
        self.assertEqual(claude.stat().st_mode & 0o777, 0o600)
        self.assertEqual(codex.stat().st_mode & 0o777, 0o600)

    def _codex_config_after_install(self, text):
        import tomllib

        config = self.profile / ".codex/config.toml"
        config.parent.mkdir(exist_ok=True)
        config.write_text(text)
        self.run_install()
        return tomllib.loads(config.read_text())

    def test_codex_quoted_tables_and_arrays_stay_valid_and_user_owned(self):
        parsed = self._codex_config_after_install(
            "[features]\n"
            'other = ["a"]\n'
            "hooks = false\n\n"
            '[mcp_servers."project-context"]\n'
            'command = "user-binary"\n'
            "args = []\n\n"
            '[mcp_servers."project-context".tools.claim_extraction]\n'
            'approval_mode = "prompt"\n'
        )
        self.assertIs(parsed["features"]["hooks"], False)
        server = parsed["mcp_servers"]["project-context"]
        self.assertEqual(server["command"], "user-binary")
        self.assertEqual(server["tools"]["claim_extraction"]["approval_mode"], "prompt")
        self.assertEqual(server["tools"]["complete_extraction"]["approval_mode"], "approve")

    def test_codex_dotted_feature_keys_stay_valid(self):
        parsed = self._codex_config_after_install("features.other = 1\n")
        self.assertEqual(parsed["features"], {"other": 1, "hooks": True})

    def test_runtime_missing_fails_before_activation(self):
        self.binary.unlink()
        self.assertNotEqual(self.run_install(), 0)
        self.assertFalse((self.profile / ".codex").exists())

    ENV_RULES = [
        "Read(.env)",
        "Read(.env.*)",
        "Read(!.env.example)",
        "Read(!.env.sample)",
        "Read(!.env.template)",
        "Edit(.env)",
        "Edit(.env.*)",
        "Edit(!.env.example)",
        "Edit(!.env.sample)",
        "Edit(!.env.template)",
    ]

    def assertEnvRulesOrdered(self, deny):
        positions = [deny.index(rule) for rule in self.ENV_RULES]
        self.assertEqual(positions, sorted(positions))
        for tool in ("Read", "Edit"):
            rule = deny.index(tool + "(.env.*)")
            for name in ("example", "sample", "template"):
                self.assertGreater(deny.index("%s(!.env.%s)" % (tool, name)), rule)
        self.assertFalse([e for e in deny if "//**/.env" in e])

    def test_env_deny_order_fresh_user_list_and_rerun(self):
        settings_path = self.profile / ".claude/settings.json"
        self.run_install()
        self.assertEnvRulesOrdered(json.loads(settings_path.read_text())["permissions"]["deny"])
        self.run_install()
        deny = json.loads(settings_path.read_text())["permissions"]["deny"]
        self.assertEnvRulesOrdered(deny)
        self.assertEqual(len(deny), len(set(deny)))
        self.run_install("--unlink")
        self.assertNotIn("permissions", json.loads(settings_path.read_text()))

    def test_env_deny_order_over_user_list(self):
        settings_path = self.profile / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        user = ["Bash(curl:*)", "Read(!.env.local)", "Read(.env)"]
        settings_path.write_text(json.dumps({"permissions": {"deny": list(user)}}))
        self.run_install()
        deny = json.loads(settings_path.read_text())["permissions"]["deny"]
        self.assertEqual(deny[:3], user)
        self.assertEnvRulesOrdered_over_user(deny)
        self.run_install()
        self.assertEqual(json.loads(settings_path.read_text())["permissions"]["deny"], deny)
        self.run_install("--unlink")
        self.assertEqual(json.loads(settings_path.read_text())["permissions"]["deny"], user)

    def assertEnvRulesOrdered_over_user(self, deny):
        # User already owns Read(.env); ours must still keep rule-before-carve-out order.
        for tool in ("Read", "Edit"):
            rule = deny.index(tool + "(.env.*)")
            for name in ("example", "sample", "template"):
                self.assertGreater(deny.index("%s(!.env.%s)" % (tool, name)), rule)
        self.assertGreater(deny.index("Edit(.env.*)"), deny.index("Edit(.env)"))

    def test_security_settings_are_owned_and_removable(self):
        settings_path = self.profile / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(
            json.dumps({"permissions": {"deny": ["Bash(curl:*)"]}, "cleanupPeriodDays": 60})
        )
        self.run_install()
        settings = json.loads(settings_path.read_text())
        deny = settings["permissions"]["deny"]
        self.assertIn("Bash(curl:*)", deny)
        self.assertEnvRulesOrdered(deny)
        self.assertEqual(settings["cleanupPeriodDays"], 60)  # user value kept
        self.assertEqual(settings["env"]["DISABLE_FEEDBACK_COMMAND"], "1")
        pre = settings["hooks"]["PreToolUse"]
        self.assertTrue(any(h.get("onFailure") == "block" for g in pre for h in g["hooks"]))
        stop = settings["hooks"]["Stop"]
        self.assertTrue(any(h.get("timeout") == 360 for g in stop for h in g["hooks"]))
        self.run_install()
        again = json.loads(settings_path.read_text())
        self.assertEqual(again["permissions"]["deny"].count("Read(.env)"), 1)
        self.run_install("--unlink")
        after = json.loads(settings_path.read_text())
        self.assertEqual(after["permissions"]["deny"], ["Bash(curl:*)"])
        self.assertEqual(after["cleanupPeriodDays"], 60)
        self.assertNotIn("DISABLE_FEEDBACK_COMMAND", after.get("env", {}))

    def test_codex_stop_handler_has_timeout_without_onfailure(self):
        self.run_install()
        hooks = json.loads((self.profile / ".codex/hooks.json").read_text())["hooks"]
        stop = [h for g in hooks["Stop"] for h in g["hooks"]]
        self.assertTrue(any(h.get("timeout") == 360 for h in stop))
        every = [h for groups in hooks.values() for g in groups for h in g["hooks"]]
        self.assertFalse(any("onFailure" in h for h in every))

    def test_default_retention_is_added_when_unset(self):
        self.run_install()
        settings = json.loads((self.profile / ".claude/settings.json").read_text())
        self.assertEqual(settings["cleanupPeriodDays"], 14)

    def test_codex_shell_environment_policy_is_managed(self):
        import tomllib

        self.run_install()
        config = (self.profile / ".codex/config.toml").read_text()
        parsed = tomllib.loads(config)
        self.assertIs(parsed["shell_environment_policy"]["ignore_default_excludes"], False)
        self.run_install("--unlink")
        self.assertNotIn("shell_environment_policy", (self.profile / ".codex/config.toml").read_text())

    def test_existing_codex_shell_policy_is_user_owned(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('[shell_environment_policy]\ninherit = "core"\n')
        self.run_install()
        parsed = tomllib.loads(codex.read_text())
        self.assertEqual(parsed["shell_environment_policy"], {"inherit": "core"})

    def test_codex_inline_shell_policy_table_is_user_owned(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('shell_environment_policy = { inherit = "core" }\n')
        self.run_install()
        parsed = tomllib.loads(codex.read_text())
        self.assertEqual(parsed["shell_environment_policy"], {"inherit": "core"})

    def test_codex_doc_limit_is_owned_and_removable(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "x"\n')
        self.run_install()
        parsed = tomllib.loads(codex.read_text())
        self.assertEqual(parsed["project_doc_max_bytes"], 65536)
        self.assertNotIn("project_doc_max_bytes", parsed["mcp_servers"]["other"])
        self.assertEqual(parsed["model"], "gpt-5")
        self.run_install()
        self.assertEqual(codex.read_text().count("project_doc_max_bytes"), 1)
        self.run_install("--unlink")
        after = tomllib.loads(codex.read_text())
        self.assertNotIn("project_doc_max_bytes", after)
        self.assertEqual(after["model"], "gpt-5")
        self.assertEqual(after["mcp_servers"]["other"], {"command": "x"})

    def test_user_codex_doc_limit_is_user_owned(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text("project_doc_max_bytes = 32768\n")
        self.run_install()
        self.assertNotIn("project-context:doc-limit", codex.read_text())
        self.assertEqual(tomllib.loads(codex.read_text())["project_doc_max_bytes"], 32768)
        self.run_install("--unlink")
        self.assertEqual(tomllib.loads(codex.read_text())["project_doc_max_bytes"], 32768)

    def test_doc_limit_in_a_codex_profile_table_does_not_count_as_root(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text("[profiles.work]\nproject_doc_max_bytes = 1024\n")
        self.run_install()
        parsed = tomllib.loads(codex.read_text())
        self.assertEqual(parsed["project_doc_max_bytes"], 65536)
        self.assertEqual(parsed["profiles"]["work"]["project_doc_max_bytes"], 1024)

    def test_claude_only_install_leaves_codex_config_alone(self):
        self.run_install("--client", "claude-code")
        self.assertFalse((self.profile / ".codex/config.toml").exists())

    def test_unlink_on_empty_profile_creates_no_files(self):
        self.run_install("--unlink")
        self.assertFalse((self.profile / ".claude/settings.json").exists())
        self.assertFalse((self.profile / ".codex/config.toml").exists())

    def test_install_then_unlink_restores_settings_without_permissions(self):
        settings_path = self.profile / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        original = {"model": "x", "env": {}}
        settings_path.write_text(json.dumps(original))
        self.run_install()
        self.run_install("--unlink")
        restored = json.loads(settings_path.read_text())
        restored.pop("hooks", None)  # empty hooks object is pre-existing unlink behaviour
        self.assertEqual(restored, original)

    def test_install_then_unlink_keeps_user_empty_containers(self):
        settings_path = self.profile / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        original = {"permissions": {"deny": [], "allow": []}}
        settings_path.write_text(json.dumps(original))
        self.run_install()
        self.run_install("--unlink")
        restored = json.loads(settings_path.read_text())
        restored.pop("hooks", None)
        self.assertEqual(restored, original)

    def test_doc_check_runs_rules_budget_and_changelog_checks(self):
        project = self.profile / "checked-project"
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        for name in (
            "README.md",
            "AGENTS.md",
            "CHANGELOG.md",
            "docs/DECISIONS.md",
            "docs/ROADMAP.md",
            "docs/KNOWN_ISSUES.md",
        ):
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("current documentation")
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(self.runtime_stub()),
        )
        self.assertIn("STUB rules-budget --text", check.stdout)
        self.assertIn("STUB changelog-check --text CHANGELOG.md", check.stdout)

    def test_doc_check_reports_rules_budget_outside_projects(self):
        outside = self.profile / "scratch"
        outside.mkdir()
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=outside,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(self.runtime_stub()),
        )
        self.assertEqual(check.stdout, "STUB rules-budget --text\n")

    def test_doc_check_without_runtime_stays_quiet(self):
        outside = self.profile / "scratch"
        outside.mkdir()
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=outside,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(),
        )
        self.assertEqual(check.stdout, "")

    def test_doc_check_skips_changelog_check_without_changelog(self):
        project = self.profile / "no-changelog-project"
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        (project / "README.md").write_text("current documentation")
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=project,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(self.runtime_stub()),
        )
        self.assertIn("STUB rules-budget --text", check.stdout)
        self.assertNotIn("changelog-check", check.stdout)

    def test_doc_check_runs_runtime_whose_path_contains_a_space(self):
        outside = self.profile / "scratch"
        outside.mkdir()
        spaced = self.profile / "bin dir/project-context"
        spaced.parent.mkdir()
        spaced.write_text('#!/bin/sh\necho "STUB $*"\n')
        spaced.chmod(0o755)
        check = subprocess.run(
            ["bash", str(ROOT / "home/hooks/doc-check.sh")],
            cwd=outside,
            check=True,
            capture_output=True,
            text=True,
            env=self.doc_hook_env(spaced),
        )
        self.assertEqual(check.stdout, "STUB rules-budget --text\n")

    def test_client_home_follows_env_only_for_the_real_home(self):
        profile = self.profile.resolve()
        env = {
            "CLAUDE_CONFIG_DIR": str(profile / "moved-claude"),
            "CODEX_HOME": str(profile / ".codex-spaces/acme"),
        }
        with patch.dict(os.environ, env):
            self.assertEqual(self.mod.client_home("claude-code", profile), profile / ".claude")
            with patch.dict(os.environ, {"HOME": str(profile)}):
                self.assertEqual(
                    self.mod.client_home("claude-code", profile), profile / "moved-claude"
                )
                # A cabinet is never treated as the main folder.
                self.assertEqual(self.mod.client_home("codex", profile), profile / ".codex")

    def test_authored_hooks_resolve_the_claude_folder(self):
        text = (ROOT / "home/settings.json").read_text()
        self.assertNotIn("~/.claude/", text)
        self.assertIn("${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/", text)

    def make_space(self, folder, space_id, kind="company"):
        root = self.profile / "Work" / folder
        root.mkdir(parents=True)
        (root / ".company").write_text(
            'id = "%s"\nname = "%s"\nkind = "%s"\n' % (space_id, folder, kind)
        )
        return root

    def install_with_profiles(self, supported=True, *args):
        with patch.object(self.mod, "codex_profiles_supported", return_value=supported):
            return self.run_install(*args)

    def test_spaces_generate_walls_cabinets_and_unlink_cleanly(self):
        acme = self.make_space("Acme", "acme")
        beta = self.make_space("Beta", "beta")
        self.assertEqual(self.install_with_profiles(), 0)
        settings = json.loads((acme / ".claude/settings.json").read_text())
        permissions = settings["permissions"]
        self.assertTrue(permissions["blockReadsOutsideWorkingDirectories"])
        self.assertTrue(permissions["blockWritesOutsideWorkingDirectories"])
        self.assertIn("Read(//" + str(beta).lstrip("/") + "/**)", permissions["deny"])
        # Review 9 (I1): the legacy Personal entry is written only when that folder exists.
        personal = str(self.profile / "Work/Personal").lstrip("/")
        self.assertNotIn("Cd(//" + personal + "/**)", permissions["deny"])
        self.assertNotIn("sandbox", settings)
        main_toml = (self.profile / ".codex/config.toml").read_text()
        self.assertIn("[permissions.space-acme.filesystem]", main_toml)
        self.assertIn('default_permissions = "space-acme"', (acme / ".codex/config.toml").read_text())
        envrc = (acme / ".envrc").read_text()
        self.assertIn("export CLAUDE_CONFIG_DIR=" + str(self.profile / ".claude-spaces/acme"), envrc)
        self.assertIn("export CODEX_HOME=" + str(self.profile / ".codex-spaces/acme"), envrc)
        cabinet = self.profile / ".claude-spaces/acme"
        self.assertTrue((cabinet / "rules").is_symlink())
        self.assertTrue((cabinet / "skills/project-context").is_symlink())
        self.assertEqual((cabinet / "CLAUDE.md").resolve(), ROOT / "home/CLAUDE.md")
        cabinet_settings = json.loads((cabinet / "settings.json").read_text())
        self.assertIn(str(acme), cabinet_settings["permissions"]["additionalDirectories"])
        self.assertIn("PreToolUse", cabinet_settings["hooks"])
        servers = json.loads((cabinet / ".claude.json").read_text())["mcpServers"]
        self.assertIn("project-context", servers)
        codex_cabinet = self.profile / ".codex-spaces/acme"
        cabinet_toml = (codex_cabinet / "config.toml").read_text()
        self.assertTrue(
            cabinet_toml.startswith("# project-context:space-select:start\ndefault_permissions")
        )
        self.assertIn("[permissions.space-acme]", cabinet_toml)
        self.assertIn("PreToolUse", json.loads((codex_cabinet / "hooks.json").read_text())["hooks"])
        names = (".claude/settings.json", ".codex/config.toml", ".envrc")
        first = [(acme / name).read_bytes() for name in names]
        self.assertEqual(self.install_with_profiles(), 0)
        self.assertEqual(first, [(acme / name).read_bytes() for name in names])
        self.assertEqual(self.run_install("--unlink"), 0)
        for name in names:
            self.assertFalse((acme / name).exists(), name)
        self.assertFalse((cabinet / "rules").exists())
        self.assertNotIn("space-acme", (self.profile / ".codex/config.toml").read_text())
        self.assertTrue((acme / ".company").exists())

    def test_user_entries_in_company_files_are_preserved(self):
        acme = self.make_space("Acme", "acme")
        self.make_space("Beta", "beta")
        (acme / ".claude").mkdir()
        (acme / ".claude/settings.json").write_text(json.dumps({
            "permissions": {
                "blockReadsOutsideWorkingDirectories": False,
                "deny": ["Read(//mine/**)"],
            }
        }))
        (acme / ".codex").mkdir()
        (acme / ".codex/config.toml").write_text('default_permissions = "mine"\n')
        self.install_with_profiles()
        permissions = json.loads((acme / ".claude/settings.json").read_text())["permissions"]
        self.assertFalse(permissions["blockReadsOutsideWorkingDirectories"])
        self.assertIn("Read(//mine/**)", permissions["deny"])
        selection = (acme / ".codex/config.toml").read_text()
        self.assertNotIn('default_permissions = "space-acme"', selection)
        self.run_install("--unlink")
        permissions = json.loads((acme / ".claude/settings.json").read_text())["permissions"]
        self.assertEqual(permissions["deny"], ["Read(//mine/**)"])
        self.assertEqual((acme / ".codex/config.toml").read_text(), 'default_permissions = "mine"\n')

    def test_codex_profile_refusal_falls_back_to_workspace_write(self):
        acme = self.make_space("Acme", "acme")
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.install_with_profiles(False)
        selection = (acme / ".codex/config.toml").read_text()
        self.assertIn('sandbox_mode = "workspace-write"', selection)
        self.assertIn("sandbox_workspace_write.writable_roots", selection)
        self.assertNotIn("space-acme", (self.profile / ".codex/config.toml").read_text())
        self.assertIn("workspace-write", out.getvalue())
        # Contract: the fallback walls writes only, and the installer says so plainly.
        self.assertIn("can still read other companies", out.getvalue())

    def test_removed_space_disappears_from_every_wall(self):
        acme = self.make_space("Acme", "acme")
        beta = self.make_space("Beta", "beta")
        self.install_with_profiles()
        (beta / ".company").unlink()
        self.install_with_profiles()
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        # Review 9 (I1): without its marker Beta is a personal folder of the work root, so it
        # stays denied once, as a personal location (no duplicate space entry).
        beta_rule = "Read(//" + str(beta).lstrip("/") + "/**)"
        self.assertEqual(deny.count(beta_rule), 1)
        self.assertFalse((beta / ".claude/settings.json").exists())
        self.assertNotIn("space-beta", (self.profile / ".codex/config.toml").read_text())

    def test_spaces_respect_the_client_selector_and_spaces_only(self):
        acme = self.make_space("Acme", "acme")
        self.assertEqual(self.install_with_profiles(True, "--client", "codex"), 0)
        self.assertFalse((acme / ".claude").exists())
        self.assertFalse((self.profile / ".claude-spaces").exists())
        beta = self.make_space("Beta", "beta")
        with patch.object(self.mod, "codex_profiles_supported", return_value=True):
            code = self.mod.main([
                "--profile-root", str(self.profile),
                "--capability-root", str(self.external),
                "--runtime-command", str(self.binary),
                "--spaces-only",
            ])
        self.assertEqual(code, 0)
        self.assertTrue((beta / ".claude/settings.json").exists())

    def test_profile_probe_without_codex_is_permissive(self):
        with patch.object(self.mod.shutil, "which", return_value=None):
            self.assertTrue(self.mod.codex_profiles_supported(self.profile, "space-x", self.profile))

    def test_claude_wall_values_nest_under_permissions(self):
        acme = self.make_space("Acme", "acme")
        self.install_with_profiles()
        for path in (acme / ".claude/settings.json", self.profile / ".claude-spaces/acme/settings.json"):
            settings = json.loads(path.read_text())
            for key in ("blockReadsOutsideWorkingDirectories", "blockWritesOutsideWorkingDirectories"):
                self.assertNotIn(key, settings)
                self.assertIs(settings["permissions"][key], True)
            self.assertNotIn("deny", settings)
            self.assertNotIn("additionalDirectories", settings)
        main = json.loads((self.profile / ".claude/settings.json").read_text())
        self.assertNotIn("blockReadsOutsideWorkingDirectories", main.get("permissions", {}))

    def test_claude_state_file_follows_the_client_folder(self):
        state_file = self.mod.claude_state_file
        self.assertEqual(state_file(self.profile / ".claude", self.profile), self.profile / ".claude.json")
        cabinet = self.mod.space_layout().cabinet("claude-code", self.profile, "acme")
        self.assertEqual(state_file(cabinet, self.profile), cabinet / ".claude.json")
        moved = self.profile / "moved-claude"
        with patch.dict(os.environ, {"HOME": str(self.profile), "CLAUDE_CONFIG_DIR": str(moved)}):
            home = self.mod.client_home("claude-code", self.profile)
        self.assertEqual(state_file(home, self.profile), moved / ".claude.json")

    def test_cabinet_mcp_registration_lands_in_the_cabinet_state_file(self):
        self.make_space("Acme", "acme")
        self.install_with_profiles()
        cabinet = self.profile / ".claude-spaces/acme"
        servers = json.loads((cabinet / ".claude.json").read_text())["mcpServers"]
        self.assertEqual(servers["project-context"]["command"], str(self.binary))
        self.assertFalse((self.profile / ".claude-spaces/.claude.json").exists())
        journal = json.loads((self.profile / ".project-context-install.json").read_text())
        self.assertIn("project-context", journal["spaces"]["acme"]["claude_cabinet"]["mcp"]["claude-code"])

    def test_codex_selection_keys_parse_at_root_and_modes_exclude_each_other(self):
        import tomllib

        acme = self.make_space("Acme", "acme")
        (acme / ".codex").mkdir()
        (acme / ".codex/config.toml").write_text('[profiles.fast]\nmodel = "x"\n')
        company = acme / ".codex/config.toml"
        cabinet = self.profile / ".codex-spaces/acme/config.toml"
        main = self.profile / ".codex/config.toml"
        self.install_with_profiles()
        parsed = tomllib.loads(company.read_text())
        self.assertEqual(parsed["default_permissions"], "space-acme")
        self.assertEqual(parsed["profiles"], {"fast": {"model": "x"}})
        parsed = tomllib.loads(cabinet.read_text())
        self.assertEqual(parsed["default_permissions"], "space-acme")
        self.assertNotIn("sandbox_mode", parsed)
        self.assertNotIn("sandbox_workspace_write", parsed)
        self.assertEqual(parsed["permissions"]["space-acme"]["filesystem"][str(acme)], "write")
        parsed = tomllib.loads(main.read_text())
        self.assertEqual(parsed["permissions"]["space-acme"]["filesystem"][str(acme)], "write")
        # Codex refuses profiles without a default; the main config names the built-in one.
        self.assertEqual(parsed["default_permissions"], ":workspace")
        # Switching to the fallback replaces the selection; the two modes never coexist.
        self.install_with_profiles(False)
        for path in (company, cabinet):
            parsed = tomllib.loads(path.read_text())
            self.assertEqual(parsed["sandbox_mode"], "workspace-write")
            self.assertEqual(parsed["sandbox_workspace_write"]["writable_roots"], [str(acme)])
            self.assertNotIn("default_permissions", parsed)
            self.assertNotIn("space-acme", parsed.get("permissions", {}))
        self.assertNotIn("permissions", tomllib.loads(main.read_text()))
        self.assertNotIn("default_permissions", tomllib.loads(main.read_text()))
        self.assertEqual(tomllib.loads(company.read_text())["profiles"], {"fast": {"model": "x"}})

    def test_user_key_of_the_other_codex_mode_is_kept_and_reported(self):
        import tomllib

        acme = self.make_space("Acme", "acme")
        company = acme / ".codex/config.toml"
        cabinet = self.profile / ".codex-spaces/acme/config.toml"
        company.parent.mkdir()
        company.write_text('sandbox_mode = "read-only"\n')
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        self.assertEqual(company.read_text(), 'sandbox_mode = "read-only"\n')
        self.assertNotIn("default_permissions", tomllib.loads(cabinet.read_text()))
        self.assertIn(str(company) + " sets sandbox_mode", out.getvalue())
        company.write_text('default_permissions = "mine"\n')
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(False), 0)
        self.assertEqual(company.read_text(), 'default_permissions = "mine"\n')
        self.assertNotIn("sandbox_mode", tomllib.loads(cabinet.read_text()))
        self.assertIn(str(company) + " sets default_permissions", out.getvalue())

    def test_company_walls_name_every_personal_location(self):
        # Review 9 (I1): personal repos and files in the work root, the legacy Personal folder
        # when it exists, and registered personal repos outside the work root are all denied.
        acme = self.make_space("Acme", "acme")
        work = self.profile / "Work"
        (work / "mine/.project-memory/people").mkdir(parents=True)
        (work / "Personal").mkdir()
        (work / "todo.txt").write_text("x\n")
        outside = self.profile / "elsewhere/side"
        outside.mkdir(parents=True)
        registry = self.profile / ".local/share/project-context/registry.sqlite"
        registry.parent.mkdir(parents=True)
        with sqlite3.connect(registry) as db:
            db.execute("CREATE TABLE projects(project_id TEXT PRIMARY KEY,root TEXT,name TEXT)")
            db.execute("INSERT INTO projects VALUES('1',?,'side')", (str(outside),))
            db.execute("INSERT INTO projects VALUES('2',?,'web')", (str(acme / "web"),))
        self.assertEqual(self.install_with_profiles(), 0)
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        cabinet = self.profile / ".claude-spaces/acme/settings.json"
        cabinet_deny = json.loads(cabinet.read_text())["permissions"]["deny"]
        for path in (work / "mine", work / "Personal", outside):
            rule = "Read(//" + str(path).lstrip("/") + "/**)"
            self.assertIn(rule, deny)
            self.assertIn(rule, cabinet_deny)
        self.assertIn("Read(//" + str(work / "todo.txt").lstrip("/") + ")", deny)
        self.assertFalse(any("/Acme" in rule for rule in deny))
        main = (self.profile / ".codex/config.toml").read_text()
        self.assertIn(json.dumps(str(work / "mine")) + ' = "deny"', main)
        self.assertIn(json.dumps(str(outside)) + ' = "deny"', main)
        # A repo cloned later is added by the next run (space new, register, retire, install).
        (work / "later").mkdir()
        self.assertEqual(self.install_with_profiles(), 0)
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        self.assertIn("Read(//" + str(work / "later").lstrip("/") + "/**)", deny)

    def test_unsafe_folder_is_left_out_while_other_spaces_keep_walls(self):
        gamma = self.make_space("Ga*mma", "gamma")
        acme = self.make_space("Acme", "acme")
        beta = self.make_space("Beta", "beta")
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        self.assertIn("Read(//" + str(beta).lstrip("/") + "/**)", deny)
        self.assertFalse(any("Ga*mma" in rule for rule in deny))
        main = (self.profile / ".codex/config.toml").read_text()
        self.assertIn("[permissions.space-acme.filesystem]", main)
        self.assertNotIn("Ga*mma", main)
        self.assertNotIn("space-gamma", main)
        self.assertFalse((gamma / ".claude/settings.json").exists())
        self.assertIn("left out of every space wall: " + str(gamma), out.getvalue())
        self.assertIn("space gamma: native walls not written", out.getvalue())
        self.assertIn("no native walls yet", out.getvalue())
        self.assertEqual(self.run_install("--unlink"), 0)
        for path in (acme / ".claude/settings.json", acme / ".envrc", gamma / ".envrc"):
            self.assertFalse(path.exists(), path)

    def test_space_renamed_to_an_unsafe_name_keeps_its_previous_walls(self):
        acme = self.make_space("Acme", "acme")
        self.make_space("Beta", "beta")
        self.install_with_profiles()
        before = (acme / ".claude/settings.json").read_bytes()
        moved = acme.with_name("Ac*me")
        acme.rename(moved)
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        self.assertIn("space acme: native walls not written", out.getvalue())
        self.assertIn("previous walls stay in place", out.getvalue())
        self.assertEqual((moved / ".claude/settings.json").read_bytes(), before)

    def test_malformed_company_settings_skip_the_space_and_journal_is_kept(self):
        acme = self.make_space("Acme", "acme")
        settings = acme / ".claude/settings.json"
        settings.parent.mkdir()
        for content in ('{"permissions": []}', "[1]", '{"permissions": {"deny": "x"}}', "{oops"):
            settings.write_text(content)
            journal = self.profile / ".project-context-install.json"
            if journal.exists():
                self.assertEqual(self.run_install("--unlink"), 0)
                journal.unlink()
            out = io.StringIO()
            with patch("sys.stdout", out):
                self.assertEqual(self.install_with_profiles(), 0)
            self.assertEqual(settings.read_text(), content)
            self.assertIn("space acme: " + str(settings), out.getvalue())
            self.assertTrue(journal.exists())
            self.assertFalse((acme / ".envrc").exists())
        self.assertEqual(self.run_install("--unlink"), 0)
        self.assertFalse((self.profile / ".agents/skills/project-context").exists())
        self.assertEqual(json.loads((self.profile / ".claude/settings.json").read_text())["hooks"], {})
        self.assertEqual(settings.read_text(), "{oops")

    def test_unexpected_error_in_a_space_is_reported_and_journal_saved(self):
        self.make_space("Acme", "acme")
        with patch.object(self.mod, "_claude_cabinet", side_effect=KeyError("boom")):
            out = io.StringIO()
            with patch("sys.stdout", out):
                self.assertEqual(self.install_with_profiles(), 0)
        self.assertIn("space acme: not fully configured", out.getvalue())
        self.assertTrue((self.profile / ".project-context-install.json").exists())

    def test_main_config_with_space_profiles_names_a_default_profile(self):
        # Codex refuses to load a config that defines [permissions] profiles without
        # default_permissions; the main config gets the built-in :workspace default.
        self.make_space("Acme", "acme")
        self.assertEqual(self.install_with_profiles(), 0)
        main = self.profile / ".codex/config.toml"
        text = main.read_text()
        self.assertIn("[permissions.space-acme.filesystem]", text)
        self.assertTrue(
            text.startswith(
                "# project-context:space-default:start\n"
                'default_permissions = ":workspace"\n'
            ),
            text[:120],
        )
        self.assertEqual(self.run_install("--unlink"), 0)
        after = main.read_text() if main.exists() else ""
        self.assertNotIn("default_permissions", after)
        self.assertNotIn("space-acme", after)

    def test_user_default_permissions_in_main_config_is_kept(self):
        self.make_space("Acme", "acme")
        main = self.profile / ".codex/config.toml"
        main.parent.mkdir(parents=True, exist_ok=True)
        main.write_text('default_permissions = ":read-only"\n')
        self.assertEqual(self.install_with_profiles(), 0)
        text = main.read_text()
        self.assertNotIn("space-default", text)
        self.assertEqual(text.count("default_permissions"), 1)
        self.assertIn('default_permissions = ":read-only"', text)

    def test_main_config_without_space_profiles_gets_no_default(self):
        self.make_space("Acme", "acme")
        self.assertEqual(self.install_with_profiles(False), 0)
        main = self.profile / ".codex/config.toml"
        self.assertNotIn("default_permissions", main.read_text() if main.exists() else "")

    def test_malformed_main_profiles_block_is_reported(self):
        self.make_space("Acme", "acme")
        self.install_with_profiles()
        main = self.profile / ".codex/config.toml"
        main.write_text(main.read_text().replace("# project-context:space-profiles:end\n", ""))
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        self.assertIn(str(main) + " not updated", out.getvalue())

    def snapshot(self):
        result = {}
        for path in sorted(Path(self.tmp.name).rglob("*")):
            if path.is_symlink():
                result[str(path)] = "link:" + os.readlink(str(path))
            elif path.is_file():
                result[str(path)] = path.read_bytes()
            else:
                result[str(path)] = "dir"
        return result

    def test_spaces_only_dry_run_and_check_write_nothing(self):
        self.make_space("Acme", "acme")
        self.install_with_profiles()
        self.make_space("Beta", "beta")
        before = self.snapshot()
        for flag in ("--dry-run", "--check"):
            out = io.StringIO()
            with patch("sys.stdout", out):
                self.assertEqual(self.install_with_profiles(True, "--spaces-only", flag), 0)
            self.assertIn("would configure space beta", out.getvalue())
            with patch("sys.stdout", io.StringIO()):
                self.install_with_profiles(True, "--spaces-only", "--unlink", flag)
            self.assertEqual(before, self.snapshot())

    def test_removal_with_a_vanished_root_creates_nothing(self):
        self.make_space("Acme", "acme")
        beta = self.make_space("Beta", "beta")
        self.install_with_profiles()
        elsewhere = self.profile / "Elsewhere"
        elsewhere.mkdir()
        beta.rename(elsewhere / "Beta")
        self.assertEqual(self.install_with_profiles(True, "--client", "codex"), 0)
        self.assertFalse(beta.exists())
        self.assertEqual(self.run_install("--unlink"), 0)
        self.assertFalse(beta.exists())
        journal = json.loads((self.profile / ".project-context-install.json").read_text())
        self.assertNotIn("spaces", journal)

    def test_renamed_space_unlinks_back_to_the_users_folder(self):
        acme = self.make_space("Acme", "acme")
        self.install_with_profiles()
        renamed = acme.with_name("AcmeNew")
        acme.rename(renamed)
        self.assertEqual(self.install_with_profiles(), 0)
        settings = json.loads((renamed / ".claude/settings.json").read_text())
        self.assertTrue(settings["permissions"]["blockReadsOutsideWorkingDirectories"])
        self.assertEqual(self.run_install("--unlink"), 0)
        self.assertEqual(
            sorted(str(p.relative_to(renamed)) for p in renamed.rglob("*")), [".company"]
        )

    def test_symlinked_company_files_are_left_alone(self):
        acme = self.make_space("Acme", "acme")
        dotfiles = self.profile / "dotfiles"
        dotfiles.mkdir()
        targets = {".envrc": "export FOO=1\n", ".claude/settings.json": '{"theme": "x"}'}
        for name, content in targets.items():
            (dotfiles / name.replace("/", "_")).write_text(content)
            (acme / name).parent.mkdir(exist_ok=True)
            (acme / name).symlink_to(dotfiles / name.replace("/", "_"))
        (acme / ".codex").symlink_to(dotfiles, target_is_directory=True)
        (dotfiles / "config.toml").write_text("# mine\n")
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        for name in (".envrc", ".claude/settings.json"):
            self.assertTrue((acme / name).is_symlink())
        self.assertTrue((acme / ".codex").is_symlink())
        self.assertEqual((dotfiles / "config.toml").read_text(), "# mine\n")
        for name, content in targets.items():
            self.assertEqual((dotfiles / name.replace("/", "_")).read_text(), content)
        self.assertIn(str(acme / ".envrc") + " is a symlink", out.getvalue())
        self.assertIn("add by hand", out.getvalue())
        self.assertIn(str(acme / ".codex/config.toml") + " is a symlink", out.getvalue())
        self.assertEqual(self.run_install("--unlink"), 0)
        for name in (".envrc", ".claude/settings.json"):
            self.assertTrue((acme / name).is_symlink())
        for name, content in targets.items():
            self.assertEqual((dotfiles / name.replace("/", "_")).read_text(), content)
        self.assertEqual((dotfiles / "config.toml").read_text(), "# mine\n")

    def test_block_removal_is_byte_exact(self):
        acme = self.make_space("Acme", "acme")
        (acme / ".codex").mkdir()
        originals = {
            acme / ".envrc": "export FOO=1\n",
            acme / ".codex/config.toml": "\n# mine\n[x]\na = 1\n",
        }
        for path, content in originals.items():
            path.write_text(content)
        self.install_with_profiles()
        self.install_with_profiles()
        self.run_install("--unlink")
        for path, content in originals.items():
            self.assertEqual(path.read_text(), content, path)
        (acme / ".envrc").write_text("export FOO=1")
        self.install_with_profiles()
        self.run_install("--unlink")
        self.assertEqual((acme / ".envrc").read_text(), "export FOO=1")
        # The managed-block writer itself, for a cabinet/main-style appended block.
        path = self.profile / "plain.toml"
        path.write_text('model = "x"\n\n[a]\nb = 1')
        state = {}
        self.mod.managed_lines(path, "space-profiles", ["[c]", "d = 1"], state)
        self.mod.managed_lines(path, "space-profiles", ["[c]", "d = 2"], state)
        self.mod.managed_lines(path, "space-profiles", [], state, True)
        self.assertEqual(path.read_text(), 'model = "x"\n\n[a]\nb = 1')

    def test_user_profile_tables_are_never_emitted_twice(self):
        import tomllib

        acme = self.make_space("Acme", "acme")
        main = self.profile / ".codex/config.toml"
        main.parent.mkdir()
        main.write_text("[permissions.space-acme.filesystem]\n")
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        parsed = tomllib.loads(main.read_text())
        self.assertEqual(parsed["permissions"]["space-acme"]["filesystem"], {})
        self.assertIn(str(main) + " already defines permissions.space-acme", out.getvalue())
        cabinet = self.profile / ".codex-spaces/acme/config.toml"
        cabinet.write_text(cabinet.read_text() + '\n[permissions."space-acme"]\n')
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        tomllib.loads(cabinet.read_text())
        self.assertIn(str(cabinet) + " already defines permissions.space-acme", out.getvalue())
        self.assertIn('default_permissions = "space-acme"', (acme / ".codex/config.toml").read_text())

    def test_user_keys_that_suppress_the_wall_are_reported(self):
        acme = self.make_space("Acme", "acme")
        company = acme / ".codex/config.toml"
        company.parent.mkdir()
        company.write_text('sandbox_mode = "danger-full-access"\n')
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.install_with_profiles(False)
        self.assertIn(
            str(company) + ' sets sandbox_mode = "danger-full-access", which overrides the '
            "workspace-write wall", out.getvalue(),
        )
        company.write_text('default_permissions = "mine"\n')
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.install_with_profiles()
        self.assertIn(
            str(company) + ' sets default_permissions = "mine", so Codex there uses that '
            "profile instead of the space-acme wall", out.getvalue(),
        )

    def test_direnv_note_asks_to_allow_again_when_envrc_changes(self):
        acme = self.make_space("Acme", "acme")
        original = self.mod.shutil.which

        def which(name):
            return "/usr/local/bin/direnv" if name == "direnv" else original(name)

        allow = "direnv allow " + str(acme)
        for expect_change in (True, False):
            out = io.StringIO()
            with patch.object(self.mod.shutil, "which", side_effect=which), patch("sys.stdout", out):
                self.install_with_profiles()
            changed = "space acme: " + str(acme / ".envrc") + " changed; direnv ignores it until you run: " + allow
            if expect_change:
                self.assertIn(changed, out.getvalue())
            else:
                self.assertNotIn(changed, out.getvalue())
                self.assertIn("run once: " + allow, out.getvalue())
        out = io.StringIO()
        with patch.object(self.mod.shutil, "which", side_effect=which), patch("sys.stdout", out):
            self.run_install("--client", "codex", "--unlink")
        self.assertIn(str(acme / ".envrc") + " changed", out.getvalue())

    def test_walled_folders_are_denied_in_every_wall(self):
        acme = self.make_space("Acme", "acme")
        locked = self.profile / "Work/Locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.install_with_profiles()
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        self.assertIn("Read(//" + str(locked).lstrip("/") + "/**)", deny)
        self.assertIn('"' + str(locked) + '" = "deny"', (self.profile / ".codex/config.toml").read_text())

    def test_unencodable_space_path_is_reported_not_fatal(self):
        acme = self.make_space("Acme", "acme")
        layout = self.mod.space_layout()
        real_survey = layout.survey

        def survey(root):
            found = real_survey(root)
            odd = {"id": "odd", "name": "Odd", "kind": "company", "root": str(root) + "/Odd\udcff"}
            return found._replace(spaces=found.spaces + [odd])

        out = io.StringIO()
        with patch.object(layout, "survey", survey), patch("sys.stdout", out):
            self.assertEqual(self.install_with_profiles(), 0)
        self.assertIn("\\udcff", out.getvalue())
        self.assertIn("space odd: native walls not written", out.getvalue())
        # Only the unencodable path is left out; Acme still gets its walls.
        deny = json.loads((acme / ".claude/settings.json").read_text())["permissions"]["deny"]
        self.assertFalse(any("Odd" in rule for rule in deny))
        self.assertTrue((acme / ".envrc").exists())

    def test_unlinking_one_client_keeps_the_other_clients_space_parts(self):
        acme = self.make_space("Acme", "acme")
        self.install_with_profiles()
        self.assertEqual(self.run_install("--client", "codex", "--unlink"), 0)
        self.assertFalse((acme / ".codex/config.toml").exists())
        self.assertTrue((acme / ".claude/settings.json").exists())
        envrc = (acme / ".envrc").read_text()
        self.assertIn("CLAUDE_CONFIG_DIR", envrc)
        self.assertNotIn("CODEX_HOME", envrc)
        self.assertEqual(self.run_install("--unlink"), 0)
        self.assertFalse((acme / ".claude/settings.json").exists())
        self.assertFalse((acme / ".envrc").exists())
        journal = json.loads((self.profile / ".project-context-install.json").read_text())
        self.assertNotIn("spaces", journal)
        beta = self.make_space("Beta", "beta")
        self.install_with_profiles(True, "--client", "codex")
        self.assertNotIn("CLAUDE_CONFIG_DIR", (beta / ".envrc").read_text())

    # --- rehearsal (./setup.sh --rehearse) -------------------------------------------

    def rehearse_dir(self):
        work = Path(self.tmp.name) / "rehearse"
        work.mkdir()
        return work

    def stat_snapshot(self, root):
        """Mode, size, mtime and content hash (or link text) of root and everything under it."""
        root = str(root)
        info = os.lstat(root)
        result = {".": (info.st_mode, info.st_size, info.st_mtime_ns, None)}
        for base, dirs, files in os.walk(root):
            for name in dirs + files:
                full = os.path.join(base, name)
                info = os.lstat(full)
                value = None
                if stat.S_ISLNK(info.st_mode):
                    value = os.readlink(full)
                elif stat.S_ISREG(info.st_mode):
                    with open(full, "rb") as handle:
                        value = hashlib.sha256(handle.read()).hexdigest()
                result[os.path.relpath(full, root)] = (
                    info.st_mode, info.st_size, info.st_mtime_ns, value
                )
        return result

    def fake_launchctl_on_path(self):
        """A `launchctl` first on PATH that records any spawn; the rehearsal must not reach it."""
        tools = Path(self.tmp.name) / "fake-tools"
        tools.mkdir()
        record = Path(self.tmp.name) / "real-launchctl-calls.log"
        script = tools / "launchctl"
        script.write_text('#!/bin/sh\necho "$@" >> ' + shlex.quote(str(record)) + "\n")
        script.chmod(0o755)
        path = patch.dict(os.environ, {"PATH": str(tools) + os.pathsep + os.environ["PATH"]})
        path.start()
        self.addCleanup(path.stop)
        return record

    def rehearse(self, *args):
        work = self.rehearse_dir()
        out, err = io.StringIO(), io.StringIO()
        with patch.object(self.mod.tempfile, "mkdtemp", return_value=str(work)), redirect_stdout(
            out
        ), redirect_stderr(err):
            code = self.run_install("--rehearse", *args)
        return code, out.getvalue(), err.getvalue(), work

    def fake_selftest(self, stdout, code=0):
        binary = Path(self.tmp.name) / "fake-project-context"
        binary.write_text(
            "#!/bin/sh\nprintf '%s' " + shlex.quote(stdout) + "\nexit " + str(code) + "\n"
        )
        binary.chmod(0o755)
        home = Path(self.tmp.name) / "selftest-home"
        home.mkdir(exist_ok=True)
        return self.mod._selftest_problems(binary, home)

    def test_rehearsal_selftest_needs_ok_true(self):
        """Final fix C9: exit 0 alone is not a pass; the JSON must say "ok": true."""
        self.assertEqual(self.fake_selftest('{"ok": true, "cases": []}'), [])
        for stdout in ('{"ok": false, "cases": [{"name": "x", "ok": false}]}', "", "{}", "[]"):
            problems = self.fake_selftest(stdout)
            self.assertEqual(len(problems), 1, stdout)
            self.assertIn("selftest failed", problems[0])
        self.assertIn(": x", self.fake_selftest(
            '{"ok": false, "cases": [{"name": "x", "ok": false}]}'
        )[0])
        self.assertEqual(len(self.fake_selftest('{"ok": true}', code=1)), 1)

    def test_rehearsal_leaves_source_untouched_and_no_residue(self):
        self.run_install()
        record = self.fake_launchctl_on_path()
        before = self.mod.tree_snapshot(self.profile)
        stats = self.stat_snapshot(self.profile)
        code, out, err, work = self.rehearse()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.mod.tree_snapshot(self.profile), before)
        self.assertEqual(self.stat_snapshot(self.profile), stats)
        self.assertIn("Changes a real install would make", out)
        self.assertIn("Rehearsal passed", out)
        self.assertNotIn("Not rehearsed", out)
        self.assertFalse(work.exists())
        # Every launchctl call went to the stub inside the temp HOME: never real launchd,
        # never the suite's own stub file, never a spawned `launchctl`.
        self.assertFalse(record.exists())
        self.assertFalse(self.launchctl_stub.exists())
        self.assertEqual(self.real_launchctl_calls, [])

    def test_rehearsal_prints_paths_and_counts_never_contents(self):
        self.run_install()
        value = "rehearse-" + hashlib.sha256(os.urandom(8)).hexdigest()
        settings = self.profile / ".claude/settings.json"
        settings.write_text(json.dumps({"env": {"MY_API_TOKEN": value}}) + "\n")
        before = self.stat_snapshot(self.profile)
        code, out, err, _ = self.rehearse()
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out, r"changed: \.claude/settings\.json \(\+\d+ -\d+ lines\)")
        self.assertNotIn(value, out + err)
        self.assertNotIn('"hooks"', out + err)
        self.assertEqual(self.stat_snapshot(self.profile), before)

    def test_rehearsal_reports_residue_and_removes_the_tree(self):
        self.run_install()
        work = self.rehearse_dir()
        err = io.StringIO()
        with patch.object(self.mod.tempfile, "mkdtemp", return_value=str(work)), patch.object(
            self.mod, "residue", return_value=["owned link: x"]
        ), redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_install("--rehearse"), 1)
        self.assertIn("Rehearsal problem: owned link: x", err.getvalue())
        # The temp HOME holds copies of secret-bearing settings: never kept.
        self.assertFalse(work.exists())

    def test_rehearsal_needs_the_runtime(self):
        self.binary.unlink()
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.run_install("--rehearse"), 1)
        self.assertIn("installed runtime", err.getvalue())

    def test_rehearsal_home_is_private_and_runs_with_its_own_environment(self):
        self.run_install()
        seen = {}

        def installer(home, args, binary, extra, client=None):
            seen["home"] = stat.S_IMODE(os.lstat(str(home)).st_mode)
            seen["work"] = stat.S_IMODE(os.lstat(str(home.parent)).st_mode)
            seen["env"] = self.mod._rehearsal_env(home)
            seen["path"] = home
            return 1, ""

        with patch.dict(
            os.environ,
            {"PROJECT_CONTEXT_WORK_ROOT": str(self.profile / "Work"), "CODEX_HOME": "/elsewhere"},
        ), patch.object(self.mod, "_rehearse_installer", side_effect=installer):
            code, _, err, work = self.rehearse()
        self.assertEqual(code, 1)
        self.assertIn("install failed", err)
        self.assertEqual((seen["home"], seen["work"]), (0o700, 0o700))
        home = str(seen["path"])
        env = seen["env"]
        self.assertEqual(env["HOME"], home)
        for key in (
            "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PROJECT_CONTEXT_WORK_ROOT",
            self.mod.LAUNCHCTL_STUB_ENV,
        ):
            self.assertTrue(env[key].startswith(home + os.sep), key)
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertFalse(work.exists())

    def test_rehearsal_removes_the_tree_on_sigterm(self):
        self.run_install()
        previous = signal.getsignal(signal.SIGTERM)

        def terminated(*_args, **_kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            return 0, ""

        with patch.object(self.mod, "_rehearse_installer", side_effect=terminated):
            with self.assertRaises(SystemExit) as caught:
                self.rehearse()
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertFalse((Path(self.tmp.name) / "rehearse").exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_rehearsal_stops_on_a_journal_path_outside_the_profile(self):
        self.run_install()
        journal_path = self.profile / self.mod.JOURNAL_NAME
        journal = json.loads(journal_path.read_text())
        journal["links"]["/elsewhere/.claude/skills/x"] = str(ROOT / "home/skills")
        journal_path.write_text(json.dumps(journal))
        before = self.stat_snapshot(self.profile)
        code, _, err, work = self.rehearse()
        self.assertEqual(code, 1)
        self.assertIn("Rehearsal stopped: journal path outside the profile", err)
        self.assertFalse(work.exists())
        self.assertEqual(self.stat_snapshot(self.profile), before)

    def test_rehearsal_staging_never_copies_secret_files(self):
        source = self.profile
        skill = source / ".agents/skills/debug-helper"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("user skill")
        secret_names = (".env", "secrets.json", "id_rsa", "deploy.pem")
        for name in secret_names:
            (skill / name).write_text("x")
        cache = source / self.mod.claude_plugin_caches()["superpowers"] / "v1"
        (cache / "skills/brainstorming").mkdir(parents=True)
        (cache / "skills/brainstorming/SKILL.md").write_text("cached")
        (cache / ".env").write_text("x")
        (cache / "node_modules").mkdir()
        (cache / "node_modules/big.js").write_text("x")
        (source / ".ssh").mkdir()
        (source / ".ssh/id_ed25519").write_text("x")
        (source / ".claude").mkdir(exist_ok=True)
        (source / ".claude/.env").write_text("x")
        home = Path(self.tmp.name) / "stage-home"
        home.mkdir()
        before = self.stat_snapshot(source)
        self.mod._stage_profile(source, home, {})
        staged = [Path(base) / name for base, dirs, files in os.walk(str(home)) for name in files]
        names = {path.name for path in staged}
        self.assertTrue((home / ".agents/skills/debug-helper/SKILL.md").is_file())
        self.assertTrue(
            (home / self.mod.claude_plugin_caches()["superpowers"] / "v1/skills/brainstorming/SKILL.md")
            .is_file()
        )
        self.assertFalse(names & set(secret_names + ("id_ed25519",)))
        self.assertNotIn("big.js", names)
        self.assertFalse(any(self.mod.secret_file(path, home) for path in staged))
        self.assertEqual(self.stat_snapshot(source), before)

    def test_rehearsal_staging_materialises_symlinked_ancestors(self):
        outside = Path(self.tmp.name) / "outside"
        (outside / "codex").mkdir(parents=True)
        (outside / "codex/config.toml").write_text("model = 'x'\n")
        (outside / "agents/skills/own").mkdir(parents=True)
        (outside / "agents/skills/own/SKILL.md").write_text("x")
        os.symlink(str(ROOT / "home/skills/debug-helper"), str(outside / "agents/skills/debug-helper"))
        (self.profile / ".codex").symlink_to(outside / "codex", target_is_directory=True)
        (self.profile / ".agents").symlink_to(outside / "agents", target_is_directory=True)
        home = Path(self.tmp.name) / "stage-home"
        home.mkdir()
        journal = {"links": {str(self.profile / ".agents/skills/own"): str(ROOT / "home/skills/x")}}
        self.mod._stage_profile(self.profile, home, journal)
        for folder in (".codex", ".agents", ".agents/skills"):
            self.assertTrue((home / folder).is_dir() and not (home / folder).is_symlink(), folder)
        config = home / ".codex/config.toml"
        self.assertTrue(config.is_file() and not config.is_symlink())
        # A binding below a linked ancestor is a link to its resolved target, never a copy
        # whose writes could land in the real tree; a link keeps its absolute target.
        own = home / ".agents/skills/own"
        self.assertTrue(own.is_symlink())
        self.assertEqual(os.readlink(str(own)), os.path.realpath(str(outside / "agents/skills/own")))
        self.assertEqual(
            os.readlink(str(home / ".agents/skills/debug-helper")), str(ROOT / "home/skills/debug-helper")
        )

    def test_rehearsal_never_writes_through_links_into_the_repo_or_profile(self):
        outside = Path(self.tmp.name) / "outside-codex"
        outside.mkdir()
        (self.profile / ".codex").symlink_to(outside, target_is_directory=True)
        (self.profile / ".claude").mkdir()
        # Like the real profile: ~/.claude/skills is a link into the repo's home/skills.
        (self.profile / ".claude/skills").symlink_to(ROOT / "home/skills", target_is_directory=True)
        for cache in ("superpowers", "understand-anything"):
            marker = (
                self.profile / self.mod.claude_plugin_caches()[cache] / "v1/skills/s/SKILL.md"
            )
            marker.parent.mkdir(parents=True)
            marker.write_text("cached")
        self.assertEqual(self.run_install(), 0)
        repo_parts = ("home", "config", "scripts", "templates")
        repo = {part: self.stat_snapshot(ROOT / part) for part in repo_parts}
        profile, codex = self.stat_snapshot(self.profile), self.stat_snapshot(outside)
        code, out, err, _ = self.rehearse()
        self.assertEqual(code, 0, out + err)
        for part in repo_parts:
            self.assertEqual(self.stat_snapshot(ROOT / part), repo[part], part)
        self.assertEqual(self.stat_snapshot(self.profile), profile)
        self.assertEqual(self.stat_snapshot(outside), codex)
        self.assertIn("Not rehearsed:", out)
        self.assertIn("symlinked skills folder " + str(self.profile / ".claude/skills"), out)

    def test_rehearsal_leaves_real_spaces_alone(self):
        acme = self.make_space("Acme", "acme")
        self.assertEqual(self.install_with_profiles(), 0)
        self.assertTrue((acme / ".envrc").exists())
        before = self.stat_snapshot(self.profile)
        # Even a work root inherited from the user's environment never reaches the rehearsal.
        with patch.dict(os.environ, {"PROJECT_CONTEXT_WORK_ROOT": str(self.profile / "Work")}):
            code, out, err, _ = self.rehearse()
        self.assertEqual(self.stat_snapshot(self.profile), before, out + err)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("Acme", out + err)
        self.assertIn("Not rehearsed:", out)
        self.assertIn("spaces acme:", out)

    def test_journal_problems_follow_the_install_check_unlink_cycle(self):
        self.run_install()
        installed = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        clients = ["claude-code", "codex"]
        self.assertEqual(self.mod._journal_problems("install", installed, clients), [])
        broken = dict(installed, manifest_error={"codex": "OSError"})
        broken["hooks"] = {"claude-code": installed["hooks"]["claude-code"]}
        problems = self.mod._journal_problems("install", broken, clients)
        self.assertTrue(any("manifest_error" in problem for problem in problems))
        self.assertTrue(any("hooks" in problem and "codex" in problem for problem in problems))
        self.assertEqual(self.run_install("--unlink"), 0)
        unlinked = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(self.mod._journal_problems("unlink", unlinked, clients), [])
        problems = self.mod._journal_problems("unlink", installed, clients)
        for key in ("manifest", "hooks", "links"):
            self.assertTrue(any(key in problem for problem in problems), key)
        if sys.platform == "darwin":
            self.assertIn("launch_agent", installed)
            self.assertTrue(any("launch_agent" in problem for problem in problems))

    def test_residue_detects_owned_leftovers(self):
        home = Path(self.tmp.name) / "h"
        (home / ".codex").mkdir(parents=True)
        (home / ".codex/hooks.json").write_text(
            json.dumps(
                {"hooks": {"Stop": [{"hooks": [{"command": "x", "statusMessage": self.mod.OWNER}]}]}}
            )
        )
        (home / ".codex/config.toml").write_text(
            "# project-context:mcp:start\n# project-context:mcp:end\n"
        )
        link = home / ".agents/skills/x"
        link.parent.mkdir(parents=True)
        link.symlink_to(ROOT / "home/skills", target_is_directory=True)
        problems = self.mod.residue(home, {"links": {str(link): str(ROOT / "home/skills")}})
        self.assertTrue(any("hooks.json" in problem for problem in problems))
        self.assertTrue(any("config.toml" in problem for problem in problems))
        self.assertTrue(any("owned link" in problem for problem in problems))

    def test_residue_allows_only_the_named_launch_logs(self):
        home = Path(self.tmp.name) / "h"
        for relative in self.mod.LAUNCH_LOGS + (".project-context/health.json", "launchctl.log"):
            (home / relative).parent.mkdir(parents=True, exist_ok=True)
            (home / relative).write_text("")
        (home / ".claude").mkdir()
        (home / ".claude/settings.json.pre-project-context").write_text("{}")
        (home / ".local/share/project-context").mkdir(parents=True)
        (home / ".local/share/project-context/registry.sqlite").write_text("")
        problems = self.mod.residue(home, {}, before={})
        self.assertEqual(
            sorted(problems),
            [
                "unexpected file after unlink: .local/share/project-context/registry.sqlite",
                "unexpected file after unlink: .project-context/health.json",
            ],
        )

    def test_setup_rehearse_passes_through_without_runtime_install(self):
        result = subprocess.run(
            ["bash", str(ROOT / "setup.sh"), "--rehearse", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--rehearse", result.stdout)
        self.assertIn("spaces", result.stdout)
        self.assertIn("symlinked", result.stdout)
        usage = (ROOT / "setup.sh").read_text()
        self.assertRegex(usage, r"# +\./setup\.sh --rehearse .*not spaces")
        # The pass-through stops the parent python writing __pycache__ into the repo.
        shims = Path(self.tmp.name) / "shims"
        shims.mkdir()
        shim = shims / "python3"
        shim.write_text('#!/bin/sh\necho "bytecode=$PYTHONDONTWRITEBYTECODE"\n')
        shim.chmod(0o755)
        result = subprocess.run(
            ["bash", str(ROOT / "setup.sh"), "--rehearse"],
            capture_output=True,
            text=True,
            check=False,
            env=dict(os.environ, PATH=str(shims) + os.pathsep + os.environ["PATH"]),
        )
        self.assertEqual(result.stdout.strip(), "bytecode=1", result.stderr)

    # --- rehearsal, round 1 ------------------------------------------------------------

    def test_rehearsal_passes_on_a_fresh_profile(self):
        before = self.stat_snapshot(self.profile)
        code, out, err, _ = self.rehearse()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.stat_snapshot(self.profile), before)

    def test_residue_accepts_stripped_owned_files_and_flags_leftover_entries(self):
        home = Path(self.tmp.name) / "h"
        (home / ".claude").mkdir(parents=True)
        (home / ".codex").mkdir()
        for relative in (".claude/settings.json", ".claude.json", ".codex/hooks.json"):
            (home / relative).write_text("{}\n")
        (home / ".claude/CLAUDE.md").write_text("user text\n")
        (home / ".codex/config.toml").write_text("model = 'x'\n")
        journal = {
            "security_deny": ["Read(./.env)"],
            "security_values": {"cleanupPeriodDays": 30},
            "extraction_permissions": ["mcp__project-context__claim_extraction"],
        }
        self.assertEqual(self.mod.residue(home, journal, before={}), [])
        (home / ".claude/settings.json").write_text(
            json.dumps({"permissions": {"deny": ["Read(./.env)"]}, "cleanupPeriodDays": 30})
        )
        problems = self.mod.residue(home, journal, before={})
        self.assertEqual(problems, [".claude/settings.json: owned entries remain"])

    def test_journal_problems_flag_leftover_owned_entries_after_unlink(self):
        problems = self.mod._journal_problems(
            "unlink",
            {
                "security_deny": ["x"],
                "extraction_permissions": [],
                "security_values": {"k": 1},
                "created_containers": ["permissions"],
                "mcp": {"claude-code": {"project-context": {}}},
            },
            ["claude-code", "codex"],
        )
        text = "\n".join(problems)
        for key in ("security_deny", "security_values", "mcp"):
            self.assertIn(key, text)
        self.assertNotIn("extraction_permissions", text)
        # A kept container mark is judged against the file: user values keep it legitimately.
        settings = Path(self.tmp.name) / "settings.json"
        settings.write_text(json.dumps({"env": {"A": "b"}, "permissions": {}}))
        journal = {"created_containers": ["env", "permissions", "permissions.deny"]}
        self.assertEqual(
            sorted(self.mod._leftover_containers(settings, journal)),
            [
                "created container left empty: permissions",
                "created_containers mark without its container: permissions.deny",
            ],
        )

    def test_reinstall_after_settings_reset_does_not_duplicate_container_marks(self):
        self.run_install()
        (self.profile / ".claude/settings.json").write_text("{}\n")
        self.run_install()
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        marks = journal.get("created_containers", [])
        self.assertEqual(len(marks), len(set(marks)))
        self.assertEqual(self.run_install("--unlink"), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(journal.get("created_containers", []), [])

    def duplicate_container_marks(self):
        """A journal written by the old _claim_container bug: every mark twice."""
        path = self.profile / self.mod.JOURNAL_NAME
        journal = json.loads(path.read_text())
        self.assertTrue(journal["created_containers"])
        journal["created_containers"] = journal["created_containers"] * 2
        path.write_text(json.dumps(journal, indent=2) + "\n")

    def test_unlink_clears_duplicate_container_marks_of_old_journals(self):
        self.run_install()
        self.duplicate_container_marks()
        self.run_install()
        self.assertEqual(self.run_install("--unlink"), 0)
        journal = json.loads((self.profile / self.mod.JOURNAL_NAME).read_text())
        self.assertEqual(journal.get("created_containers", []), [])

    def test_rehearsal_passes_for_a_journal_with_duplicate_container_marks(self):
        self.run_install()
        self.duplicate_container_marks()
        code, out, err, _ = self.rehearse()
        self.assertEqual(code, 0, out + err)

    def test_real_install_check_runs_read_only_from_root(self):
        import argparse

        calls = []

        def run(command, *args, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "", "")

        workdir = Path(self.tmp.name) / "w"
        options = argparse.Namespace(
            capability_root=self.external, mcp=[], client="both",
            install_runtime=True, install_capabilities=True,
        )
        with patch.object(self.mod.subprocess, "run", run):
            self.assertEqual(
                self.mod._real_install_refusals(self.profile, options, self.binary, workdir), []
            )
        command, kwargs = calls[0]
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertTrue(kwargs["env"][self.mod.LAUNCHCTL_STUB_ENV].startswith(str(workdir) + os.sep))
        self.assertIn("--check", command)
        self.assertIn("--install-runtime", command)
        self.assertIn("--install-capabilities", command)
        self.assertNotIn("--unlink", command)

    def test_check_with_install_flags_installs_and_writes_nothing(self):
        self.run_install()
        empty = Path(self.tmp.name) / "no-capabilities"
        empty.mkdir()
        before, roots = self.stat_snapshot(self.profile), self.stat_snapshot(empty)
        spawned = []
        real_run = subprocess.run

        def run(command, *args, **kwargs):
            spawned.append(list(command) if isinstance(command, (list, tuple)) else [command])
            return real_run(command, *args, **kwargs)

        self.binary.unlink()
        with patch.object(self.mod.subprocess, "run", run), patch.object(
            self.mod, "install_capabilities", side_effect=AssertionError("installed")
        ), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(
                self.mod.main([
                    "--profile-root", str(self.profile), "--capability-root", str(empty),
                    "--runtime-command", str(self.binary),
                    "--check", "--install-runtime", "--install-capabilities",
                ]),
                1,
            )
        self.assertFalse(any(call and os.path.basename(str(call[0])) == "uv" for call in spawned))
        self.binary.write_text(STUB_RUNTIME)
        self.binary.chmod(0o755)
        after = self.stat_snapshot(self.profile)
        for key in ("bin", "bin/project-context", "."):
            before.pop(key, None)
            after.pop(key, None)
        self.assertEqual(after, before)
        self.assertEqual(self.stat_snapshot(empty), roots)

    def test_refusals_the_install_flags_would_resolve_are_tagged_not_failed(self):
        empty = Path(self.tmp.name) / "no-capabilities"
        empty.mkdir()
        code, out, err, _ = self.rehearse("--capability-root", str(empty), "--install-capabilities")
        self.assertIn("(would be installed by --install-capabilities)", out)
        self.assertNotIn("real install would refuse: Install upstream capability first", err)
        code, out, err, _ = self.rehearse_again("--capability-root", str(empty))
        self.assertIn("real install would refuse: Install upstream capability first", err)

    def rehearse_again(self, *args):
        shutil.rmtree(str(Path(self.tmp.name) / "rehearse"), ignore_errors=True)
        return self.rehearse(*args)

    def test_corrupt_journal_after_install_or_unlink_is_a_clean_failure(self):
        outside = Path(self.tmp.name) / "outside-agents"
        outside.mkdir()
        (self.profile / ".agents").mkdir()
        (self.profile / ".agents/skills").symlink_to(outside, target_is_directory=True)
        for stage, flag in (("install", None), ("unlink", "--unlink")):

            def installer(home, args, binary, extra, client=None, flag=flag):
                if (flag in extra) if flag else not extra:
                    (home / self.mod.JOURNAL_NAME).write_text("{not json")
                return 0, ""

            with patch.object(self.mod, "_rehearse_installer", side_effect=installer):
                code, out, err, work = self.rehearse_again()
            self.assertEqual(code, 1, stage)
            self.assertIn("journal after " + stage + ": unreadable", err)
            self.assertIn("Not rehearsed:", out)
            self.assertNotIn("Traceback", out + err)
            self.assertFalse(work.exists())

    def test_rehearsal_stages_a_custom_claude_config_dir(self):
        moved = self.profile / ".config/claude"
        env = {"HOME": str(self.profile), "CLAUDE_CONFIG_DIR": str(moved)}
        with patch.dict(os.environ, env):
            self.assertEqual(self.run_install(), 0)
            self.assertTrue((moved / "settings.json").is_file())
            self.assertTrue((moved / ".claude.json").is_file())
            before = self.stat_snapshot(self.profile)
            code, out, err, _ = self.rehearse()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.stat_snapshot(self.profile), before)
        self.assertIn("custom client folder " + str(moved) + " (rehearsed as .claude)", out)
        self.assertRegex(out, r"\d+ owned path\(s\) copied")
        self.assertNotRegex(out, r" 0 owned path\(s\) copied")

    def test_rehearsal_stops_on_a_client_folder_outside_the_profile(self):
        elsewhere = Path(self.tmp.name) / "elsewhere-claude"
        with patch.dict(os.environ, {"HOME": str(self.profile), "CLAUDE_CONFIG_DIR": str(elsewhere)}):
            code, _, err, work = self.rehearse()
        self.assertEqual(code, 1)
        self.assertIn("Rehearsal stopped: client folder outside the profile: " + str(elsewhere), err)
        self.assertFalse(work.exists())
        self.assertFalse(elsewhere.exists())

    def test_rehearsal_reports_refusals_of_the_real_install(self):
        outside = Path(self.tmp.name) / "outside-skills"
        outside.mkdir()
        (self.profile / ".claude").mkdir()
        (self.profile / ".claude/skills").symlink_to(outside, target_is_directory=True)
        before, skills = self.stat_snapshot(self.profile), self.stat_snapshot(outside)
        code, out, err, _ = self.rehearse()
        self.assertEqual(code, 1)
        self.assertIn(
            "real install would refuse: Refusing to write inside symlinked skills directory", err
        )
        self.assertIn("symlinked skills folder", out)
        # The check of the real profile is read-only.
        self.assertEqual(self.stat_snapshot(self.profile), before)
        self.assertEqual(self.stat_snapshot(outside), skills)

    def test_rehearse_rejects_action_flags_and_keeps_setup_flags(self):
        for flag in ("--unlink", "--check", "--dry-run", "--spaces-only"):
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit) as caught:
                self.run_install("--rehearse", flag)
            self.assertEqual(caught.exception.code, 2, flag)
            self.assertIn("--rehearse cannot be combined with " + flag, err.getvalue())
        self.run_install()
        code, out, err, _ = self.rehearse(
            "--install-runtime", "--install-capabilities", "--client", "codex"
        )
        self.assertEqual(code, 0, out + err)

    def test_rehearsal_cleanup_ignores_a_repeat_sigterm(self):
        self.run_install()
        previous = signal.getsignal(signal.SIGTERM)
        real_rmtree = shutil.rmtree

        def rmtree(path, *args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            return real_rmtree(path, *args, **kwargs)

        with patch.object(self.mod, "_rehearse_installer", return_value=(1, "")), patch.object(
            self.mod.shutil, "rmtree", rmtree
        ):
            code, _, err, work = self.rehearse()
        self.assertEqual(code, 1)
        self.assertFalse(work.exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_rehearsal_removes_the_tree_on_sigterm_during_creation(self):
        self.run_install()
        work = Path(self.tmp.name) / "rehearse-created"

        def mkdtemp(*_args, **_kwargs):
            work.mkdir()
            os.kill(os.getpid(), signal.SIGTERM)
            return str(work)

        with patch.object(self.mod.tempfile, "mkdtemp", mkdtemp), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.run_install("--rehearse")
        self.assertFalse(work.exists())

    def test_upstream_bindings_use_the_named_plugin_caches(self):
        capabilities = self.mod.locate_capabilities(self.external)
        names = {dest.name for dest, _ in self.mod.upstream_bindings("claude-code", self.profile, capabilities)}
        self.assertIn("understand", names)
        marker = self.profile / self.mod.claude_plugin_caches()["understand-anything"] / "v/skills/u/SKILL.md"
        marker.parent.mkdir(parents=True)
        marker.write_text("x")
        names = {dest.name for dest, _ in self.mod.upstream_bindings("claude-code", self.profile, capabilities)}
        self.assertNotIn("understand", names)
        # One source with the engine: the installer's Claude caches are space_layout's.
        layout = self.mod.space_layout()
        self.assertEqual(
            self.mod.claude_plugin_caches(),
            {name: ".claude/" + cache for name, cache in layout.CLAUDE_PLUGIN_CACHES.items()},
        )
        self.assertFalse(layout.native_claude_plugin(self.profile / "elsewhere", "understand-anything"))
        self.assertTrue(layout.native_claude_plugin(self.profile / ".claude", "understand-anything"))


if __name__ == "__main__":
    unittest.main()
