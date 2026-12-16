"""Deny destructive, secret-revealing and .env-writing shell commands, suggesting safe alternatives."""

import os
import re
import urllib.parse

from . import shell_words, spaces, tool_guard
from .models import ADMIN_COMMANDS, ANY_SPACE_FLAG
from .secret_guard import is_env_file

_DISPOSABLE = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "coverage",
        ".next",
        "target",
        "_to_delete",
        ".turbo",
        ".cache",
    }
)
# git commit short options whose value is the rest of the cluster or the next word.
_VALUE_FLAGS = frozenset("mFCctSu")
_READERS = frozenset({"cat", "less", "more", "head", "tail", "bat", "nl", "strings", "xxd", "od"})

REVEAL = (
    "Blocked: this command would reveal secret values (or skip the secret checks in git hooks). "
    "Refer to secrets by name only; ask the user to run it themselves if they need the value."
)
ENV_WRITE = (
    "Blocked: writing to a .env file from the shell. .env files are edited only by the user; "
    "tell them the exact line to add, or update .env.example with an empty placeholder."
)
STASH = (
    "Blocked: this discards uncommitted work permanently. Keep it recoverable instead: "
    '`git stash push -u -m "<reason>"` (or `git stash push -- <path>` for specific files).'
)
PUSH = "Blocked: force-pushing rewrites shared history. Stop and ask the user to push."
# Subcommands whose --yes form rewrites a project store; only the user runs them.
REWRITING_COMMANDS = frozenset({"forget", "slim", "retire"})
FORGET = (
    "Blocked: `project-context forget --yes` (or `slim --yes`, `retire --yes`) permanently "
    "deletes, rewrites or retires project memory, and only the user may forget, slim or retire. "
    "Show the preview (the same command without --yes) and ask the user to run it themselves."
)
ANY_SPACE = (
    f"Blocked: `project-context {ANY_SPACE_FLAG}` reaches another space's memory, and only the "
    "user may use it. Ask the user to run the command themselves."
)
PYTHON_API = (
    "Blocked: inline Python that uses project_context bypasses the space walls on project "
    "memory. Use the project-context CLI instead (for example `project-context search <id> "
    "<query>`), or ask the user to run it themselves."
)
SPACE_NEW = (
    "Blocked: `project-context space new` creates a company space (its .company marker and "
    "client cabinets), and only the user may create one. Ask the user to run it themselves."
)
HOOK = (
    "Blocked: `project-context hook` is the clients' own hook entry point; agents never run it. "
    "Ask the user if a hook needs to run again."
)
STORE_WRITE = (
    "Blocked: this shell command could write a project-context database (a project's "
    ".project-memory store, the registry or the state store). Only the project-context "
    "program writes them: records, receipts or bindings written by hand are forgeries. Read "
    'with `sqlite3 -readonly <db> "SELECT ..."` or use the project-context CLI.'
)
# Launchers that append arguments read from stdin, which the guard cannot see.
_STDIN_LAUNCHERS = frozenset({"xargs", "parallel"})
_CLI_MODULES = frozenset({"project_context", "project_context.cli"})


def check(payload: dict) -> str | None:
    if tool_guard.tool_name(payload) not in tool_guard.SHELL_TOOLS:
        return None
    cwd = payload.get("cwd")
    command = tool_guard.command_text(tool_guard.tool_input(payload))
    return check_command(command, cwd=cwd if isinstance(cwd, str) else None)


def check_command(command: str, depth: int = 0, cwd: str | None = None) -> str | None:
    if depth > 3:
        return None
    if _store_write(command, cwd):
        return STORE_WRITE
    for body in shell_words.substitutions(command):
        reason = check_command(body, depth + 1, cwd)
        if reason:
            return reason
    # Piped and heredoc code lies in other segments, so the whole visible text decides.
    mentions = "project_context" in command
    for segment in shell_words.segments(command):
        reason = _check_segment(segment, depth, mentions)
        if reason:
            return reason
    return None


def _disposable(path: str) -> bool:
    expanded = os.path.expanduser(path)
    if shell_words.is_scratch_path(os.path.abspath(expanded)):
        return True
    return os.path.basename(os.path.normpath(expanded)) in _DISPOSABLE


def _rm(args: list[str]) -> str | None:
    flags = [a for a in args if a.startswith("-") and a != "-"]
    paths = [a for a in args if not a.startswith("-")]
    recursive = any(
        flag == "--recursive" or (not flag.startswith("--") and {"r", "R"} & set(flag[1:]))
        for flag in flags
    )
    if not recursive or (paths and all(_disposable(path) for path in paths)):
        return None
    targets = " ".join(paths) or "<paths>"
    return (
        f"Blocked: `rm -r` permanently deletes {targets}. Move them so they can be recovered: "
        f"`mkdir -p _to_delete && mv {targets} _to_delete/` (the user empties _to_delete/ later)."
    )


