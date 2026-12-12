"""Repository rule and skill files: budget, frontmatter and cross-references."""

import json
import re
from pathlib import Path

import pytest

from project_context import changelog_format, rules_budget

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / "home/skills"
NEW_SKILLS = [
    "reuse-review",
    "verify-loop",
    "secrets-handling",
    "spec-first",
    "claude-mem-coexistence",
    "message-writing",
]


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    assert text.startswith("---\n"), path
    block = text.split("---\n", 2)[1]
    return dict(line.split(": ", 1) for line in block.strip().splitlines())


@pytest.mark.parametrize("skill", sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md")))
def test_every_skill_has_matching_frontmatter(skill):
    meta = _frontmatter(SKILLS / skill / "SKILL.md")
    assert meta["name"] == skill
    assert len(meta["description"]) >= 40


@pytest.mark.parametrize("skill", NEW_SKILLS)
def test_new_skills_are_in_the_capability_manifest(skill):
    manifest = json.loads((ROOT / "config/environment-capabilities.json").read_text())
    sources = {item["id"]: item["source"] for item in manifest["capabilities"]}
    assert sources["skill." + skill] == "home/skills/" + skill + "/SKILL.md"


def test_project_context_skill_holds_the_extraction_procedure():
    text = (SKILLS / "project-context/SKILL.md").read_text()
    for phrase in ("claim_extraction", "complete_extraction", "claim-extraction", "15 minutes"):
        assert phrase in text


def test_message_writing_skill_holds_the_agreed_rules():
    text = (SKILLS / "message-writing/SKILL.md").read_text()
    for phrase in (
        "Formal",
        "Semi-formal",
        "Informal",
        "Unclear → semi-formal",
        "people file",
        "Tone:",
        "at most once per message",
        "One clear, easy ask",
        "150 words",
        "em dashes",
        "en dashes",
        "exclamation mark",
        "subject lines",
        "references/communication-playbook-full-text.md",
    ):
        assert phrase in text, phrase
    assert "private/" not in text


def test_message_writing_skill_contains_no_dashes_it_forbids():
    text = (SKILLS / "message-writing/SKILL.md").read_text()
    body = text.replace("em dashes (—)", "").replace("en dashes (–)", "")
    assert "—" not in body and "–" not in body


@pytest.mark.parametrize(
    "name", ["communication-playbook-full-text.md", "Communication_Playbook.pdf"]
)
def test_playbook_ships_with_the_skill(name):
    path = SKILLS / "message-writing/references" / name
    assert path.is_file() and path.stat().st_size > 10_000, name
    assert "message-writing" not in (ROOT / ".gitignore").read_text()


def test_playbook_text_has_every_page():
    text = (SKILLS / "message-writing/references/communication-playbook-full-text.md").read_text()
    assert all(f"## Page {n}\n" in text for n in range(1, 55))


RULES = ROOT / "home/rules"


def test_principles_cover_every_spec_item():
    text = (RULES / "principles.md").read_text()
    for phrase in (
        "Find a way yourself",
        "second, independent method",
        "live source",
        "failing case",
        "Tag test data",
        "deploy target",
        "scope exception",
        "Long output",
        "code graph",
        "two failed attempts",
        "the `message-writing` skill",
        "**Done**",
        "**Proof**",
        "**Not verified**",
        "**Needs you**",
        "**Next**",
    ):
        assert phrase in text, phrase


def test_conflict_procedure_lives_in_the_single_source_section():
    text = (RULES / "code-quality.md").read_text()
    section = text.split("## Single source of truth", 1)[1].split("\n## ", 1)[0]
    for phrase in ("Conflict procedure", "find the authoritative source", "fix the copy", "dated"):
        assert phrase in section, phrase


def test_router_lists_every_rule_file():
    router = (ROOT / "home/CLAUDE.md").read_text()
    for rule in RULES.glob("*.md"):
        assert "`" + rule.name + "`" in router, rule.name
    manifest = json.loads((ROOT / "config/environment-capabilities.json").read_text())
    sources = {item["source"] for item in manifest["capabilities"]}
    for rule in RULES.glob("*.md"):
        assert "home/rules/" + rule.name in sources, rule.name


def test_repository_rules_fit_the_budget():
    total = rules_budget.measure([RULES])
    assert total < rules_budget.WARN_BYTES, total
    assert rules_budget.status(total) == "ok"


def test_every_rule_starts_with_a_heading_and_stays_short():
    for rule in RULES.glob("*.md"):
        text = rule.read_text()
        assert text.startswith("# "), rule.name
        assert rule.stat().st_size <= 3 * 1024, rule.name


def test_skills_named_by_rules_exist():
    for rule in RULES.glob("*.md"):
        for name in re.findall(r"the `([a-z0-9-]+)` skill", rule.read_text()):
            assert (SKILLS / name / "SKILL.md").is_file(), (rule.name, name)


@pytest.mark.parametrize(
    "rule, phrases",
    [
        ("reusability.md", ["reuse-preflight", "second matching use", "Reuse review", "agent_id"]),
        (
            "verification.md",
            ["TEST-CHANGE:", "BLOCKED:", "Playwright", "verify-command", "phone width (375 px)"],
        ),
        ("premium-design.md", ["browser step in `verification.md`"]),
        ("secrets.md", ["rotate", ".env.example", "printenv", "ask the user to run"]),
        ("spec-first.md", ["80%", "AskUserQuestion", "acceptance criteria"]),
        ("project-context.md", ["index.md", "claim_extraction", "complete_extraction"]),
        ("git-workflow.md", ["only when the user asks", "type(scope): summary"]),
        ("documentation.md", ["- [Area]", "verify gate", "ROADMAP"]),
        ("repo-hygiene.md", [".project-memory/", ".env.example"]),
    ],
)
def test_core_must_lines_survive_the_trim(rule, phrases):
    text = (RULES / rule).read_text()
    for phrase in phrases:
        assert phrase in text, (rule, phrase)


@pytest.mark.parametrize("path", ["CHANGELOG.md", "templates/claude/CHANGELOG.md"])
def test_changelogs_follow_the_entry_format(path):
    text = (ROOT / path).read_text()
    assert "one `- [Area] summary` line per change" in text
    assert changelog_format.problems(text) == []
