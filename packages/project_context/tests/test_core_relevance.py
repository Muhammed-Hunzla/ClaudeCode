"""Fifty labeled natural questions over deterministic topic vocabulary (not semantic search)."""

from project_context.engine import Engine


def test_fifty_labeled_topic_questions_recall_at_ten(tmp_path):
    e = Engine(tmp_path / "registry")
    root = tmp_path / "project"
    root.mkdir()
    project = e.register(root)["project_id"]
    groups = [
        (
            "navigation",
            "Header uses cobalt blue.",
            [
                "Finish the mobile menu",
                "Explain navbar requirements",
                "Which navigation design was chosen",
                "Show header details",
                "What remains for the sidebar",
                "Review menu behavior",
                "Find the navbar decision",
                "Continue navigation work",
            ],
        ),
        (
            "identity",
            "Authentication uses verified email.",
            [
                "Explain login requirements",
                "Review auth behavior",
                "What is the authentication decision",
                "Show account access rules",
                "Continue login work",
                "Find the password policy",
                "What remains for auth",
            ],
        ),
        (
            "billing",
            "Invoices use monthly payment terms.",
            [
                "Explain billing requirements",
                "Show payment terms",
                "Which invoice decision was approved",
                "Review subscription behavior",
                "Continue billing work",
                "Find payment details",
                "What remains for invoices",
            ],
        ),
        (
            "verification",
            "Pytest returned all green checks.",
            [
                "Show test outcomes",
                "Which tests passed",
                "Review lint evidence",
                "What build result was recorded",
                "Explain verification status",
                "Find pytest output",
                "Continue test verification",
            ],
        ),
        (
            "decisions",
            "Approved requirement is a shared component.",
            [
                "List the decision",
                "Which requirement is approved",
                "Show requirements evidence",
                "Review approved choices",
                "Find decision history",
                "Explain the requirement",
                "Continue approved work",
            ],
        ),
        (
            "communications",
            "Meeting notes identify Morgan as reviewer.",
            [
                "Find meeting notes",
                "Show slack discussion",
                "Review teams context",
                "Explain granola notes",
                "Which people were involved",
                "Find message context",
                "Continue meeting review",
            ],
        ),
        (
            "context",
            "Project memory stays in a local SQLite archive.",
            [
                "Explain context storage",
                "Show memory requirements",
                "Review routing design",
                "Find codex integration details",
                "Explain claude integration",
                "Continue context work",
                "What memory design was chosen",
            ],
        ),
    ]
    expected = {}
    for topic, body, _ in groups:
        receipt = e.record_event(
            project, {"source": "fixture", "source_id": topic, "role": "user", "body": body}
        )
        e.record_decision(project, f"{topic} requirement", [receipt["event_id"]], "confirmed")
        expected[topic] = receipt["event_id"]
    questions = [(topic, q) for topic, _, items in groups for q in items]
    assert len(questions) == 50
    hits = 0
    for index, (topic, question) in enumerate(questions):
        packet = e.prepare_prompt(project, "codex", "questions", str(index), "1", question, 4000)
        hits += int(expected[topic] in [row["event_id"] for row in packet["evidence"][:10]])
    assert hits / 50 >= 0.9, f"Topic vocabulary recall@10: {hits}/50"
    print(f"Topic vocabulary recall@10: {hits}/50; no embedding/model calls")
