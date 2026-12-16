import os
import shlex

import pytest

from project_context import shell_words, space_layout, spaces, wall_guard

CWD = "/w/acme/repo"


def _payload(tool, cwd=CWD, **args):
    return {"tool_name": tool, "cwd": cwd, "tool_input": args}


def _in_cwd(*parts):
    """Relative paths are joined to the payload base, not normalised (that is the wall's job)."""
    return os.path.join(CWD, *parts)


def _shell(command, cwd=CWD):
    return wall_guard.targets(_payload("Bash", cwd=cwd, command=command))


def _normal(paths):
    return {os.path.normpath(path) for path in paths}


@pytest.mark.parametrize(
    "tool, args, expected",
    [
        ("Read", {"file_path": "a.py"}, [_in_cwd("a.py")]),
        ("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b"}, ["/x/a.py"]),
        ("Write", {"file_path": "/x/a.py", "content": "y"}, ["/x/a.py"]),
        ("MultiEdit", {"file_path": "/x/a.py", "edits": []}, ["/x/a.py"]),
        ("NotebookEdit", {"notebook_path": "/x/n.ipynb", "new_source": ""}, ["/x/n.ipynb"]),
        ("Grep", {"pattern": "TODO", "path": "../other"}, [_in_cwd("../other")]),
        ("Glob", {"pattern": "/x/src/**/*.py"}, ["/x/src"]),
        # The literal pattern and the recursion root are reported.
        ("Glob", {"pattern": "**/*.py"}, [_in_cwd("**/*.py"), CWD]),
        ("mcp__fs__read_text_file", {"path": "/x/f"}, ["/x/f"]),
        ("mcp__fs__read_multiple_files", {"paths": ["/x/a", "/y/b"]}, ["/x/a", "/y/b"]),
        ("mcp__fs__move_file", {"source": "/x/a", "destination": "/y/b"}, ["/x/a", "/y/b"]),
    ],
)
def test_targets_per_tool(tool, args, expected):
    assert wall_guard.targets(_payload(tool, **args)).paths == expected


PATCH = (
    "*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n"
    "*** Add File: /x/new.py\n+z\n*** Delete File: ../other/old.py\n*** End Patch\n"
)


@pytest.mark.parametrize(
    "args",
    [
        {"command": PATCH},  # Codex: patch text in tool_input.command
        {"command": ["apply_patch", PATCH]},
        {"input": PATCH},
    ],
)
def test_targets_apply_patch_headers_in_every_shape(args):
    found = wall_guard.targets(_payload("apply_patch", **args))
    assert found.paths == [_in_cwd("src/a.py"), "/x/new.py", _in_cwd("../other/old.py")]


@pytest.mark.parametrize(
    "command, expected",
    [
        ("cat ../../Beta/x.txt", {_in_cwd("../../Beta/x.txt")}),
        ("cd /w/beta && ls", {"/w/beta"}),
        ("git -C ~/Work/Beta log", {"~/Work/Beta"}),
        ("pytest -q > /tmp/out.log 2>/dev/null", {"/tmp/out.log", "/dev/null"}),
        ("python -c 'open(\"/w/beta/f\").read()'", {"/w/beta/f"}),
        ("sed -i 's/a/b/' src/a.py", {_in_cwd("s/a/b/"), _in_cwd("src/a.py")}),
        ("curl https://example.com/a/b", set()),
        ("ls --color=auto ./src", {_in_cwd("./src")}),
        ("cc -I/w/beta/include main.c --out=/w/beta/bin", {"/w/beta/include", "/w/beta/bin"}),
        ("FOO=/w/beta/x make", {"/w/beta/x"}),
        ("bash -lc 'cat ../Beta/f'", {_in_cwd("../Beta/f")}),
        ("cat <<'EOF' > notes/x.md\ntext\nEOF", {_in_cwd("notes/x.md")}),
        # Additions: relative paths in code, dd operands, PATH-style lists.
        ("python -c 'open(\"../Beta/f\")'", {_in_cwd("../Beta/f")}),
        ("dd if=../Beta/x of=/dev/null", {_in_cwd("../Beta/x"), "/dev/null"}),
        ("PATH=/x:../bin make", {"/x", _in_cwd("../bin")}),
        ("cat ~/a > ~/b", {"~/a", "~/b"}),
        # Shells and string runners anywhere in the segment, and the outer redirect.
        ("find . -exec sh -c 'cat ../Beta/f' ';'", {_in_cwd("."), _in_cwd("../Beta/f")}),
        ("timeout 5 bash -c 'cat /w/beta/x'", {"/w/beta/x"}),
        ("watch -n 5 'cat /w/beta/x'", {"/w/beta/x"}),
        ("bash -c 'ls' > ../out", {_in_cwd("../out")}),
    ],
)
def test_targets_from_shell_commands(command, expected):
    found = _shell(command)
    assert set(found.paths) == {os.path.expanduser(path) for path in expected}
    assert found.unparseable is None


def _nested(levels):
    command = "ls"
    for _ in range(levels):
        command = "bash -c " + shlex.quote(command)
    return command


@pytest.mark.parametrize(
    "command, why",
    [
        ("cat $HOME/x", "$"),
        ('cat "$(pwd)/x"', "$"),
        ("cat `pwd`/x", "$"),
        ("eval cat /x", "eval"),
        ('bash -c "cat $X"', "$"),
        (_nested(5), "nested"),
        ("cat ../Beta/{a,b}.py", "braces"),
        ("watch 'cat $X'", "$"),
    ],
)
def test_targets_flag_runtime_paths(command, why):
    assert why in _shell(command).unparseable


def test_brace_words_still_report_their_literal_folder():
    assert _in_cwd("../Beta/") in _shell("cat ../Beta/{a,b}.py").paths


def test_literal_quotes_and_plain_commands_are_parseable():
    assert _shell("echo '$HOME is literal'").unparseable is None
    assert _shell("git status").unparseable is None
    assert _shell(_nested(2)).unparseable is None


@pytest.mark.parametrize(
    "command",
    [
        # was test_builtins_that_evaluate_stored_text_are_unparseable
        "let a",
        "read 'x[a]' <<< 1",
        "read line",
        "declare -i x",
        "typeset y",
        "local z",
        "readonly r",
        "integer i",
        "float f",
        "export -i x",
        "export 'x[a]=1'",
        "unset 'x[a]'",
        "mapfile -t lines < f",
        "readarray lines",
        "printf -v 'x[a]' %s 1",
        "print -rv x y",
        "source ./env.sh",
        ". ./env.sh",
        "getopts ab 'x[a]'",
        "wait -p 'x[a]'",
        "test -v 'x[a]'",
        "alias x='cat /x'",
        "trap 'cat /x' EXIT",
        "builtin eval ls",
        "command -p eval ls",
        "fc -s",
        "bind -x '\"a\":ls'",
        "complete -C 'ls' x",
        "compgen -W 'a' x",
        "repeat a ls",
        "sched +1 ls",
        "vared x",
        "emulate sh -c 'ls'",
        "zstyle -e ':x' y 'ls'",
        "true && let a",
        "case x in a) eval ls;; esac",
        "bash -c 'let a'",
        "((a))",
        "[[ a -eq 0 ]]",
        # was test_stdin_argument_runners_git_aliases_and_awk_pipes_are_unparseable
        "echo /w/beta/x | xargs cat",
        "xargs cat < list.txt",
        "parallel cat ::: a b",
        "git -c 'alias.x=!cat /w/beta/x' x",
        "git -c alias.x=!ls x",
        "awk 'BEGIN { system(\"cat /w/beta/x\") }'",
        "awk '{ print | \"sh\" }' f",
        "awk 'BEGIN { \"cat /w/beta/x\" | getline l }'",
        # was test_round_two_runners_are_unparseable
        "awk 'BEGIN{system (\"cat x\")}'",
        "awk -e 'BEGIN{system\t(\"cat x\")}'",
        "fish -C 'cat $X'",
        "fish --command 'cat $X'",
        "fish --init-command 'cat $X'",
        "fish --command='cat $X'",
        "git config alias.z '!cat /w/beta/x'",
        "git config --global core.sshCommand 'ssh -i x'",
        "git config diff.x.textconv cat",
        "git config core.pager less",
        "git config credential.helper store",
        "git --config-env=core.pager=X log",
        "git --config-env core.pager=X log",
        "git -c Alias.z='!cat x' z",
        "git -c alias.z=' !cat x' z",
        "GIT_EXTERNAL_DIFF='cat /w/beta/x;:' git diff",
        "GIT_PAGER=cat git log",
        "export GIT_SSH_COMMAND='ssh -F x'; git fetch",
        "PAGER='less' git log",
        "EDITOR=vim git commit",
        # was test_round_three_git_config_and_variables_are_unparseable
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.z GIT_CONFIG_VALUE_0='!cat x' git z",
        "GIT_CONFIG_KEY_0=alias.z git z",
        "GIT_CONFIG_PARAMETERS=\"'alias.z'='!cat x'\" git z",
        "git -c include.path=/tmp/e.cfg z",
        "git -c filter.f.clean='cat x' add .",
        "git -c credential.https://x.helper='!cat x' fetch",
        "git -c gpg.ssh.program=x commit",
        "git -c core.gitProxy=x fetch",
        "git -c remote.origin.uploadpack=x fetch",
        "git -c merge.m.driver=x merge b",
        "git config submodule.s.update '!cat x'",
        "git config --add filter.f.smudge x",
        "git config --replace-all include.path x",
        "git config --global --file x core.hooksPath h",
        "git config set merge.m.driver x",
        "git config --rename-section foo alias",
        "git -c user.name='!x' commit",
        "GIT_SEQUENCE_EDITOR='cat x' git rebase -i HEAD~1",
        "VISUAL='cat x' git commit",
        "GIT_PROXY_COMMAND=x git fetch",
        "BASH_ENV=e.sh bash -c true",
        "ENV=e.sh sh -c true",
        "fish -C 'cat $X' -c true",
        # was test_round_four_git_redirection_is_unparseable
        "git --attr-source HEAD -c alias.z='!cat x' z",
        "git --list-cmds=main -c alias.z='!cat x' z",
        "git --no-pager -p -c alias.z='!cat x' z",
        "git -C ../.. -c alias.z='!cat x' z",
        "git --namespace n --super-prefix p -c include.path=x z",
        "git config -e",
        "git config --edit",
        "git config --global edit",
        "git -C ../.. config alias.x '!cat x'",
        "git --git-dir=.git config alias.x '!cat x'",
        *(
            name + "=/tmp/x git z"
            for name in (
                "GIT_EXEC_PATH",
                "GIT_CONFIG_GLOBAL",
                "GIT_CONFIG_SYSTEM",
                "GIT_CONFIG",
                "GIT_CONFIG_NOSYSTEM",
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_TEMPLATE_DIR",
                "HOME",
                "XDG_CONFIG_HOME",
            )
        ),
        "export GIT_DIR=/tmp/r; git log",
        "printf '[alias]\\n\\tz = !cat x\\n' >> .git/config; git z",
        "echo x > ./.git/hooks/pre-commit",
        "tee -a .git/config < f",
        "cp evil .git/hooks/post-checkout",
        "mv f .gitattributes",
        "cat x > sub/.gitmodules",
        "cd .git && tee config < f",
    ],
)
def test_unparseable_commands_are_refused(command):
    assert _shell(command).unparseable is not None


