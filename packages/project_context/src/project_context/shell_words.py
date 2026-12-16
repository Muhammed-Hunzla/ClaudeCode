"""Quote-aware shell command helpers shared by tool guards. Not a complete shell parser."""

import os
import re
import shlex
import string
import tempfile

# Quoted text is data unless a shell re-executes it or it contains command substitution.
_REEXECUTES = re.compile(r"\b(?:bash|sh|zsh|dash|ksh|fish|eval|source)\b")
_SINGLE_QUOTED = re.compile(r"'[^']*'")
_DOUBLE_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_REDIRECT = re.compile(r"(?<![\d&])>{1,2}(?!&)\s*(\S*)")
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
# Allow-list for expands(): characters that are plain outside quotes.
_PLAIN = frozenset(string.ascii_letters + string.digits + "_./,:=+@%-")
_DIGITS = frozenset(string.digits)
_SPACE = frozenset(" \t\n")
_SEPARATORS = frozenset(";&|")
_GLOB = frozenset("*?[]")
# Literal inside double quotes in bash and zsh; $, backtick, backslash and ! stay "can't tell".
_DOUBLE_QUOTED_PLAIN = _PLAIN | _SPACE | _SEPARATORS | _GLOB | frozenset("'()#<>~{}^")
_WORD_END = _SPACE | _SEPARATORS | frozenset(")")
_HEREDOC_DELIMITER = re.compile(r"[A-Za-z0-9_.-]+")
_NUMERIC_GLOB = re.compile(r"<[0-9]*-[0-9]*>")  # zsh <1-10>
_REFLOG_INDEX = re.compile(r"\{[0-9]+\}")  # stash@{0}, HEAD@{1}; ASCII digits only
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
# Wrappers before the real command word, including zsh precommand modifiers (`-`, `builtin`,
# `command`, `exec`, `nocorrect`, `noglob`): `noglob cd x` is a cd.
_PREFIXES = frozenset(
    {"sudo", "command", "exec", "nohup", "nice", "noglob", "nocorrect", "builtin", "-"}
)
# Shell keywords and grouping tokens that can start a segment after splitting on ; & |.
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "(", "time"})
_CLOSERS = frozenset({")", "}"})
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SCRATCH_ROOTS = tuple(
    {
        os.path.realpath(root)
        for root in (tempfile.gettempdir(), "/tmp", "/private/tmp", "/var/folders")
    }
)


def unquoted(command: str) -> str:
    """Drop quoted literals that the shell will not execute as code."""
    stripped = _DOUBLE_QUOTED.sub(
        lambda match: match.group(0) if "$(" in match.group(0) or "`" in match.group(0) else " ",
        command,
    )
    stripped = _SINGLE_QUOTED.sub(" ", stripped)
    # A shell or eval outside the quotes runs the quoted text, so keep it for scanning.
    return command if _REEXECUTES.search(stripped) else stripped


def segments(command: str, split_pipes: bool = True) -> list[str]:
    """Split on ; & | and newlines that are outside quotes.

    With split_pipes=False a single `|` stays inside its segment, so each part is one
    pipeline (`||` still splits)."""
    parts: list[str] = []
    current: list[str] = []
    quote = ""
    escaped = False
    for index, char in enumerate(command):
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            current.append(char)
            escaped = True
            continue
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            continue
        if char in ";&|\n":
            if (
                char == "|"
                and not split_pipes
                and command[index - 1 : index] != "|"
                and command[index + 1 : index + 2] != "|"
            ):
                current.append(char)
                continue
            if current and "".join(current).strip():
                parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if current and "".join(current).strip():
        parts.append("".join(current))
    return parts


def substitutions(command: str) -> list[str]:
    """Bodies of $(...) and backtick substitutions (one nesting level)."""
    return [first or second for first, second in _SUBSTITUTION.findall(command)]


def words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def redirect_targets(text: str) -> list[str]:
    return [target for target in _REDIRECT.findall(text) if target]


def is_scratch_path(target: str) -> bool:
    """Redirects to /dev/null or a temp directory cannot change project source."""
    if target == "/dev/null":
        return True
    if not target.startswith("/"):
        return False
    resolved = os.path.realpath(os.path.normpath(target))
    return any(resolved == root or resolved.startswith(root + os.sep) for root in SCRATCH_ROOTS)


