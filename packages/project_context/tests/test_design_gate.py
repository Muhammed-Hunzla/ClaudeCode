"""Design gate: a user-approved design receipt before screen-file writes, visual proof at Stop."""

import json
import os
import subprocess
import time

import pytest
from helpers import ask

from project_context import cli, design_gate, receipts, verify_gate
from project_context.hooks import handle_hook
from project_context.models import VERIFY_CONTINUATION
from project_context.reuse_gate import record_preflight

FIRST_REQUEST = "Make the header look better on mobile please."
CHOICE_PROMPT = "Go with the second option please, the calm sidebar layout looks best."
REFERENCE = "UI/UX Pro Max: minimal dashboard style, slate palette, Inter type scale, 8px grid."
PNG = b"\x89PNG\r\n\x1a\n"


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _make_repo(engine, root):
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('app')\n")
    (root / "src" / "App.tsx").write_text("export const App = () => null;\n")
    git(root, "init", "-q")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    return engine.register(root)["project_id"]


@pytest.fixture
def repo(tmp_path, engine):
    root = tmp_path / "repo"
    return engine, _make_repo(engine, root), root


def _reuse(engine, project, client="claude-code", session="s", agent_id=None):
    record_preflight(
        engine,
        project,
        client,
        session,
        "Shared app shell rendering",
        ["src/App.tsx"],
        ["src/App.tsx"],
        "Only the page content varies",
        ["src/app.py"],
        agent_id=agent_id,
    )


def _blocked(engine, project, root, client="claude-code", session="s"):
    """The user's request, then a screen write the design gate decides (a block when the
    session has no design receipt; the reuse gate runs first, so its receipt comes first)."""
    turn = f"t-{time.monotonic_ns()}"
    ask(engine, root, FIRST_REQUEST, client=client, session=session, turn=turn)
    _reuse(engine, project, client, session)
    return _decision(engine, _write(root, "src/App.tsx", client, session), client)


def _ready(engine, project, root, client="claude-code", prompt=CHOICE_PROMPT, session="s"):
    """After the gate blocked, the user's reply through the real hook, then this turn's reuse
    receipt: a design receipt may now quote the reply."""
    _blocked(engine, project, root, client, session)
    ask(engine, root, prompt, client=client, session=session, turn=f"t-{time.monotonic_ns()}")
    _reuse(engine, project, client, session)


def _designed(engine, project, root, client="claude-code"):
    """A session whose user approved a design (a valid design receipt)."""
    _ready(engine, project, root, client)
    design_gate.record_design(engine, project, client, "s", REFERENCE, _choice())


def _write(root, path, client="claude-code", session="s", **extra):
    target = str(root / path)
    if client == "codex":
        patch = f"*** Begin Patch\n*** Add File: {target}\n+x\n*** End Patch\n"
        call = {"tool_name": "apply_patch", "tool_input": {"command": patch}}
    else:
        call = {"tool_name": "Write", "tool_input": {"file_path": target, "content": "x"}}
    base = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(root)}
    return base | call | extra


def _shell(root, command):
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "s",
        "cwd": str(root),
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }


def _decision(engine, payload, client="claude-code"):
    output = handle_hook(engine, client, payload)
    specific = output.get("hookSpecificOutput", {})
    return specific.get("permissionDecision", "allow"), specific.get("permissionDecisionReason", "")


def _choice(quote=CHOICE_PROMPT, options=("Dense data grid", "Calm sidebar layout")):
    chosen = options[-1]
    return {"kind": "user_choice", "options": list(options), "chosen": chosen, "user_quote": quote}