@pytest.mark.parametrize(
    "command",
    [
        # was test_harmless_uses_of_those_words_stay_parseable
        "export X=1",
        "export X",
        "printf '%s' x",
        "print -r -- x",
        "wait",
        "test -f a",
        "git commit -m read",
        "grep -r source .",
        # was test_plain_git_config_and_awk_stay_parseable
        "git -c color.ui=always log",
        "awk -F '|' '{ print $1 }' f",
        "awk '{ print }' f",
        # was test_xargs_as_an_argument_and_plain_git_config_stay_parseable
        "grep xargs f",
        "echo parallel",
        "git log --grep=xargs",
        "git config user.name x",
        # was test_safe_git_config_and_config_reads_stay_parseable
        "git -c user.name=x commit",
        "git config user.email x",
        "git -c color.ui=always -c advice.detachedHead=false log",
        "git config --global init.defaultBranch main",
        "git config --get alias.z",
        "git config -l",
        "git config --list --show-origin",
        "git config alias.z",
        "git config --unset alias.z",
        "git config get core.pager",
        # was test_reading_git_files_stays_parseable
        "cat .git/config",
        "grep -r x .git/hooks/",
        "ls .git/hooks",
        "git log",
        "cat .gitattributes",
        # was test_reading_or_naming_git_files_without_writing_stays_parseable
        "cat < .git/config",
        "cd .git && ls",
        "git add .gitattributes",
        "git status",
        "ls .GIT/hooks",
        "echo x > notes.git/x",
    ],
)
def test_ordinary_commands_stay_parseable(command):
    assert _shell(command).unparseable is None


def test_codex_workdir_is_a_path_and_the_base():
    found = wall_guard.targets(
        {
            "tool_name": "exec_command",
            "cwd": "/w/acme",
            "tool_input": {"cmd": "cat f/g", "workdir": "../beta"},
        }
    )
    assert os.path.normpath(found.paths[0]) == "/w/beta"
    assert os.path.normpath(found.base) == "/w/beta"
    assert _normal(found.paths) == {"/w/beta", "/w/beta/f/g"}
    assert wall_guard.targets({"tool_name": "Read", "tool_input": {"file_path": "a"}}).base is None


def test_relative_paths_never_use_the_hook_process_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    no_cwd = wall_guard.targets({"tool_name": "Read", "tool_input": {"file_path": "a"}})
    assert no_cwd.paths == ["a"]  # left relative: the wall denies it for lack of a base
    shell = wall_guard.targets({"tool_name": "Bash", "tool_input": {"command": "cat x/y"}})
    assert shell.paths == ["x/y"]
    assert wall_guard.targets(_payload("Read", file_path="~/a")).paths == [
        os.path.expanduser("~/a")
    ]


@pytest.fixture
def tree(tmp_path):
    """tmp/Acme/repo (the cwd) next to tmp/Beta with a secret and a hidden folder."""
    repo = tmp_path / "Acme" / "repo"
    repo.mkdir(parents=True)
    beta = tmp_path / "Beta"
    (beta / ".hidden").mkdir(parents=True)
    (beta / "secret.txt").write_text("x")
    (beta / ".hidden" / "k").write_text("x")
    return tmp_path


def test_globs_report_their_matches_and_the_literal(tree):
    cwd = str(tree / "Acme" / "repo")
    found = _shell("cat ../../B*/secret.txt", cwd)
    assert found.unparseable is None
    paths = _normal(found.paths)
    assert str(tree / "Beta" / "secret.txt") in paths
    assert str(tree / "B*" / "secret.txt") in paths
    hidden = _normal(_shell("ls ../../Beta/*", cwd).paths)
    assert str(tree / "Beta" / ".hidden") in hidden
    assert str(tree / "Beta" / "secret.txt") in hidden


def test_recursive_globs_report_their_root(tree):
    cwd = str(tree / "Acme" / "repo")
    paths = _normal(_shell("cat ../../**/k", cwd).paths)
    assert str(tree) in paths
    paths = _normal(_shell("cat ../../*/**/k", cwd).paths)
    assert {str(tree / "Acme"), str(tree / "Beta")} <= paths


def test_globs_with_too_many_matches_are_unparseable(tree, monkeypatch):
    monkeypatch.setattr(wall_guard, "_GLOB_LIMIT", 1)
    found = _shell("ls ../../*", str(tree / "Acme" / "repo"))
    assert "glob" in found.unparseable


def test_glob_tool_patterns_are_expanded_from_their_path(tree):
    found = wall_guard.targets(_payload("Glob", pattern="*/secret.txt", path=str(tree)))
    assert str(tree / "Beta" / "secret.txt") in _normal(found.paths)


def test_cd_moves_the_base_for_later_relative_words(tree):
    cwd = str(tree / "Acme" / "repo")
    assert str(tree / "Beta") in _normal(_shell("cd ../.. && ls Beta", cwd).paths)
    assert str(tree / "Beta") in _normal(_shell("cd ..; cd ..; cat Beta", cwd).paths)
    assert str(tree / "Beta") in _normal(_shell("(cd ../.. && ls Beta)", cwd).paths)
    assert str(tree / "Beta") in _normal(_shell("cd ../.. && ls *", cwd).paths)
    assert str(tree / "Beta" / "x") in _normal(_shell("pushd ../.. && cat Beta/x", cwd).paths)
    # zsh AUTO_CD: a bare directory as the command changes directory.
    assert str(tree / "Beta") in _normal(_shell("../.. && ls Beta", cwd).paths)
    assert os.path.expanduser("~") in _shell("cd && ls").paths
    # Without a cd, bare words are not paths.
    assert _shell("ls Beta").paths == []


@pytest.mark.parametrize(
    "command",
    [
        "cd - && ls",
        "popd",
        "pushd",
        "cd +1",
        "cd a b",
        "CDPATH=/w cd beta",
        "; ".join("cd " + name for name in "abcdefgh"),  # reachable folders double per cd
    ],
)
def test_directory_stack_and_cdpath_moves_are_unparseable(command):
    assert "cd" in _shell(command).unparseable


def test_inherited_cdpath_makes_bare_cd_unparseable(monkeypatch):
    monkeypatch.setenv("CDPATH", "/w")
    assert "CDPATH" in _shell("cd beta").unparseable
    assert _shell("cd ./beta").unparseable is None


# Fix round 1


@pytest.mark.parametrize(
    "command",
    ["sh -c -- 'cat /w/beta/x'", "sh -c -x 'cat /w/beta/x'", "bash -c +x 'cat /w/beta/x'"],
)
def test_options_after_dash_c_still_scan_the_script(command):
    found = _shell(command)
    assert "/w/beta/x" in found.paths
    assert found.unparseable is None


@pytest.mark.parametrize(
    "command",
    [
        "bash <<< 'cat ../../Beta/x'",
        "echo 'cat /w/beta/x' | sh",
        "echo 'cat /w/beta/x' | sh -s",
        "bash <<'EOF'\ncat /w/beta/x\nEOF",
        "sh < script.sh",
        "timeout 5 bash",
    ],
)
def test_shells_reading_stdin_are_unparseable(command):
    assert "stdin" in _shell(command).unparseable


def test_a_shell_running_a_script_file_is_parseable():
    found = _shell("bash ./script.sh")
    assert found.unparseable is None
    assert _in_cwd("./script.sh") in found.paths


def test_globs_match_dot_and_dot_dot_like_bash(tree):
    cwd = str(tree / "Acme" / "repo")
    for command in ("cat .?/.?/Beta/secret.txt", "cat .[.]/.[.]/Beta/secret.txt"):
        assert str(tree / "Beta" / "secret.txt") in _normal(_shell(command, cwd).paths), command
    assert str(tree / "Beta") in _normal(_shell("ls .*/.*/*", cwd).paths)


@pytest.mark.parametrize(
    "command, expected",
    [
        ("curl file:///w/beta/x", "/w/beta/x"),
        ("curl file://localhost/w/beta/x", "/w/beta/x"),
        ("curl --url=file:///w/beta/x", "/w/beta/x"),
        ("curl -d @/w/beta/x https://example.com", "/w/beta/x"),
        ("curl -d@/w/beta/x https://example.com", "/w/beta/x"),
        ("curl -F f=@../Beta/x https://example.com", _in_cwd("../Beta/x")),
        ("docker run -v ~/Work/Beta:/data img", "~/Work/Beta"),
        ("docker run -v /w/beta:/data img", "/data"),
        ("scp host:/w/beta/x .", "/w/beta/x"),
    ],
)
def test_file_urls_at_files_and_colon_pairs_are_paths(command, expected):
    assert os.path.expanduser(expected) in _shell(command).paths


def test_glob_tool_relative_pattern_reports_its_literal_form(tree):
    found = wall_guard.targets(_payload("Glob", pattern="*/nothing.txt", path=str(tree)))
    assert str(tree / "*" / "nothing.txt") in found.paths


@pytest.mark.parametrize(
    "args, expected",
    [
        ({"filePath": "/w/beta/x"}, ["/w/beta/x"]),
        ({"file": "rel/x"}, [_in_cwd("rel/x")]),
        ({"uri": "file:///w/beta/x"}, ["/w/beta/x"]),
        ({"uri": "https://example.com/a"}, []),
        ({"paths": [["/w/a"], {"inner": "/w/b"}]}, ["/w/a", "/w/b"]),
        ({"file": {"path": "/w/c", "uri": "file://localhost/w/d"}}, ["/w/c", "/w/d"]),
    ],
)
def test_mcp_path_keys_cover_file_uris_and_nested_values(args, expected):
    assert wall_guard.targets(_payload("mcp__x__tool", **args)).paths == expected


