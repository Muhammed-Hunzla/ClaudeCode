import shlex
import tempfile
import time

import pytest

from project_context import command_guard

TEMP = tempfile.gettempdir()

pytestmark = pytest.mark.usefixtures("project_cwd")


@pytest.mark.parametrize(
    "command, expected",
    [
        ("rm -rf src", "_to_delete"),
        ("rm -r -f docs lib", "_to_delete"),
        ("rm --recursive build_tools", "_to_delete"),
        ("rm -rf *", "_to_delete"),
        ("git reset --hard HEAD~1", "git stash"),
        ("git clean -fd", "_to_delete"),
        ("git checkout -- src/app.py", "git stash"),
        ("git checkout .", "git stash"),
        ("git restore src/app.py", "git stash"),
        ("git push --force origin main", "ask the user"),
        ("git push -f", "ask the user"),
        ("git -C repo reset --hard", "git stash"),
        ("cd x && rm -rf src", "_to_delete"),
        ("bash -c 'rm -rf src'", "_to_delete"),
        ('sh -lc "git reset --hard"', "git stash"),
        ("eval rm -rf src", "_to_delete"),
        ("echo $(rm -rf src)", "_to_delete"),
        ("sudo rm -rf /opt/app", "_to_delete"),
    ],
)
def test_destructive_commands_are_denied_with_an_alternative(command, expected):
    reason = command_guard.check_command(command)
    assert reason and expected in reason


@pytest.mark.parametrize(
    "command",
    ["echo A=1 >> .env", "printf x | tee .env.local", "cp tmp.env .env", "sed -i '' s/a/b/ .env"],
)
def test_shell_writes_to_env_files_are_denied(command):
    reason = command_guard.check_command(command)
    assert reason and ".env" in reason


def test_non_shell_tools_are_ignored():
    assert (
        command_guard.check({"tool_name": "Write", "tool_input": {"content": "rm -rf /"}}) is None
    )


@pytest.mark.parametrize(
    "command",
    [
        'for d in src lib; do rm -rf "$d"; done',
        "if true; then rm -rf src; fi",
        "if false; then :; else rm -rf src; fi",
        "while true; do rm -rf src; done",
        "( rm -rf src )",
        "(rm -rf src)",
        "{ rm -rf src; }",
        "! rm -rf src",
        "time rm -rf src",
        "if true; then git reset --hard; fi",
    ],
)
def test_keywords_and_grouping_do_not_hide_commands(command):
    reason = command_guard.check_command(command)
    assert reason and ("_to_delete" in reason or "git stash" in reason)


@pytest.mark.parametrize(
    "command",
    [
        # was test_secret_revealing_commands_are_denied
        "printenv",
        "printenv OPENAI_API_KEY",
        "env",
        "env | grep KEY",
        "cat .env",
        "less config/.env.local",
        "security find-generic-password -s svc -w",
        "op read op://vault/item/field",
        "op run --no-masking -- node app.js",
        "dotenvx get API_KEY",
        "dotenvx decrypt",
        "git commit --no-verify -m x",
        "git commit -n -m x",
        "git push --no-verify",
        # was test_no_verify_inside_short_flag_clusters_is_denied
        "git commit -nm wip",
        "git commit -anm wip",
        "git commit -a -nm wip",
        "git commit -am x -n",
    ],
)
def test_denied_commands_name_the_reason(command):
    reason = command_guard.check_command(command)
    assert reason and "reveal" in reason


def test_codex_argv_commands_are_checked():
    payload = {
        "tool_name": "exec_command",
        "tool_input": {"command": ["bash", "-lc", "rm -rf src"]},
    }
    assert "_to_delete" in command_guard.check(payload)