def _skips_hooks(sub: str, rest: list[str]) -> bool:
    """--no-verify, or git commit's -n alone or inside a short-option cluster (-nm, -anm)."""
    if "--no-verify" in rest:
        return True
    if sub != "commit":
        return False
    skip_next = False
    for arg in rest:
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            break
        if arg.startswith("-") and not arg.startswith("--"):
            for position, char in enumerate(arg[1:], 1):
                if char == "n":
                    return True
                if char in _VALUE_FLAGS:
                    skip_next = position == len(arg) - 1
                    break
    return False


def _git(args: list[str]) -> str | None:
    _options, index = shell_words.git_global_options(args)
    if index >= len(args):
        return None
    sub, rest = args[index], args[index + 1 :]
    if sub in {"commit", "push"} and _skips_hooks(sub, rest):
        return REVEAL
    if sub == "reset" and "--hard" in rest:
        return STASH
    if sub == "clean" and any(
        a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a) for a in rest
    ):
        return (
            "Blocked: `git clean -f` deletes untracked files permanently. Move them instead: "
            "`mkdir -p _to_delete && mv <files> _to_delete/`."
        )
    if sub == "checkout" and ("--" in rest or "." in rest):
        return STASH
    if sub == "restore" and rest and not any(a in {"--staged", "-S"} for a in rest):
        return STASH
    if sub == "push" and any(
        a in {"--force", "-f", "--force-with-lease"} or a.startswith("--force-with-lease=")
        for a in rest
    ):
        return PUSH
    return None


def _reveals(command: str, args: list[str]) -> bool:
    if command == "printenv" or (command == "env" and not args):
        return True
    if command in _READERS and any(is_env_file(a) for a in args if not a.startswith("-")):
        return True
    if command == "security" and args[:1] in (
        ["find-generic-password"],
        ["find-internet-password"],
    ):
        return any(a in {"-w", "-g"} for a in args)
    if command == "op" and args[:1] == ["read"]:
        return True
    if command == "op" and args[:1] == ["run"] and "--no-masking" in args:
        return True
    return command == "dotenvx" and args[:1] in (["get"], ["decrypt"])


def _writes_env(command: str, args: list[str]) -> bool:
    operands = [a for a in args if not a.startswith("-")]
    if command == "tee":
        return any(is_env_file(a) for a in operands)
    if command in {"cp", "mv"}:
        return bool(operands) and is_env_file(operands[-1])
    if command in {"sed", "gsed"} and any(a.startswith("-i") or a == "--in-place" for a in args):
        return any(is_env_file(a) for a in operands)
    return False


def _runs_cli(word: str, previous: str) -> bool:
    """Whether word starts the project-context CLI (script, module or file)."""
    if os.path.basename(word) == "project-context" or word.endswith("project_context/cli.py"):
        return True
    if word.startswith("-m") and word[2:] in _CLI_MODULES:
        return True
    return previous == "-m" and word in _CLI_MODULES


def _forget_code(code: str) -> bool:
    """Python code (`python -c`) that names both project_context and forget.

    Deliberately blunt: aliases, getattr, cli.main([...]), runpy and comments or strings
    claiming dry_run all defeat a narrower check, so a code that merely mentions both is
    denied too (an accepted false positive; file-path arguments are not -c code).
    """
    return "project_context" in code and "forget" in code


# Quoted argument lists in -c code, e.g. cli.main(['doctor', 'p', '--any']).
_DASHED = re.compile(r"--[\w-]*")


def _any_space_word(word: str) -> bool:
    """A word argparse reads as --any-space: the flag or an unambiguous prefix (--a ...)."""
    name = word.split("=", 1)[0]
    return len(name) >= 3 and ANY_SPACE_FLAG.startswith(name)


def _any_space_code(code: str) -> bool:
    """Python code (`python -c`) that names project_context and the any-space override."""
    if "project_context" not in code:
        return False
    if "any_space" in code or "any-space" in code:
        return True
    return any(_any_space_word(match.group()) for match in _DASHED.finditer(code))


# A Python interpreter word (python, python3, python3.13; any directory).
_INTERPRETER = re.compile(r"python[\d.]*")
# Interpreter options whose value is the next word.
_PYTHON_VALUE_OPTIONS = frozenset({"-W", "-X", "-Q"})