# --- A. screen-file detection ----------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "src/App.tsx",
        "src/Button.jsx",
        "src/Page.vue",
        "src/Card.svelte",
        "src/pages/index.astro",
        "public/index.html",
        "src/styles.css",
        "src/theme.scss",
        "src/theme.sass",
        "src/theme.less",
        "tailwind.config.js",
        "tailwind.config.ts",
        "postcss.config.cjs",
        "SRC/APP.TSX",
    ],
)
def test_screen_files_are_detected(path):
    assert design_gate.is_screen_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "src/app.ts",
        "README.md",
        "node_modules/pkg/index.html",
        "dist/index.html",
        "build/app.css",
        ".next/static/app.css",
        "coverage/index.html",
        "src/__tests__/App.tsx",
        "tests/page.html",
        "test/page.css",
        "src/App.test.tsx",
        "src/App.spec.jsx",
        "src/Button.stories.tsx",
        ".project-memory/proofs/x.html",
        ".superpowers/sdd/mock.html",
    ],
)
def test_non_screen_files_are_excluded(path):
    assert not design_gate.is_screen_file(path)


def test_exclusions_are_judged_inside_the_project_root(tmp_path):
    root = tmp_path / "test" / "app"
    assert design_gate.is_screen_file(str(root / "src/App.tsx"), root)
    assert not design_gate.is_screen_file(str(root / "tests/App.tsx"), root)


# --- B. design receipt -----------------------------------------------------------------------


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_screen_write_needs_a_design_receipt_then_is_allowed(repo, client):
    engine, project, root = repo
    _ready(engine, project, root, client)
    decision, reason = _decision(engine, _write(root, "src/App.tsx", client), client)
    assert decision == "deny"
    for phrase in ("ui-ux-pro-max", "design-preflight", "user_choice", "user_spec", project):
        assert phrase in reason, phrase
    record = design_gate.record_design(engine, project, client, "s", REFERENCE, _choice())
    assert record["receipt_id"]
    assert _decision(engine, _write(root, "src/App.tsx", client), client)[0] == "allow"
    # The receipt lasts for the session: a later turn (its own reuse receipt) is not re-blocked.
    _ready(engine, project, root, client, prompt="Now tweak the header spacing a little.")
    assert _decision(engine, _write(root, "src/styles.css", client), client)[0] == "allow"
    # Another session has no receipt.
    _ready(engine, project, root, client, session="other")
    assert _decision(engine, _write(root, "src/App.tsx", client, "other"), client)[0] == "deny"


def test_non_screen_write_is_unaffected(repo):
    engine, project, root = repo
    _ready(engine, project, root)
    assert _decision(engine, _write(root, "src/app.py"))[0] == "allow"
    assert _decision(engine, _write(root, "src/App.test.tsx"))[0] == "allow"


def test_projectless_screen_write_is_allowed(tmp_path, engine):
    loose = tmp_path / "loose"
    loose.mkdir()
    assert design_gate.check_design_preflight(engine, _write(loose, "index.html"), "codex") == {}


def test_shell_writes_to_screen_files_are_caught(repo):
    engine, project, root = repo
    _ready(engine, project, root)
    (root / "p.diff").write_text("--- a/src/App.tsx\n+++ b/src/App.tsx\n@@ -1 +1 @@\n-a\n+b\n")
    for command in (
        "cat > src/App.tsx <<'EOF'\nx\nEOF",
        "sed -i '' 's/a/b/' src/styles.css",
        "python3 -c \"open('src/App.tsx','w').write('x')\"",
        # Review I3: formatters, fixers, patches, links and copies write screen files too.
        "npx prettier --write src/App.tsx",
        "npx eslint --fix src/App.tsx",
        "git apply p.diff",
        "patch -p1 < p.diff",
        "ln -sf ../shared.css src/theme.css",
        "dd if=new.css of=src/theme.css",
        "rsync -a new.css src/theme.css",
        "cp new.tsx src/App.tsx",
    ):
        verdict = design_gate.check_design_preflight(engine, _shell(root, command), "claude-code")
        assert verdict.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", command
    for command in (
        "cat src/App.tsx",
        "grep -n App src/App.tsx > /tmp/out.txt",
        # Review I4: a screen file that is only read inside a writing command is not a target.
        "grep -n header src/App.tsx | tee notes.txt",
        "python scripts/lint.py src/App.tsx",
        "git commit -m 'tweak src/App.tsx' && touch notes.txt",
        "cat src/App.tsx > notes.txt",
    ):
        assert (
            design_gate.check_design_preflight(engine, _shell(root, command), "claude-code") == {}
        ), command