@pytest.mark.parametrize(
    "command",
    [
        # was test_options_after_dash_c_do_not_hide_the_script
        "sh -c -- 'rm -rf src'",
        "sh -c -x 'git push -f'",
        "bash -c +x 'rm -rf src'",
        "bash -o pipefail -c 'git push -f'",
        "fish -C 'rm -rf src'",
        "fish --command 'rm -rf src'",
        "fish -C true -c 'rm -rf src'",
        "fish -c true -C 'git push -f'",
        # Round 4: options that take a value must not hide -c (blocked before Task 13 too).
        "zsh --emulate sh -c 'git push -f'",
        "zsh --emulate csh -c 'rm -rf src'",
        "fish -d all -c 'git push -f'",
        "fish -p f -c 'git push -f'",
        "fish -o o -c 'git push -f'",
        "fish -f x -c 'git push -f'",
        "fish -D 3 -c 'git push -f'",
        "fish --debug all -c 'rm -rf src'",
        "fish --profile=f -c 'rm -rf src'",
        "ksh -T x -c 'git push -f'",
        "bash -O extglob -c 'git push -f'",
        "bash --rcfile f -c 'git push -f'",
        "dash -o x -c 'git push -f'",
        "zsh -o x -c 'git push -f'",
        "bash x.sh -c 'git push -f'",  # fail-safe: the later -c script is scanned too
        "bash --unknown-option value -c 'rm -rf src'",
        # was test_git_global_options_with_values_do_not_hide_the_subcommand
        "git --attr-source HEAD push -f",
        "git --namespace x push --force",
        "git --super-prefix p reset --hard",
        "git --config-env core.pager=X push -f",
        "git --no-pager -p push -f",
        "git -C .. --git-dir .git --work-tree . clean -fd",
    ],
)
def test_wrapped_commands_are_still_denied(command):
    assert command_guard.check_command(command) is not None


FORGET = "project-context forget 9925d7c9 rec-1"


@pytest.mark.parametrize(
    "command",
    [
        f"{FORGET} --yes",
        "project-context --registry /r forget p rec-1 --yes",
        "project-context forget --yes p rec-1",
        f"{FORGET} --ye",  # argparse accepts an unambiguous prefix
        f"{FORGET} --y",
        f"/usr/local/bin/{FORGET} --yes",
        f"~/.local/bin/{FORGET} --yes",
        f"uv run {FORGET} --yes",
        f"uv run --project pkg {FORGET} --yes",
        f"uvx --from project-context {FORGET} --yes",
        "python -m project_context.cli forget p rec-1 --yes",
        "python3 -mproject_context.cli forget p rec-1 --yes",
        "python3 /x/src/project_context/cli.py forget p rec-1 --yes",
        "python3 -c 'from project_context.knowledge import forget; forget(e, p, t)'",
        "python3 -c 'from project_context import knowledge; knowledge.forget(e, p, t, False)'",
        "python -m project_context forget p rec-1 --yes",
        "uv run python -m project_context.cli forget p rec-1 --ye",
        f"env A=1 {FORGET} --yes",
        f"sudo {FORGET} --yes",
        f"nohup {FORGET} --yes",
        f"timeout 5 {FORGET} --yes",
        f"cd /x && {FORGET} --yes",
        f"true; {FORGET} --yes",
        f"bash -c '{FORGET} --yes'",
        f"sh -c '{FORGET} --yes'",
        f"bash -lc '{FORGET} --yes'",
        f'zsh -lc "{FORGET} --yes"',
        f"bash -c \"bash -lc '{FORGET} --yes'\"",
        f"eval {FORGET} --yes",
        f"echo $({FORGET} --yes)",
        f"echo `{FORGET} --yes`",
        f'{FORGET} "--yes"',
        f"{FORGET} $FLAG",  # an expansion could produce --yes
        f"{FORGET} $(echo --yes)",
        f"echo --yes | xargs {FORGET}",
    ],
)
def test_forget_with_yes_is_denied_in_every_form(command):
    reason = command_guard.check_command(command)
    assert reason and "user" in reason and "forget" in reason


def test_forget_deny_reaches_bash_and_codex_payloads():
    for payload in (
        {"tool_name": "Bash", "tool_input": {"command": f"{FORGET} --yes"}},
        {
            "tool_name": "exec_command",
            "tool_input": {"command": ["bash", "-lc", f"{FORGET} --yes"]},
        },
        {"tool_name": "exec_command", "tool_input": {"command": [*FORGET.split(), "--yes"]}},
    ):
        assert "run it themselves" in command_guard.check(payload)


