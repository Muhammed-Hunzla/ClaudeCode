import tempfile

import pytest

from project_context import shell_words, tool_guard


def test_segments_split_outside_quotes_only():
    command = "echo 'a; b' && rm -rf src | tee log; git status\nls"
    assert shell_words.segments(command) == [
        "echo 'a; b' ",
        " rm -rf src ",
        " tee log",
        " git status",
        "ls",
    ]


def test_segments_can_keep_each_pipeline_whole():
    command = "cat a | grep b || echo c && sort d | uniq; ls 'x | y'"
    assert shell_words.segments(command, split_pipes=False) == [
        "cat a | grep b ",
        " echo c ",
        " sort d | uniq",
        " ls 'x | y'",
    ]


def test_substitutions_and_words():
    assert shell_words.substitutions("echo $(rm -rf x) `ls y`") == ["rm -rf x", "ls y"]
    assert shell_words.words("rm -rf 'my dir' b") == ["rm", "-rf", "my dir", "b"]
    assert shell_words.words("echo 'unterminated") == ["echo", "'unterminated"]


def test_unquoted_keeps_reexecuted_text():
    assert "python" not in shell_words.unquoted("echo 'python is a word'")
    assert "rm -rf" in shell_words.unquoted("bash -c 'rm -rf src'")


def test_redirects_and_scratch_paths():
    assert shell_words.redirect_targets("pytest > /tmp/out.log 2>&1") == ["/tmp/out.log"]
    assert shell_words.is_scratch_path(f"{tempfile.gettempdir()}/x/run.log")
    assert not shell_words.is_scratch_path("/tmp/../Users/someone/file.py")


def test_payload_helpers_and_deny_shape():
    payload = {"tool_name": "mcp__x__Bash", "tool_input": {"command": ["bash", "-lc", "ls -la"]}}
    assert tool_guard.tool_name(payload) == "bash"
    assert tool_guard.command_text(tool_guard.tool_input(payload)) == "bash -lc 'ls -la'"
    decision = tool_guard.deny("because")
    assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert decision["hookSpecificOutput"]["permissionDecisionReason"] == "because"


def test_strip_prefixes_and_shells_are_shared():
    words = shell_words.words("sudo FOO=1 env nice (rm -rf src)")
    assert shell_words.strip_prefixes(words) == ["rm", "-rf", "src"]
    assert "bash" in shell_words.SHELLS


@pytest.mark.parametrize(
    "args, expected",
    [
        (["-c", "--", "ls"], ("c", "ls")),
        (["-c", "-x", "ls"], ("c", "ls")),
        (["-c", "+x", "-e", "ls"], ("c", "ls")),
        (["-c", "--", "-weird"], ("c", "-weird")),
        (["-o", "pipefail", "-c", "ls"], ("c", "ls")),
        (["-c", "-o", "pipefail", "ls"], ("c", "ls")),
        (["--rcfile", "x", "-lc", "ls"], ("c", "ls")),
        (["-c"], ("stdin", None)),
        (["script.sh", "a"], ("file", "script.sh")),
        (["-x", "--", "script.sh"], ("file", "script.sh")),
        ([], ("stdin", None)),
        (["-s", "a"], ("stdin", None)),
        (["-x"], ("stdin", None)),
    ],
)
def test_shell_invocation_skips_options_after_dash_c(args, expected):
    assert shell_words.shell_invocation(args) == expected


def test_shell_invocation_fish_command_options():
    # -C runs an init script, then fish reads stdin unless -c or a file follows.
    assert shell_words.shell_invocation(["-C", "ls"], "fish") == ("stdin", None)
    assert shell_words.shell_scripts(["-C", "ls"], "fish") == ["ls"]
    assert shell_words.shell_invocation(["-C", "ls"], "bash") == ("file", "ls")  # noclobber
    assert shell_words.shell_scripts(["-C", "ls"], "bash") == []
    assert shell_words.shell_invocation(["--command", "ls"], "fish") == ("c", "ls")
    assert shell_words.shell_scripts(["--init-command=ls"], "/usr/bin/fish") == ["ls"]
    assert shell_words.shell_scripts(["-C", "a", "-c", "b"], "fish") == ["a", "b"]
    assert shell_words.shell_scripts(["-iC", "a", "--command=b", "x"], "fish") == ["a", "b"]
    assert shell_words.shell_scripts(["-cb"], "fish") == ["b"]
    assert shell_words.shell_invocation(["-C", "a", "f.fish"], "fish") == ("file", "f.fish")
    assert shell_words.shell_scripts(["-c", "a"], "bash") == ["a"]


