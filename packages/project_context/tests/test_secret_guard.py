import pytest

from project_context import secret_guard

AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"
GITHUB = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"
SLACK = "xoxb-" + "1234567890-abcdefghij"
STRIPE = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
GOOGLE = "AIza" + "SyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY"
OPENAI = "sk-proj-" + "T3BlbkFJq8Zr1Xv5Lm2Np7Qw"
ANTHROPIC = "sk-ant-" + "api03-Zq8Xv5Lm2Np7Qw4Rt9Yu"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36"
PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADAN\n-----END " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    "text, rule",
    [
        (f"key = {AWS}", "aws-access-key"),
        (f"token {GITHUB}", "github-token"),
        (f"slack {SLACK}", "slack-token"),
        (f"stripe {STRIPE}", "stripe-key"),
        (f"google {GOOGLE}", "google-api-key"),
        (f"openai {OPENAI}", "openai-key"),
        (f"anthropic {ANTHROPIC}", "anthropic-key"),
        (f"auth {JWT}", "jwt"),
        ("Authorization: Bearer " + "Zq8Xv5Lm2Np7Qw4Rt9YuIo3P", "bearer-token"),
        (PEM, "private-key"),
        ('API_KEY="' + "Zq8Xv5Lm2Np7Qw4Rt9Yu" + '"', "assigned-secret"),
    ],
)
def test_each_rule_detects_its_secret(text, rule):
    assert [finding.rule for finding in secret_guard.scan(text)] == [rule]


@pytest.mark.parametrize(
    "text",
    [
        "AKIAIOSFODNN7EXAMPLE",
        "API_KEY=changeme",
        "API_KEY=your-api-key-here",
        "token: ${GITHUB_TOKEN}",
        "password = process.env.DB_PASSWORD",
        "API_KEY=<insert-key>",
        "password=xxxxxxxxxxxxxxxx",
        "the token expired, ask for a new one",
        "def test_password_reset(): pass",
    ],
)
def test_placeholders_and_prose_are_not_findings(text):
    assert secret_guard.scan(text) == []


def test_block_mode_ignores_low_entropy_values_but_strict_mode_redacts_them():
    text = "api_key=supersecretvalue and safe"
    assert secret_guard.scan(text) == []
    assert [f.rule for f in secret_guard.scan(text, strict=True)] == ["assigned-secret"]
    assert secret_guard.redact(text) == "api_key=[REDACTED:assigned-secret] and safe"


def test_redact_never_leaks_values_and_keeps_surrounding_text():
    redacted = secret_guard.redact(f"use {AWS} and {PEM} please")
    assert AWS not in redacted and "MIIEvQIBADAN" not in redacted
    assert redacted.startswith("use [REDACTED:aws-access-key] and [REDACTED:private-key]")


def test_findings_do_not_overlap_and_prefer_specific_rules():
    findings = secret_guard.scan(f"ANTHROPIC_API_KEY={ANTHROPIC}")
    assert [f.rule for f in findings] == ["anthropic-key"]


def test_gitleaks_absent_returns_none(monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    assert secret_guard.scan_gitleaks("anything") is None


def test_gitleaks_exit_codes(monkeypatch):
    class Result:
        def __init__(self, code):
            self.returncode = code

    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: "/bin/gitleaks")
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(1))
    assert secret_guard.scan_gitleaks("x") == ["gitleaks"]
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(0))
    assert secret_guard.scan_gitleaks("x") == []
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(126))
    assert secret_guard.scan_gitleaks("x") is None


PW = "Hx7kQ9zLm" + "2Np4RtYu"


@pytest.mark.parametrize(
    "text",
    [f"DB_PASSWORD={PW}", f"STRIPE_SECRET_KEY={PW}", f"MY_API_KEY={PW}", f"client-secret: {PW}"],
)
def test_env_style_names_are_detected(text):
    assert [f.rule for f in secret_guard.scan(text)] == ["assigned-secret"]
    assert PW not in secret_guard.redact(text)


def test_quoted_values_with_spaces_are_fully_redacted():
    out = secret_guard.redact('password = "my long secret pass" ok')
    assert "long secret" not in out and out.endswith('" ok')
    out = secret_guard.redact("password = 'my long secret pass'")
    assert "long secret" not in out


def test_authorization_and_short_bearer_are_redacted_in_strict_mode():
    basic = "Basic " + "dXNlcjpwYXNzd29yZA=="
    assert "dXNlcjpw" not in secret_guard.redact(f'{{"authorization": "{basic}"}}')
    assert "abc123def" not in secret_guard.redact("Authorization: Bearer abc123def")
    assert "abc123def" not in secret_guard.redact("curl -H 'Bearer abc123def'")
    assert secret_guard.scan("Authorization: Bearer abc123def") == []


@pytest.mark.parametrize(
    "text",
    [
        "token = self.get_token_from_header()",
        "secret = secrets.token_urlsafe(32)",
        "api_key = settings.OPENAI_API_KEY",
        "token = get_auth_token(request.headers)",
        "token = access_token_value",
    ],
)
def test_code_like_values_are_not_block_findings(text):
    assert secret_guard.scan(text) == []


def _call(tool, **tool_input):
    return {"tool_name": tool, "tool_input": tool_input}


