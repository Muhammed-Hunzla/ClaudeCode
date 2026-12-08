"""Run upstream deterministic Understand Anything parser/merge on context only."""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .routing import MARKER, atomic_write, projection_lock, publish_context, reject_symlink_path

# Tested upstream script contract. Upgrades require rerunning integration tests and review.
UPSTREAM_SHA256 = {
    "parse-knowledge-base.py": "4eb78d9a8a628bb4547a0c88cb57c2b2a22ba595664736a579ad56d9e46d7249",
    "merge-knowledge-graph.py": "97e625234ce28bec7b1b02ec7191c70c6c75a54dda3579f7e94bc06ec10679f3",
}


def refresh_context_graph(
    engine: Any, project_id: str, semantic: bool = False, skill_dir: Path | None = None
) -> dict[str, Any]:
    if semantic:
        raise ValueError("Semantic graph enrichment requires an approved processing provider")
    published = publish_context(engine, project_id)
    root = Path(published["path"]).parent
    reject_symlink_path(root / ".ua")
    skill = skill_dir or Path.home() / ".agents/skills/understand-knowledge"
    scripts = [skill / name for name in ("parse-knowledge-base.py", "merge-knowledge-graph.py")]
    if not all(p.is_file() for p in scripts):
        raise FileNotFoundError("Understand Anything knowledge scripts are not installed")
    fingerprints = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in scripts}
    if fingerprints != UPSTREAM_SHA256:
        raise ValueError(
            "Understand Anything script version changed; review/test adapter before refresh"
        )
    # Stage only the current revision: no old projections, stale AI batches or code graph.
    with (
        projection_lock(root),
        tempfile.TemporaryDirectory(prefix=".graph-", dir=root) as directory,
    ):
        stage = Path(directory)
        index = (root / "index.md").read_text()
        shutil.copy2(root / "index.md", stage / "index.md")
        revision = json.loads(index.split(MARKER)[1].split("\n-->")[0])["revision"]
        source = root / "wiki" / f"rev-{revision}"
        if source.exists():
            shutil.copytree(source, stage / "wiki" / f"rev-{revision}")
        else:
            (stage / "wiki").mkdir()
        for script in scripts:
            result = subprocess.run(
                [sys.executable, str(script), str(stage)],
                capture_output=True,
                check=False,
                text=True,
                timeout=5,
            )
            if result.returncode:
                raise RuntimeError(
                    f"Understand Anything {script.name} failed: {result.stderr[-1500:]}"
                )
        graph = json.loads((stage / ".ua/intermediate/assembled-graph.json").read_text())
        if graph.get("kind") != "knowledge":
            raise ValueError("Unsupported upstream graph kind")
        ids = {n["id"] for n in graph["nodes"]}
        required = {"id", "type", "name", "summary", "tags", "complexity"}
        if any(not required.issubset(n) for n in graph["nodes"]):
            raise ValueError("Unsupported upstream node contract")
        if any(e["source"] not in ids or e["target"] not in ids for e in graph["edges"]):
            raise ValueError("Graph contains dangling references")
        for node in graph["nodes"]:
            if node.get("type") == "article" and node.get("filePath"):
                relative = Path("wiki") / node["filePath"]
                if not (root / relative).is_file():
                    raise ValueError("Graph article path is unresolved")
                node["filePath"] = relative.as_posix()
        graph["project"]["rootPath"] = str(root)
        graph["contextProvenance"] = {
            "project_id": project_id,
            "revision": revision,
            "scripts": fingerprints,
            "semantic": False,
        }
        output = root / ".ua/knowledge-graph.json"
        atomic_write(output, json.dumps(graph, indent=2))
    return {
        "validated": True,
        "path": str(output),
        "output_path": str(output),
        "revision": revision,
        "nodes": len(graph["nodes"]),
        "edges": len(graph["edges"]),
        "provider_calls": 0,
        "upstream_fingerprints": fingerprints,
    }
