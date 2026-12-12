from project_context import rules_budget


def test_status_thresholds():
    assert rules_budget.WARN_BYTES == 24 * 1024
    assert rules_budget.FAIL_BYTES == 32 * 1024
    assert rules_budget.status(0) == "ok"
    assert rules_budget.status(rules_budget.WARN_BYTES - 1) == "ok"
    assert rules_budget.status(rules_budget.WARN_BYTES) == "warn"
    assert rules_budget.status(rules_budget.FAIL_BYTES - 1) == "warn"
    assert rules_budget.status(rules_budget.FAIL_BYTES) == "fail"


def test_measure_expands_directories_counts_each_file_once_and_skips_missing(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "a.md").write_text("é")  # two UTF-8 bytes
    (rules / "notes.txt").write_text("not a rule")
    linked = tmp_path / "linked"
    linked.symlink_to(rules, target_is_directory=True)
    paths = [rules, linked, rules / "a.md", tmp_path / "missing"]
    assert rules_budget.measure(paths) == 2
    assert rules_budget.files(paths) == [rules / "a.md"]


def test_report_and_message(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "a.md").write_text("abc")
    result = rules_budget.report([rules])
    assert result == {
        "total": 3,
        "status": "ok",
        "warn_bytes": rules_budget.WARN_BYTES,
        "fail_bytes": rules_budget.FAIL_BYTES,
        "files": [{"path": str(rules / "a.md"), "bytes": 3}],
    }
    assert rules_budget.message(result) is None
    (rules / "b.md").write_bytes(b"x" * rules_budget.WARN_BYTES)
    warn = rules_budget.message(rules_budget.report([rules]))
    assert warn is not None and warn.startswith("[RULES]") and "target" in warn
    (rules / "c.md").write_bytes(b"x" * rules_budget.FAIL_BYTES)
    fail = rules_budget.message(rules_budget.report([rules]))
    assert fail is not None and "limit" in fail


def test_default_paths_follow_claude_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cabinet"))
    cabinet = tmp_path / "cabinet"
    assert rules_budget.default_paths() == [cabinet / "rules", cabinet / "CLAUDE.md"]
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".claude"
    assert rules_budget.default_paths() == [home / "rules", home / "CLAUDE.md"]


def test_default_budget_counts_claude_md_and_its_imports_once(tmp_path, monkeypatch):
    """Final fix D2: the always-loaded total is rules/*.md plus CLAUDE.md and its @ imports."""
    config = tmp_path / "config"
    (config / "rules").mkdir(parents=True)
    (config / "extra").mkdir()
    (config / "rules" / "a.md").write_bytes(b"a" * 100)
    (config / "extra" / "b.md").write_bytes(b"b" * 50)
    (config / "extra" / "c.md").write_bytes(b"c" * 7)  # imported by b.md
    (config / "extra" / "b.md").write_text("b" * 46 + "\n@c.md\n")
    claude = "# Router\n\n@rules/a.md\nSee @extra/b.md and `@not/code.md`.\n"
    (config / "CLAUDE.md").write_text(claude)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    paths = rules_budget.default_paths()
    counted = {path.resolve() for path in rules_budget.files(paths)}
    assert counted == {
        (config / name).resolve()
        for name in ("rules/a.md", "CLAUDE.md", "extra/b.md", "extra/c.md")
    }
    expected = 100 + len(claude) + (config / "extra/b.md").stat().st_size + 7
    assert rules_budget.measure(paths) == expected
