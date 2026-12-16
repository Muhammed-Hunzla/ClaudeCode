"""Which shell commands may write, and which files they write (review I3 and I4)."""

import pytest

from project_context import shell_writes


@pytest.mark.parametrize(
    "command",
    [
        "npx prettier --write src/App.tsx",
        "npx --yes prettier -w src/App.tsx",
        "pnpm exec eslint --fix src/App.tsx",
        "eslint --fix src",
        "stylelint --fix 'src/**/*.css'",
        "gofmt -w main.go",
        "git apply ../p.diff",
        "git -C repo apply fix.patch",
        "patch -p1 < x.diff",
        "ln -s ../shared.css src/theme.css",
        "dd if=new.css of=src/theme.css",
        "rsync -a build/ public/",
        "install -m 644 a.css src/a.css",
        "truncate -s 0 src/a.css",
        "sed --in-place s/a/b/ src/a.css",
    ],
)
def test_more_shell_writers_are_writes(command):
    assert shell_writes.writes(command)


@pytest.mark.parametrize(
    "command",
    [
        "npm install",
        "yarn install",
        "pip install requests",
        "brew install jq",
        "eslint src",
        "npx eslint --fix-dry-run src",
        "git log --patch",
        "git format-patch -1",
        "prettier --check src",
        "echo 'run --write later'",
    ],
)
def test_non_writers_stay_reads(command):
    assert not shell_writes.writes(command)


@pytest.mark.parametrize(
    "command, expected",
    [
        ("echo x > src/App.tsx", ["src/App.tsx"]),
        ("cat a >> b.css", ["b.css"]),
        ("sed -i '' 's/a/b/' src/a.css src/b.css", ["src/a.css", "src/b.css"]),
        ("sed -i -e 's/a/b/' src/a.css", ["src/a.css"]),
        ("perl -pi -e 's/a/b/' src/a.css", ["src/a.css"]),
        ("grep x src/App.tsx | tee notes.txt", ["notes.txt"]),
        ("tee -a src/a.css < in.css", ["src/a.css"]),
        ("cp src/App.tsx backup.tsx", ["backup.tsx"]),
        ("mv src/Old.tsx src/New.tsx", ["src/New.tsx", "src/Old.tsx"]),
        ("cp -t src/ a.css b.css", ["src/a.css", "src/b.css"]),
        ("touch src/a.css && rm src/b.css", ["src/a.css", "src/b.css"]),
        ("dd if=src/App.tsx of=copy.tsx", ["copy.tsx"]),
        ("npx prettier --write src/App.tsx src/a.css", ["src/App.tsx", "src/a.css"]),
        ("python3 -c \"open('src/App.tsx','w').write('x')\"", ["src/App.tsx"]),
        ("node -e \"require('fs').writeFileSync('a.css','x')\"", ["a.css"]),
    ],
)
def test_targets_are_the_operands_of_writers(command, expected):
    found = shell_writes.targets(command)
    for path in expected:
        assert path in found, (command, found)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n header src/App.tsx | tee notes.txt",
        "python scripts/lint.py src/App.tsx",
        "git commit -m 'tweak src/App.tsx' && touch notes.txt",
        "cat src/App.tsx > notes.txt",
        "cp src/App.tsx backup.txt",
        "python3 -c \"print(open('src/App.tsx').read())\"",
        "sed -i 's/a/b/' notes.txt  # src/App.tsx",
    ],
)
def test_a_file_only_read_is_not_a_target(command):
    assert "src/App.tsx" not in shell_writes.targets(command)


def test_copy_into_a_folder_writes_the_source_names(tmp_path):
    (tmp_path / "src").mkdir()
    assert shell_writes.targets("cp a.css src", str(tmp_path)) == ["src/a.css"]


def test_git_apply_and_patch_target_the_files_in_the_diff(tmp_path):
    diff = tmp_path / "p.diff"
    diff.write_text(
        "diff --git a/src/App.tsx b/src/App.tsx\n--- a/src/App.tsx\n+++ b/src/App.tsx\n"
        "@@ -1 +1 @@\n-x\n+y\n"
    )
    assert "src/App.tsx" in shell_writes.targets("git apply p.diff", str(tmp_path))
    assert "src/App.tsx" in shell_writes.targets("patch -p1 < p.diff", str(tmp_path))
    assert shell_writes.targets("git apply missing.diff", str(tmp_path)) == []


def test_scratch_targets_are_dropped():
    assert shell_writes.targets("echo x > /tmp/out.txt") == []