def test_fabricated_quote_is_rejected(repo):
    engine, project, root = repo
    _ready(engine, project, root)
    with pytest.raises(ValueError, match="user_quote"):
        design_gate.record_design(
            engine, project, "claude-code", "s", REFERENCE, _choice("I love the dense grid")
        )
    # Whitespace differences are normalised; the exact words still have to be there.
    spaced = "Go  with the\nsecond   option please, the calm  sidebar layout"
    assert design_gate.record_design(
        engine, project, "claude-code", "s", REFERENCE, _choice(spaced)
    )


def test_quote_must_come_from_this_session_and_project(repo, tmp_path):
    engine, project, root = repo
    _ready(engine, project, root, session="elsewhere")
    # No block in session s here: nothing the user said can answer a design question yet.
    with pytest.raises(ValueError, match="pending"):
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, _choice())
    _blocked(engine, project, root, session="s")
    with pytest.raises(ValueError, match="user_quote"):  # the reply was in another session
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, _choice())
    other_root = tmp_path / "other"
    other = _make_repo(engine, other_root)
    _ready(engine, other, other_root, session="t")
    with pytest.raises(ValueError, match="pending"):  # session t never blocked in `project`
        design_gate.record_design(engine, project, "claude-code", "t", REFERENCE, _choice())
    assert design_gate.record_design(engine, other, "claude-code", "t", REFERENCE, _choice())


def test_prompts_not_typed_by_the_user_do_not_count(repo):
    engine, project, root = repo
    _blocked(engine, project, root)
    # A prompt recorded through the MCP/CLI prepare path (an agent can call it) is not trusted.
    engine.prepare_prompt(project, "claude-code", "s", "t9", "r", "Use the calm sidebar layout now")
    # Subagent hand-backs and task notifications arrive as prompts but are not the user.
    hand_back = '<agent-message from="a1">Use the bold hero layout here</agent-message>'
    ask(engine, root, hand_back, client="claude-code")
    notice = "<task-notification>Pick the bold hero layout</task-notification>"
    ask(engine, root, notice, client="claude-code")
    # The user's own words around a hand-back still count.
    ask(engine, root, hand_back + " Keep the calm sidebar layout from before", client="claude-code")
    for quote in ("Use the calm sidebar layout", "Use the bold hero layout", "Pick the bold hero"):
        with pytest.raises(ValueError, match="user_quote"):
            design_gate.record_design(
                engine, project, "claude-code", "s", REFERENCE, _choice(quote)
            )
    kept = _choice("Keep the calm sidebar layout")
    assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, kept)


@pytest.mark.parametrize(
    "decision, message",
    [
        (_choice(options=("Only one",)), "options"),
        ({**_choice(), "chosen": "Something else"}, "chosen"),
        (_choice(quote="Go with"), "3 words"),
        ({"kind": "guess", "user_quote": CHOICE_PROMPT}, "kind"),
        ({"kind": "user_spec"}, "user_quote"),
    ],
)
def test_malformed_decisions_are_rejected(repo, decision, message):
    engine, project, root = repo
    _ready(engine, project, root)
    with pytest.raises(ValueError, match=message):
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, decision)


def test_design_reference_must_say_what_the_skill_said(repo):
    engine, project, root = repo
    _ready(engine, project, root)
    with pytest.raises(ValueError, match="design_reference"):
        design_gate.record_design(engine, project, "claude-code", "s", "looks fine", _choice())


def test_user_spec_receipt_allows(repo):
    engine, project, root = repo
    _ready(engine, project, root, prompt="Make the button blue with 12px radius and bold label.")
    spec = {"kind": "user_spec", "user_quote": "button blue with 12px radius"}
    assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, spec)
    assert _decision(engine, _write(root, "src/App.tsx"))[0] == "allow"


