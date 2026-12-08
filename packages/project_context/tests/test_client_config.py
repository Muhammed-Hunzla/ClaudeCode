import json
import subprocess
from pathlib import Path

import pytest

from project_context.client_config import configure_enrolled_project


def enroll(root: Path) -> None:
    (root / ".project-memory").mkdir()
    (root / ".project-memory/project.json").write_text('{"project_id":"fixture"}')


def test_only_enrolled_project_can_change(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not enrolled"):
        configure_enrolled_project(tmp_path)
    assert not (tmp_path / ".claude").exists()


def test_preserves_unrelated_local_settings_and_backs_up(tmp_path: Path) -> None:
    enroll(tmp_path)
    folder = tmp_path / ".claude"
    folder.mkdir()
    settings = folder / "settings.local.json"
    original = {"permissions": {"allow": ["Read"]}, "enabledPlugins": {"other@mine": True}}
    settings.write_text(json.dumps(original))
    result = configure_enrolled_project(tmp_path)
    data = json.loads(settings.read_text())
    assert data["permissions"] == original["permissions"]
    assert data["enabledPlugins"] == {"other@mine": True, "claude-mem@thedotmack": False}
    assert json.loads((folder / "settings.local.json.pre-project-context").read_text()) == original
    assert result["restart_required"] is True
    first = settings.read_bytes()
    assert configure_enrolled_project(tmp_path)["changed"] is False
    assert settings.read_bytes() == first
    assert ".claude/" not in (tmp_path / ".gitignore").read_text().splitlines()
    assert "/.claude/settings.local.json" in (tmp_path / ".gitignore").read_text().splitlines()


def test_invalid_settings_do_not_change_ignore_or_files(tmp_path: Path) -> None:
    enroll(tmp_path)
    folder = tmp_path / ".claude"
    folder.mkdir()
    (folder / "settings.local.json").write_text("broken")
    with pytest.raises(ValueError):
        configure_enrolled_project(tmp_path)
    assert not (tmp_path / ".gitignore").exists()


def test_refuses_symlinked_local_folder(tmp_path: Path) -> None:
    enroll(tmp_path)
    external = tmp_path / "outside"
    external.mkdir()
    (tmp_path / ".claude").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        configure_enrolled_project(tmp_path)
    assert list(external.iterdir()) == []


def test_git_project_uses_local_exclude_and_keeps_team_config(tmp_path: Path) -> None:
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    enroll(tmp_path)
    configure_enrolled_project(tmp_path)
    assert not (tmp_path / ".gitignore").exists()
    exclude = (tmp_path / ".git/info/exclude").read_text()
    assert "/.claude/settings.local.json" in exclude.splitlines()
    assert ".claude/" not in exclude.splitlines()
