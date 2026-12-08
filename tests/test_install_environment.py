import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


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
        self.binary.write_text("#!/bin/sh\nexit 0\n")
        self.binary.chmod(0o755)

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
            "mcp__project-context__claim_extraction", settings["permissions"]["allow"]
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

    def test_reviewed_same_capability_migrates_with_restorable_backup(self):
        target = self.profile / ".agents/skills/debug-helper"
        shutil.copytree(ROOT / "home/skills/debug-helper", target)
        original = (target / "SKILL.md").read_bytes()
        self.assertEqual(self.run_install("--client", "codex"), 0)
        self.assertTrue(target.is_symlink())
        self.assertEqual(self.run_install("--client", "codex", "--unlink"), 0)
        self.assertFalse(target.is_symlink())
        self.assertEqual((target / "SKILL.md").read_bytes(), original)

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


if __name__ == "__main__":
    unittest.main()