def _python_script(word: str, state: dict[str, bool]) -> str | None:
    """One word of a pending interpreter invocation (state["interpreter"] is True).

    Ends the invocation at its script, module, code or a stdin redirect, and denies
    `-m project_context.<module>` other than the CLI (whose own rules then apply)."""
    if state["value"]:
        state["value"] = False
    elif state["module"]:
        state["module"] = state["interpreter"] = False
        return _module(word)
    elif word.startswith("-m") and word != "-":
        state["module"] = word == "-m"
        state["interpreter"] = state["module"]
        return None if state["module"] else _module(word[2:])
    elif word == "-" or word.startswith("<<"):
        state["stdin"], state["interpreter"] = True, False  # code from a pipe, heredoc or <<<
    elif word.startswith("<") or (
        word.startswith("-") and not word.startswith("--") and word.endswith("c")
    ):
        state["interpreter"] = False  # a script redirected from a file, or -c CODE
    elif word.startswith("-"):
        state["value"] = word in _PYTHON_VALUE_OPTIONS
    else:
        state["interpreter"] = False  # a script given by its path
    return None


def _module(name: str) -> str | None:
    if name.startswith("project_context") and name not in _CLI_MODULES:
        return PYTHON_API
    return None


def _project_context_cli(words: list[str], mentions: bool = False) -> str | None:
    """Deny what only the user may run through project-context, and the routes around its
    space walls: the deleting form of `forget` (its preview stays allowed), the cross-space
    override --any-space, the clients' hook entry point and inline Python naming
    project_context.

    One linear pass (a guard must stay linear in the word count). The CLI is found anywhere
    in the words, so launchers (uv run, uvx, timeout, python -m) are covered.
    - forget: after `forget` (once the CLI has been seen), any --y prefix argparse accepts as
      --yes and any expansion ($, backticks) that could produce one; arguments that
      xargs/parallel append from stdin; and `python -c` code naming project_context and forget.
    - --any-space: the flag or any prefix argparse accepts, anywhere after the CLI; an admin
      command (the only ones that accept it) with an expansion or stdin-appended arguments
      that could produce it; a stdin-launched CLI with no visible subcommand; and `python -c`
      code naming project_context and any_space / any-space / a --a prefix.
    - hook: the CLI's subcommand (after global options) is `hook`, or an expansion that could
      be it. Clients run hooks themselves; an agent never needs to (a forged payload could
      pin a session to another space).
    - space new: the word after the `space` subcommand is `new` or an expansion, or `space`
      is launched from stdin (creating a space is the user's call, like forget --yes).
    - Python API: `-c` code naming project_context; `-m project_context.<module>` other than
      the CLI; and an interpreter reading its code from stdin (`-`, no script, a heredoc or
      `<<<`) when the visible command text (`mentions`) names project_context.
    """
    cli = deleting = launcher = launched = python = admin = expansion = operand = False
    subcommand = registry_value = hidden = space = False
    run = {"interpreter": False, "value": False, "module": False, "stdin": False}
    previous = ""
    for word in words:
        if deleting and (word.startswith("--y") or "$" in word or "`" in word):
            return FORGET
        if cli and word in REWRITING_COMMANDS:
            if launched:
                return FORGET
            deleting = True
        if cli:
            if _any_space_word(word):
                return ANY_SPACE
            admin = admin or word in ADMIN_COMMANDS
            expansion = expansion or "$" in word or "`" in word
            operand = operand or not word.startswith("-")
            if space and not word.startswith(("-", "<", ">")):
                space = False  # the word after `space`: `new`, or an expansion that could be
                if word == "new" or "$" in word or "`" in word:
                    return SPACE_NEW
            if subcommand:
                if registry_value:
                    registry_value = False
                elif word == "--registry":
                    registry_value = True
                elif not word.startswith(("-", "<", ">")) and not _runs_cli(word, previous):
                    subcommand = False
                    if word == "hook":
                        return HOOK
                    hidden = "$" in word or "`" in word  # an expansion could be `hook`
                    space = word == "space"
        if not cli and _runs_cli(word, previous):
            cli, launched, subcommand = True, launcher, True
        short = previous.startswith("-") and not previous.startswith("--")
        if python and short and previous.endswith("c"):
            if _forget_code(word):
                return FORGET
            if _any_space_code(word):
                return ANY_SPACE
            if "project_context" in word:
                return PYTHON_API
        if run["interpreter"]:
            denied = _python_script(word, run)
            if denied:
                return denied
        name = os.path.basename(word)
        if _INTERPRETER.fullmatch(name):
            run.update(interpreter=True, value=False, module=False)
        launcher = launcher or name in _STDIN_LAUNCHERS
        python = python or name.startswith("python")
        previous = word
    if mentions and (run["stdin"] or run["interpreter"]):
        return PYTHON_API  # code read from stdin whose visible text names project_context
    if cli and ((admin and (expansion or launched)) or (launched and not operand)):
        return ANY_SPACE
    if space and launched:  # `space` with its subcommand appended from stdin
        return SPACE_NEW
    return HOOK if hidden else None