def test_expands_ignores_single_quoted_text():
    assert shell_words.expands("cat $HOME/x")
    assert shell_words.expands('cat "$(pwd)/x"')
    assert shell_words.expands("cat `pwd`")
    assert shell_words.expands("echo ${X}")
    assert not shell_words.expands("echo '$HOME is literal'")
    assert not shell_words.expands("git commit -m 'costs $5'")
    assert shell_words.expands("echo price: 5$")  # allow-list: any $ is "can't tell"


def test_expands_allows_a_literal_backslash_inside_double_quotes():
    assert not shell_words.expands('grep -n -i -A3 "next\\|todo\\|pending" NOTES.md')
    assert not shell_words.expands('grep "a\\.b" x')
    assert shell_words.words('grep "a\\|b" x') == ["grep", "a\\|b", "x"]
    # Before $ ` " \ or a newline the backslash is an escape: still "can't tell".
    for command in ('echo "\\$HOME"', 'echo "\\`pwd\\`"', 'echo "\\""', 'echo "\\\\"', 'echo "a\\\nb"'):
        assert shell_words.expands(command), command
    assert shell_words.expands("grep a\\|b x")  # unquoted backslash: unchanged


def test_expands_is_quote_aware_and_fails_closed():
    for command in (
        'cat "\'" $HOME/x "\'"',
        "cat \"a'$HOME'b\"",
        "cat $'\\x2fetc\\x2fhosts'",
        "cat <(ls)",
        "tee >(cat)",
        "echo $[1+1]",
        "cat ~other/x",
        'echo "`pwd`"',
        "echo \\\\$HOME",
        "echo \\$HOME",
    ):
        assert shell_words.expands(command), command
    for command in (
        "ls",
        "cat a.txt",
        "echo 'it''s'",
        'cat "plain/path"',
        "cat ~/x",
        "cd ~",
        "echo '$(x)' \"it's\"",
    ):
        assert not shell_words.expands(command), command


def test_expands_covers_continuations_comments_heredocs_tilde_and_zsh():
    for command in (
        "echo $\\\nHOME",
        'echo "$\\\nHOME"',
        "echo hi #it's\ncat $HOME/x #'",
        "cat <<EOF\nit's $HOME\nEOF",
        "cat <<EOF\nit's\nEOF\necho $HOME/secret #'",
        "X=~root/x cmd",
        "PATH=/x:~root/bin env",
        "dd if=~root/.profile of=/dev/null",
        "echo a=~root/x",
        "cat <~root/.profile",
        "echo hi >~root/x",
        "echo =ls",
        "echo /etc/host*(e:'id':)",
        "ls ?(x)",
        "cat <<EOF\nplain\nEOF",
        "echo a#b",
        "echo == x",
        "ls [a](x)",
    ):
        assert shell_words.expands(command), command
    for command in (
        "echo hi # it's a $comment",
        "cat <<< plain",
        "echo a=b",
        "cat <<'EOF'\n$HOME\nEOF",  # quoted delimiter: the body is literal
    ):
        assert not shell_words.expands(command), command