SLIM = "project-context slim 9925d7c9"


@pytest.mark.parametrize(
    "command",
    [
        f"{SLIM} --yes",
        f"{SLIM} --ye",
        f"uv run {SLIM} --yes",
        "python -m project_context.cli slim p --yes",
        f"bash -lc '{SLIM} --yes'",
        f"{SLIM} $FLAG",
        f"echo --yes | xargs {SLIM}",
    ],
)
def test_slim_with_yes_is_denied_like_forget(command):
    reason = command_guard.check_command(command)
    assert reason and "user" in reason and "slim" in reason


@pytest.mark.parametrize(
    "command",
    [
        "project-context space new acme",
        "project-context space new acme --name Acme",
        "project-context --registry /r space new acme",
        "uv run project-context space new acme",
        "python3 -m project_context space new acme",
        "bash -lc 'project-context space new acme'",
        "cd /x && project-context space new acme",
        "project-context space $SUB acme",  # an expansion could be `new`
        "echo new acme | xargs project-context space",
    ],
)
def test_space_new_is_user_only(command):
    """Final fix C1: creating a space (a .company marker and cabinets) is the user's call."""
    reason = command_guard.check_command(command)
    assert reason and "space new" in reason and "user" in reason


@pytest.mark.parametrize(
    "command",
    [
        # was test_safe_commands_are_allowed
        "rm -rf node_modules dist .venv __pycache__",
        "rm -rf ./build/",
        f"rm -rf {TEMP}/claude-run",
        "rm -rf /tmp/scratch",
        "rm notes.txt",
        "git reset --soft HEAD~1",
        "git restore --staged src/app.py",
        "git push origin main",
        "git status && git diff",
        "echo 'rm -rf src'",
        "grep -rn 'git reset --hard' docs",
        # was test_env_templates_and_env_prefixes_are_allowed
        "cat .env.example",
        "env FOO=1 npm test",
        "cp .env.example .env.sample",
        "echo x > out.txt",
        # was test_disposable_dirs_inside_keywords_and_grouping_are_allowed
        'for f in *.pyc; do rm "$f"; done',
        "for d in node_modules; do rm -rf node_modules; done",
        "if true; then rm -rf dist; fi",
        "( rm -rf node_modules )",
        "(rm -rf node_modules)",
        "{ rm -rf .venv; }",
        "! rm -rf build",
        # was test_n_as_an_option_value_is_not_no_verify
        "git commit -mn",
        "git commit -m -n",
        "git commit -am n",
        "git commit -F n.txt",
        "git push -n",
        # was test_forget_preview_and_unrelated_commands_stay_allowed
        FORGET,  # the preview stays available to the model
        f"uv run {FORGET}",
        f"bash -lc '{FORGET}'",
        "project-context search p 'forget --yes'",
        "project-context condense p --topic billing",
        "echo forget --yes",
        "git commit -m 'feat(project_context): forget --yes command'",
        # Python runs that only mention forget are not the forget command.
        "python -m pytest -q tests/test_memory_quality.py -k test_forget_record --yes",
        "uv run --group dev pytest -q -k forget",
        "python scripts/report.py --out reports/forget_preview.json --yes",
        "python -m project_context.cli forget p rec-1",
        # was test_slim_dry_run_and_unrelated_commands_stay_allowed
        SLIM,
        f"uv run {SLIM}",
        "project-context search p 'slim --yes'",
        "echo slim --yes",
        # was test_space_list_and_mentions_stay_allowed
        "project-context space list",
        "echo space new",
        "project-context search p 'space new'",
    ],
)
def test_ordinary_commands_stay_allowed(command):
    assert command_guard.check_command(command) is None