def strip_prefixes(words: list[str]) -> list[str]:
    """Drop keywords, grouping, assignments and wrappers before the real command word."""
    index = 0
    opened = False
    while index < len(words):
        word = words[index]
        if word.startswith("("):  # "(rm" -> "rm"
            opened = True
            word = word.lstrip("(")
        is_env_prefix = word == "env" and index + 1 < len(words)
        if (
            not word
            or word in _KEYWORDS
            or ASSIGNMENT.match(word)
            or word in _PREFIXES
            or is_env_prefix
        ):
            index += 1
            continue
        rest = list(words[index + 1 :])
        while rest and rest[-1] in _CLOSERS:
            rest.pop()
        if opened and rest and rest[-1].endswith(")"):  # "src)" -> "src"
            rest[-1] = rest[-1].rstrip(")")
        return [word, *(arg for arg in rest if arg)]
    return []


# Long options that take the next word (bash --rcfile, zsh --emulate sh).
_OPTION_ARGUMENT = frozenset({"--rcfile", "--init-file", "--emulate"})
_COMMAND_OPTIONS = frozenset({"--command", "--init-command"})  # fish
# fish options that take a value: -p/-d/-f/-D/-o and their long forms.
_FISH_VALUE_LETTERS = "pdfDo"
_FISH_VALUE_OPTIONS = frozenset(
    {"--profile", "--debug", "--features", "--debug-stack-frames", "--debug-output"}
)
_KSH_VALUE_LETTERS = "T"  # ksh -T value


def _fish(args: list[str]) -> tuple[list[str], bool, str | None]:
    """fish's (scripts, whether one is -c/--command, first operand).

    Each -c/--command and -C/--init-command takes its own script: the rest of a short
    cluster (-cSCRIPT), `=SCRIPT`, or the next word. -C scripts run before an interactive
    shell, which then reads stdin unless a -c script or a file operand is given.
    """
    scripts: list[str] = []
    runs = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            break
        name, equals, value = arg.partition("=")
        letter = ""
        script: str | None = None
        if name in _COMMAND_OPTIONS:
            letter = "c" if name == "--command" else "C"
            script = value if equals else None
        elif name in _FISH_VALUE_OPTIONS:
            index += 0 if equals else 1
            continue
        elif arg.startswith("--"):
            continue
        elif len(arg) > 1 and arg[0] == "-":
            letters = "cC" + _FISH_VALUE_LETTERS
            spot = next((at for at in range(1, len(arg)) if arg[at] in letters), None)
            if spot is None:
                continue
            if arg[spot] in _FISH_VALUE_LETTERS:  # -d all, -dall: a value, not a script
                index += 0 if arg[spot + 1 :] else 1
                continue
            letter, script = arg[spot], arg[spot + 1 :] or None
        else:
            index -= 1
            break
        if script is None and index < len(args):
            script = args[index]
            index += 1
        if script is not None:
            scripts.append(script)
            runs = runs or letter == "c"
    return scripts, runs, args[index] if index < len(args) else None


def shell_scripts(args: list[str], shell: str = "") -> list[str]:
    """Every script a shell may run from its arguments (fish may take several -c/-C scripts).

    Fail-safe: the word after ANY later short cluster containing c (C for fish) is included
    too, as before the option-aware parser, so an option this parser does not know (one that
    takes a value) can never hide a -c script. Extra words only make the scan stricter.
    """
    fish = os.path.basename(shell) == "fish"
    if fish:
        scripts = _fish(args)[0]
    else:
        kind, operand = shell_invocation(args, shell)
        scripts = [operand] if kind == "c" and operand is not None else []
    letters = "cC" if fish else "c"
    for index, arg in enumerate(args[:-1]):
        if arg.startswith("-") and not arg.startswith("--") and any(c in arg for c in letters):
            scripts.append(args[index + 1])
    return list(dict.fromkeys(scripts))