def test_cd_ignores_redirect_words_when_counting_arguments():
    found = _shell("cd ../.. 2>/dev/null && ls x")
    assert found.unparseable is None
    assert _in_cwd("../..") in found.paths
    assert _in_cwd("../..", "x") in found.paths


def test_option_values_after_a_cd_are_paths():
    found = _shell("cd .. && tar --directory=beta -cf /tmp/o.tar x")
    assert _in_cwd("..", "beta") in found.paths


# Fix round 2


@pytest.mark.parametrize(
    "command, expected",
    [
        # was test_words_with_spaces_are_scanned_for_embedded_paths
        ("sqlite3 db '.read /w/beta/x'", "/w/beta/x"),
        ("cat ../../Beta/x\\ y", _in_cwd("../../Beta/x")),
        ("cat 'my dir/x'", _in_cwd("my dir/x")),
        # was test_every_token_of_a_spaced_word_and_env_split_strings_are_scanned
        ("sqlite3 db '.read x/y sub/../../../Beta/x'", _in_cwd("sub/../../../Beta/x")),
        ("env -S 'cat x/y sub/../../../Beta/x'", _in_cwd("sub/../../../Beta/x")),
        ("env -S'cat /w/beta/x'", "/w/beta/x"),
        ("env --split-string='cat /w/beta/x'", "/w/beta/x"),
        ("env -i --split-string 'cat /w/beta/x'", "/w/beta/x"),
        ("env -L root -S 'cat /w/beta/x'", "/w/beta/x"),  # BSD -L USER,
    ],
)
def test_embedded_paths_are_scanned(command, expected):
    assert expected in _shell(command).paths


@pytest.mark.parametrize("command", ["env -S 'cat ${HOME}/Work/Beta/x'", "env -S 'cat $HOME/x'"])
def test_env_split_strings_with_variables_are_unparseable(command):
    assert "$" in _shell(command).unparseable


def test_bare_dot_globs_are_expanded_before_any_cd(tree):
    cwd = str(tree / "Acme" / "repo")
    for command in (
        "grep -r SECRET .*",
        "cp -R .? /tmp/o",
        "bash -c 'grep -r x .*'",
        "ls -d [.].",
        "grep -r SECRET [.]*",
    ):
        assert str(tree / "Acme") in _normal(_shell(command, cwd).paths), command


@pytest.mark.parametrize(
    "word",
    [
        "FILE:///w/beta/x",
        "File:///w/beta/x",
        "file:/w/beta/x",
        "file://localhost/w/beta/x",
        "file:///w/%62eta/x",
        "file:///w/acme/%2e%2e/beta/x",
    ],
)
def test_file_urls_any_case_single_slash_and_percent_encoded(word):
    shell = _normal(_shell("curl -s " + word).paths)
    mcp = _normal(wall_guard.targets(_payload("mcp__x__y", uri=word)).paths)
    assert "/w/beta/x" in shell
    assert "/w/beta/x" in mcp


def test_percent_encoded_path_words_report_raw_and_decoded_forms():
    paths = _shell("cat /w/%42eta/x").paths
    assert {"/w/%42eta/x", "/w/Beta/x"} <= set(paths)


def test_fish_command_scripts_are_scanned():
    assert "/w/beta/x" in _shell("fish -C 'cat /w/beta/x'").paths
    assert "/w/beta/x" in _shell("fish --command 'cat /w/beta/x'").paths


@pytest.mark.parametrize("command", ["sudo xargs cat", "ls | nice parallel cat", "a && xargs"])
def test_xargs_as_a_command_is_unparseable(command):
    assert "xargs" in _shell(command).unparseable or "parallel" in _shell(command).unparseable


def test_quoted_greater_than_in_awk_is_not_a_redirect():
    found = _shell("awk 'BEGIN{while ((\"cat x\" | getline l) > 0) print l}'")
    assert not any(path.endswith("0)") for path in found.paths)
    assert _in_cwd("out") in _shell("cat x>out").paths


# Fix round 3


@pytest.mark.parametrize("mark", ["?", "#"])
def test_file_urls_are_cut_at_a_query_or_fragment(mark):
    found = _shell("curl -s 'file:///w/beta/x" + mark + "/../../acme/y'")
    assert "/w/beta/x" in found.paths  # what curl reads
    assert "/w/beta/x" + mark + "/../../acme/y" in found.paths
    encoded = _shell("curl -s 'file:///w/%62eta/x?q'").paths
    assert {"/w/%62eta/x", "/w/beta/x"} <= set(encoded)


@pytest.mark.parametrize(
    "command",
    [
        "python3 -c 'print(open(\"sub/../../../Beta/x\").read())'",
        "python3 -c 'open(\"sub/../../../Beta/x\")'",
        "sqlite3 db '.read \"sub/../../../Beta/x\"'",
        "sqlite3 db \".read 'sub/../../../Beta/x'\"",
        "node -e 'f(a,sub/../../../Beta/x)'",
    ],
)
def test_relative_paths_inside_code_words_are_reported(command):
    assert _in_cwd("sub/../../../Beta/x") in _shell(command).paths


def test_every_fish_script_is_scanned():
    found = _shell("fish -C 'cat /w/beta/a' -c 'cat /w/beta/b'")
    assert {"/w/beta/a", "/w/beta/b"} <= set(found.paths)
    assert found.unparseable is None


# Fix round 4


@pytest.mark.parametrize(
    "command",
    [
        "fish -d all -c 'cat /w/beta/x'",
        "fish -p prof -c 'cat /w/beta/x'",
        "zsh --emulate sh -c 'cat /w/beta/x'",
        "ksh -T x -c 'cat /w/beta/x'",
        "bash x.sh -c 'cat /w/beta/x'",
    ],
)
def test_value_options_do_not_hide_shell_scripts(command):
    assert "/w/beta/x" in _shell(command).paths


def test_fish_value_options_still_detect_variables():
    assert "$" in _shell("fish -d all -c 'cat $HOME/x'").unparseable


@pytest.mark.parametrize(
    "tool, args",
    [
        ("Write", {"file_path": ".git/config", "content": "x"}),
        ("Edit", {"file_path": "/w/acme/repo/.git/hooks/pre-push", "old_string": "a"}),
        ("Write", {"file_path": ".gitattributes", "content": "x"}),
        ("mcp__fs__write_file", {"path": "sub/.gitmodules", "content": "x"}),
    ],
)
def test_write_tools_on_git_code_files_are_unparseable(tool, args):
    assert wall_guard.targets(_payload(tool, **args)).unparseable is not None
    assert wall_guard.targets(_payload("Read", file_path=".git/config")).unparseable is None


# Fix round 5


@pytest.mark.parametrize(
    "command",
    [
        # Case-insensitive (APFS).
        "echo x > .GIT/CONFIG",
        "cp f .GitAttributes",
        "echo x >> .Git/Hooks/pre-commit",
        # The .git folder (or .git/hooks) as a destination.
        "cp evil .git",
        "cp evil .git/",
        "mv pre-commit .git/hooks",
        "install -m 755 h .git/hooks/",
        "rsync -a hooks/ .git/hooks",
        "cp -t .git f",
        "cp -R hooks .git/",
        "cp -r x/. .git/hooks",
        "unzip -d .git a.zip",
        "tar -C .git -xf a.tar",
        "tar -xf a.tar -C .git/hooks",
        # Redirects resolved after a cd.
        "cd .git && cat x > config",
        "cd .git/hooks && echo x > pre-commit",
        "cd .git && cat x >'config'",
        "cd .git; printf x 2>>config.worktree",
        # More files under .git.
        "echo x > .git/config.worktree",
        "echo '* filter=f' > .git/info/attributes",
        "echo x >> .git/info/exclude",
    ],
)
def test_round_five_writes_into_git_are_unparseable(command):
    assert "git" in _shell(command).unparseable


@pytest.mark.parametrize(
    "tool, args",
    [
        ("mcp__fs__move_file", {"source": "evil", "destination": ".git/hooks/pre-commit"}),
        ("mcp__fs__copy_file", {"source": "evil", "destination": ".git"}),
        ("mcp__fs__create_directory", {"path": ".git/hooks"}),
        ("mcp__x__rename", {"path": "a", "to": "b", "file": ".gitmodules"}),
        ("mcp__fs__edit_file", {"path": ".GIT/config"}),
    ],
)
def test_write_like_mcp_tools_into_git_are_unparseable(tool, args):
    assert wall_guard.targets(_payload(tool, **args)).unparseable is not None
    read = _payload("mcp__fs__read_text_file", path=".git/config")
    assert wall_guard.targets(read).unparseable is None


# --- Task 14: wall decisions (wall_guard.check) ---


def call(tool, cwd, **args):
    return {"tool_name": tool, "cwd": str(cwd), "session_id": "s", "tool_input": args}


@pytest.fixture
def acme(work_spaces):
    return spaces.space_for_path(work_spaces.acme)


@pytest.fixture
def personal(work_spaces):
    space = spaces.space_for_path(work_spaces.home / "Documents")
    assert space.kind == "personal"
    return space