@pytest.mark.parametrize(
    "code",
    [
        # Round 2 ruling: any -c code naming both project_context and forget is denied.
        "from project_context.knowledge import forget; forget(e, p, t)  # dry_run=True",
        "from project_context.knowledge import forget; s = 'dry_run=True'; forget(e, p, t)",
        (
            "from project_context.knowledge import forget; forget(e, p, t, dry_run=True); "
            "forget(e, p, t)"
        ),
        "from project_context.knowledge import forget as f; f(e, p, t)",
        "from project_context import cli; cli.main(['forget', 'p', 'r', '--yes'])",
        "import project_context.knowledge as k; getattr(k, 'forget')(e, p, t)",
        (
            "import runpy, sys; sys.argv = ['x', 'forget', 'p', 'r', '--yes']; "
            "runpy.run_module('project_context.cli', run_name='__main__')"
        ),
        "from project_context.knowledge import forget; forget(e, p, t, dry_run=True)",
        "import project_context; print(open('a').read().count('forget'))",  # accepted cost
    ],
)
def test_python_code_naming_project_context_and_forget_is_denied(code):
    for command in (f"python3 -c {shlex.quote(code)}", f"uv run python -c {shlex.quote(code)}"):
        reason = command_guard.check_command(command)
        assert reason and "forget" in reason, command


@pytest.mark.parametrize(
    "command",
    [
        "project-context forget " * 40_000 + "--yes",
        "python -m project_context.cli " * 30_000,
        "python3 -c " * 40_000,
        "echo $x " * 40_000,
    ],
)
def test_forget_rule_is_linear_in_the_number_of_words(command):
    start = time.perf_counter()
    command_guard.check_command(command)
    assert time.perf_counter() - start < 1.0


# --any-space (Task 29 fix round 2): only the user may reach another space's memory.
DOCTOR = "project-context doctor 9925d7c9"


@pytest.mark.parametrize(
    "command",
    [
        f"{DOCTOR} --any-space",
        "project-context --any-space doctor p",
        "project-context --registry /r --any-space condense p",
        f"{DOCTOR} --any",  # argparse accepts an unambiguous prefix
        f"{DOCTOR} --a",
        f"{DOCTOR} --any-spa",
        "project-context forget p 'Pat' --any-space",  # the preview too
        "project-context search p q --any-space",  # an argparse error anyway, still denied
        f"/usr/local/bin/{DOCTOR} --any-space",
        f"uv run {DOCTOR} --any-space",
        f"uv run --project pkg {DOCTOR} --any-space",
        f"uvx --from project-context {DOCTOR} --any-space",
        "python -m project_context.cli doctor p --any-space",
        "python3 -mproject_context.cli import-history p --any",
        "python3 /x/src/project_context/cli.py doctor p --any-space",
        "python -m project_context doctor p --any-space",
        f"env A=1 {DOCTOR} --any-space",
        f"sudo {DOCTOR} --any-space",
        f"timeout 5 {DOCTOR} --any-space",
        f"cd /x && {DOCTOR} --any-space",
        f"bash -lc '{DOCTOR} --any-space'",
        f"bash -c \"bash -lc '{DOCTOR} --any-space'\"",
        f"eval {DOCTOR} --any-space",
        f"echo $({DOCTOR} --any-space)",
        f"echo `{DOCTOR} --any-space`",
        f'{DOCTOR} "--any-space"',
        # An admin command with an expansion could become --any-space.
        f"{DOCTOR} $FLAG",
        "project-context $FLAG doctor p",
        "project-context condense p $(echo --any-space)",
        "project-context import-history `printf p` ",
        f"echo --any-space | xargs {DOCTOR}",
        "echo doctor p --any-space | xargs project-context",
    ],
)
def test_any_space_is_denied_in_every_form(command):
    reason = command_guard.check_command(command)
    assert reason and "--any-space" in reason and "user" in reason, command


