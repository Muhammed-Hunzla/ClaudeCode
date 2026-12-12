#!/usr/bin/env python3
"""Locate installed upstream capabilities without copying their policies or data."""

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAYOUT_FILE = ROOT / "packages/project_context/src/project_context/space_layout.py"
_LAYOUT = []


def load_layout():
    """The shared space layout (Python 3.9-compatible), loaded once by file path."""
    if not _LAYOUT:
        spec = importlib.util.spec_from_file_location("space_layout", LAYOUT_FILE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _LAYOUT.append(module)
    return _LAYOUT[0]


def client_home(client, profile):
    """Main client folder (CLAUDE_CONFIG_DIR / CODEX_HOME honoured only for the real home)."""
    return load_layout().main_client_home(client, profile, os.environ)


def locate(profile, capability):
    managed = profile / ".project-context-tools" / capability
    managed_paths = {
        "superpowers": managed / "skills",
        "understand-anything": managed / "understand-anything-plugin",
        "ui-ux-pro-max": managed / ".claude/skills/ui-ux-pro-max/scripts/search.py",
    }
    path = managed_paths[capability]
    if (
        (path / "using-superpowers/SKILL.md").is_file()
        or (path / "skills/understand-knowledge/SKILL.md").is_file()
        or path.is_file()
    ):
        return path
    if capability == "ui-ux-pro-max":
        candidates = sorted(
            (client_home("claude-code", profile) / "plugins/cache/ui-ux-pro-max-skill/ui-ux-pro-max").glob(
                "*/.claude/skills/ui-ux-pro-max/scripts/search.py"
            )
        )
        if candidates:
            return candidates[-1]
    if capability == "understand-anything":
        path = profile / ".understand-anything/repo/understand-anything-plugin"
        if (path / "skills/understand/SKILL.md").is_file() and (
            path / "skills/understand-knowledge/SKILL.md"
        ).is_file():
            return path
    if capability == "superpowers":
        candidates = sorted(
            (client_home("codex", profile) / "plugins/cache/openai-curated/superpowers").glob(
                "*/skills/using-superpowers/SKILL.md"
            )
        )
        candidates += sorted(
            (
                client_home("claude-code", profile) / "plugins/cache/superpowers-marketplace/superpowers"
            ).glob("*/skills/using-superpowers/SKILL.md")
        )
        if candidates:
            return candidates[0].parent.parent
    raise FileNotFoundError("Install upstream capability first: " + capability)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile-root", type=Path, default=Path.home())
    parser.add_argument(
        "capability", choices=["ui-ux-pro-max", "understand-anything", "superpowers"]
    )
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        path = locate(args.profile_root, args.capability)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.arguments:
        if args.capability != "ui-ux-pro-max":
            parser.error(
                "Only UI/UX search accepts execution arguments; other capabilities are host skills"
            )
        return subprocess.run(
            [sys.executable, str(path), *args.arguments], check=False
        ).returncode
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