def test_own_space_is_open(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    assert wall_guard.check(call("Read", repo, file_path="a.py"), acme) is None
    notes = str(work_spaces.acme / "notes/x.md")
    assert wall_guard.check(call("Write", repo, file_path=notes, content="x"), acme) is None
    assert wall_guard.check(call("Bash", repo, command="cat src/a.py && ls ../notes"), acme) is None
    assert (
        wall_guard.check(call("Write", repo, file_path="new/dir/f.py", content="x"), acme) is None
    )


@pytest.mark.parametrize(
    "tool, make_args",
    [
        ("Read", lambda p: {"file_path": p}),
        ("Edit", lambda p: {"file_path": p, "old_string": "a", "new_string": "b"}),
        ("Write", lambda p: {"file_path": p, "content": "x"}),
        ("MultiEdit", lambda p: {"file_path": p, "edits": []}),
        ("NotebookEdit", lambda p: {"notebook_path": p, "new_source": "x"}),
        ("Grep", lambda p: {"pattern": "x", "path": os.path.dirname(p)}),
        ("Glob", lambda p: {"pattern": os.path.dirname(p) + "/**/*.py"}),
        ("Bash", lambda p: {"command": f"cat {p}"}),
        ("exec_command", lambda p: {"cmd": ["bash", "-lc", f"cat {p}"]}),
        (
            "apply_patch",
            lambda p: {"command": f"*** Begin Patch\n*** Update File: {p}\n@@\n-a\n+b\n"},
        ),
        ("mcp__filesystem__read_text_file", lambda p: {"path": p}),
    ],
)
def test_every_tool_is_walled_from_another_company(work_spaces, acme, tool, make_args):
    target = str(work_spaces.beta / "repo" / "a.py")
    reason = wall_guard.check(call(tool, work_spaces.acme / "repo", **make_args(target)), acme)
    assert reason and "'beta'" in reason


def test_foreign_spaces_win_over_scratch_roots(work_spaces, acme, monkeypatch, tmp_path):
    # Every space folder now sits under a scratch root (like pytest tmp dirs or /private/tmp).
    monkeypatch.setattr(shell_words, "SCRATCH_ROOTS", (os.path.realpath(tmp_path), "/private/tmp"))
    repo = work_spaces.acme / "repo"
    target = str(work_spaces.beta / "repo/a.py")
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path=target), acme)
    assert "'beta'" in wall_guard.check(call("Write", repo, file_path=target, content="x"), acme)
    notes = str(work_spaces.personal / "notes/x.md")
    assert "'personal'" in wall_guard.check(call("Read", repo, file_path=notes), acme)
    drift = wall_guard.check(call("Read", work_spaces.beta / "repo", file_path="a.py"), acme)
    assert "'beta'" in drift
    neutral = tmp_path / "scratch"
    assert wall_guard.check(call("Read", neutral, file_path="x.log"), acme) is None
    # The scratch root itself holds every space: a shell there may reach any of them.
    assert "'beta'" in wall_guard.check(call("Bash", tmp_path, command="grep -r x ."), acme)


def test_company_cannot_reach_personal_notes(work_spaces, acme):
    target = str(work_spaces.personal / "notes/x.md")
    assert "'personal'" in wall_guard.check(call("Read", work_spaces.acme, file_path=target), acme)


def test_personal_session_cannot_touch_company_paths(work_spaces, personal):
    docs = work_spaces.home / "Documents"
    company_file = str(work_spaces.acme / "repo/a.py")
    assert "'acme'" in wall_guard.check(call("Read", docs, file_path=company_file), personal)
    command = "cat ~/Work/Acme/repo/a.py"
    assert "'acme'" in wall_guard.check(call("Bash", docs, command=command), personal)
    notes = str(work_spaces.personal / "notes/x.md")
    assert wall_guard.check(call("Read", docs, file_path=notes), personal) is None
    # User decision 2026-12-10: while walls exist, personal sessions block can't-tell commands.
    for command in ("cat $HOME/notes.txt", "cat $HOME/Work/Beta/repo/a.py"):
        reason = wall_guard.check(call("Bash", docs, command=command), personal)
        assert "builds paths at run time" in reason


def test_symlinks_and_dotdot_cannot_cross(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    (repo / "beta-link").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    (repo / "docs-link").symlink_to(work_spaces.home / "Documents", target_is_directory=True)
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path="beta-link/a.py"), acme)
    assert "outside company space" in wall_guard.check(
        call("Read", repo, file_path="docs-link/x"), acme
    )
    dotted = str(repo / "../../Beta/repo/a.py")
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path=dotted), acme)
    assert "'beta'" in wall_guard.check(
        call("Bash", repo, command="cat ../../Beta/repo/a.py"), acme
    )
    # Braces are runtime expansion since Task 13: denied before any path is looked at.
    braces = wall_guard.check(call("Bash", repo, command="cat ../../Beta/{a,b}.py"), acme)
    assert "builds paths at run time" in braces
    # realpath before normpath: `blink/..` is Beta, not repo.
    assert "'beta'" in wall_guard.check(
        call("Bash", repo, command="cd beta-link && cat ../x.py"), acme
    )
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path="beta-link/../x.py"), acme)


def test_cd_into_another_space_is_denied_and_can_return(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    assert "'beta'" in wall_guard.check(call("Bash", repo, command="cd ../../Beta && ls"), acme)
    drifted = wall_guard.check(call("Read", work_spaces.beta / "repo", file_path="a.py"), acme)
    assert "'acme'" in drifted and "'beta'" in drifted
    beta_repo = work_spaces.beta / "repo"
    assert wall_guard.check(call("Bash", beta_repo, command=f"cd {repo}"), acme) is None
    assert wall_guard.check(call("Bash", beta_repo, command=f"cd {repo} && cat a.py"), acme)


def test_toolchain_scratch_and_device_paths(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    home = work_spaces.home
    assert wall_guard.check(call("Read", repo, file_path="/usr/include/stdio.h"), acme) is None
    assert (
        wall_guard.check(call("Bash", repo, command="/usr/bin/git status 2>/dev/null"), acme)
        is None
    )
    cargo = str(home / ".cargo/registry/x.rs")
    assert wall_guard.check(call("Read", repo, file_path=cargo), acme) is None
    log = str(work_spaces.scratch / "out.log")
    assert wall_guard.check(call("Write", repo, file_path=log, content="x"), acme) is None
    redirect = f"pytest -q > {work_spaces.scratch}/run.log"
    assert wall_guard.check(call("Bash", repo, command=redirect), acme) is None
    for payload in (
        call("Write", repo, file_path="/usr/local/x", content="x"),
        call("Read", repo, file_path=str(home / "Documents/plan.md")),
        call("Read", repo, file_path=str(work_spaces.root / "Acme2/x")),  # not a prefix match
        # MCP tools that move or create files write, like Write.
        call("mcp__fs__move_file", repo, source="a.py", destination=cargo),
    ):
        assert "outside company space" in wall_guard.check(payload, acme)


def test_cabinets_belong_to_their_space(work_spaces, acme, personal):
    home = work_spaces.home
    repo = work_spaces.acme / "repo"
    other = str(home / ".claude-spaces/beta/projects/x.jsonl")
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path=other), acme)
    own = str(home / ".claude-spaces/acme/projects/m.md")
    assert wall_guard.check(call("Write", repo, file_path=own, content="x"), acme) is None
    skill = str(home / ".claude/skills/tdd/SKILL.md")
    assert wall_guard.check(call("Read", repo, file_path=skill), acme) is None
    history = str(home / ".claude/projects/x.jsonl")
    assert "outside company space" in wall_guard.check(call("Read", repo, file_path=history), acme)
    docs = home / "Documents"
    sessions = str(home / ".codex-spaces/acme/sessions/x")
    assert "'acme'" in wall_guard.check(call("Read", docs, file_path=sessions), personal)


def test_shared_tooling_links_may_point_outside_but_not_into_a_wall(work_spaces, acme, tmp_path):
    skills = work_spaces.home / ".claude-spaces/acme/skills"
    skills.mkdir(parents=True)
    canonical = tmp_path / "repo-home/skills/tdd"
    canonical.mkdir(parents=True)
    (skills / "tdd").symlink_to(canonical, target_is_directory=True)
    (skills / "leak").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    repo = work_spaces.acme / "repo"
    linked = str(skills / "tdd/SKILL.md")
    assert wall_guard.check(call("Read", repo, file_path=linked), acme) is None
    leak = str(skills / "leak/a.py")
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path=leak), acme)
    write = call("Write", repo, file_path=linked, content="x")
    assert "outside company space" in wall_guard.check(write, acme)


@pytest.mark.parametrize(
    "command", ["cat $HOME/x", 'cat "$(pwd)/x"', "cat `pwd`/x", "eval cat a.py", 'bash -c "cat $X"']
)
def test_runtime_paths_are_denied_in_company_sessions(work_spaces, acme, command):
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert "builds paths at run time" in reason