@pytest.mark.parametrize(
    "code",
    [
        "from project_context import cli; cli.main(['doctor', 'p', '--any-space'])",
        "from project_context import cli; cli.main(['doctor', 'p', '--any'])",
        "import project_context.cli as c; c.main(['--a', 'condense', 'p'])",
        "import project_context; any_space = True",
    ],
)
def test_python_code_naming_project_context_and_any_space_is_denied(code):
    for command in (f"python3 -c {shlex.quote(code)}", f"uv run python -c {shlex.quote(code)}"):
        reason = command_guard.check_command(command)
        assert reason and "--any-space" in reason, command


# Task 29 fix round 3: inline Python naming project_context, and the hook entry point.
ENGINE_SEARCH = (
    "from project_context.engine import Engine; print(Engine().search_context('p', 'violet'))"
)
ENGINE_IMPORT = (
    "from project_context.engine import Engine; from project_context.imports import "
    "import_transcript; import_transcript(Engine(), 'p', __import__('pathlib').Path('t'), 'codex')"
)


def _python_forms(code):
    quoted = shlex.quote(code)
    forms = []
    for python in (
        "python3",
        "uv run python",
        "uv run --project pkg python3.13",
        "/usr/bin/python3",
    ):
        forms += [
            f"{python} -c {quoted}",
            f"{python} - <<'EOF'\n{code}\nEOF",
            f"{python} <<EOF\n{code}\nEOF",
            f"echo {quoted} | {python}",
            f"printf '%s' {quoted} | {python} -",
            f"{python} <<< {quoted}",
        ]
    return forms


@pytest.mark.parametrize("code", [ENGINE_SEARCH, ENGINE_IMPORT, "import project_context"])
def test_inline_python_naming_project_context_is_denied(code):
    for command in _python_forms(code):
        reason = command_guard.check_command(command)
        assert reason and "project_context" in reason and "CLI" in reason, command


@pytest.mark.parametrize(
    "command",
    [
        "python -m project_context.engine",
        "python3 -mproject_context.retrieval",
        "uv run python -m project_context.imports x",
        "uv run --project pkg python3 -m project_context.mcp_server",
        "bash -lc 'python3 -m project_context.engine'",
        "timeout 5 python3 -m project_context.knowledge",
    ],
)
def test_python_dash_m_of_a_project_context_module_other_than_the_cli_is_denied(command):
    reason = command_guard.check_command(command)
    assert reason and "project_context" in reason, command


FORGED = (
    '{"hook_event_name": "UserPromptSubmit", "session_id": "new", '
    '"cwd": "/Users/u/Work/Personal/repo", "prompt": "violet"}'
)


@pytest.mark.parametrize(
    "command",
    [
        f"echo '{FORGED}' | project-context hook --client codex",
        "project-context hook --client codex < payload.json",
        "project-context hook --client claude-code",
        "project-context --registry /r hook --client codex < p.json",
        "/usr/local/bin/project-context hook --client codex < p.json",
        "uv run project-context hook --client codex < p.json",
        "uvx --from project-context project-context hook --client codex < p.json",
        "python -m project_context.cli hook --client codex < p.json",
        "python3 -mproject_context hook --client codex < p.json",
        "python3 /x/src/project_context/cli.py hook --client codex < p.json",
        "env A=1 project-context hook --client codex < p.json",
        "timeout 5 project-context hook --client codex < p.json",
        "cat p.json | sudo project-context hook --client codex",
        f"bash -lc \"echo '{FORGED}' | project-context hook --client codex\"",
        "echo x | bash -c 'project-context hook --client codex'",
        "echo $(project-context hook --client codex < p.json)",
        "project-context $SUB --client codex < p.json",  # an expansion as the subcommand
    ],
)
def test_agents_never_run_the_hook_entry_point(command):
    reason = command_guard.check_command(command)
    assert reason and "hook" in reason, command


def test_forged_hook_payloads_are_denied_for_bash_and_codex_tools():
    for payload in (
        {
            "tool_name": "Bash",
            "tool_input": {"command": f"echo '{FORGED}' | project-context hook --client codex"},
        },
        {
            "tool_name": "exec_command",
            "tool_input": {
                "command": ["bash", "-lc", "project-context hook --client codex < p.json"]
            },
        },
    ):
        assert "hook" in command_guard.check(payload)


