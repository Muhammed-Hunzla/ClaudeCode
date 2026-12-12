"""Byte budget for always-loaded rule files.

Claude Code loads every rules/*.md into each session, and Codex stops reading instruction
files at project_doc_max_bytes. The shared rules therefore stay small: warn at 24 KiB, fail
at 32 KiB. How-to detail belongs in on-demand skills.
"""

import re
from pathlib import Path
from typing import Any

WARN_BYTES = 24 * 1024
FAIL_BYTES = 32 * 1024
# Claude Code's `@path` imports (outside code); it follows them up to five hops deep.
_IMPORT = re.compile(r"(?:^|(?<=\s))@([~\w./-]+)")
_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE_SPAN = re.compile(r"`[^`]*`")
MAX_IMPORT_HOPS = 5


def imports(path: Path, hops: int = MAX_IMPORT_HOPS) -> list[Path]:
    """Files a memory file pulls in with `@path` (relative to its folder, or ~/), recursively;
    code blocks and code spans are not imports. Missing or unreadable files are skipped."""
    found: list[Path] = []
    pending, seen = [(path, 0)], {path}
    while pending:
        current, depth = pending.pop(0)
        try:
            text = current.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fenced = False
        for line in text.splitlines():
            if _FENCE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for name in _IMPORT.findall(_CODE_SPAN.sub(" ", line)):
                target = Path(name).expanduser()
                target = target if target.is_absolute() else current.parent / target
                if target not in seen and target.is_file():
                    seen.add(target)
                    found.append(target)
                    if depth + 1 < hops:
                        pending.append((target, depth + 1))
    return found


def default_paths() -> list[Path]:
    """What the active Claude Code profile always loads: rules/*.md, CLAUDE.md and every file
    CLAUDE.md imports with `@path` (each counted once by `files`)."""
    from .spaces import client_config_dir

    config = client_config_dir("claude-code")
    memory = config / "CLAUDE.md"
    return [config / "rules", memory, *imports(memory)]


def files(paths: list[Path]) -> list[Path]:
    """Markdown files named directly or found directly inside a directory, each counted once."""
    seen: set[Path] = set()
    result: list[Path] = []
    for path in paths:
        candidates = sorted(path.glob("*.md")) if path.is_dir() else [path]
        for candidate in candidates:
            if not candidate.is_file():
                continue
            real = candidate.resolve()
            if real not in seen:
                seen.add(real)
                result.append(candidate)
    return result


def measure(paths: list[Path]) -> int:
    return sum(path.stat().st_size for path in files(paths))


def status(total: int) -> str:
    if total >= FAIL_BYTES:
        return "fail"
    return "warn" if total >= WARN_BYTES else "ok"


def report(paths: list[Path]) -> dict[str, Any]:
    found = [(path, path.stat().st_size) for path in files(paths)]
    total = sum(size for _, size in found)
    return {
        "total": total,
        "status": status(total),
        "warn_bytes": WARN_BYTES,
        "fail_bytes": FAIL_BYTES,
        "files": [{"path": str(path), "bytes": size} for path, size in found],
    }


def message(result: dict[str, Any]) -> str | None:
    """One advisory line for hooks and the health check; None when within budget."""
    if result["status"] == "ok":
        return None
    if result["status"] == "fail":
        bound = "over the " + format(FAIL_BYTES, ",") + "-byte limit"
    else:
        bound = "over the " + format(WARN_BYTES, ",") + "-byte target"
    return (
        "[RULES] Always-loaded rules are "
        + format(result["total"], ",")
        + " bytes, "
        + bound
        + ". Keep must-do lines in rules and move how-to detail into skills."
    )