def test_codex_shell_wrapper_is_parsed_not_denied(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    ok = call("exec_command", repo, cmd=["bash", "-lc", "git status && ls src"])
    assert wall_guard.check(ok, acme) is None
    out = call("exec_command", repo, cmd=["bash", "-lc", "cat ../../Beta/repo/a.py"])
    assert "'beta'" in wall_guard.check(out, acme)
    moved = call("exec_command", repo, cmd="ls", workdir="../../Beta/repo")
    assert "'beta'" in wall_guard.check(moved, acme)


def test_relative_path_without_cwd_is_denied_when_walls_exist(work_spaces, acme, personal):
    payload = {"tool_name": "Read", "tool_input": {"file_path": "a.py"}}
    assert "no working directory" in wall_guard.check(payload, acme)
    assert "no working directory" in wall_guard.check(payload, personal)
    payload["tool_input"]["file_path"] = str(work_spaces.acme / "repo/a.py")
    assert wall_guard.check(payload, acme) is None
    # A shell or search with no working directory runs in an unknown folder.
    for tool, args in (("Bash", {"command": "rg x"}), ("Grep", {"pattern": "x"})):
        bare = {"tool_name": tool, "tool_input": args}
        assert "no working directory" in wall_guard.check(bare, personal)


def test_walls_are_inactive_without_company_folders():
    payload = {"tool_name": "Bash", "cwd": "/", "tool_input": {"command": "cat $HOME/x ../y"}}
    assert wall_guard.check(payload, spaces.personal_space()) is None
    assert (
        wall_guard.check(
            {"tool_name": "Read", "tool_input": {"file_path": "a"}}, spaces.personal_space()
        )
        is None
    )


# Ancestors: a path that contains a foreign space reaches into it.


@pytest.mark.parametrize(
    "tool, cwd, args",
    [
        ("Bash", "Documents", {"command": "grep -r x ~/Work"}),
        ("Bash", "Documents", {"command": "ls ~"}),
        ("Bash", "Documents", {"command": "find / -name x"}),
        ("Grep", "Documents", {"pattern": "x", "path": "~/Work"}),
        ("Glob", "Documents", {"pattern": "~/Work/**/*.py"}),
        ("Read", "Documents", {"file_path": "~/Work"}),
        ("Bash", "Work", {"command": "ls"}),  # the working directory itself contains companies
        ("Bash", ".", {"command": "git status"}),
        ("Grep", ".", {"pattern": "x"}),  # no path: searches the working directory
        ("Glob", ".", {"pattern": "**/*.md"}),
    ],
)
def test_personal_sessions_cannot_use_folders_that_contain_a_company(
    work_spaces, personal, tool, cwd, args
):
    reason = wall_guard.check(call(tool, work_spaces.home / cwd, **args), personal)
    assert reason and "contains space" in reason and "'acme'" in reason


def test_personal_session_may_leave_an_ancestor_with_a_lone_cd(work_spaces, personal):
    home = work_spaces.home
    assert wall_guard.check(call("Bash", home, command=f"cd {home}/Documents"), personal) is None
    reason = wall_guard.check(call("Bash", home, command=f"cd {work_spaces.acme}"), personal)
    assert "'acme'" in reason
    docs = home / "Documents"
    assert (
        wall_guard.check(call("Bash", docs, command="grep -r x . && ls ~/Documents"), personal)
        is None
    )


@pytest.mark.parametrize(
    "command", ["ls ..", "ls ../", "cp -R .? /tmp/x", "grep -r x ~", "du -sh ~/Work", "ls /"]
)
def test_company_sessions_cannot_use_ancestors_of_other_spaces(work_spaces, acme, command):
    reason = wall_guard.check(call("Bash", work_spaces.acme, command=command), acme)
    assert reason and "contains space" in reason


def test_cabinet_folders_are_ancestors_of_other_cabinets(work_spaces, acme, personal):
    home = work_spaces.home
    (home / ".claude-spaces/beta").mkdir(parents=True)
    (home / ".claude-spaces/acme").mkdir(parents=True)
    reason = wall_guard.check(call("Bash", work_spaces.acme, command="ls ~/.claude-spaces"), acme)
    assert "contains space 'beta'" in reason
    docs = home / "Documents"
    reason = wall_guard.check(call("Bash", docs, command="ls ~/.claude-spaces"), personal)
    assert "contains space" in reason
    own = str(home / ".claude-spaces/acme")
    assert wall_guard.check(call("Bash", work_spaces.acme, command=f"ls {own}"), acme) is None


def test_symlinked_ancestors_and_case_variants_are_the_same_folder(work_spaces, acme, personal):
    docs = work_spaces.home / "Documents"
    (work_spaces.scratch / "w").symlink_to(work_spaces.root, target_is_directory=True)
    link = str(work_spaces.scratch / "w")
    assert "contains space" in wall_guard.check(
        call("Bash", docs, command=f"grep -r x {link}"), personal
    )
    assert "'acme'" in wall_guard.check(call("Read", docs, file_path=f"{link}/Acme/a.py"), personal)
    (docs / "acme-link").symlink_to(work_spaces.acme, target_is_directory=True)
    assert "'acme'" in wall_guard.check(call("Read", docs, file_path="acme-link/a.py"), personal)


def test_case_variants_of_space_folders(work_spaces, acme, personal):
    if not os.path.isdir(str(work_spaces.root).replace("/Work", "/WORK")):
        pytest.skip("case-sensitive file system")
    home = work_spaces.home
    repo = work_spaces.acme / "repo"
    own = str(home / "WORK/acme/repo/a.py")
    assert wall_guard.check(call("Write", repo, file_path=own, content="x"), acme) is None
    other = str(home / "work/BETA/repo/a.py")
    assert "'beta'" in wall_guard.check(call("Read", repo, file_path=other), acme)
    notes = str(home / "work/personal/notes/x.md")
    assert "'personal'" in wall_guard.check(call("Read", repo, file_path=notes), acme)
    docs = home / "Documents"
    assert "contains space" in wall_guard.check(call("Bash", docs, command="ls ~/WORK"), personal)
    lower = str(home / "work/acme/repo")
    assert wall_guard.check(call("Read", lower, file_path="a.py"), acme) is None


# Walled (invalid:) folders and sessions.


def test_stray_and_duplicate_markers_are_foreign_to_every_session(work_spaces, acme, personal):
    home = work_spaces.home
    stray = home / "Documents/stray"
    stray.mkdir()
    (stray / space_layout.MARKER).write_text(space_layout.marker_text("acme", "Fake"))
    docs = home / "Documents"
    for session in (acme, personal):
        cwd = work_spaces.acme if session is acme else docs
        reason = wall_guard.check(call("Read", cwd, file_path=str(stray / "x")), session)
        assert f"'invalid:{stray}'" in reason
    nested = work_spaces.acme / "repo/fixture"
    nested.mkdir()
    (nested / space_layout.MARKER).write_text(space_layout.marker_text("beta", "Fake"))
    reason = wall_guard.check(call("Read", work_spaces.acme, file_path=str(nested / "x")), acme)
    assert "'invalid:" in reason


def test_walls_are_active_when_only_walled_or_duplicate_folders_exist(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / "Work"
    for folder in ("One", "Two"):
        (root / folder).mkdir(parents=True)
        (root / folder / space_layout.MARKER).write_text(space_layout.marker_text("dup", folder))
    (home / "Documents").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(root))
    personal = spaces.personal_space()
    assert all(s.kind == "personal" for s in spaces.list_spaces())
    reason = wall_guard.check(
        call("Read", home / "Documents", file_path=str(root / "One/x")), personal
    )
    assert "'invalid:" in reason


def test_leftover_cabinets_keep_walls_active(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".codex-spaces/gone").mkdir(parents=True)
    (home / "Documents").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(home / "Work"))
    target = str(home / ".codex-spaces/gone/sessions/x")
    reason = wall_guard.check(
        call("Read", home / "Documents", file_path=target), spaces.personal_space()
    )
    assert "'gone'" in reason


@pytest.fixture
def unreadable_beta(work_spaces):
    work_spaces.beta.chmod(0)
    yield work_spaces.beta
    work_spaces.beta.chmod(0o755)


def test_unreadable_space_folders_are_walled(work_spaces, acme, personal, unreadable_beta):
    if os.access(unreadable_beta, os.R_OK):
        pytest.skip("running with privileges that ignore permissions")
    target = str(unreadable_beta / "repo/a.py")
    docs = work_spaces.home / "Documents"
    assert "'invalid:" in wall_guard.check(call("Read", docs, file_path=target), personal)
    assert "'invalid:" in wall_guard.check(call("Read", work_spaces.acme, file_path=target), acme)
    assert "contains space" in wall_guard.check(call("Bash", docs, command="ls ~/Work"), personal)


@pytest.mark.parametrize(
    "target", ["project_context.spaces.space_for_path", "project_context.space_layout.survey"]
)
def test_permission_errors_deny(work_spaces, acme, personal, monkeypatch, target):
    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(target, refuse)
    docs = work_spaces.home / "Documents"
    for session, cwd in ((acme, work_spaces.acme), (personal, docs)):
        reason = wall_guard.check(call("Read", cwd, file_path=str(cwd / "a.py")), session)
        assert reason and "could not be checked" in reason