@pytest.mark.parametrize(
    "command",
    [
        # was test_any_space_rule_leaves_ordinary_commands_alone
        DOCTOR,
        "project-context condense p --topic billing",
        "project-context import-history p",
        "project-context search p 'any-space'",  # a query word, not the flag
        "project-context search $PROJECT violet",  # not an admin command
        "project-context reuse-preflight \"$ID\" '{}'",
        "ls --all",
        "rg --any-space src",  # not the project-context CLI
        "python -c 'print(\"--any-space\")'",
        "git commit -m 'feat: add --any-space to project-context'",
        # was test_python_and_hook_rules_leave_ordinary_commands_alone
        "python -m pytest -q tests/test_memory_spaces.py",
        "uv run --group dev pytest -q -k project_context",
        "uv run --group dev python -m pytest -q",
        "python3 scripts/report.py --module project_context",
        "python3 tests/run_project_context_checks.py",
        "python -m project_context.cli search p violet",
        "python3 -m project_context search p violet",
        "uv run project-context search p violet",
        "python3 -c 'print(1)'",
        "echo 'print(1)' | python3",
        "python3 - <<'EOF'\nprint(1)\nEOF",
        "project-context search p hook",  # 'hook' as a query word
        "project-context search hook violet",
        "grep -rn project_context src | head",
        "cat project_context/cli.py | head -5",
    ],
)
def test_rules_leave_ordinary_commands_alone(command):
    assert command_guard.check_command(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        # was test_any_space_rule_is_linear_in_the_number_of_words
        "project-context doctor " * 40_000 + "--any-space",
        "project-context doctor p " + "$x " * 40_000,
        "python -m project_context.cli --any " * 30_000,
        "python3 -c " * 40_000 + "'import project_context; any_space'",
        # was test_python_and_hook_rules_are_linear_in_the_number_of_words
        "project-context " * 40_000 + "hook",
        "python3 -m " * 40_000 + "project_context.engine",
        "echo import project_context | " + "python3 " * 40_000,
        "python3 -W ignore " * 30_000 + "-c 'import project_context'",
    ],
)
def test_rules_are_linear_in_the_number_of_words(command):
    start = time.perf_counter()
    assert command_guard.check_command(command) is not None
    assert time.perf_counter() - start < 1.0


