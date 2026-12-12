"""Changelog discipline: one "- [Area] summary" line per change in the Unreleased section.

Released sections keep their historical form. A reversal is a new line that names the
earlier entry's date, never an edit of the old line.
"""

import re
from pathlib import Path
from typing import Any

_ENTRY = re.compile(r"- \[[A-Za-z0-9][A-Za-z0-9 ./_-]{0,40}\] \S")
_REVERSAL = re.compile(
    r"- \[[^\]]+\] (?:revert(?:s|ed)?|undo(?:es)?|roll(?:s|ed)? back)\b", re.IGNORECASE
)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def _unreleased(text: str) -> list[tuple[int, str]]:
    lines: list[tuple[int, str]] = []
    inside = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## "):
            inside = line.lower().startswith("## [unreleased]")
        elif inside:
            lines.append((number, line))
    return lines


_BULLETS = ("- ", "* ")


def _is_placeholder(line: str) -> bool:
    return line.strip() == "-"  # empty template placeholder


def unreleased_entries(text: str) -> list[str]:
    """The entry (bullet) lines under `## [Unreleased]`, in file order; placeholders excluded."""
    return [
        line
        for _, line in _unreleased(text)
        if line.startswith(_BULLETS) and not _is_placeholder(line)
    ]


def problems(text: str) -> list[str]:
    found: list[str] = []
    for number, line in _unreleased(text):
        where = "line " + str(number) + ": "
        if _is_placeholder(line):
            continue
        if line.startswith(_BULLETS):
            if not _ENTRY.match(line):
                found.append(where + "start each change with '- [Area] summary'")
            elif _REVERSAL.match(line) and not _DATE.search(line):
                found.append(where + "a reversal must name the earlier entry's date (YYYY-MM-DD)")
        elif line[:1] in (" ", "\t") and line.strip():
            found.append(where + "keep each change on one line")
    return found


def report(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return {"path": str(path), "problems": problems(text)}
