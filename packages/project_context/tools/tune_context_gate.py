"""Tune the per-prompt context gate on this project's own real prompts.

Developer tool, not shipped. It never opens the live store for anything but a read-only
backup: the store is copied (sqlite backup API, source opened `mode=ro`) into a scratch
directory, and every query, index refresh and show-once mark happens on that copy.

  uv run --group dev python tools/tune_context_gate.py <project-root> [--limit 60]
      [--store <memory.sqlite>] [--work-dir <scratch>] [--out-dir <dir>]
  uv run --group dev python tools/tune_context_gate.py <project-root> --labels <csv>

Pass 1 writes context-gate-<date>.csv (default: <project>/.project-memory/tuning, which is
git-ignored). Prompt previews live only in that local file; stdout carries aggregates only.
Fill the CSV's `expected` column (y = this prompt should receive pointers, n = it should
not) for at least 30 rows, then run pass 2 with --labels for precision/recall per
threshold and a recommendation.
"""

import argparse
import csv
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from project_context import code_graph, docs_index, git_tools, models, retrieval, space_layout
from project_context.engine import Engine

MIN_LABELLED = 30
ISOLATED_ENV = ("HOME", space_layout.WORK_ROOT_ENV, "GIT_CEILING_DIRECTORIES")
GRID = (0.2, 0.25, 0.3, 0.34, 0.4, 0.5, 0.6)
STORE_RELATIVE = ".project-memory/memory.sqlite"
PREVIEW_CHARS = 80
# Latest revision of each prompt the hooks captured, in either client. Machine continuation
# prompts and injected context are dropped in Python (models.is_continuation and
# models.is_injected_context), which cover more than one SQL prefix could.
PROMPT_QUERY = """
SELECT e.body, e.source, e.session_id FROM events e
WHERE e.role = 'user'
  AND e.quarantined = 0
  AND e.source IN ('claude-code', 'codex')
  AND e.source_id LIKE 'prompt:%'
  AND NOT EXISTS (
    SELECT 1 FROM events newer
    WHERE newer.source = e.source AND newer.session_id = e.session_id
      AND newer.source_id = e.source_id AND newer.revision > e.revision)
ORDER BY e.captured_at DESC
"""
FIELDS = ["id", "chars", "skipped", "best", "qualifying", "preview", "expected"]


def _readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def copy_store(source: Path, destination: Path) -> None:
    """Consistent snapshot of `source` at `destination`; the source is opened read-only."""
    if source.resolve() == destination.resolve():
        raise SystemExit("BLOCKED: the working copy must not be the source store")
    destination.parent.mkdir(parents=True, exist_ok=True)
    reader = _readonly(source)
    writer = sqlite3.connect(destination)
    try:
        reader.backup(writer)
    finally:
        writer.close()
        reader.close()


def _copy_project(root: Path, store: Path, work: Path) -> None:
    copy_store(store, work / STORE_RELATIVE)
    for relative, path in docs_index.candidate_files(root).items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, work / relative)
    graph = code_graph.graph_file(root)
    if graph:
        destination = work / graph.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(graph, destination)


def load_prompts(copy: Path, limit: int) -> list[tuple[str, str, str]]:
    """Newest-first (body, client, session) of real human prompts, from the working copy."""
    prompts: list[tuple[str, str, str]] = []
    with _readonly(copy) as db:
        for body, client, session in db.execute(PROMPT_QUERY):
            if models.is_continuation(body) or models.is_injected_context(body):
                continue
            prompts.append((body, client, session))
            if len(prompts) >= limit:
                break
    return prompts


def measure(root: Path, store: Path, limit: int, work: Path) -> list[dict[str, str]]:
    """Score up to `limit` real prompts against a copy of the project made under `work`."""
    root, work = root.resolve(), work.resolve()
    _check_work_dir(root, work)
    with _isolated_environment(work):
        return _measure(root, store, limit, work)


def _check_work_dir(root: Path, work: Path) -> None:
    """Refuse a working directory that is, or sits inside, the project or any git work tree."""
    if work == root or root in work.parents:
        raise SystemExit("BLOCKED: the working copy must not be inside the live project")
    existing = work
    while not existing.exists():  # nothing may be created before the checks pass
        existing = existing.parent
    if git_tools.toplevel(existing) is not None:
        raise SystemExit("BLOCKED: the working copy must not be inside a git work tree")