def _check_segment(segment: str, depth: int, mentions: bool = False) -> str | None:
    if any(is_env_file(target) for target in shell_words.redirect_targets(segment)):
        return ENV_WRITE
    words = shell_words.strip_prefixes(shell_words.words(segment))
    if not words:
        return None
    command, args = os.path.basename(words[0]), words[1:]
    # Deny-only: it never allows what the rules below would deny.
    user_only = _project_context_cli(words, mentions)
    if user_only:
        return user_only
    if command in shell_words.SHELLS:
        for script in shell_words.shell_scripts(args, command):
            reason = check_command(script, depth + 1)
            if reason:
                return reason
        return None
    if command == "eval":
        return check_command(" ".join(args), depth + 1)
    if command == "rm":
        return _rm(args)
    if command == "git":
        return _git(args)
    if _reveals(command, args):
        return REVEAL
    if _writes_env(command, args):
        return ENV_WRITE
    return None


# Shell writes to project-context databases (review finding M5). Records, receipts (reuse,
# design, visual) and bindings live in these files; only the project-context program writes
# them, so a hand-written row would be a forgery. Matched by path: a database file inside a
# `.project-memory` folder (or any database file once a `cd` or the payload cwd is inside one),
# the registry folder `.../project-context/registry.sqlite` and the state store
# `~/.project-context/*.sqlite`.
MEMORY_FOLDER = spaces.MEMORY_FOLDER
_DATABASE_NAME = re.compile(r"\.(?:sqlite3?|db)(?:-wal|-shm|-journal)?$|-journal$", re.IGNORECASE)
_GLOB_CHARS = frozenset("*?[")
# Text every protected path contains (the store folder, the state folder, the registry file).
_STORE_MARKS = (MEMORY_FOLDER, ".project-context", "registry.")
_PATH_TOKEN = re.compile(r"[^\s'\"`;|&<>(){}=,]+")
_SQLITE_PROGRAMS = frozenset({"sqlite3", "sqlite", "litecli", "sqlite-utils", "sqlite_utils"})
_CODE_RUNNERS = re.compile(r"(?:python[\d.]*|node|nodejs|perl|ruby|deno|bun|php|lua|tclsh)")
# sqlite3 options that take a value (the value is not the database or SQL).
_SQLITE_VALUE_OPTIONS = frozenset(
    {"-separator", "-newline", "-nullvalue", "-vfs", "-maxsize", "-mmap", "-cmd", "-init"}
)
# Dot commands that only read (anything else, such as .shell, .output or .import, is denied).
_READ_DOTS = frozenset(
    {
        ".schema",
        ".tables",
        ".indexes",
        ".indices",
        ".dump",
        ".fullschema",
        ".headers",
        ".mode",
        ".help",
        ".databases",
        ".show",
        ".width",
        ".dbinfo",
    }
)
_READ_STATEMENTS = frozenset({"select", "explain", "with", "values"})
# SQL that writes a file other than the (read-only) main database, denied even with -readonly.
_FILE_SQL = re.compile(r"\b(?:vacuum|writefile|load_extension|edit|attach)\b", re.IGNORECASE)
# An SQLite URI inside one shell word: only `file:<store>?mode=ro` opens a store read-only.
_FILE_URI = re.compile(r"file:[^\s'\"`;|<>(){},]+")
_WRITE_SQL = re.compile(
    r"\b(?:insert|update|delete|replace|create|drop|alter|attach|detach|vacuum|reindex|"
    r"pragma|begin|commit|savepoint|release|analyze|writefile|load_extension|edit)\b",
    re.IGNORECASE,
)


def _store_file(token: str, inside_memory: bool) -> bool:
    """Whether a path token names a project-context database (globs count: fail closed)."""
    if token.startswith("file:"):  # an SQLite URI: its query (?mode=ro) is not the name
        token = re.sub(r"^file:(?://)?", "", token).split("?", 1)[0]
    parts = os.path.expanduser(token).split("/")
    name = parts[-1]
    if not name or not (_DATABASE_NAME.search(name) or _GLOB_CHARS & set(name)):
        return False
    folders = parts[:-1]
    if MEMORY_FOLDER in folders or ".project-context" in folders:
        return True
    if folders[-1:] == ["project-context"] and name.startswith("registry."):
        return True
    return inside_memory and not token.startswith("/")