def test_subagent_inherits_the_parent_session_receipt_and_can_hold_its_own(repo):
    engine, project, root = repo
    _ready(engine, project, root)
    call = _write(root, "src/App.tsx", agent_id="agent-one")
    _reuse(engine, project, agent_id="agent-one")
    decision, reason = _decision(engine, call)
    assert decision == "deny" and '"agent_id": "agent-one"' in reason
    design_gate.record_design(
        engine, project, "claude-code", "s", REFERENCE, _choice(), agent_id="agent-one"
    )
    assert _decision(engine, call)[0] == "allow"
    assert _decision(engine, _write(root, "src/App.tsx"))[0] == "deny"  # the parent has none
    design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, _choice())
    _reuse(engine, project, agent_id="agent-two")
    other = _write(root, "src/App.tsx", agent_id="agent-two")
    assert _decision(engine, other)[0] == "allow"  # inherited from the parent session


def test_cli_design_preflight_round_trip(repo, capsys):
    engine, project, root = repo
    _ready(engine, project, root)
    registry = ["--registry", str(engine.registry_dir)]
    value = {
        "client": "claude-code",
        "session_id": "s",
        "design_reference": REFERENCE,
        "decision": _choice(),
    }
    code = cli.main(registry + ["design-preflight", project, json.dumps(value)])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert json.loads(out.out)["receipt_id"]
    bad = dict(value, decision=_choice("words the user never typed"))
    assert cli.main(registry + ["design-preflight", project, json.dumps(bad)]) == 1
    assert "user_quote" in capsys.readouterr().err


def test_design_receipt_key_never_holds_a_secret_session_id():
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    assert secret not in receipts.receipt_key("design-preflight", "codex", secret)
    assert receipts.receipt_key("design-preflight", "codex", "s1", "a1") == (
        "design-preflight:codex:s1:agent:a1"
    )


# --- C. visual proof at Stop -----------------------------------------------------------------


def _image(path, width=375, header=PNG, size=4096):
    """A file that passes the magic-byte check: PNG with an IHDR width, or other headers."""
    body = bytearray(header)
    if header == PNG:
        body += b"\x00\x00\x00\x0dIHDR" + width.to_bytes(4, "big") + (800).to_bytes(4, "big")
    body += os.urandom(size)
    path.write_bytes(bytes(body))
    return str(path)


def _shots(tmp_path, phone=375, desktop=1280):
    return [
        {"path": _image(tmp_path / "phone.png", phone * 2), "width": phone},
        {"path": _image(tmp_path / "desktop.png", desktop), "width": desktop},
    ]


def _begin(engine, project, root, client="claude-code"):
    verify_gate.begin_turn(engine, project, client, "s", "t1", str(root))


def _stop(engine, project, message="Done.", client="claude-code"):
    payload = {"last_assistant_message": message}
    return design_gate.check_visual(engine, project, client, "s", payload)


def test_stop_sends_back_when_screen_files_changed_without_proof(repo):
    engine, project, root = repo
    _designed(engine, project, root)  # the visual check runs once the design is approved
    _begin(engine, project, root)
    (root / "src" / "App.tsx").write_text("export const App = () => 'new';\n")
    for _ in range(verify_gate.MAX_BLOCKS):
        out = _stop(engine, project)
        assert out["decision"] == "block"
        assert out["reason"].startswith(VERIFY_CONTINUATION)
        for phrase in ("375 px", "1280 px", "visual-proof", "NOT CHECKED VISUALLY:", "src/App.tsx"):
            assert phrase in out["reason"], phrase
    out = _stop(engine, project)  # the verify gate's re-prompt cap
    assert "decision" not in out and "not checked visually" in out["systemMessage"].lower()


def test_stop_ignores_turns_without_screen_changes(repo):
    engine, project, root = repo
    _begin(engine, project, root)
    (root / "src" / "app.py").write_text("print('changed')\n")
    (root / "src" / "App.test.tsx").write_text("test\n")
    assert _stop(engine, project) == {}


def test_stop_passes_with_valid_proof(repo, tmp_path):
    engine, project, root = repo
    _designed(engine, project, root)  # the visual check runs once the design is approved
    _begin(engine, project, root)
    (root / "src" / "styles.css").write_text("body { margin: 0 }\n")
    time.sleep(0.01)
    proof = design_gate.record_visual_proof(engine, project, "claude-code", "s", _shots(tmp_path))
    assert proof["receipt_id"]
    out = _stop(engine, project)
    assert "decision" not in out and "Visually checked" in out["systemMessage"]
    # A screen edit after the proof needs a fresh one.
    time.sleep(0.01)
    (root / "src" / "styles.css").write_text("body { margin: 1px }\n")
    assert _stop(engine, project)["decision"] == "block"


