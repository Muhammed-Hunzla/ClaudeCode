"""Which shell commands may write files, and which files they write (the write gates' view).

`writes` is deliberately broad: any command that might change files (a redirect, a known
writer, an interpreter running code) asks the write gates for their receipts. `targets` is
deliberately narrow: only the operands of known writers count as written paths (redirect
targets, `sed -i` files, `tee` files, `cp`/`mv`/`ln`/`rsync`/`install` destinations, formatter
operands, `dd of=`, files named in a patch that `git apply`/`patch` applies, and paths in
interpreter code that opens a file for writing). A path a command only reads is not a target.
Not a complete shell parser; anything it cannot place is left to the Stop checks.
"""

import re
from pathlib import Path

from . import shell_words

# Interpreter invocations that only run verification tools, not arbitrary code.
_VERIFY_MODULE = re.compile(r"\bpython\d*(?:\.\d+)?\s+-m\s+(?:pytest|unittest|mypy)\b")
_INTERPRETER = re.compile(r"\b(?:python\d*(?:\.\d+)?|node|perl|ruby)\b")
_FIXER_FLAG = re.compile(r"(?:^|\s)--(?:write|fix)(?![\w-])")
_WRITE_WORDS = re.compile(r"\b(?:apply_patch|tee|touch|cp|mv|rm)\b")
# Command words that write files whatever their options (git apply is matched separately).
_WRITER_COMMANDS = frozenset({"ln", "dd", "rsync", "install", "patch", "truncate"})
# Formatters whose -w flag means "write in place".
_W_FORMATTERS = frozenset({"gofmt", "goimports", "shfmt", "prettier"})
# Runners that start a formatter: `npx prettier`, `pnpm exec eslint`, `yarn dlx prettier`.
_RUNNERS = frozenset({"npx", "bunx", "pnpx"})
_RUNNER_SUBCOMMANDS = {"pnpm": {"exec", "dlx"}, "yarn": {"exec", "dlx"}, "npm": {"exec"}}
_INTERPRETERS = re.compile(r"(?:python\d*(?:\.\d+)?|node|perl|ruby|deno|bun)")
_CODE_OPTIONS = frozenset({"-c", "-e", "-E", "--eval"})
# Interpreter code that writes a file.
_CODE_WRITES = re.compile(
    r"open\([^)]*?,\s*(?:mode\s*=\s*)?['\"][rbt]*[wax][rbt+]*['\"]"
    r"|write_text|write_bytes|writeFile|appendFile"
    r"|createWriteStream|File\.write|\bcopyfile|\bcopy2?\(|\bmove\(|\brename\("
)
_CODE_PATH = re.compile(r"[^\s'\"`;|&<>(){}=,]+")
_PATCH_FILE = re.compile(
    r"^(?:\*\*\* (?:Add|Update|Delete) File|\*\*\* Move to): (.+)$", re.MULTILINE
)
_DIFF_TARGET = re.compile(r"^(?:\+\+\+|---) (\S+)", re.MULTILINE)
_PATCH_READ_LIMIT = 1_000_000


def _command_word(words: list[str]) -> list[str]:
    """Words from the real command on: wrappers and formatter runners dropped."""
    words = shell_words.strip_prefixes(words)
    while words:
        name = Path(words[0]).name
        rest = words[1:]
        if name in _RUNNER_SUBCOMMANDS and rest and rest[0] in _RUNNER_SUBCOMMANDS[name]:
            rest = rest[1:]
        elif name not in _RUNNERS:
            break
        while rest and rest[0].startswith("-"):  # npx --yes prettier
            rest = rest[1:]
        if not rest:
            break
        words = rest
    return words


def _words(part: str) -> list[str]:
    """A segment's command words, a trailing `# comment` dropped."""
    words = shell_words.words(part)
    cut = next((i for i, word in enumerate(words) if word.startswith("#")), len(words))
    return _command_word(words[:cut])


def _segments(command: str) -> list[list[str]]:
    return [_words(part) for part in shell_words.segments(command)]


def writes(command: str) -> bool:
    """Whether a shell command may write files (broad; read-only tools and test runs pass)."""
    text = shell_words.unquoted(command)
    if any(not shell_words.is_scratch_path(t) for t in shell_words.redirect_targets(text)):
        return True
    if (
        _WRITE_WORDS.search(text)
        or _INTERPRETER.search(_VERIFY_MODULE.sub("", text))
        or re.search(r"\bsed\s+-\w*i", text)
        or re.search(r"\bsed\s+--in-place\b", text)
        or _FIXER_FLAG.search(text)
    ):
        return True
    for words in _segments(text):
        if not words:
            continue
        name = Path(words[0]).name
        if name in _WRITER_COMMANDS:
            return True
        if name == "git" and _git_subcommand(words) == "apply":
            return True
        if name in _W_FORMATTERS and "-w" in words[1:]:
            return True
    return False


def _git_subcommand(words: list[str]) -> str | None:
    _options, index = shell_words.git_global_options(words[1:])
    rest = words[1 + index :]
    return rest[0] if rest else None


_REDIRECT_WORD = re.compile(r"^\d*(?:>>?|<<?<?|>&|&>)")


