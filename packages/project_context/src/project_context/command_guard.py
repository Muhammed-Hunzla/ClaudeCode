"""Deny destructive, secret-revealing and .env-writing shell commands, suggesting safe alternatives."""

import os
import re

from . import shell_words, tool_guard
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
FORGET = (
    "Blocked: `project-context forget --yes` permanently deletes project memory, and only the "
    "user may forget. Show the preview (the same command without --yes) and ask the user to "
    "run it themselves."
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
# Launchers that append arguments read from stdin, which the guard cannot see.
_STDIN_LAUNCHERS = frozenset({"xargs", "parallel"})
_CLI_MODULES = frozenset({"project_context", "project_context.cli"})


def check(payload: dict) -> str | None:
    if tool_guard.tool_name(payload) not in tool_guard.SHELL_TOOLS:
        return None
    return check_command(tool_guard.command_text(tool_guard.tool_input(payload)))


def check_command(command: str, depth: int = 0) -> str | None:
    if depth > 3:
        return None
    for body in shell_words.substitutions(command):
        reason = check_command(body, depth + 1)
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
        if cli and word == "forget":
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