def test_stop_passes_with_not_checked_visually_line(repo):
    engine, project, root = repo
    _designed(engine, project, root)  # the visual check runs once the design is approved
    _begin(engine, project, root)
    (root / "src" / "App.tsx").write_text("export const App = () => 'x';\n")
    out = _stop(engine, project, "Done.\nNOT CHECKED VISUALLY: no browser in this sandbox")
    assert "decision" not in out and "no browser in this sandbox" in out["systemMessage"]
    assert _stop(engine, project, "NOT CHECKED VISUALLY:")["decision"] == "block"  # no reason


def test_stop_respects_the_blocked_escape(repo):
    engine, project, root = repo
    _begin(engine, project, root)
    (root / "src" / "App.tsx").write_text("export const App = () => 'x';\n")
    assert "decision" not in _stop(engine, project, "BLOCKED: the dev server will not start")


def test_stale_proof_is_rejected(repo, tmp_path):
    engine, project, root = repo
    _begin(engine, project, root)
    shots = _shots(tmp_path)
    time.sleep(0.01)
    (root / "src" / "App.tsx").write_text("export const App = () => 'later';\n")
    with pytest.raises(ValueError, match="older than"):
        design_gate.record_visual_proof(engine, project, "claude-code", "s", shots)


def _bad_header(t):
    return [_shots(t)[0], {"path": _image(t / "a.png", header=b"GIF89a"), "width": 1280}]


@pytest.mark.parametrize(
    "shots, message",
    [
        (lambda t: _shots(t)[:1], "desktop"),
        (lambda t: _shots(t)[1:], "phone"),
        (lambda t: [_shots(t)[0], {"path": _image(t / "m.png", 800), "width": 800}], "desktop"),
        (lambda t: [_shots(t)[0], {"path": str(t / "missing.png"), "width": 1280}], "exist"),
        (_bad_header, "PNG, JPEG or WebP"),
        (
            lambda t: [_shots(t)[0], {"path": _image(t / "s.png", 1280, size=10), "width": 1280}],
            "1 KB",
        ),
        (lambda t: [_shots(t)[0], {"path": _shots(t)[0]["path"], "width": 1280}], "same"),
        (lambda t: [_shots(t)[0], {"path": _image(t / "w.png", 375), "width": 1280}], "pixels"),
        (lambda t: [_shots(t)[0], {"path": _shots(t)[1]["path"], "width": True}], "width"),
    ],
)
def test_bad_visual_proof_is_rejected(repo, tmp_path, shots, message):
    engine, project, root = repo
    _begin(engine, project, root)
    with pytest.raises(ValueError, match=message):
        design_gate.record_visual_proof(engine, project, "claude-code", "s", shots(tmp_path))


def test_jpeg_and_webp_screenshots_are_accepted(repo, tmp_path):
    engine, project, root = repo
    _begin(engine, project, root)
    shots = [
        {"path": _image(tmp_path / "p.jpg", header=b"\xff\xd8\xff\xe0"), "width": 390},
        {"path": _image(tmp_path / "d.webp", header=b"RIFF\x00\x00\x00\x00WEBP"), "width": 1440},
    ]
    assert design_gate.record_visual_proof(engine, project, "claude-code", "s", shots)


def test_cli_visual_proof_round_trip(repo, tmp_path, capsys):
    engine, project, root = repo
    _begin(engine, project, root)
    registry = ["--registry", str(engine.registry_dir)]
    value = {"client": "claude-code", "session_id": "s", "screenshots": _shots(tmp_path)}
    assert cli.main(registry + ["visual-proof", project, json.dumps(value)]) == 0
    assert json.loads(capsys.readouterr().out)["receipt_id"]
    value["screenshots"] = value["screenshots"][:1]
    assert cli.main(registry + ["visual-proof", project, json.dumps(value)]) == 1
    assert "desktop" in capsys.readouterr().err