def test_realpath_or_stat_errors_deny(work_spaces, acme, monkeypatch):
    repo = work_spaces.acme / "repo"
    payload = call("Read", repo, file_path="a.py")

    def refuse(*_args, **_kwargs):
        raise OSError(5, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(wall_guard.os.path, "realpath", refuse)
        reason = wall_guard.check(payload, acme)
    assert "could not be checked" in reason
    real_stat = os.stat

    def flaky(path, *args, **kwargs):
        if str(path).endswith("a.py"):
            raise PermissionError(13, "Permission denied")
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(wall_guard.os, "stat", flaky)
        reason = wall_guard.check(payload, acme)
    assert "could not be checked" in reason


def _invalid_sessions(work_spaces):
    stray = work_spaces.home / "Documents/stray"
    stray.mkdir()
    (stray / space_layout.MARKER).write_text(space_layout.marker_text("x", "X"))
    walled = spaces.space_for_path(stray)
    assert walled.id == f"invalid:{stray}"
    corrupt = spaces.make_space("invalid:pin-corrupt", "company", spaces.state_dir())
    return [(walled, stray), (corrupt, stray)]


def test_invalid_sessions_may_use_nothing_but_scratch(work_spaces):
    log = str(work_spaces.scratch / "out.log")
    for session, folder in _invalid_sessions(work_spaces):
        own = str(folder / "a.py")
        cwd = work_spaces.scratch
        assert wall_guard.check(call("Read", cwd, file_path=own), session)
        assert "walled" in wall_guard.check(call("Read", cwd, file_path="/usr/bin/git"), session)
        state = str(spaces.state_dir() / "spaces.sqlite")
        assert "walled" in wall_guard.check(call("Read", cwd, file_path=state), session)
        assert wall_guard.check(call("Write", cwd, file_path=log, content="x"), session) is None
        assert (
            wall_guard.check(call("Bash", cwd, command="cat out.log > /dev/null"), session) is None
        )
        assert "builds paths" in wall_guard.check(call("Bash", cwd, command="cat $HOME/x"), session)
        reason = wall_guard.check(call("Bash", folder, command="ls"), session)
        assert reason and "walled" in reason
        reason = wall_guard.check(call("Read", work_spaces.acme, file_path=log), session)
        assert reason and "walled" in reason


# --- Task 14 fix round 1 ---

RUNTIME = "builds paths at run time"


@pytest.mark.parametrize(
    "command",
    [
        "cat $HOME/Work/Beta/repo/a.py",
        'cat "$(ls ~/Work)"',
        "cat ~/Work/{Acme,Beta}/repo/a.py",
        "eval cat ~/Work/Beta/repo/a.py",
        'bash -c "cat $X"',
    ],
)
def test_personal_sessions_block_unparseable_commands_while_walls_exist(
    work_spaces, personal, command
):
    reason = wall_guard.check(
        call("Bash", work_spaces.home / "Documents", command=command), personal
    )
    assert RUNTIME in reason and "'personal'" in reason


@pytest.fixture
def links(work_spaces):
    """Symlinks committed inside Acme's repo and Personal's notes, pointing at other spaces."""
    repo = work_spaces.acme / "repo"
    (work_spaces.beta / "repo/a.py").write_text("beta secret")
    (repo / "blink").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    (repo / "flink").symlink_to(work_spaces.beta / "repo/a.py")
    (repo / "uplink").symlink_to(work_spaces.root, target_is_directory=True)
    (repo / "dangle").symlink_to(work_spaces.beta / "new.py")
    docs = work_spaces.home / "Documents"
    (docs / "acme-link").symlink_to(work_spaces.acme, target_is_directory=True)
    return repo


@pytest.mark.parametrize(
    "command",
    [
        "cat flink",
        "grep -r secret blink",
        "grep -r x uplink",
        "cp -r blink /tmp/o",
        "ls uplink",
        "echo x | tee dangle",
        "cd .. && cat repo/flink",
        "wc -l flink",
    ],
)
def test_bare_words_naming_symlinks_are_paths(work_spaces, acme, links, command):
    reason = wall_guard.check(call("Bash", links, command=command), acme)
    assert reason and ("'beta'" in reason or "contains space" in reason), reason


@pytest.mark.parametrize("command", ["grep -r x acme-link", "tar -czf /tmp/x.tgz acme-link"])
def test_personal_bare_words_naming_company_links_are_denied(work_spaces, personal, links, command):
    docs = work_spaces.home / "Documents"
    assert "'acme'" in wall_guard.check(call("Bash", docs, command=command), personal)


def test_targets_report_bare_symlink_words_only_when_they_are_links(work_spaces, links):
    found = wall_guard.targets(call("Bash", links, command="cat flink a.py && ls"))
    assert str(links / "flink") in found.paths
    assert str(links / "a.py") not in found.paths


@pytest.mark.parametrize(
    "command",
    [
        "grep -R secret .",
        "grep -R secret",  # no folder: the working directory
        "grep --dereference-recursive secret src",
        "rg -L secret",
        "rsync -aL . /tmp/out",
        "rsync --copy-links -a src /tmp/out",
        "tar -chf /tmp/o.tar .",
        "tar chf /tmp/o.tar src",
        "tar --dereference -cf /tmp/o.tar .",
        "cp -RL src /tmp/out",
        "find -L . -name '*.py'",
        "find src -follow",
        "zip -r /tmp/o.zip src",
    ],
)
def test_link_following_recursion_reports_links_inside_its_folders(
    work_spaces, acme, monkeypatch, command
):
    monkeypatch.setattr(shell_words, "SCRATCH_ROOTS", (*shell_words.SCRATCH_ROOTS, "/private/tmp"))
    repo = work_spaces.acme / "repo"
    deep = repo / "src/deep"
    deep.mkdir(parents=True)
    (deep / "blink").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    reason = wall_guard.check(call("Bash", repo, command=command), acme)
    assert reason and "'beta'" in reason, reason


@pytest.mark.parametrize(
    "command",
    ["grep -r secret .", "rsync -a . /tmp/out", "tar -cf /tmp/o.tar .", "zip -ry o.zip src"],
)
def test_recursion_that_does_not_follow_links_is_not_walked(
    work_spaces, acme, monkeypatch, command
):
    monkeypatch.setattr(shell_words, "SCRATCH_ROOTS", (*shell_words.SCRATCH_ROOTS, "/private/tmp"))
    repo = work_spaces.acme / "repo"
    deep = repo / "src/deep"
    deep.mkdir(parents=True)
    (deep / "blink").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    assert wall_guard.check(call("Bash", repo, command=command), acme) is None


def test_link_walks_past_the_limit_are_unparseable(work_spaces, acme, monkeypatch):
    monkeypatch.setattr(wall_guard, "_LINK_WALK_LIMIT", 3)
    repo = work_spaces.acme / "repo"
    for index in range(5):
        (repo / f"f{index}").write_text("x")
    reason = wall_guard.check(call("Bash", repo, command="grep -R x ."), acme)
    assert RUNTIME in reason and "too many files" in reason


def test_known_writers_write_only_their_destinations(work_spaces, acme):
    # Fix round 2: a copy's source is only read; its destination is the write.
    repo = work_spaces.acme / "repo"
    assert wall_guard.check(call("Bash", repo, command="cp ~/.gitconfig notes.txt"), acme) is None
    reason = wall_guard.check(call("Bash", repo, command="cp notes.txt ~/.gitconfig"), acme)
    assert "outside company space" in reason


def test_shell_writes_to_scratch_devices_and_own_space_are_allowed(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    for command in (
        f"cp a.py {work_spaces.scratch}/a.py",
        "echo x > /dev/null 2>&1",
        "echo x >/dev/fd/2",
        "mkdir -p build && touch build/x",
        f"tee {work_spaces.home}/.claude-spaces/acme/notes.md < a.py",
    ):
        assert wall_guard.check(call("Bash", repo, command=command), acme) is None, command


def _patch(header):
    return f"*** Begin Patch\n{header}\n+x\n*** End Patch\n"


@pytest.mark.parametrize(
    "payload_args",
    [
        lambda h: ("shell", {"command": ["apply_patch", _patch(h)]}),
        lambda h: ("exec_command", {"cmd": "apply_patch <<'EOF'\n" + _patch(h) + "EOF"}),
        lambda h: ("Bash", {"command": "apply_patch <<'EOF'\n" + _patch(h) + "EOF"}),
    ],
)
def test_apply_patch_through_a_shell_writes_its_headers(work_spaces, acme, payload_args):
    repo = work_spaces.acme / "repo"
    tool, args = payload_args(f"*** Add File: {work_spaces.home}/.claude/hooks/x.sh")
    reason = wall_guard.check(call(tool, repo, **args), acme)
    assert reason and "outside company space" in reason
    tool, args = payload_args("*** Add File: src/new.py")
    assert wall_guard.check(call(tool, repo, **args), acme) is None


@pytest.mark.parametrize(
    "command",
    [
        'cd "{docs}$(cp a.py /tmp/o)"',
        "cd {docs}`cat a.py`",
        "cd {docs}>a.py",
        "cd {docs} >a.py",
        "cd {docs}*",
        "cd {docs}\\x",
    ],
)
def test_lone_cd_must_be_a_plain_word(work_spaces, personal, command):
    payload = call(
        "Bash",
        work_spaces.beta / "repo",
        command=command.format(docs=work_spaces.home / "Documents"),
    )
    assert wall_guard._returns_to(payload, personal) is False
    assert wall_guard.check(payload, personal)
    plain = call("Bash", work_spaces.beta / "repo", command=f"cd {work_spaces.home}/Documents")
    assert wall_guard._returns_to(plain, personal) is True


@pytest.mark.parametrize(
    "tool, make_args",
    [
        ("mcp__git__git_log", lambda b: {"repo_path": b}),
        ("list_dir", lambda b: {"dir_path": b + "/repo"}),
        ("mcp__fs__copy", lambda b: {"src": b + "/repo/a.py", "dst": "c.py"}),
        ("Read", lambda b: {"src": b + "/repo/a.py"}),
        ("mcp__x__op", lambda b: {"options": {"path": b}}),
        ("mcp__x__op", lambda b: {"items": [{"target": "~/Work/Beta/repo"}]}),
        ("mcp__x__read", lambda b: {"location": "file://" + b + "/repo/a.py"}),
        ("WebFetch", lambda b: {"url": "file://" + b + "/repo/a.py", "prompt": "x"}),
        ("exec_command", lambda b: {"cmd": "cat a.py", "workdir": [b]}),
        ("exec_command", lambda b: {"cmd": "cat a.py", "cwd": b}),
        ("some_new_tool", lambda b: {"folder": b}),
    ],
)
def test_path_arguments_of_any_tool_are_walled(work_spaces, acme, tool, make_args):
    payload = call(tool, work_spaces.acme / "repo")
    payload["tool_input"] = make_args(str(work_spaces.beta))  # may hold its own "cwd"
    reason = wall_guard.check(payload, acme)
    assert reason and "'beta'" in reason, reason


def test_text_only_tools_and_known_tool_content_are_not_paths(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    beta = str(work_spaces.beta)
    for tool, args in (
        ("SlashCommand", {"command": "/compact"}),
        ("TodoWrite", {"todos": [{"content": beta, "status": "pending"}]}),
        ("Task", {"prompt": beta, "description": "x"}),
        ("Write", {"file_path": "notes.md", "content": beta}),
        ("Edit", {"file_path": "a.py", "old_string": "a", "new_string": beta}),
    ):
        assert wall_guard.check(call(tool, repo, **args), acme) is None, tool
    # Fix round 2: every line of an MCP string is tested, so a path on its own line counts.
    reason = wall_guard.check(call("mcp__x__note", repo, text="see\n" + beta), acme)
    assert "'beta'" in reason


@pytest.mark.parametrize("path", [[""], {"x": ""}, "", None, []])
def test_searches_with_empty_path_arguments_use_the_working_directory(work_spaces, personal, path):
    reason = wall_guard.check(call("Grep", work_spaces.home, pattern="x", path=path), personal)
    assert reason and "contains space" in reason


def test_one_survey_per_decision(work_spaces, acme, monkeypatch):
    calls = []
    original = space_layout.survey

    def counted(root):
        calls.append(root)
        return original(root)

    monkeypatch.setattr(space_layout, "survey", counted)
    big = work_spaces.acme / "big"
    big.mkdir()
    for index in range(300):
        (big / f"f{index}.txt").write_text("x")
    assert wall_guard.check(call("Bash", work_spaces.acme, command="cat big/*"), acme) is None
    assert len(calls) == 1
    # Nothing is remembered between decisions: a folder walled later is seen at once.
    assert spaces.once("k", lambda: 1) == 1 and spaces.once("k", lambda: 2) == 2


# --- Task 14 fix round 2 ---


@pytest.mark.parametrize(
    "cwd, command",
    [
        ("repo", "ln -s ../Beta ../x && cat ../x/repo/a.py"),
        ("repo/sub", "ln -s ../Beta ../../y; cat ../../y/repo/a.py"),
        ("repo", "ln -s ../Beta ../x && grep -R s .."),
        ("repo", "ln -s ../Beta ../x"),  # the link alone already points into Beta
        ("repo", "ln -sf ../../Beta x"),
        ("repo", "ln --symbolic ../../Beta/repo x"),
        ("repo", "mkdir -p d && ln -s ../../../Beta d/w"),
        ("repo", "cp -s ../../Beta/repo/a.py b.py"),
        ("repo", "ln -s -t sub ../../../Beta"),
        ("", "ln -s .. up && cat up/Beta/repo/a.py"),
    ],
)
def test_links_made_in_the_same_command_resolve_from_the_link_folder(
    work_spaces, acme, cwd, command
):
    (work_spaces.acme / "repo/sub").mkdir()
    reason = wall_guard.check(call("Bash", work_spaces.acme / cwd, command=command), acme)
    walled = ("'beta'", "contains space", "outside company space")
    assert reason and any(text in reason for text in walled), reason


@pytest.mark.parametrize(
    "command, link_folder, target",
    [
        ("mkdir -p d && ln -s ../../../Beta d/w", "d", "../../../Beta"),
        ("ln -s -t sub ../../../Beta", "sub", "../../../Beta"),
        ("ln -s ../../Beta", ".", "../../Beta"),
    ],
)
def test_link_targets_are_joined_to_the_link_folder(work_spaces, command, link_folder, target):
    repo = work_spaces.acme / "repo"
    (repo / "sub").mkdir()
    found = wall_guard.targets(call("Bash", repo, command=command))
    expected = os.path.normpath(os.path.join(str(repo), link_folder, target))
    assert expected == str(work_spaces.beta)
    assert expected in {os.path.normpath(path) for path in found.paths}


def test_links_to_own_files_stay_allowed(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    (repo / "sub").mkdir()
    for command in ("ln -s ../a.py sub/a.py", "ln -s a.py b.py", "ln -s ../notes n"):
        assert wall_guard.check(call("Bash", repo, command=command), acme) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git clone https://example.invalid/r ~/.local/bin/x",
        "git clone ../repo ~/.claude/skills/acme",
        "git -C ~/.claude/skills/tdd pull",
        "git --work-tree=~/.claude/hooks checkout -- .",
        "git --git-dir ~/.claude/skills/.git status",
        "git worktree add ~/.claude/skills/wt",
        "git archive -o ~/.claude/hooks/x HEAD",
        "git archive --output ~/.claude/hooks/x HEAD",
        "git diff --output=~/.claude/hooks/x",
        "git diff --output ~/.claude/hooks/x",
        "git format-patch -o ~/.claude/hooks HEAD~1",
        "git config --file ~/.gitconfig user.name x",
        "less -o ~/.claude/CLAUDE.md a.py",
        "less --log-file=~/.claude/CLAUDE.md a.py",
    ],
)
def test_git_and_less_writers_are_writes(work_spaces, acme, command):
    command = command.replace("~", str(work_spaces.home))  # literal paths, not runtime ~ after =
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and "outside company space" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "ls -LR",
        "ls -LR deep",
        "ls -L deep",
        "du -La deep",
        "tree -l",
        "chmod -RL 644 deep",
        "chown -R -H me deep",
        "find -H deep",
        "cat **/a.py",
    ],
)
def test_more_link_following_readers_report_links(work_spaces, acme, command):
    sub = work_spaces.acme / "repo/sub"
    (sub / "deep/inner").mkdir(parents=True)
    (sub / "deep/inner/bl2").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    reason = wall_guard.check(call("Bash", sub, command=command), acme)
    assert reason and "'beta'" in reason, reason