def _sqlite_reads_only(args: list[str]) -> bool:
    """sqlite3 arguments that can only read: visible SELECT-only SQL and read-only dot commands.

    `-readonly` makes only the main connection read-only (review 9, I4): it relaxes the SQL
    check (any statement but those that write other files, such as VACUUM INTO), never the
    dot-command allowlist; stdin, `-init` and redirects stay denied either way.
    """
    sql: list[str] = []
    database = readonly = False
    option = ""
    for arg in args:
        if option:
            if option == "-init":
                return False  # SQL read from a file the guard cannot see
            if option == "-cmd":
                sql.append(arg)
            option = ""
        elif arg.startswith(("<", ">")):
            return False  # SQL from a redirected file, or output to one
        elif arg.startswith("-"):
            readonly = readonly or arg in {"-readonly", "--readonly"}
            option = arg if arg in _SQLITE_VALUE_OPTIONS else ""
        elif not database:
            database = True
        else:
            sql.append(arg)
    return bool(sql) and all(_read_only_sql(text, readonly) for text in sql)


def _read_only_sql(text: str, readonly: bool = False) -> bool:
    # A dot command ends at a line break, so each line is looked at on its own as well.
    for statement in re.split(r"[;\n]", text):
        words = statement.split()
        if not words:
            continue
        first = words[0].lower()
        if first.startswith("."):
            if first not in _READ_DOTS:
                return False
        elif readonly:
            if _FILE_SQL.search(statement):
                return False
        elif first not in _READ_STATEMENTS or _WRITE_SQL.search(statement):
            return False
    return True


def _read_only_uri(uri: str, inside_memory: bool) -> bool:
    """A `file:` URI naming a project-context database that it opens read-only (mode=ro)."""
    path, _, query = uri.partition("?")
    modes = urllib.parse.parse_qs(query).get("mode", [])
    return bool(modes) and set(modes) == {"ro"} and _store_file(path, inside_memory)


def _named_stores(words: list[str], inside_memory: bool) -> tuple[bool, bool]:
    """(a store is named at all, a store is named other than by a read-only URI)."""
    named = writable = False
    for word in words:
        if any(_store_file(token, inside_memory) for token in _PATH_TOKEN.findall(word)):
            named = True
            rest = word
            for uri in _FILE_URI.findall(word):
                if _read_only_uri(uri, inside_memory):
                    rest = rest.replace(uri, " ")
            writable = writable or any(
                _store_file(token, inside_memory) for token in _PATH_TOKEN.findall(rest)
            )
    return named, writable


def _store_write(command: str, cwd: str | None) -> bool:
    """Whether a shell command may write a project-context database (STORE_WRITE).

    Denied: any writer whose target is such a file (shell_writes.targets: redirects, cp, mv,
    tee, dd, rm, sed -i ...); sqlite3 (and similar) naming one unless every statement it is
    given is a visible read (SELECT, EXPLAIN, WITH; any statement but a file-writing one under
    `-readonly`) and every dot command is on the read-only allowlist (no SQL means stdin,
    which is denied); and an interpreter (python, node, perl ...) in the same pipeline as a
    store named other than by a read-only URI (`file:<store>?mode=ro`). Readers such as cat,
    ls or a cp from the store stay allowed, and so does the project-context program.
    """
    from . import shell_writes

    inside = cwd is not None and MEMORY_FOLDER in cwd.split("/")
    if not inside and not any(mark in command for mark in _STORE_MARKS):
        return False  # cheap first look: no store, registry or state path is named
    # An interpreter counts only with a store named in the same pipeline (review 9, M1); a
    # heredoc's body spans lines, so a command holding one stays a single group.
    groups = [command] if "<<" in command else shell_words.segments(command, split_pipes=False)
    for group in groups:
        named = runner = False
        for segment in shell_words.segments(group):
            words = shell_words.strip_prefixes(shell_words.words(segment))
            if len(words) > 1 and words[0] == "cd":
                inside = inside or MEMORY_FOLDER in os.path.expanduser(words[1]).split("/")
                continue
            if any(_store_file(target, inside) for target in shell_writes.targets(segment, cwd)):
                return True
            found, writable = _named_stores(words, inside)
            named = named or writable
            runner = runner or any(_CODE_RUNNERS.fullmatch(os.path.basename(w)) for w in words)
            sqlite = bool(words) and os.path.basename(words[0]) in _SQLITE_PROGRAMS
            if found and sqlite and not _sqlite_reads_only(words[1:]):
                return True
        if named and runner:
            return True
    return False