def _stop_hook(engine, root, client):
    payload = {
        "hook_event_name": "Stop",
        "session_id": "s",
        "cwd": str(root),
        "last_assistant_message": "Done.",
    }
    return handle_hook(engine, client, payload)


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_stop_hook_runs_the_visual_check(repo, client):
    engine, project, root = repo
    # TEST-CHANGE: without a design receipt the Stop hook now asks for the design first
    # (review I3), so the visual-proof request is checked after an approved design.
    _designed(engine, project, root, client)
    ask(engine, root, "Restyle the header please.", client=client, session="s", turn="t1")
    (root / "src" / "App.tsx").write_text(f"export const App = () => '{client}';\n")
    out = _stop_hook(engine, root, client)
    assert out.get("decision") == "block" and "visual-proof" in out["reason"]


# --- review I3: Stop asks for the design receipt a shell write skipped ---------------------


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_stop_hook_asks_for_the_design_when_screen_files_changed_without_one(repo, client):
    engine, project, root = repo
    ask(engine, root, "Restyle the header please.", client=client, session="s", turn="t1")
    (root / "src" / "App.tsx").write_text(f"export const App = () => '{client}';\n")
    out = _stop_hook(engine, root, client)
    assert out.get("decision") == "block"
    for phrase in ("design-preflight", "ui-ux-pro-max", "BLOCKED: waiting", project):
        assert phrase in out["reason"], phrase


def test_only_blocked_waives_the_missing_design_receipt(repo):
    engine, project, root = repo
    _begin(engine, project, root)
    (root / "src" / "App.tsx").write_text("export const App = () => 'x';\n")
    out = _stop(engine, project, "Done.\nNOT CHECKED VISUALLY: no browser here")
    assert out["decision"] == "block" and "design-preflight" in out["reason"]
    waiting = "Which option?\nBLOCKED: waiting for the user's design choice"
    assert "decision" not in _stop(engine, project, waiting)
    for _ in range(verify_gate.MAX_BLOCKS - 1):  # one shared cap with the visual reminders
        assert _stop(engine, project)["decision"] == "block"
    out = _stop(engine, project)
    assert "decision" not in out and "design receipt" in out["systemMessage"]


def test_a_stop_block_lets_the_users_reply_answer_it(repo):
    engine, project, root = repo
    _begin(engine, project, root)
    (root / "src" / "App.tsx").write_text("export const App = () => 'x';\n")
    assert _stop(engine, project)["decision"] == "block"
    ask(engine, root, CHOICE_PROMPT, client="claude-code", session="s", turn="t2")
    assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, _choice())


# --- review I1: the receipt quotes the user's reply to the question asked after a block -----


def test_the_original_request_cannot_be_quoted(repo):
    engine, project, root = repo
    ask(engine, root, FIRST_REQUEST, client="claude-code", session="s", turn="t0")
    spec = {"kind": "user_spec", "user_quote": "make the header look better"}
    with pytest.raises(ValueError, match="pending"):  # the gate never blocked: no question
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, spec)
    _ready(engine, project, root)  # blocks, then the user replies with CHOICE_PROMPT
    spec = {"kind": "user_spec", "user_quote": "Make the header look better"}
    with pytest.raises(ValueError, match="after the design gate blocked"):
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, spec)


def test_the_denial_tells_the_assistant_to_ask_and_quote_the_reply(repo):
    engine, _project, root = repo
    reason = _blocked(engine, repo[1], root)[1]
    for phrase in ("end your turn", "after this block", "original request does not count"):
        assert phrase in reason, phrase


def test_a_choice_quote_must_name_the_chosen_option(repo):
    engine, project, root = repo
    _ready(engine, project, root, prompt="Yes that looks good to me, go ahead.")
    with pytest.raises(ValueError, match="name the chosen option"):
        design_gate.record_design(
            engine, project, "claude-code", "s", REFERENCE, _choice("that looks good to me")
        )
    spec = {"kind": "user_spec", "user_quote": "that looks good to me"}
    assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, spec)


LABELLED = ("A) Dense data grid", "B) Calm sidebar layout")