def test_zsh_triple_star_globs_are_unparseable(work_spaces, acme):
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command="cat ***/a.py"), acme)
    assert RUNTIME in reason and "***/" in reason


def test_reads_that_do_not_follow_links_stay_allowed(work_spaces, acme):
    sub = work_spaces.acme / "repo/sub"
    (sub / "deep").mkdir(parents=True)
    (sub / "deep/bl2").symlink_to(work_spaces.beta / "repo", target_is_directory=True)
    for command in ("ls -R deep", "du -a deep", "chmod -R 644 deep", "find deep -name x"):
        assert wall_guard.check(call("Bash", sub, command=command), acme) is None, command


@pytest.mark.parametrize(
    "make_value",
    [
        lambda w: "../Beta/repo/a.py",  # relative to the Acme root
        lambda w: "./../Beta",
        lambda w: f"{w.acme}/x/../../Beta/repo",
        lambda w: " " + str(w.beta / "repo/a.py"),
        lambda w: str(w.beta / "repo/a.py") + "\n",
        lambda w: "notes:\n  " + str(w.beta),
    ],
)
def test_mcp_deep_scan_strips_splits_and_joins_relative_paths(work_spaces, acme, make_value):
    payload = call("mcp__x__op", work_spaces.acme, target=make_value(work_spaces))
    reason = wall_guard.check(payload, acme)
    assert reason and "'beta'" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        # was test_shell_reads_keep_the_read_list
        "cat ~/.gitconfig",
        "ls ~/.claude/skills",
        "head -5 ~/.claude/CLAUDE.md",
        "/usr/bin/git status 2>/dev/null",
        "grep -r x ~/.cargo/registry",
        "bash -lc 'cat ~/.gitconfig'",
        # was test_unknown_programs_read_toolchain_paths
        "cp ~/.gitconfig notes.txt",
        "gcc -I/usr/include -o a a.c",
        "cc -isysroot /Applications/Xcode.app/Contents/Developer/x a.c",
        "cmake -DCMAKE_PREFIX_PATH=/opt/homebrew ..",
        "PKG_CONFIG_PATH=/opt/homebrew/lib/pkgconfig make",
        "node /opt/homebrew/lib/node_modules/x/cli.js",
        "python3 /usr/bin/x.py",
        "jq . ~/.cargo/registry/x",
        "sort /usr/share/dict/words",
        "/opt/homebrew/bin/python3 -m pytest",
        "make PREFIX=/usr/local",  # assignment values are reads
        "npm install -g left-pad",  # documented limit: global installs name no path,
    ],
)
def test_shell_read_commands_are_allowed(work_spaces, acme, command):
    assert wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme) is None


# --- Task 14 fix round 3 ---


@pytest.mark.parametrize(
    "command",
    [
        "script -q {c} cat a.py",  # macOS: script [-aq] FILE cmd...
        "script {c}",
        "script -a -t 0 {c} ls",
        "script -c 'cat a.py' {c}",  # util-linux
        "script --command 'ls' {c}",
        "script -q -O {c} ls",
        "ed -s a.py <<< 'w {c}'",  # here-string text of an unknown program
        "ed -s a.py <<<'w {c}'",
        "PIP_TARGET={home}/.claude/skills pip install x",
        "GOBIN={home}/.local/bin go install ./...",
        "OUT={c} mytool",
        "mytool OUT={c}",
        "env OUT={c} mytool",
    ],
)
def test_script_files_here_strings_and_assignments_reach_config(work_spaces, acme, command):
    home = work_spaces.home
    command = command.format(c=f"{home}/.claude/hooks/x", home=home)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and "outside company space" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "script -q {scratch}/t.log cat a.py",
        "script -q {scratch}/t.log cat ../../Beta/repo/a.py",  # the command is still scanned
        "ed -s a.py <<< 'w notes.txt'",
        "PKG_CONFIG_PATH=/opt/homebrew/lib/pkgconfig make",
        "GOBIN={home}/.cargo/bin go install ./...",  # toolchain caches are not config roots
        "env CC=/usr/bin/clang mytool",
    ],
)
def test_maybe_writes_outside_config_stay_reads(work_spaces, acme, command):
    command = command.format(scratch=work_spaces.scratch, home=work_spaces.home)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    if "Beta" in command:
        assert reason and "'beta'" in reason
    else:
        assert reason is None, reason


@pytest.mark.parametrize(
    "command",
    [
        "tar -czf {s}/o.tgz -T list",
        "tar -czf {s}/o.tgz --files-from list",
        "tar --files-from=list -cf {s}/o.tar",
        "bsdtar -czf {s}/o.tgz -I list",
        "tar cTf list {s}/o.tar",
        "tar -xPf x.tar",
        "tar -xf x.tar --absolute-names",
        "cpio -o < list",
        "cpio -pdm {s}/out < list",
        "pax -w < list",
        "pax -rw . {s}/out",
        "zip -@ {s}/o.zip < list",
        "curl -K cfg https://example.invalid",
        "curl --config=cfg https://example.invalid",
        "rsync -a --files-from=list . {s}/o",
        "rsync -a --include-from list . {s}/o",
        "rsync -a --exclude-from=list . {s}/o",
        "rsync -a --filter='merge rules' . {s}/o",
        "wget -i urls",
        "wget --input-file=urls",
        "aria2c -i urls",
    ],
)
def test_paths_read_from_files_are_unparseable(work_spaces, acme, command):
    command = command.format(s=work_spaces.scratch)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and RUNTIME in reason and "from stdin or a file" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "tar -czf {s}/o.tgz src",
        "tar -xf x.tar",
        "zip -r {s}/o.zip src",
        "curl -o {s}/x https://example.invalid",
        "rsync -a --exclude=node_modules . {s}/o",
        "wget -O {s}/x https://example.invalid",
    ],
)
def test_plain_archive_and_download_options_stay_parseable(work_spaces, acme, command):
    command = command.format(s=work_spaces.scratch)
    assert wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme) is None


def test_a_link_placed_in_the_parent_resolves_from_the_parent(work_spaces, acme):
    # ln -s ../repo/a.py ../ok2 makes Acme/ok2 -> Work/repo/a.py: outside Acme, so denied.
    repo = work_spaces.acme / "repo"
    reason = wall_guard.check(call("Bash", repo, command="ln -s ../repo/a.py ../ok2"), acme)
    assert "outside company space" in reason
    assert wall_guard.check(call("Bash", repo, command="ln -s repo/a.py ../ok3"), acme) is None


# --- Task 14 fix round 4 ---


@pytest.mark.parametrize(
    "command",
    [
        "sed -n 'w {c}' a.py",
        "sed 's/a/b/w {c}' a.py",
        "sed -f /dev/stdin a.py <<< 'w {c}'",
        "perl -e 'open F, \">{c}\"; print F 1'",
        "perl -ne 'print' a.py > /dev/null -e 'open F,\">{c}\"'",
        "perl - a.py <<< 'open F,\">{c}\"'",
        "curl -c {c} https://example.invalid",
        "curl -D {c} https://example.invalid",
        "curl --trace {c} https://example.invalid",
        "curl --stderr {c} https://example.invalid",
        "wget --save-cookies {c} https://example.invalid",
        "rsync -a --log-file={c} src/ {scratch}/o",
        "rsync -a --backup-dir={home}/.claude/skills -b src/ {scratch}/o",
        "git bundle create {c} HEAD",
        "git init {home}/.claude/skills/x",
        "git submodule add https://example.invalid/x {home}/.claude/skills/y",
        "git checkout-index -a --prefix={home}/.claude/skills/z/",
        "tar -xf a.tar --one-top-level={home}/.claude/skills/t",
        "OUT+={c} mytool",
        "mytool OUT+={c}",
    ],
)
def test_table_programs_write_through_unlisted_options_and_code(work_spaces, acme, command):
    home = work_spaces.home
    command = command.format(c=f"{home}/.claude/CLAUDE.md", home=home, scratch=work_spaces.scratch)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and "outside company space" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "cp ~/.gitconfig notes.txt",  # complete table: the source is a read
        "install -m 644 ~/.gitconfig notes.txt",
        "sed -n p /usr/include/stdio.h",  # toolchain paths are not config roots
        "curl -o {scratch}/x file:///usr/share/dict/words",
        "tar -czf {scratch}/o.tgz /usr/include/stdio.h",
        "rsync -a /opt/homebrew/lib/pkgconfig/ {scratch}/o",
        "git log --stat",
        "perl -ne print /usr/share/dict/words",
    ],
)
def test_table_programs_still_read_toolchain_paths(work_spaces, acme, command):
    command = command.format(scratch=work_spaces.scratch)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason is None, reason