def test_expands_round_three_heredoc_comment_and_zsh_forms():
    for command in (
        "cat <<EOF\nx\nEOF\ncat <(echo /etc/hosts)",
        "cat <<'EOF'\nx\nEOF\ncat <(echo /etc/hosts)",
        "cat <<EOF\nx\nEOF\necho =ls",
        "cat <<EOF\nx\nEOF\necho /etc/host*(e:'id':)",
        "(echo hi)#it's\necho $HOME/x #'",
        "cat =(echo X)",
        "echo /etc/hosts(e:'id':)",
        "echo /etc/(hosts)(e:'id':)",
        "echo x >=ls",
        "echo x <=ls",
    ):
        assert shell_words.expands(command), command
    for command in (
        "(cd x && ls)",
        "ls; (cd x && ls)",
        "true && (cd x)",
        "ls | (cat)",
    ):
        assert not shell_words.expands(command), command
    # Allow-list: an unquoted heredoc delimiter means the body expands, so it fails closed.
    assert shell_words.expands("cat <<EOF\nplain\nEOF\nls")


def test_expands_allow_list_blocks_zsh_forms_and_anything_unknown():
    for command in (
        "echo $=HOME",
        "echo $~HOME",
        "echo $^HOME",
        "setopt extendedglob; echo (#i)/ETC/HOSTS; echo $HOME/x",
        "setopt extendedglob; echo (#i)/ETC/HOSTS(e:'echo PWNED >&2':)",
        "(#it's\necho $HOME/x #')",
        "case a in a)#it's\necho $HOME/x;; esac #'",
        "cat /Users/{me,OTHER}/x 2>&1",
        "echo {a,b}/x",
        "cat ~other/x",
        "echo ~+/x",
        "f() { echo $1; }; f a",
        "echo a\\\n$HOME",
        "for f in *.md; do wc -l $f; done",
        "echo done!",
        "cat <<EOF\nhello\nEOF",
        "cat <<-EOF\n\tplain\n\tEOF",
        "cat <<'EOF'x\nbody\nEOFx",
        "a='b[$(echo PWNED >&2)]'; ((a)); echo ok",
        "a='b[$(echo PWNED >&2)]'; [[ a -eq 0 ]]; echo ok",
        "X==ls",
        "x[a]=1",
        "x[a]+=1",
        "echo $'x'",
        'echo $"x"',
        "echo 'unterminated",
        'echo "unterminated',
        "echo café",
        'echo "café"',
        "echo x | (cat) ^ y",
        "echo <1-10>",
        "echo hi >&#x",
        'echo "done!"',
        "echo a\\;",
        "echo {} x}",
        "git stash pop stash@{٠}",
    ):
        assert shell_words.expands(command), command


def test_expands_allow_list_keeps_everyday_commands_plain():
    for command in (
        "ls *.py",
        "git log --oneline -5",
        "npm run build",
        'pytest -k "a and b"',
        "(cd x && make)",
        "git status",
        "ls -la",
        "rg -n 'foo' src",
        "git diff HEAD~1",
        "uv run pytest -q tests/",
        "cat README.md | head -20",
        "git commit -m 'fix: x'",
        "ls ~/x",
        "find . -name '*.py'",
        "make -j4 2>&1 | tail",
        "python -c 'print(1)'",
        "awk '{print $1}' f",
        "ls src/[ab]*.py",
        "cd ~ && ls",
        "find . -exec rm {} \\;",
        "git stash pop stash@{0}",
        "npm i react@^18",
        "git log # note",
        "cat > f <<'EOF'\nhello $x\nEOF",
        'cat <<"EOF" > f\nit\'s `x`\nEOF\nls',
        "cat <<-'EOF'\n\thello $x\n\tEOF",
        "ls &> out.log; cat >> out.log < in.txt",
        "cat <<< plain",
        "! grep -q x f",
        'git commit -m "fix(scope): it\'s #1"',
        'find . -name "*.py"',
        "ls & (cd x && ls)",
        "echo ~/x HEAD~1 ~",
    ):
        assert not shell_words.expands(command), command


def test_expands_tilde_after_equals_or_colon_is_cant_tell():
    # bash puts HOME into the word, but a wall would read the whole word as a relative path.
    for command in (
        "dd if=~/x",
        "echo c=~/d",
        "X=~/y cmd",
        "PATH=/x:~/bin make",
        "a+=~/x",
        "--file=~/x",
        "echo a:~/b",
        "echo hi >&(cat)",
        "echo hi <&(cat)",
    ):
        assert shell_words.expands(command), command