@pytest.mark.parametrize(
    "reply, quote, chosen, ok",
    [
        ("B", "B", 1, True),
        ("b.", "b.", 1, True),
        ("I would go with option b please", "go with option b", 1, True),
        ("Let us do B) for the dashboard", "do B) for the", 1, True),
        ("Take the calm   SIDEBAR layout", "calm SIDEBAR layout", 1, True),
        ("A bit calmer would be nice overall", "A bit calmer would", 1, False),
        ("A bit calmer would be nice overall", "A bit calmer would", 0, False),
        ("option A is the one for me", "option A is", 0, True),
    ],
)
def test_labelled_options_may_be_named_by_their_label(repo, reply, quote, chosen, ok):
    engine, project, root = repo
    _ready(engine, project, root, prompt=reply)
    decision = {
        "kind": "user_choice",
        "options": list(LABELLED),
        "chosen": LABELLED[chosen],
        "user_quote": quote,
    }
    if ok:
        assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, decision)
    else:
        with pytest.raises(ValueError, match="name the chosen option"):
            design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, decision)


def test_a_short_reply_counts_only_whole_and_only_for_a_choice(repo):
    engine, project, root = repo
    _ready(engine, project, root, prompt="B please")
    decision = {"kind": "user_choice", "options": list(LABELLED), "chosen": LABELLED[1]}
    for quote in ("B", "please"):  # part of a short reply
        with pytest.raises(ValueError, match="3 words"):
            design_gate.record_design(
                engine, project, "claude-code", "s", REFERENCE, decision | {"user_quote": quote}
            )
    full = decision | {"user_quote": "B please"}
    assert design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, full)
    with pytest.raises(ValueError, match="3 words"):
        spec = {"kind": "user_spec", "user_quote": "B please"}
        design_gate.record_design(engine, project, "claude-code", "s", REFERENCE, spec)


def test_the_first_allowed_write_echoes_the_recorded_decision(repo):
    engine, project, root = repo
    _designed(engine, project, root)
    out = handle_hook(engine, "claude-code", _write(root, "src/App.tsx"))
    assert "hookSpecificOutput" not in out
    assert 'option "Calm sidebar layout"' in out["systemMessage"]
    assert CHOICE_PROMPT in out["systemMessage"]
    assert "systemMessage" not in handle_hook(engine, "claude-code", _write(root, "src/a.css"))


# --- review I2: the project that owns a screen file decides, whatever the chat ------------


def test_a_screen_write_into_another_project_needs_that_projects_receipt(repo, tmp_path):
    engine, home, root = repo
    other_root = tmp_path / "b"
    other = _make_repo(engine, other_root)
    ask(engine, root, FIRST_REQUEST, client="claude-code", session="s", turn="t1")
    _reuse(engine, home)
    sibling = _write(root, other_root / "src" / "App.tsx")
    decision, reason = _decision(engine, sibling)
    assert decision == "deny" and other in reason and home not in reason
    # The user's reply arrives in this chat's own project; the receipt is the other project's.
    ask(engine, root, CHOICE_PROMPT, client="claude-code", session="s", turn="t2")
    _reuse(engine, home)
    design_gate.record_design(engine, other, "claude-code", "s", REFERENCE, _choice())
    assert _decision(engine, sibling)[0] == "allow"
    # Stop in this chat's project asks for the other project's screenshots.
    out = _stop(engine, home)
    assert out["decision"] == "block" and f"visual-proof {other}" in out["reason"]
    time.sleep(0.01)
    design_gate.record_visual_proof(engine, other, "claude-code", "s", _shots(tmp_path))
    out = _stop(engine, home)
    assert "decision" not in out and "Visually checked" in out["systemMessage"]


def test_a_screen_write_outside_every_project_stays_allowed(repo, tmp_path):
    engine, home, root = repo
    loose = tmp_path / "loose"
    loose.mkdir()
    ask(engine, root, FIRST_REQUEST, client="claude-code", session="s", turn="t1")
    _reuse(engine, home)
    assert _decision(engine, _write(root, loose / "index.html"))[0] == "allow"