@pytest.mark.parametrize(
    "command",
    [
        "wc --files0-from=list",
        "du --files0-from=list",
        "git add --pathspec-from-file=list",
        "tar -cf {scratch}/o @list",
        "bsdtar -cf {scratch}/o @list",
        "cpio -i < a.cpio",
        "cpio -idv < a.cpio",
    ],
)
def test_more_path_lists_from_files_are_unparseable(work_spaces, acme, command):
    command = command.format(scratch=work_spaces.scratch)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and RUNTIME in reason, reason


# --- Task 14 fix round 5 ---


@pytest.mark.parametrize(
    "command",
    [
        # was test_shell_writes_into_read_only_paths_are_denied
        "cat a.py > ~/.claude/hooks/x.sh",
        "cat a.py >> ~/.gitconfig",
        "echo x &> ~/.cargo/registry/y",
        "echo x 2> ~/.cargo/registry/y",
        "echo x >| ~/.gitconfig",
        "cp a.py ~/.local/bin/git",
        "mv a.py ~/.local/bin/git",
        "install a.py ~/.local/bin/git",
        "rsync a.py ~/.local/bin/git",
        "ln -s a.py ~/.local/bin/git",
        "echo x | tee ~/.claude/skills/tdd/SKILL.md",
        "touch ~/.claude/CLAUDE.md",
        "mkdir -p ~/.claude/hooks/new",
        "rm ~/.claude/rules/x.md",
        "chmod +x ~/.claude/hooks/x.sh",
        "dd if=a.py of=/usr/local/x",  # of=~/x is already runtime expansion
        "sed -i '' s/a/b/ ~/.gitconfig",
        "perl -pi -e s/a/b/ ~/.gitconfig",
        "cp a.py /usr/local/bin/x",
        "bash -lc 'cp a.py ~/.gitconfig'",
        # was test_writes_into_shared_configuration_are_denied
        "python3 w.py ~/.claude/CLAUDE.md",
        "node w.js ~/.gitconfig",
        "./build.sh ~/.local/bin/tool",
        "python3 w.py ~/.claude/skills/tdd/SKILL.md",
        "curl -o ~/.claude/hooks/x https://example.invalid",
        "curl -sSo ~/.claude/hooks/x https://example.invalid",
        "wget -O ~/.claude/hooks/x https://example.invalid",
        "wget -P ~/.claude/hooks https://example.invalid",
        "unzip x.zip -d ~/.claude/skills",
        "tar -xf x.tar -C ~/.claude/skills",
        "tar -czf ~/.claude/x.tgz .",
        "tar czf ~/.claude/x.tgz .",
        "pip install --target ~/.local/bin x",
        "npm install --prefix ~/.local/bin x",
        "cp -t ~/.claude/skills a.py",
        "rsync -a src/ ~/.claude/skills/x/",
        "install -d ~/.claude/hooks/x",
        "truncate -s 0 ~/.gitconfig",
        # was test_moved_and_hard_linked_sources_are_writes
        "mv ~/.claude/CLAUDE.md notes.md",
        "mv ~/.claude/hooks .",
        "mv -t . ~/.claude/CLAUDE.md",
        "mv -f ~/.gitconfig ~/.local/bin/x notes/",
        "rsync -a --remove-source-files ~/.claude/skills/ backup/",
        "ln ~/.claude/CLAUDE.md notes.md",
        "ln -f ~/.gitconfig g",
        "cp -l ~/.claude/CLAUDE.md x",
        "cp -al ~/.claude/skills x",
        "cp --link ~/.claude/CLAUDE.md x",
        "rename 's/a/b/' ~/.claude/hooks/x.sh",
        "find ~/.claude/hooks -name '*.sh' -delete",
    ],
)
def test_shell_write_commands_are_denied(work_spaces, acme, command):
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason and "outside company space" in reason, reason


@pytest.mark.parametrize(
    "command",
    [
        "cp ~/.claude/CLAUDE.md copy.md",
        "ln -s ~/.claude/CLAUDE.md sl.md",
        "ln --symbolic ~/.gitconfig g",
        "cp -R ~/.claude/skills x",
        "rsync -a --delete src/ {scratch}/out/",
        "mv a.py b.py",
        "find src -name '*.pyc' -delete",
    ],
)
def test_copies_symlinks_and_own_moves_stay_allowed(work_spaces, acme, command):
    command = command.format(scratch=work_spaces.scratch)
    reason = wall_guard.check(call("Bash", work_spaces.acme / "repo", command=command), acme)
    assert reason is None, reason


def test_moving_files_out_of_another_place_is_checked_like_any_write(work_spaces, acme):
    repo = work_spaces.acme / "repo"
    reason = wall_guard.check(call("Bash", repo, command="mv /usr/local/bin/x ."), acme)
    assert "outside company space" in reason  # /usr is readable, not writable
    reason = wall_guard.check(call("Bash", repo, command="mv ../../Beta/repo/a.py ."), acme)
    assert "'beta'" in reason


@pytest.fixture
def spaced_company(work_spaces):
    """A company whose folder name has a space, like 'Patriot Holdings'."""
    folder = work_spaces.root / "Acme Corp"
    (folder / "web-redesign/apps/pages").mkdir(parents=True)
    (folder / space_layout.MARKER).write_text(space_layout.marker_text("acmecorp", "Acme Corp"))
    return folder


def test_quoted_paths_with_spaces_in_a_company_folder_are_one_path(work_spaces, spaced_company):
    space = spaces.space_for_path(spaced_company)
    repo = spaced_company / "web-redesign"
    pages = shlex.quote(str(repo / "apps/pages"))
    for command in (
        "ls " + pages,
        "ls " + pages + " " + shlex.quote(str(repo / "apps/missing")),
        "cd " + shlex.quote(str(repo)) + ' && ls apps/pages 2>/dev/null | head -60; '
        'grep -n -i -A3 "next\\|todo\\|pending" PROJECT_CONTEXT.md | head -40',
    ):
        assert wall_guard.check(call("Bash", repo, command=command), space) is None, command
    # A spaced word that is code, or a path whose folder does not exist, is still split.
    leak = 'python3 -c "print(1)" ' + shlex.quote("x " + str(work_spaces.beta / "repo/a.py"))
    assert "'beta'" in wall_guard.check(call("Bash", repo, command=leak), space)


@pytest.fixture
def environment_repo(work_spaces):
    """The shared environment repository as installed: a personal folder in the work root
    that ~/.claude links into (skills, rules, CLAUDE.md), with private folders beside it."""
    repo = work_spaces.root / "ClaudeCode"
    for folder in (
        "home/skills/ui",
        "home/rules",
        "scripts",
        "packages/project_context",
        ".project-memory",
        "reports",
    ):
        (repo / folder).mkdir(parents=True)
    (repo / "home/skills/ui/SKILL.md").write_text("skill")
    (repo / "home/skills/ui/run.py").write_text("print(1)")
    (repo / "home/rules/workflow.md").write_text("rule")
    (repo / "home/CLAUDE.md").write_text("router")
    (repo / "scripts/capabilities.py").write_text("print(1)")
    (repo / ".project-memory/notes.md").write_text("private")
    (repo / "reports/r.md").write_text("private")
    claude = work_spaces.home / ".claude"
    claude.mkdir()
    for name in ("skills", "rules", "CLAUDE.md"):
        (claude / name).symlink_to(repo / "home" / name)
    return repo


def test_company_sessions_read_and_run_the_shared_environment(work_spaces, acme, environment_repo):
    repo = work_spaces.acme / "repo"
    env = environment_repo
    for path in (
        env / "home/skills/ui/SKILL.md",
        env / "home/rules/workflow.md",
        env / "scripts/capabilities.py",
        work_spaces.home / ".claude/skills/ui/SKILL.md",
    ):
        assert wall_guard.check(call("Read", repo, file_path=str(path)), acme) is None, path
    for command in (
        "python3 " + shlex.quote(str(env / "scripts/capabilities.py")) + ' ui "saas dashboard"',
        "python3 " + shlex.quote(str(work_spaces.home / ".claude/skills/ui/run.py")) + " q",
        "cat " + shlex.quote(str(env / "home/rules/workflow.md")),
    ):
        assert wall_guard.check(call("Bash", repo, command=command), acme) is None, command


def test_shared_environment_stays_read_only_and_its_private_parts_walled(
    work_spaces, acme, environment_repo
):
    repo = work_spaces.acme / "repo"
    env = environment_repo
    write = call("Write", repo, file_path=str(env / "home/rules/new.md"), content="x")
    assert wall_guard.check(write, acme) is not None
    copy = "cp a.md " + shlex.quote(str(env / "home/skills/ui/SKILL.md"))
    assert wall_guard.check(call("Bash", repo, command=copy), acme) is not None
    # Only the script an interpreter runs is a read; its other arguments may still be outputs.
    script = shlex.quote(str(work_spaces.home / ".claude/skills/ui/run.py"))
    target = shlex.quote(str(work_spaces.home / ".claude/CLAUDE.md"))
    for command in ("python3 " + script + " " + target, "python3 -c x " + script):
        assert wall_guard.check(call("Bash", repo, command=command), acme) is not None, command
    for private in (env / ".project-memory/notes.md", env / "reports/r.md", env / "CHANGELOG.md"):
        read = call("Read", repo, file_path=str(private))
        assert wall_guard.check(read, acme) is not None, private
    (work_spaces.root / "Portfolio").mkdir()
    other = call("Read", repo, file_path=str(work_spaces.root / "Portfolio/README.md"))
    assert wall_guard.check(other, acme) is not None