def shell_invocation(args: list[str], shell: str = "") -> tuple[str, str | None]:
    """What a shell runs: ("c", SCRIPT), ("file", PATH) or ("stdin", None).

    Shells read every option before the first operand, so `sh -c -x -- SCRIPT` runs SCRIPT.
    -o/-O (also in a cluster such as -eo) and --rcfile/--init-file take the next word; `--`
    or `-` ends the options; -s reads commands from stdin even with operands. fish is parsed
    by _fish (its first -c script; see shell_scripts for all of them).
    """
    if os.path.basename(shell) == "fish":
        scripts, runs, first = _fish(args)
        if runs:
            return "c", scripts[0]
        return ("file", first) if first is not None else ("stdin", None)
    command = stdin = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg in ("--", "-"):
            break
        if len(arg) > 1 and arg[0] in "-+":
            if arg in _OPTION_ARGUMENT:
                index += 1
            elif not arg.startswith("--"):
                command = command or (arg[0] == "-" and "c" in arg)
                stdin = stdin or (arg[0] == "-" and "s" in arg)
                ksh = os.path.basename(shell) in ("ksh", "mksh") and _KSH_VALUE_LETTERS in arg
                if "o" in arg or "O" in arg or ksh:
                    index += 1
            continue
        index -= 1
        break
    operand = args[index] if index < len(args) else None
    if command:
        return ("c", operand) if operand is not None else ("stdin", None)
    if stdin or operand is None:
        return "stdin", None
    return "file", operand


# git global options whose value is the next word (git --attr-source TREE, -C DIR, -c K=V).
GIT_VALUE_OPTIONS = frozenset(
    {
        *("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix"),
        *("--attr-source", "--list-cmds", "--config-env"),
    }
)


def git_global_options(args: list[str]) -> tuple[list[tuple[str, str | None]], int]:
    """git's global options before the subcommand, each with its separate value word (or
    None), and the subcommand's index (len(args) when there is none). Options not in
    GIT_VALUE_OPTIONS (--no-pager, -p, --bare, --opt=value) take no separate word."""
    options: list[tuple[str, str | None]] = []
    index = 0
    while index < len(args) and args[index].startswith("-"):
        arg = args[index]
        if arg in GIT_VALUE_OPTIONS:
            options.append((arg, args[index + 1] if index + 1 < len(args) else None))
            index += 2
        else:
            options.append((arg, None))
            index += 1
    return options, index


def _ends_word(char: str) -> bool:
    return not char or char in _WORD_END


def _command_starts(command: str, index: int) -> bool:
    """A `(` here opens a subshell: at the start or after ; & && || | or a newline."""
    before = command[:index].rstrip(" \t")
    if not before or before.endswith(("\n", "&&")):
        return True
    if before.endswith(";"):
        return not before.endswith("\\;")
    if before.endswith("&"):  # background `ls & (cd x)`, but not the redirects >& and <&
        return not before.endswith((">&", "<&"))
    return before.endswith("|") and not before.endswith(">|")


def _comment_starts(command: str, index: int) -> bool:
    """A word-initial `#` after whitespace or a separator (not a redirect such as >&#)."""
    previous = command[index - 1 : index] if index else ""
    if previous in ("", " ", "\t", "\n", ";"):
        return True
    return previous in ("|", "&") and command[index - 2 : index - 1] not in ("<", ">")


def _quoted_heredoc(command: str, start: int) -> tuple[str, bool, int] | None:
    """Delimiter, tab stripping and end index of `<<'EOF'`, `<<"EOF"` or `<<-'EOF'`."""
    strip_tabs = command.startswith("-", start)
    position = start + strip_tabs
    while command[position : position + 1] in (" ", "\t"):
        position += 1
    mark = command[position : position + 1]
    if mark not in ("'", '"'):
        return None  # an unquoted delimiter: the body is expanded
    close = command.find(mark, position + 1)
    if close < 0:
        return None
    delimiter = command[position + 1 : close]
    after = command[close + 1 : close + 2]
    if not _HEREDOC_DELIMITER.fullmatch(delimiter) or not (_ends_word(after) or after in "<>"):
        return None
    return delimiter, strip_tabs, close + 1


def _skip_heredocs(command: str, position: int, heredocs: list[tuple[str, bool]]) -> int:
    """Index after the literal bodies of the pending quoted heredocs."""
    for delimiter, strip_tabs in heredocs:
        while position < len(command):
            end = command.find("\n", position)
            end = len(command) if end < 0 else end
            line = command[position:end]
            position = end + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return position