@contextmanager
def _isolated_environment(work: Path) -> Iterator[None]:
    """Throwaway HOME and work root, and no git discovery above `work`, restored afterwards.

    Ranking consults the space walls, which read (and may create) state under HOME.
    """
    saved = {name: os.environ.get(name) for name in ISOLATED_ENV}
    home, work_root = work / "home", work / "work-root"
    home.mkdir(parents=True, exist_ok=True)
    work_root.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "HOME": str(home),
            space_layout.WORK_ROOT_ENV: str(work_root),
            "GIT_CEILING_DIRECTORIES": str(work),
        }
    )
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _measure(root: Path, store: Path, limit: int, work: Path) -> list[dict[str, str]]:
    project_dir = work / "project"
    _copy_project(root, store, project_dir)
    # Registering opens the copy through the normal storage layer, which migrates an older
    # schema (e.g. adds `quarantined`) in the copy only, before the prompt query runs.
    engine = Engine(work / "registry")
    registered = engine.register(project_dir)
    if Path(registered["root"]).resolve() != project_dir.resolve():
        raise SystemExit("BLOCKED: the registered project is not the working copy")
    project = registered["project_id"]
    prompts = load_prompts(project_dir / STORE_RELATIVE, limit)
    if len(prompts) < MIN_LABELLED:
        raise SystemExit(f"BLOCKED: only {len(prompts)} real prompts; need {MIN_LABELLED}")
    retrieval.refresh_indexes(engine, project)
    rows = []
    walled = 0
    for prompt, client, session in prompts:
        skipped = retrieval.should_skip(prompt)
        if not skipped and not retrieval.space_allows(engine, project, client, session):
            walled += 1
        ranked = [] if skipped else retrieval.rank(engine, project, prompt, client, session)
        best = max((item.score for item in ranked), default=0.0)
        rows.append(
            {
                "id": hashlib.sha256(prompt.encode()).hexdigest()[:12],
                "chars": str(len(" ".join(retrieval.strip_pasted(prompt).split()))),
                "skipped": "y" if skipped else "n",
                "best": f"{best:.3f}",
                "qualifying": str(sum(i.score >= retrieval.MIN_ITEM_SCORE for i in ranked)),
                "preview": retrieval.clip(" ".join(prompt.split()), PREVIEW_CHARS),
                "expected": "",
            }
        )
    if walled:
        print(
            f"WARNING: {walled} prompts were blocked by a space wall and score 0", file=sys.stderr
        )
    return rows


def summarize(rows: list[dict[str, str]]) -> list[str]:
    """Aggregate lines only: counts per threshold and character-length buckets."""
    skipped = [row for row in rows if row["skipped"] == "y"]
    lines = [f"prompts={len(rows)} skipped={len(skipped)}"]
    lengths = sorted(int(row["chars"]) for row in rows)
    lines.append(
        f"chars min={lengths[0]} median={lengths[len(lengths) // 2]} max={lengths[-1]} "
        f"under_{retrieval.MIN_PROMPT_CHARS}={sum(n < retrieval.MIN_PROMPT_CHARS for n in lengths)}"
    )
    for threshold in GRID:
        injected = sum(row["skipped"] == "n" and float(row["best"]) >= threshold for row in rows)
        lines.append(f"threshold={threshold:.2f} would_inject={injected}")
    return lines


def recommend(rows: list[dict[str, str]]) -> None:
    labelled = [row for row in rows if row["expected"] in {"y", "n"}]
    if len(labelled) < MIN_LABELLED:
        raise SystemExit(f"BLOCKED: {len(labelled)} labelled rows; need {MIN_LABELLED}")
    results = []
    for threshold in GRID:
        tp = fp = fn = 0
        for row in labelled:
            inject = row["skipped"] == "n" and float(row["best"]) >= threshold
            wanted = row["expected"] == "y"
            tp += inject and wanted
            fp += inject and not wanted
            fn += wanted and not inject
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        results.append((f1, threshold, precision, recall))
        print(
            f"threshold={threshold:.2f} precision={precision:.2f} recall={recall:.2f} f1={f1:.2f}"
        )
    # Highest F1; on ties prefer the stricter threshold (fewer wasted tokens).
    f1, threshold, precision, recall = max(results, key=lambda item: (item[0], item[1]))
    print(f"recommend MIN_BEST_SCORE={threshold} (labelled={len(labelled)}, f1={f1:.2f})")


def write_csv(rows: list[dict[str, str]], out_dir: Path) -> Path:
    out = out_dir / f"context-gate-{datetime.now(UTC):%Y-%m-%d}.csv"
    missing = [d for d in (out.parent, *out.parent.parents) if not d.exists()]
    out.parent.mkdir(parents=True, exist_ok=True)
    for directory in missing:  # mkdir's mode applies to the leaf only; every new one is private
        directory.chmod(0o700)
    with out.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--store", type=Path, help="source memory.sqlite (default: project's)")
    parser.add_argument("--work-dir", type=Path, help="scratch directory for the copy")
    parser.add_argument("--out-dir", type=Path, help="CSV directory (default: git-ignored)")
    parser.add_argument("--labels", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.labels:
        with args.labels.open() as handle:
            recommend(list(csv.DictReader(handle)))
        return 0
    store = (args.store or root / STORE_RELATIVE).resolve()
    out_dir = args.out_dir or root / ".project-memory/tuning"
    with tempfile.TemporaryDirectory(prefix="gate-tune-") as temporary:
        rows = measure(root, store, args.limit, args.work_dir or Path(temporary))
    out = write_csv(rows, out_dir)
    for line in summarize(rows):
        print(line)
    print(f"details={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