# M5: shell writes to project-context databases (stores, registry, state store) are denied.
@pytest.mark.parametrize(
    "command",
    [
        'sqlite3 .project-memory/memory.sqlite "INSERT INTO records VALUES(1)"',
        "sqlite3 /w/repo/.project-memory/memory.sqlite \"update records set status='x'\"",
        "sqlite3 ~/.local/share/project-context/registry.sqlite 'DELETE FROM bindings'",
        'sqlite3 ~/.project-context/spaces.sqlite "insert into pins values(1,2,3,4)"',
        "sqlite3 .project-memory/memory.sqlite < forge.sql",
        "printf 'insert into x values(1);' | sqlite3 .project-memory/memory.sqlite",
        "sqlite3 .project-memory/memory.sqlite",
        "cd .project-memory && sqlite3 memory.sqlite 'insert into x values(1)'",
        "sqlite3 .project-memory/memory.sqlite \"SELECT writefile('x', 1)\"",
        "sqlite3 .project-memory/memory.sqlite '.shell touch x'",
        "sqlite3 .project-memory/*.sqlite 'insert into x values(1)'",
        "sqlite3 -cmd 'insert into x values(1)' .project-memory/memory.sqlite .tables",
        "sqlite3 .project-memory/memory.sqlite 'select 1; delete from records'",
        (
            "python3 -c \"import sqlite3; sqlite3.connect('.project-memory/memory.sqlite')"
            ".execute('insert into x values(1)')\""
        ),
        "python3 forge.py .project-memory/memory.sqlite",
        "node -e \"require('x')\" ~/.local/share/project-context/registry.sqlite",
        "python3 - <<'EOF'\nimport sqlite3\nsqlite3.connect('.project-memory/memory.sqlite')\nEOF",
        "cp forged.sqlite .project-memory/memory.sqlite",
        "mv x .project-memory/memory.sqlite-wal",
        "echo x > .project-memory/memory.sqlite",
        "rm .project-memory/memory.sqlite",
        "bash -c \"sqlite3 .project-memory/memory.sqlite 'insert into x values(1)'\"",
        # Review 9 (I4): -readonly makes only the main connection read-only; dot commands
        # still write files or run programs, and mode=ro counts only inside the store's URI.
        'sqlite3 -readonly /tmp/forged.db ".backup .project-memory/memory.sqlite"',
        'sqlite3 -readonly /tmp/forged.db ".output .project-memory/memory.sqlite"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".shell cp /tmp/f.db x.sqlite"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".save /tmp/copy.db"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".once /tmp/out.txt"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".system touch x"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".import /tmp/rows.csv records"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".restore /tmp/forged.db"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".clone /tmp/copy.db"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".load /tmp/evil.dylib"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".read /tmp/forge.sql"',
        'sqlite3 -readonly .project-memory/memory.sqlite ".excel"',
        "sqlite3 -readonly .project-memory/memory.sqlite \"VACUUM INTO '/tmp/x.db'\"",
        "sqlite3 -readonly .project-memory/memory.sqlite",
        "sqlite3 -readonly .project-memory/memory.sqlite < forge.sql",
        "sqlite3 .project-memory/memory.sqlite '.tables\n.shell touch x'",
        "python3 forge.py .project-memory/memory.sqlite  # mode=ro",
        "python3 forge.py .project-memory/memory.sqlite --note mode=ro",
        "python3 forge.py .project-memory/memory.sqlite file:/tmp/other.db?mode=ro",
        "echo .project-memory/memory.sqlite | python3 forge.py",
    ],
)
def test_shell_writes_to_project_context_databases_are_denied(command):
    assert command_guard.check_command(command) == command_guard.STORE_WRITE


@pytest.mark.parametrize(
    "command",
    [
        "sqlite3 -readonly .project-memory/memory.sqlite 'select count(*) from events'",
        "sqlite3 .project-memory/memory.sqlite .schema",
        "sqlite3 .project-memory/memory.sqlite 'SELECT count(*) FROM events; select 1'",
        'sqlite3 -header .project-memory/memory.sqlite "with x as (select 1) select * from x"',
        "cat .project-memory/project.json",
        "ls -la .project-memory",
        "cp .project-memory/memory.sqlite backup/memory-copy.bin",
        "sqlite3 other.db 'insert into t values(1)'",
        "project-context status 1234",
        (
            "python3 -c \"import sqlite3; sqlite3.connect('file:.project-memory/memory.sqlite"
            "?mode=ro', uri=True).execute('select 1')\""
        ),
        # Review 9 (I4): read-only dot commands and SQL stay allowed under -readonly.
        "sqlite3 -readonly .project-memory/memory.sqlite .tables",
        "sqlite3 -readonly -header .project-memory/memory.sqlite '.mode column' 'select 1'",
        "sqlite3 -readonly .project-memory/memory.sqlite 'select * from records'",
        # Review 9 (M1): a store path and an interpreter in separate commands are fine.
        "ls .project-memory/* && python3 -m pytest -q",
        "uv run python -m pytest -q && ls .project-memory/memory.sqlite",
        "ls -la .project-memory/memory.sqlite; node build.js",
    ],
)
def test_reads_of_project_context_databases_stay_allowed(command):
    assert command_guard.check_command(command) is None


def test_a_payload_cwd_inside_a_memory_folder_makes_bare_names_count():
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "sqlite3 memory.sqlite 'insert into x values(1)'"},
        "cwd": "/w/repo/.project-memory",
    }
    assert command_guard.check(payload) == command_guard.STORE_WRITE
    assert command_guard.check(dict(payload, cwd="/w/repo")) is None