def _operands(args: list[str], valued: frozenset[str] = frozenset()) -> list[str]:
    """Non-option words, redirections dropped; options in `valued` consume the next word."""
    found = []
    skip = False
    redirect = False
    for word in args:
        if skip or redirect:
            skip = redirect = False
            continue
        if _REDIRECT_WORD.match(word):
            redirect = _REDIRECT_WORD.sub("", word) == ""
            continue
        if word == "--":
            continue
        if word.startswith("-") and word != "-":
            skip = word in valued
            continue
        found.append(word)
    return found


def _into(destination: str, sources: list[str], cwd: str | None) -> list[str]:
    """The written paths of a copy/move: the destination, or source names inside it."""
    base = Path(cwd or ".") / destination if not Path(destination).is_absolute() else None
    folder = destination.endswith("/") or (Path(destination) if base is None else base).is_dir()
    if folder:
        return [str(Path(destination) / Path(s).name) for s in sources]
    return [destination]


def _target_directory(args: list[str]) -> str | None:
    for index, word in enumerate(args):
        if word in {"-t", "--target-directory"} and index + 1 < len(args):
            return args[index + 1]
        if word.startswith("--target-directory="):
            return word.split("=", 1)[1]
    return None


def _patch_targets(patch_file: str, cwd: str | None, strip: int = 1) -> list[str]:
    """Files a unified diff changes (read from the patch file, bounded)."""
    path = Path(patch_file).expanduser()
    if not path.is_absolute():
        path = Path(cwd or ".") / path
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(_PATCH_READ_LIMIT)
    except OSError:
        return []
    found = []
    for name in _DIFF_TARGET.findall(text):
        if name == "/dev/null":
            continue
        parts = Path(name).parts
        found.append(str(Path(*parts[strip:])) if len(parts) > strip else name)
    found += [name.strip() for name in _PATCH_FILE.findall(text)]
    return found


def _segment_targets(words: list[str], cwd: str | None) -> list[str]:
    name, args = Path(words[0]).name, words[1:]
    if name in {"tee", "touch", "rm"}:
        return _operands(args)
    if name == "truncate":
        return _operands(args, frozenset({"-s", "-r", "--size", "--reference"}))
    if name in {"cp", "ln", "rsync", "install", "mv"}:
        folder = _target_directory(args)
        found = _operands(args, frozenset({"-t", "-S", "--suffix", "-m", "-o", "-g", "-e"}))
        if folder:
            written = [str(Path(folder) / Path(s).name) for s in found]
        else:
            written = _into(found[-1], found[:-1], cwd) if len(found) >= 2 else []
        sources = found if folder else found[:-1]
        return written + (sources if name == "mv" else [])
    if name == "dd":
        return [w.split("=", 1)[1] for w in args if w.startswith("of=")]
    if name in {"sed", "perl"} and (
        any(re.fullmatch(r"-\w*i\S*", w) for w in args) or "--in-place" in args
    ):
        scripted = any(w in {"-e", "-f", "--expression", "--file"} for w in args)
        found = _operands(args, frozenset({"-e", "-f", "--expression", "--file"}))
        return found if scripted else found[1:]
    if name == "git" and _git_subcommand(words) == "apply":
        rest = args[args.index("apply") + 1 :] if "apply" in args else []
        return [t for f in _operands(rest) for t in _patch_targets(f, cwd)]
    if name == "patch":
        valued = frozenset({"-i", "--input", "-p", "-d", "-o", "--output", "-B", "-r"})
        found = _operands(args, valued)
        inputs = [args[i + 1] for i, w in enumerate(args[:-1]) if w in {"-i", "--input", "<"}]
        inputs += [w[1:] for w in args if w.startswith("<") and len(w) > 1]
        strip = next((int(w[2:]) for w in args if re.fullmatch(r"-p\d+", w)), 0)
        outputs = [args[i + 1] for i, w in enumerate(args[:-1]) if w in {"-o", "--output"}]
        if outputs:
            return outputs
        return found[:1] or [t for f in inputs for t in _patch_targets(f, cwd, strip)]
    if _FIXER_FLAG.search(" " + " ".join(args)) or (name in _W_FORMATTERS and "-w" in args):
        return _operands(args)
    if _INTERPRETERS.fullmatch(name):
        code = [args[i + 1] for i, w in enumerate(args[:-1]) if w in _CODE_OPTIONS]
        code += [w.split("=", 1)[1] for w in args if w.startswith("--eval=")]
        return [p for c in code if _CODE_WRITES.search(c) for p in _CODE_PATH.findall(c)]
    return []


def targets(command: str, cwd: str | None = None) -> list[str]:
    """Paths a shell command writes, as written in the command (relative to `cwd`)."""
    found = list(shell_words.redirect_targets(shell_words.unquoted(command)))
    if "apply_patch" in command:
        found += [name.strip() for name in _PATCH_FILE.findall(command)]
    for part in shell_words.segments(command):
        words = _words(part)
        if words:
            found += _segment_targets(words, cwd)
    return list(dict.fromkeys(t for t in found if t and not shell_words.is_scratch_path(t)))