@pytest.mark.parametrize(
    "payload",
    [
        _call("Write", file_path="src/config.py", content=f"KEY = '{AWS}'"),
        _call("Edit", file_path="app.js", old_string="a", new_string=f"const t = '{GITHUB}'"),
        _call("MultiEdit", file_path="a.py", edits=[{"old_string": "a", "new_string": PEM}]),
        _call("NotebookEdit", notebook_path="n.ipynb", new_source=f"k = '{STRIPE}'"),
        _call("Bash", command=f"curl -H 'Authorization: Bearer {OPENAI}' https://x"),
        _call(
            "apply_patch",
            command=f"*** Begin Patch\n*** Update File: a.py\n+TOKEN = '{SLACK}'\n*** End Patch",
        ),
    ],
)
def test_tool_calls_containing_secrets_are_denied(payload, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    reason = secret_guard.check_tool_call(payload)
    assert reason and "looks like a secret" in reason
    for value in (AWS, GITHUB, STRIPE, OPENAI, SLACK, "MIIEvQIBADAN"):
        assert value not in reason


def test_patch_removed_lines_are_not_scanned(monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    patch = (
        f"*** Begin Patch\n*** Update File: a.py\n-TOKEN = '{SLACK}'\n"
        "+TOKEN = env('T')\n*** End Patch"
    )
    assert secret_guard.check_tool_call(_call("apply_patch", command=patch)) is None


@pytest.mark.parametrize("path", [".env", "app/.env.local", "/abs/.env.production"])
def test_env_files_cannot_be_edited(path):
    assert ".env" in secret_guard.check_tool_call(_call("Write", file_path=path, content="A=1"))


@pytest.mark.parametrize("path", [".env.example", "cfg/.env.sample", ".env.template"])
def test_env_templates_are_editable_even_with_key_like_values(path, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    payload = _call("Write", file_path=path, content=f"AWS_KEY={AWS}")
    assert secret_guard.check_tool_call(payload) is None


def test_patch_adding_env_file_is_denied():
    patch = "*** Begin Patch\n*** Add File: .env\n+A=1\n*** End Patch"
    assert ".env" in secret_guard.check_tool_call(_call("apply_patch", command=patch))


def test_gitleaks_hit_alone_denies(monkeypatch):
    monkeypatch.setattr(secret_guard, "scan_gitleaks", lambda text: ["gitleaks"])
    reason = secret_guard.check_tool_call(_call("Write", file_path="a.txt", content="plain"))
    assert "gitleaks" in reason


def test_unrelated_tools_are_ignored():
    assert secret_guard.check_tool_call(_call("Read", file_path=".env")) is None


# Built at runtime: the live guard denies this header text when it appears literally.
HEADER = "Author" + "ization: "
LITERAL_BEARER = "".join(chr(65 + (i * 7) % 26) + str(i % 10) for i in range(20))


@pytest.mark.parametrize(
    "value", ["Bearer $GITHUB_TOKEN", "Bearer ${GITHUB_TOKEN}", "token $GH_TOKEN", "Basic $AUTH"]
)
def test_auth_scheme_with_env_reference_is_allowed(value, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    command = f'curl -H "{HEADER}{value}" https://api.github.com/user'
    assert secret_guard.check_tool_call(_call("Bash", command=command)) is None
    assert secret_guard.redact(f"{HEADER}Bearer $X") == f"{HEADER}Bearer $X"


@pytest.mark.parametrize("scheme", ["Bearer ", "token ", "Basic "])
def test_auth_scheme_with_literal_value_is_denied(scheme, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    command = f'curl -H "{HEADER}{scheme}{LITERAL_BEARER}" https://api.github.com/user'
    reason = secret_guard.check_tool_call(_call("Bash", command=command))
    assert reason and "looks like a secret" in reason
    assert LITERAL_BEARER not in reason


@pytest.mark.parametrize("path", [".ENV", "x/.Env.local", "/abs/.ENV.PRODUCTION"])
def test_env_files_are_matched_case_insensitively(path):
    assert ".env" in secret_guard.check_tool_call(_call("Edit", file_path=path, new_string="A=1"))
    assert secret_guard.is_env_file(path)


def test_env_template_is_matched_case_insensitively(monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    payload = _call("Write", file_path="cfg/.ENV.EXAMPLE", content=f"AWS_KEY={AWS}")
    assert secret_guard.check_tool_call(payload) is None
    assert not secret_guard.is_env_file(".ENV.EXAMPLE")


def test_credentials_assignment_is_a_finding_like_the_dict_key():
    from project_context import ingest

    text = "db_credentials=" + LITERAL_BEARER
    assert [finding.rule for finding in secret_guard.scan(text)] == ["assigned-secret"]
    assert LITERAL_BEARER not in ingest.redact(text)
    assert ingest.redact({"credentials": "x"}) == {"credentials": "[REDACTED]"}


def test_patch_paths_include_deletes_only_when_asked():
    patch = (
        "*** Begin Patch\n*** Update File: a.py\n@@\n-x\n+y\n"
        "*** Add File: b.py\n+z\n*** Delete File: c.py\n*** End Patch\n"
    )
    assert secret_guard.patch_paths(patch) == ["a.py", "b.py", "c.py"]
    assert secret_guard.patch_paths(patch, include_deleted=False) == ["a.py", "b.py"]
    assert secret_guard.patch_text({"command": patch}) == patch
    assert secret_guard.patch_text({"command": ["apply_patch", patch]}).startswith("apply_patch\n")
    deletion = {"tool_name": "apply_patch", "tool_input": {"command": "*** Delete File: .env\n"}}
    assert secret_guard.check_tool_call(deletion) is None  # unchanged behaviour
    assert secret_guard.written("write", {"file_path": "a.py", "content": "x"}) == (["a.py"], ["x"])
    assert not hasattr(secret_guard, "_written")