def expands(command: str) -> bool:
    """False only when a command is plainly safe to read word by word; True means "can't tell".

    Allow-list (user decision 2026-12-09): every unquoted or double-quoted character must be
    in [A-Za-z0-9_./,:=+@%-], whitespace or ; & |. Single-quoted text is literal. Also plain:
    `(` at command start and `)`; < > redirects (2>&1, >>, &>) not followed by `(`; `<<<`;
    quoted-delimiter heredocs (`<<'EOF'`, `<<"EOF"`, `<<-'EOF'`; the body is skipped); glob
    characters * ? [ ] not followed by `(`, which the wall guard must resolve or fail closed on;
    `~` as a word, as `~/` at word start, or mid-word (HEAD~1); `=` mid-word except after
    = : < >; a word-initial comment; and the whole words `{}`, `\\;` and `!`, plus `@{N}` and
    `@^N`. Inside double quotes the characters ' ( ) # < > ~ { } ^ * ? [ ] are literal too, and
    so is a backslash before one of those plain characters ("a\\|b"; never before $ ` " \\).
    Everything else is True: any `$` or backtick, any other backslash, braces, `!`, `^`, `#`,
    an unquoted heredoc delimiter, `((`, `[[` and `x[i]=`, an unterminated quote, non-ASCII text.
    Command meaning is not judged here: builtins that evaluate a variable as arithmetic (let,
    declare -i, read 'x[i]') and globs are left to the caller.
    """
    length = len(command)
    quote = ""
    started = False  # the current word has content; quote marks alone do not count
    heredocs: list[tuple[str, bool]] = []
    index = 0
    while index < length:
        char = command[index]
        following = command[index + 1 : index + 2]
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                started = True
            index += 1
            continue
        if quote == '"':
            if char == '"':
                quote = ""
            elif char in _DOUBLE_QUOTED_PLAIN:
                started = True
            elif char == "\\" and following and following in _DOUBLE_QUOTED_PLAIN - _SPACE:
                # "next\|todo": before an ordinary character the backslash is literal text.
                started = True
                index += 1
            else:
                return True
            index += 1
            continue
        if char in "'\"":
            quote = char
            index += 1
            continue
        if char == "\n":
            index = _skip_heredocs(command, index + 1, heredocs)
            heredocs = []
            started = False
            continue
        if char in _SPACE or char in _SEPARATORS:
            started = False
            index += 1
            continue
        previous = command[index - 1] if index else ""
        if char == "#":
            if started or not _comment_starts(command, index):
                return True
            newline = command.find("\n", index)
            index = length if newline < 0 else newline
            continue
        if char in "<>":
            if following == "(" or _NUMERIC_GLOB.match(command, index):
                return True
            if command.startswith("<<<", index):
                index += 3
            elif command.startswith("<<", index):
                heredoc = _quoted_heredoc(command, index + 2)
                if heredoc is None:
                    return True
                delimiter, strip_tabs, index = heredoc
                heredocs.append((delimiter, strip_tabs))
            else:
                index += 1
            started = False
            continue
        if char in "()":
            if char == "(" and not _command_starts(command, index):
                return True
            started = False
            index += 1
            continue
        if char == "\\":
            # Only `\;` as a whole word (find -exec ... \;).
            if started or following != ";" or not _ends_word(command[index + 2 : index + 3]):
                return True
            index += 2
            started = True
            continue
        if char == "{":
            if not started and following == "}" and _ends_word(command[index + 2 : index + 3]):
                index += 2  # find -exec ... {}
            else:
                reflog = _REFLOG_INDEX.match(command, index) if previous == "@" else None
                if reflog is None:
                    return True
                index = reflog.end()
            started = True
            continue
        if char == "~":
            if previous in "=:":
                return True  # dd if=~/x, PATH=/x:~/bin: the shell puts HOME into the word
            at_word_start = not started or previous in "<>"
            if at_word_start and following != "/" and not _ends_word(following):
                return True
        elif char == "=":
            if not started or previous in "=:<>":
                return True  # zsh =cmd, and X==cmd in assignments
        elif char in _GLOB:
            if following == "(" or (char == "[" and not started and following == "["):
                return True
            if char == "]" and command.startswith(("=", "+="), index + 1):
                return True  # x[a]=1 evaluates the subscript as arithmetic
        elif char == "^":
            if previous != "@" or following not in _DIGITS:
                return True
        elif char == "!":
            if started or following not in _SPACE:
                return True
        elif char not in _PLAIN:
            return True
        started = True
        index += 1
    return bool(quote)
