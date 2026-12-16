"""Space walls (spec §4.3): deny tool calls that reach another space's files.

A company session may use only its own folder, scratch folders and toolchain read paths; a
personal session may not touch any company folder. This runs inside tool_guard.check, which
denies the call if anything here raises (fail closed).
"""

import fnmatch
import glob
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import command_guard, secret_guard, shell_words, space_layout, spaces, tool_guard
from .spaces import Space

# Argument names that carry paths in Claude Code, Codex and MCP file tools. Their values may be
# strings, file:// URIs, or lists and objects holding those.
PATH_KEYS = (
    *("file_path", "notebook_path", "path", "paths", "source", "destination", "directory"),
    *("filePath", "file", "uri", "dir_path", "repo_path", "src", "dst"),
)
# Folder arguments that are also where the call runs (Codex workdir; some tools send cwd).
_BASE_KEYS = ("cwd", "workdir")
# Tools whose arguments the wall knows: only their path keys hold paths.
_KNOWN_TOOLS = frozenset(
    {"read", "write", "edit", "multiedit", "notebookedit", "grep", "glob", "ls", "apply_patch"}
)
# Tools that only carry text (plans, prompts, queries): none of their strings is a path.
_TEXT_TOOLS = frozenset(
    {"todowrite", "slashcommand", "skill", "task", "agent", "askuserquestion", "exitplanmode"}
    | {"websearch"}
)
# Recursive copies and searches that follow symlinks; every link inside their folder
# arguments is reported. More entries than this cannot be checked.
_LINK_WALK_LIMIT = 20000
_GLOB = re.compile(r"[*?\[{]")
_REDIRECT_PREFIX = re.compile(r"^(?:\d*|&)[<>]{1,2}&?")
# A whole redirect word: the operator alone (its target is the next word) or with its target.
_REDIRECT_WORD = re.compile(r"^(?:\d*|&)(?:<<<|<<-?|<>|>>|>\||[<>]&?)(.*)$", re.DOTALL)
_CLOBBER = re.compile(r">\|\s*([^\s;&|<>()]+)")
_FLAG_PREFIX = re.compile(r"^-{1,2}[A-Za-z]+(?=[/~.@])")
_FILE_URL = re.compile(r"^file:(?://[^/]*)?(/.*)$", re.IGNORECASE | re.DOTALL)
_PERCENT = re.compile(r"%[0-9A-Fa-f]{2}")
_CODE_CHARS = frozenset("()\"'`;<>|&$=")
_CODE_SPLIT = re.compile(r"[\s()\"'`;<>|&$=,{}\[\]]+")  # code characters, commas, brackets
# Absolute, ~/ and ./ ../ paths inside code-like words, e.g. python -c 'open("/abs/f")'.
_EMBEDDED = re.compile(r"(?<![\w.~/:$-])((?:~|\.{1,2})?/[^\s'\"`(),;:=<>|&*?\[\]{}]+)")
_MAX_DEPTH = 3
_GLOB_LIMIT = 1000  # more matches than this (at any folder level) cannot be checked
_MAX_BASES = 64  # folders a chain of cd commands may have reached
# Longer calls are denied unchecked while walls exist: parsing them could outlast the hook.
MAX_COMMAND = 64 * 1024  # characters of a shell command
MAX_STRING = 1024 * 1024  # characters of any one tool-input string
_EXPANSION = "shell expansion: $VAR, $(...), backticks, braces or similar"
# Builtins that evaluate stored text as code or arithmetic. After a='b[$(cmd)]', `let a` and
# `read 'x[a]' <<< 1` run cmd, and no character check can see that. Their mere use is
# unparseable. zsh global aliases (alias -g) can rewrite any word and cannot be detected here.
# Likewise, aliases and functions already defined in the user's shell can rewrite commands.
_EVALUATES = frozenset(
    {
        *("eval", "let", "declare", "typeset", "local", "readonly", "integer", "float"),
        *("read", "unset", "mapfile", "readarray", "source", ".", "getopts", "[[", "(("),
        *("alias", "trap", "builtin", "fc", "bind", "complete", "compgen"),
        *("repeat", "sched", "vared", "emulate", "zstyle"),
    }
)
# Option checks for builtins that are harmless without them: name -> unsafe argument.
_EVALUATES_WITH = {
    "export": re.compile(r"^-|\["),  # export -i, export 'x[a]=1'
    "printf": re.compile(r"^-[A-Za-z]*v"),  # printf -v 'x[a]'
    "print": re.compile(r"^-[A-Za-z]*v"),  # zsh print -v
    "wait": re.compile(r"^-[A-Za-z]*p"),  # wait -p 'x[a]'
    "test": re.compile(r"\["),  # test -v 'x[a]'
    "[": re.compile(r"\[.*\]"),
}
# Programs that run a string argument through a shell.
_STRING_RUNNERS = frozenset({"watch", "su", "runuser", "script", "flock", "entr"})
# Programs that build command lines from stdin or a file: their arguments cannot be known.
_STDIN_RUNNERS = frozenset({"xargs", "parallel"})
# Commands that only name a shell (which bash), rather than run it.
_NAMES_ONLY = frozenset({"which", "type", "whereis", "whatis", "man", "echo", "printf", "chsh"})
_AWKS = frozenset({"awk", "gawk", "mawk", "nawk"})
_AWK_SYSTEM = re.compile(r"system\s*\(")
# Environment variables whose value a program runs as a command or script (git, pagers,
# editors, shells), or that inject git config.
_COMMAND_VARIABLES = frozenset(
    {
        *("GIT_EXTERNAL_DIFF", "GIT_PAGER", "GIT_EDITOR", "GIT_SSH_COMMAND", "GIT_SSH"),
        *("GIT_ASKPASS", "PAGER", "EDITOR", "GIT_SEQUENCE_EDITOR", "VISUAL"),
        *("GIT_PROXY_COMMAND", "BASH_ENV", "ENV", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"),
        # Point git at other config, programs or repositories (whose config may run code).
        *("GIT_EXEC_PATH", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"),
        *("GIT_CONFIG_NOSYSTEM", "GIT_DIR", "GIT_WORK_TREE", "GIT_TEMPLATE_DIR"),
        *("HOME", "XDG_CONFIG_HOME"),
    }
)
# Commands that do not write the paths they name. git is included: what git itself writes
# into .git is governed by the config allow-list (git -c / git config checks above).
_READERS = frozenset(
    {
        *("cat", "less", "more", "head", "tail", "ls", "grep", "rg", "wc", "diff", "file"),
        *("stat", "cd", "pushd", "chdir", "git"),
    }
)
# Writing into .git (config, config.worktree, hooks/, info/attributes, info/exclude, or the
# folder itself as a copy destination), .gitattributes or .gitmodules lets a later git command
# run code past the config allow-list. Case-insensitive: APFS folds case. A core.hooksPath
# that already points elsewhere is the accepted write-then-run class and is not covered here.
_GIT_CODE_FILE = re.compile(
    r"(?:^|/)\.git(?:/|$)|(?:^|/)\.git(?:attributes|modules)$", re.IGNORECASE
)
_GIT_CODE_WRITE = "it writes into .git, .gitattributes or .gitmodules, which git may run as code"
# Tool-name words that mark a tool (MCP or otherwise) as writing the paths it names.
_WRITE_WORDS = ("write", "move", "copy", "create", "edit", "rename")
_COMMAND_VARIABLE_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
# Allow-list (user decision 2026-12-09): git config keys that never run a command. Setting any
# other key (filters, drivers, include.path, aliases, programs...) is "can't tell".
_GIT_SAFE_KEYS = frozenset(
    {
        *("user.name", "user.email", "core.autocrlf", "core.filemode", "core.ignorecase"),
        *("init.defaultbranch", "pull.rebase", "push.default", "format.pretty"),
    }
)
_GIT_SAFE_SECTIONS = ("color.", "advice.", "log.")
# git config options that only read or remove values, and options that take the next word.
_GIT_CONFIG_READS = frozenset(
    {
        *("--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color"),
        *("--get-colorbool", "-l", "--list", "--unset", "--unset-all", "--remove-section"),
        *("get", "list", "unset", "remove-section"),
    }
)
_GIT_CONFIG_VALUE_OPTIONS = frozenset(
    {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"}
)
_CHANGES_DIR = frozenset({"cd", "pushd", "chdir"})
# Programs that write every path they are given.
_EVERY_ARGUMENT_WRITERS = frozenset(
    {"tee", "touch", "mkdir", "rm", "rmdir", "chmod", "chown", "chgrp", "truncate", "unlink"}
    | {"shred", "rename"}  # rename: perl and util-linux forms both rename their file operands
)
# HOME_READ entries that are toolchain caches: an unknown program writing there is treated as
# reading them. The other HOME_READ entries (git config, ~/.local/bin, shared skills) and the
# shared client configuration count as writes for any program.
_TOOLCHAIN_CACHES = frozenset({".cache", ".npm", ".cargo", ".rustup", ".pyenv", ".local/share/uv"})
# Plain file utilities whose destination table is complete: their other arguments are reads.
_COMPLETE_WRITERS = frozenset(
    {"cp", "gcp", "mv", "install", "ln", "tee", "touch", "mkdir", "rmdir", "rm", "chmod"}
    | {"chown", "chgrp", "truncate", "dd", "unlink", "shred"}
)
# Interpreters whose first operand is the script they run (python3.12, node, ruby, perl).
_INTERPRETER = re.compile(r"python[0-9.]*|node|ruby|perl")
# Options that give code inline (python -c/-m, node -e/-p, ruby -e, perl -e/-E): no script.
_INLINE_CODE_OPTIONS = frozenset("cmepE")
# Options that take the next word as their value (python -W/-X, node -r/--require).
_INTERPRETER_VALUE_OPTIONS = frozenset({"-W", "-X", "-r", "--require", "-I"})
# Shell assignments, including the append form X+=value (shell_words.ASSIGNMENT has no +=).
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
# Options of any program that read the paths to act on from a file.
_PATH_LIST_OPTIONS = ("--files0-from", "--files-from", "--pathspec-from-file")
_HERE_STRING = re.compile(r"^\d*<<<(.*)$", re.DOTALL)
# script's options that take the next word as their value (util-linux long forms).
_SCRIPT_LONG_VALUES = frozenset(
    {"--command", "--echo", "--logging-format", "--log-out", "--log-in", "--log-io"}
    | {"--log-timing", "--output-limit"}
)
# zsh `***/` recurses through symlinked folders.
_FOLLOWING_GLOB = re.compile(r"\*\*\*/")
# Variables that choose the CLI's space: CLAUDE_PROJECT_DIR (retrieval.current_space reads it
# before the folder) and the work root that decides which folders are spaces at all.
_SPACE_VARIABLES = ("CLAUDE_PROJECT_DIR", "PROJECT_CONTEXT_WORK_ROOT")
_SPACE_VARIABLE_ASSIGNMENT = re.compile(
    r"^(?:" + "|".join(_SPACE_VARIABLES) + r")(?:\[[^\]]*\])?\+?="
)
# Commands whose bare-name argument sets, exports or unsets a variable.
_SETS_VARIABLES = frozenset({"export", "unset", "env", "declare", "typeset", "readonly", "local"})
# Words after which a bare name is assigned: env -u NAME, and for/select loop variables.
_NAMES_ASSIGNED_AFTER = ("-u", "--unset", "for", "select")
# Launcher options whose value is the folder the program runs in (uv run --directory, env -C,
# fd --base-directory, npm --prefix); the folder is checked like the CLI's own.
_CHDIR_OPTIONS = (
    *("--directory", "--chdir", "--cwd", "--base-directory", "--working-directory"),
    "--prefix",
)
# find options that run the program in each found file's folder: not knowable in advance.
_PER_FILE_FOLDER = frozenset({"-execdir", "-okdir"})
# A mention of the CLI that some program could run from a string (sqlite3 `.shell`, ed `!`,
# expect `spawn`, tmux, perl/python/node system()): the program name as a whole token, or the
# Python module forms. Paths such as packages/project_context and ~/.project-context are not.
_CLI_MENTION = re.compile(
    r"(?<![\w./~-])project-context(?![\w/.-])"
    r"|-m\s*project_context\b"
    r"|\bproject_context(?:\.cli\b|/cli\.py)"
)


def _sets_space_variable(raw: list[str]) -> bool:
    """A segment that sets, exports or unsets CLAUDE_PROJECT_DIR or PROJECT_CONTEXT_WORK_ROOT
    (assignment, array element, export, env, env -u / --unset, a for/select loop variable):
    the CLI would take its space from text the wall cannot pin."""
    names = {os.path.basename(word) for word in raw}
    previous = ""
    for word in raw:
        if _SPACE_VARIABLE_ASSIGNMENT.match(word):
            return True
        if word.startswith("-") and word.endswith(_SPACE_VARIABLES):  # --unset=X, -uX
            return True
        if word in _SPACE_VARIABLES and (
            names & _SETS_VARIABLES or previous in _NAMES_ASSIGNED_AFTER
        ):
            return True
        previous = word
    return False


def _exports_all(raw: list[str]) -> bool:
    """`set -a`, `set -o allexport` or zsh `setopt allexport` (any spelling): every later
    assignment, by any means, is exported to the CLI."""
    for index, word in enumerate(raw):
        rest = raw[index + 1 :]
        if word == "set":
            for position, arg in enumerate(rest):
                if arg.startswith("-") and not arg.startswith("--") and "a" in arg[1:]:
                    return True
                following = rest[position + 1] if position + 1 < len(rest) else ""
                if arg == "-o" and following.lower().replace("_", "") == "allexport":
                    return True
        if word == "setopt" and any(a.lower().replace("_", "") == "allexport" for a in rest):
            return True
    return False


def _is_cli(word: str, previous: str, scan: "_Scan") -> bool:
    """command_guard's CLI test, plus a copy or link of the CLI made earlier in this command
    and an existing link to it named by path (`./pc`)."""
    if command_guard._runs_cli(word, previous):
        return True
    if not word or word.startswith("-"):
        return False
    if os.path.basename(word) in {os.path.basename(alias) for alias in scan.cli_aliases}:
        return True
    if "/" not in word:
        return False
    for form in _resolve(word, scan.bases):
        if form in scan.cli_aliases:
            return True
        existing = os.path.isabs(form) and os.path.lexists(form)
        if existing and command_guard._runs_cli(os.path.realpath(form), ""):
            return True
    return False


def _cli_launch(raw: list[str], scan: "_Scan") -> tuple[bool, list[str], str | None]:
    """(runs the project-context CLI, folders a launcher before it moves it to, why its folder
    cannot be known). find -execdir/-okdir runs it in each found file's folder."""
    previous = ""
    folders: list[str] = []
    pending = False
    why: str | None = None
    tmux = any(os.path.basename(word) == "tmux" for word in raw)
    for word in raw:
        if pending:
            folders.append(word)
            pending = False
            previous = word
            continue
        if _is_cli(word, previous, scan):
            return True, folders, why
        name, equals, value = word.partition("=")
        short = not word.startswith("--")
        if word in _PER_FILE_FOLDER:
            why = "find -execdir/-okdir runs the project-context CLI in each found file's folder"
        elif name in _CHDIR_OPTIONS:
            if equals:
                folders.append(value)
            else:
                pending = True
        elif word == "-C" or (tmux and word == "-c"):
            pending = True
        elif short and (word.startswith("-C") or (tmux and word.startswith("-c"))):
            folders.append(word[2:])
        previous = word
    return False, [], None


def _mentions_cli(raw: list[str], scripts: set[str], scan: "_Scan") -> bool:
    """One rule for the CLI hidden in text (round 4): any word before the CLI's own
    invocation, other than a nested shell script (parsed on its own), that mentions the CLI
    (_CLI_MENTION) is "can't tell", whatever program receives it. Text given to echo/printf
    and the plain readers (cat, grep, rg, git commit -m, git log ...) runs nothing; the CLI's
    own arguments are its data (its folder is checked instead)."""
    names = {os.path.basename(words[0]) for words in _commands(raw)}
    if names & (_NAMES_ONLY | _READERS):
        return False
    previous = ""
    for word in raw:
        if _is_cli(word, previous, scan):
            return False
        if word not in scripts and _CLI_MENTION.search(word):
            return True
        previous = word
    return False


@dataclass
class Targets:
    paths: list[str] = field(default_factory=list)
    base: str | None = None  # absolute folder that relative paths are joined to
    unparseable: str | None = None  # why a shell command's paths cannot be known
    # Paths a shell command may write: redirect targets, every argument path of a command that
    # is not a plain reader, and apply_patch headers run through a shell. Also in paths.
    writes: list[str] = field(default_factory=list)
    # Argument paths of programs the wall does not know: writes only under shared config.
    maybe_writes: list[str] = field(default_factory=list)
    # Folders the project-context CLI may run in: it picks its space from its folder (or
    # CLAUDE_PROJECT_DIR), so each must lie in the session's own space; no scratch exemption.
    cli_bases: list[str | None] = field(default_factory=list)


@dataclass
class _Scan:
    found: Targets
    bases: list[str | None]  # every folder a relative shell word may start from
    moved: bool = False  # a cd ran, so bare words may name folders outside the base
    # Destinations of a copy or link of the CLI made earlier in the command (`ln -s ... pc`).
    cli_aliases: set[str] = field(default_factory=set)

    def flag(self, why: str) -> None:
        self.found.unparseable = self.found.unparseable or why


def _cwd(payload: dict[str, Any]) -> str | None:
    cwd = payload.get("cwd") or payload.get("working_directory")
    if not isinstance(cwd, str) or not cwd:
        return None
    expanded = os.path.expanduser(cwd)
    return expanded if os.path.isabs(expanded) else None


def _resolve(path: str, bases: list[str | None]) -> list[str]:
    """~ expanded; a relative path joined to each base (kept relative when there is none)."""
    expanded = os.path.expanduser(path)
    if os.path.isabs(expanded):
        return [expanded]
    return [os.path.join(base, expanded) if base else expanded for base in bases]


def _expand(pattern: str) -> list[str] | None:
    """Matches of an absolute glob, cut before its first ** (the recursion roots). None: too many."""
    parts = pattern.split("/")
    for index, part in enumerate(parts):
        if "**" in part:
            parts = parts[:index]
            break
    current = ["/"]
    for part in parts:
        if not part:
            continue
        if glob.has_magic(part):
            # bash 3.2 also matches `.` and `..` when the pattern starts with a dot (.?, .*).
            dots = [d for d in (".", "..") if part[0] in ".[" and fnmatch.fnmatchcase(d, part)]
            current = [
                os.path.join(folder, name)
                for folder in current
                if os.path.isdir(folder)
                for name in [*glob.glob(part, root_dir=folder, include_hidden=True), *dots]
            ]
            if len(current) > _GLOB_LIMIT:
                return None
        else:
            current = [os.path.join(folder, part) for folder in current]
    return current


def _add(scan: _Scan, path: str, bases: list[str | None] | None = None) -> list[str]:
    """Record path (and any glob matches); returns its resolved forms."""
    forms = _resolve(path, scan.bases if bases is None else bases)
    scan.found.paths.extend(forms)
    if glob.has_magic(path):
        for form in forms:
            if not os.path.isabs(form):
                continue
            matches = _expand(form)
            if matches is None:
                scan.flag("a glob matches too many paths")
            else:
                scan.found.paths.extend(matches)
                if "**" in form:  # a recursive shell glob lists the links below its roots
                    _walk_folders(scan, [match for match in matches if os.path.isdir(match)])
    return forms


def _glob_base(pattern: str) -> str:
    match = _GLOB.search(pattern)
    prefix = pattern[: match.start()] if match else pattern
    if "/" not in prefix:
        return ""
    return prefix.rsplit("/", 1)[0] or "/"


def _decoded(path: str) -> list[str]:
    """path, plus its percent-decoded form when it has %XX (URL readers decode it)."""
    if _PERCENT.search(path) is None:
        return [path]
    return [path, urllib.parse.unquote(path)]


def _file_url(text: str) -> list[str] | None:
    """Local path forms of a file: URL (any case; file:/x, file:///x, file://host/x), else None.

    Readers stop at a ?query or #fragment, so the cut path is reported as well as the whole.
    """
    match = _FILE_URL.match(text)
    if match is None:
        return None
    path = match.group(1)
    cut = re.split(r"[?#]", path, maxsplit=1)[0]
    return list(dict.fromkeys([*_decoded(cut), *_decoded(path)]))


def _word_paths(word: str) -> list[str]:
    word = _REDIRECT_PREFIX.sub("", word)
    if word.startswith("-") and "=" in word:
        word = word.split("=", 1)[1]
    elif shell_words.ASSIGNMENT.match(word):  # FOO=/x, dd if=../x, PATH=/x:../bin, f=@x
        value = word.split("=", 1)[1]
        if "://" in value or _FILE_URL.match(value):
            return _word_paths(value)
        return [path for part in value.split(":") for path in _word_paths(part)]
    word = _FLAG_PREFIX.sub("", word).lstrip("@")  # curl -d @file, -d@file
    if not word:
        return []
    url = _file_url(word)
    if url is not None:
        return url
    if "://" in word:
        return []
    if any(char.isspace() for char in word):
        # One path ("my dir/x"), or code and command text ('.read x sub/../y'): scan the
        # embedded paths and every token, and keep the whole word too when it is plain.
        # A plain absolute path whose folder exists ('/Work/Acme Corp/web') is one path:
        # its pieces ('/Work/Acme') are not paths the command names.
        if not _CODE_CHARS & set(word) and _existing_spaced_path(word):
            return _plain_path(word)
        tokens = [path for token in word.split() for path in _word_paths(token)]
        whole = [] if _CODE_CHARS & set(word) else _plain_path(word)
        return [*_EMBEDDED.findall(word), *tokens, *whole]
    if _CODE_CHARS & set(word):
        # Code such as open("sub/../x") or f(a,b/c): every token with a / may be a path.
        tokens = [token for token in _CODE_SPLIT.split(word) if "/" in token]
        return [*_EMBEDDED.findall(word), *(p for token in tokens for p in _word_paths(token))]
    if ":" in word:  # src:dst pairs such as docker -v ~/x:/data, scp host:/x
        return [path for part in word.split(":") for path in _word_paths(part)]
    return _plain_path(word)


def _existing_spaced_path(word: str) -> bool:
    """word is an absolute (or ~) path with no line breaks whose parent folder exists."""
    if "\n" in word or "\r" in word:
        return False
    expanded = os.path.expanduser(word)
    return os.path.isabs(expanded) and os.path.isdir(os.path.dirname(expanded.rstrip("/")))


def _plain_path(word: str) -> list[str]:
    word = word.split("{", 1)[0]  # brace expansion: keep the literal folder part
    # A bare glob starting with a dot (.* or .?) also matches `.` and `..` in bash 3.2.
    dot_glob = word.startswith((".", "[")) and glob.has_magic(word)  # .*, .?, [.]*
    git_file = word.lower().startswith(".git")  # .git, .gitattributes, .gitmodules, any case
    if dot_glob or git_file or word in {".", ".."} or word.startswith(("/", "~")) or "/" in word:
        return _decoded(word)
    return []


def _without_redirects(words: list[str]) -> list[str]:
    """Words minus redirections; an operator on its own also takes the next word."""
    kept: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        match = _REDIRECT_WORD.match(word)
        if match is None:
            kept.append(word)
        elif not match.group(1):
            skip = True
    return kept


def _outside_quotes(text: str) -> str:
    """text with every quoted span (quotes included) replaced by a space."""
    kept: list[str] = []
    quote = ""
    escaped = False
    for char in text:
        if escaped:
            escaped = False
            if not quote:
                kept.append(char)
            continue
        if char == "\\" and quote != "'":
            escaped = True
            if not quote:
                kept.append(char)
            continue
        if quote:
            if char == quote:
                quote = ""
                kept.append(" ")
            continue
        if char in "'\"":
            quote = char
            continue
        kept.append(char)
    return "".join(kept)


def _env_split_strings(raw: list[str]) -> list[str]:
    """Strings that `env -S STRING` (also -iS, -SSTRING, --split-string[=]STRING) runs."""
    found: list[str] = []
    for index, word in enumerate(raw):
        if os.path.basename(word) != "env":
            continue
        rest = raw[index + 1 :]
        position = 0
        while position < len(rest):
            arg = rest[position]
            following = rest[position + 1] if position + 1 < len(rest) else None
            position += 1
            if shell_words.ASSIGNMENT.match(arg):
                continue
            if not arg.startswith("-") or arg == "--":
                break
            if arg.startswith("--"):
                name, equals, value = arg.partition("=")
                if name == "--split-string":
                    found.extend([value] if equals else [following] if following else [])
                    position += 0 if equals else 1
                elif name in ("--unset", "--chdir") and not equals:
                    position += 1
            elif "S" in arg:
                after = arg[arg.index("S") + 1 :]
                found.extend([after] if after else [following] if following else [])
                position += 0 if after else 1
            elif arg[-1] in "uCPL":  # -u NAME, -C DIR, -P PATH, BSD -L USER take a word
                position += 1
    return found


def _git_unsafe_setting(key: str, value: str) -> bool:
    """Setting key=value could make git run a command: not allow-listed, or a `!` value."""
    key = key.lower()
    safe = key in _GIT_SAFE_KEYS or key.startswith(_GIT_SAFE_SECTIONS)
    return not safe or value.lstrip().startswith("!")


def _git_config_sets_unsafe(args: list[str]) -> bool:
    """`git config ...` (old and new syntax) that sets or renames a key outside the allow-list."""
    positional: list[str] = []
    reads = writes = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        name, equals, _value = arg.partition("=")
        if arg in ("--rename-section", "-e", "--edit"):  # edit: any key may be written
            return True
        if arg in _GIT_CONFIG_READS and (arg.startswith("-") or not positional):
            reads = True
        elif arg in ("--add", "--replace-all"):
            writes = True
        elif name in _GIT_CONFIG_VALUE_OPTIONS and not equals:
            index += 1
        elif not arg.startswith("-"):
            positional.append(arg)
    if positional[:1] in (["rename-section"], ["edit"]):
        return True
    if positional[:1] == ["set"]:
        positional, writes = positional[1:], True
    if reads or not (writes or len(positional) >= 2):
        return False  # reads, removals and `git config KEY` (a read)
    key = positional[0] if positional else ""
    return _git_unsafe_setting(key, positional[1] if len(positional) > 1 else "")


def _git_runs_config(args: list[str]) -> bool:
    """git -c KEY=VALUE, --config-env, --exec-path=DIR or `git config` setting an unsafe key."""
    options, index = shell_words.git_global_options(args)
    for option, value in options:
        if option.startswith(("--config-env", "--exec-path=")):
            return True
        if option == "-c" or (option.startswith("-c") and not option.startswith("--")):
            setting = option[2:] if len(option) > 2 else value or ""
            key, _, assigned = setting.partition("=")
            if _git_unsafe_setting(key, assigned):
                return True
    # The subcommand: a -c after it is its own option (git grep -c, git commit -c REV).
    return args[index : index + 1] == ["config"] and _git_config_sets_unsafe(args[index + 1 :])


def _awk_runs_commands(args: list[str]) -> bool:
    """An awk program that can run commands (system(), | pipes) or comes from a file (-f)."""
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg in ("-F", "-v"):
            skip = True
            continue
        if arg.startswith(("-F", "-v")):
            continue
        if arg.startswith("-f") or _AWK_SYSTEM.search(arg) or "|" in arg:
            return True
    return False


def _bare(word: str) -> str | None:
    """A plain relative word that names a path once a cd has moved the base."""
    word = _REDIRECT_PREFIX.sub("", word).rstrip(")")
    if word.startswith("-") and "=" in word:  # --directory=Beta
        word = word.split("=", 1)[1]
    if not word or word.startswith("-") or "://" in word or _CODE_CHARS & set(word):
        return None
    return word


def _strip(words: list[str]) -> list[str]:
    """Command words without prefixes, and without options left by `command -p` or `time -p`."""
    while True:
        stripped = shell_words.strip_prefixes(words)
        while stripped and stripped[0].startswith("-"):
            stripped = stripped[1:]
        if stripped == words:
            return words
        words = stripped


def _commands(raw: list[str]) -> list[list[str]]:
    """A segment's command words; a case pattern `a)` hides the real command after it."""
    words = _strip(raw)
    found = [words] if words else []
    for index, word in enumerate(words[:-1]):
        if word.endswith(")") and not word.startswith("("):
            rest = _strip(words[index + 1 :])
            if rest:
                found.append(rest)
    return found


def _evaluates(name: str, args: list[str]) -> str | None:
    unsafe = _EVALUATES_WITH.get(name)
    if name in _EVALUATES or (unsafe is not None and any(unsafe.search(arg) for arg in args)):
        return name + " evaluates text as code or arithmetic"
    return None


def _move(scan: _Scan, folders: list[str]) -> None:
    """Later relative words may start from any folder a cd could have reached."""
    scan.moved = True
    bases = list(dict.fromkeys([*scan.bases, *folders]))
    if len(bases) > _MAX_BASES:
        scan.flag("too many cd commands to follow")
        return
    scan.bases[:] = bases


def _change_dir(scan: _Scan, name: str, args: list[str]) -> None:
    """Record a cd target and add it to the folders later relative words may start from."""
    words = _without_redirects(args)  # cd ../.. 2>/dev/null
    targets = [arg for arg in words if arg == "-" or not arg.startswith("-")]
    if (name == "pushd" and not targets) or any(t == "-" or t[:1] == "+" for t in targets):
        scan.flag("cd -, pushd and popd use the directory stack")
        return
    if len(targets) > 1:
        scan.flag("cd with two arguments substitutes text in the folder name")
        return
    target = targets[0] if targets else "~"
    # CDPATH is skipped only for /, ~, ., .. and ./ ../ forms (`.claude` is searched).
    explicit = target in (".", "..") or target.startswith(("/", "~", "./", "../"))
    if os.environ.get("CDPATH") and not explicit:
        scan.flag("cd may search CDPATH")
    _move(scan, _add(scan, target))


def _writes(name: str) -> bool:
    """A tool that writes the paths it names (Write, Edit, MCP write/move/copy/create...)."""
    return name in tool_guard.WRITE_TOOLS or any(word in name for word in _WRITE_WORDS)


def _writes_git_code(paths: list[str]) -> bool:
    return any(_GIT_CODE_FILE.search(os.path.normpath(path)) for path in paths)


def _segment(segment: str, scan: _Scan, depth: int) -> None:
    start = len(scan.found.paths)
    scripts = _segment_paths(segment, scan, depth)
    # Writes into .git (config, hooks, info/...), .gitattributes or .gitmodules: redirect
    # targets always (resolved against the bases after any cd), and every path of a command
    # that is not a plain reader (cp -t .git, tar -C .git, unzip -d .git ...).
    raw = shell_words.words(segment)
    commands = _commands(raw)
    names = {os.path.basename(words[0]) for words in commands}
    targets = [*shell_words.redirect_targets(_outside_quotes(segment)), *_redirect_words(raw)]
    redirects = [form for target in targets for form in _resolve(target, scan.bases)]
    paths = scan.found.paths[start:] if names - _READERS else []
    if _writes_git_code([*paths, *redirects]):
        scan.flag(_GIT_CODE_WRITE)
    # Write destinations for the space wall (a nested shell's script reports its own):
    # redirect targets; the destinations of known writers (cp's last argument, tee's files,
    # curl -o...); and, for any other program, every argument path as a "maybe" write that
    # counts only under shared configuration (python3 w.py ~/.claude/CLAUDE.md).
    scan.found.writes.extend(redirects)
    # Assignment values anywhere in the segment (PIP_TARGET=x pip, env OUT=x tool, tool OUT=x)
    # may name an output: writes only under shared configuration, like unknown arguments.
    assignments = [word for word in raw if _ASSIGNMENT.match(word)]  # also X+=value
    scan.found.maybe_writes.extend(_word_forms(assignments, scan))
    for words in commands:
        name = os.path.basename(words[0].rstrip(")"))
        if name in shell_words.SHELLS:
            continue
        if name == "script":  # its FILE argument is not a script, whatever _STRING_RUNNERS says
            scan.found.writes.extend(_word_forms(_script_files(words[1:]), scan))
        args = [word for word in _without_redirects(words[1:]) if word not in scripts]
        destinations = _destinations(name, args)
        if destinations is not None:
            scan.found.writes.extend(_word_forms(destinations, scan))
        if (
            name in _COMPLETE_WRITERS
            and destinations
            and any(command_guard._runs_cli(arg, "") for arg in args if arg not in destinations)
        ):
            # A copy or link of the CLI: later words naming it run the CLI too.
            for word in destinations:
                scan.cli_aliases.update(_resolve(word, scan.bases))
        # Unknown programs, and table programs whose table is not complete (sed's `w FILE`,
        # perl -e code, curl -c, git init DIR...): every other argument, option value, code
        # word and here-string word is a write only under shared configuration.
        if destinations is None or (name not in _COMPLETE_WRITERS and name not in _READERS):
            program = _interpreter_script(name, args)
            if program is not None and not _shared_tooling(_word_forms([program], scan)):
                program = None  # only a shared-tooling script is run rather than written
            maybe = [arg for arg in args if not _ASSIGNMENT.match(arg) and arg is not program]
            maybe += _here_strings(words[1:])  # ed -s a.py <<< 'w FILE'
            scan.found.maybe_writes.extend(_word_forms(maybe, scan))
        elif name == "git":
            scan.found.maybe_writes.extend(_word_forms(args, scan))
        if name in ("ln", "cp", "gcp") and (
            _short_options(args, "s") or "--symbolic" in args or "--symbolic-link" in args
        ):
            scan.found.paths.extend(_link_targets(args, scan.bases))


def _long_options(args: list[str], names: tuple[str, ...]) -> bool:
    return any(arg.partition("=")[0] in names for arg in args if arg.startswith("--"))


def _paths_from_files(name: str, args: list[str]) -> bool:
    """Options that take the paths to read or write (or the whole configuration) from stdin or
    a file, which the wall cannot see; like xargs, they are "can't tell" (user decision).

    Accepted limit: the Write tool can create such a file, but no command can consume it.
    """
    if _long_options(args, _PATH_LIST_OPTIONS):  # wc/du --files0-from, git --pathspec-from-file
        return True
    if name in ("tar", "bsdtar", "gtar"):
        first = args[0] if args and not args[0].startswith("-") else ""  # tar cTf list x
        names = ("--files-from", "--absolute-names")
        return (
            bool(set(first) & set("TP"))
            or _short_options(args, "TIP")
            or _long_options(args, names)
            or any(arg.startswith("@") for arg in args)  # @archive: another archive's entries
        )
    if name == "cpio":  # -o/-p take names from stdin; -i writes the archive's own paths
        return True
    if name == "pax":
        return True
    if name == "zip":
        return _short_options(args, "@")
    if name == "curl":
        return _short_options(args, "K") or _long_options(args, ("--config",))
    if name == "rsync":
        lists = ("--files-from", "--include-from", "--exclude-from")
        filters = _option_values(args, "", ("--filter",))
        merges = any("merge" in value or value.lstrip().startswith(".") for value in filters)
        return _long_options(args, lists) or merges
    if name in ("wget", "aria2c"):
        return _short_options(args, "i") or _long_options(args, ("--input-file",))
    return False


def _here_strings(words: list[str]) -> list[str]:
    """Text of here-strings (`<<< TEXT`, `<<<TEXT`, `0<<< TEXT`) as words that may hold paths."""
    found: list[str] = []
    for index, word in enumerate(words):
        match = _HERE_STRING.match(word)
        if match is None:
            continue
        text = match.group(1) or (words[index + 1] if index + 1 < len(words) else "")
        found.extend(text.split())
    return found


def _shared_tooling(forms: list[str]) -> bool:
    """Every form lies in shared tooling: skills and rules (shared client configuration,
    ~/.agents/skills) or the environment repository's shared parts."""
    home = Path.home()
    roots = [*_shared_config(), home / ".agents/skills", *space_layout.environment_read(home)]
    return bool(forms) and all(
        os.path.isabs(form)
        and any(_within(Path(form), _lineage(Path(form), strict=False), root) for root in roots)
        for form in forms
    )


def _interpreter_script(name: str, args: list[str]) -> str | None:
    """The script word an interpreter runs (`python3 [opts] run.py ...`), or None.

    Code given inline (-c, -e, -m and the like) has no script word. The script is still a
    path the wall checks; it only stops counting as a possible write.
    """
    if not _INTERPRETER.fullmatch(name):
        return None
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            return args[index] if index < len(args) else None
        if arg.startswith("-") and len(arg) > 1:
            if arg.lstrip("-")[:1] in _INLINE_CODE_OPTIONS or arg in ("--eval", "--print"):
                return None
            if arg in _INTERPRETER_VALUE_OPTIONS:
                index += 1  # the option's value is the next word
            continue
        return arg
    return None


def _script_files(args: list[str]) -> list[str]:
    """`script [-aq] FILE cmd...` (macOS) and util-linux `script -c CMD FILE`: the typescript
    FILE and the -O/-I/-B/-T log files."""
    logs = _option_values(args, "OIBT", ("--log-out", "--log-in", "--log-io", "--log-timing"))
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            break
        if arg.startswith("-") and len(arg) > 1:
            short_value = not arg.startswith("--") and arg[-1] in "tcEmOIBT"
            if short_value or arg in _SCRIPT_LONG_VALUES:
                index += 1  # the option's value is the next word
            continue
        return [arg, *logs]
    return [*args[index : index + 1], *logs]


def _word_forms(words: list[str], scan: _Scan) -> list[str]:
    """Resolved forms of the paths in words; a bare word counts when it names a symlink, or
    once a cd has moved the base (`cd ~/.claude && cp x CLAUDE.md` writes CLAUDE.md there)."""
    forms: list[str] = []
    for word in words:
        bare = _bare(word)
        counts = bare is not None and (scan.moved or _is_link(bare, scan.bases))
        paths = _word_paths(word) or ([bare] if bare is not None and counts else [])
        forms.extend(form for path in paths for form in _resolve(path, scan.bases))
    return forms


def _option_values(args: list[str], short: str, longs: tuple[str, ...]) -> list[str]:
    """Values of options: `-o X`, `-oX`, `-sSo X` (short letters in short), `--long[=]X`."""
    values: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg.startswith("--"):
            name, equals, value = arg.partition("=")
            if name in longs:
                if equals:
                    values.append(value)
                elif index < len(args):
                    values.append(args[index])
                    index += 1
        elif short and arg.startswith("-") and len(arg) > 1:
            for position, letter in enumerate(arg[1:], start=2):
                if letter in short:
                    if arg[position:]:
                        values.append(arg[position:])
                    elif index < len(args):
                        values.append(args[index])
                        index += 1
                    break
    return values


def _git_destinations(args: list[str]) -> list[str]:
    """Paths a git call may write. With -C, --git-dir or --work-tree: every argument."""
    options, index = shell_words.git_global_options(args)
    moved = ("-C", "--git-dir", "--work-tree")
    if any(
        option in moved or option.startswith(("--git-dir=", "--work-tree="))
        for option, _ in options
    ):
        return [value or option for option, value in options] + args[index:]
    command, rest = (args[index], args[index + 1 :]) if index < len(args) else ("", [])
    if command == "clone" or (command == "worktree" and rest[:1] == ["add"]):
        return rest
    if command in ("archive", "diff", "log", "show", "format-patch", "range-diff"):
        return _option_values(rest, "o", ("--output", "--output-directory"))
    if command == "config":
        return _option_values(rest, "f", ("--file",))
    return []


def _tar_destinations(args: list[str]) -> list[str]:
    found = _option_values(args, "C", ("--directory",))
    first = args[0] if args else ""
    old_style = bool(first) and not first.startswith("-")  # tar cf out.tar src
    letters = first if old_style else ""
    creates = bool(set(letters) & set("cru")) or _short_options(args, "cru")
    if creates or any(arg in ("--create", "--append", "--update") for arg in args):
        if old_style and "f" in letters and len(args) > 1:
            found.append(args[1])
        found += _option_values(args, "f", ("--file",))
    return found


def _changes_sources(name: str, args: list[str]) -> bool:
    """mv removes its sources; rsync --remove-source-files too. A hard link (ln without -s,
    cp -l/--link) shares the source's data, so later writes to the link change the source."""
    if name == "mv":
        return True
    if name == "rsync":
        return _long_options(args, ("--remove-source-files", "--remove-sent-files"))
    if name == "ln":
        return not (_short_options(args, "s") or _long_options(args, ("--symbolic",)))
    if name in ("cp", "gcp"):
        return _short_options(args, "l") or _long_options(args, ("--link",))
    return False


def _destinations(name: str, args: list[str]) -> list[str] | None:
    """The words a known program writes; None for a program the wall does not know."""
    positional = [arg for arg in args if not arg.startswith("-")]
    if name in ("cp", "gcp", "mv", "install", "ln", "rsync", "scp"):
        target = _option_values(args, "t", ("--target-directory",))
        if _changes_sources(name, args):  # every source is removed or shared with the copy
            return [*positional, *target]
        if target:
            return target
        if name == "install" and _short_options(args, "d"):
            return positional
        return positional[-1:]
    if name in _EVERY_ARGUMENT_WRITERS:
        return positional
    if name in ("sed", "gsed", "perl"):
        in_place = _short_options(args, "i") or any(a.startswith("--in-place") for a in args)
        return positional if in_place else []
    if name == "find" and "-delete" in args:  # deletes below its start folders
        return positional
    # rsync --delete deletes inside its destination, which is already a write (last argument).
    if name == "dd":
        return [arg[3:] for arg in args if arg.startswith("of=")]
    if name == "curl":
        return _option_values(args, "o", ("--output", "--output-dir"))
    if name == "wget":
        longs = ("--output-document", "--directory-prefix", "--output-file", "--append-output")
        return _option_values(args, "OPoa", longs)
    if name == "unzip":
        return _option_values(args, "d", ())
    if name in ("tar", "bsdtar", "gtar"):
        return _tar_destinations(args)
    if name in ("pip", "pip3"):
        return _option_values(args, "t", ("--target", "--prefix", "--root"))
    if name in ("npm", "pnpm", "yarn"):
        return _option_values(args, "", ("--prefix", "--global-folder", "--cache"))
    if name == "git":
        return _git_destinations(args)
    if name == "less":
        return _option_values(args, "oO", ("--log-file", "--LOG-FILE"))
    if name in _READERS:
        return []
    return None


def _link_targets(args: list[str], bases: list[str | None]) -> list[str]:
    """`ln -s TARGET... LINK`: each relative TARGET resolved from the link's own folder."""
    folders = _option_values(args, "t", ("--target-directory",))
    positional = [arg for arg in args if not arg.startswith("-") and arg not in folders]
    if not folders and len(positional) > 1:
        link = positional.pop()
        is_folder = link.endswith("/") or any(
            os.path.isdir(form) for form in _resolve(link, bases) if os.path.isabs(form)
        )
        folders = [link if is_folder else (os.path.dirname(link) or ".")]
    elif not folders:  # `ln -s TARGET`: the link is made in the working directory
        folders = ["."]
    found: list[str] = []
    for folder in folders:
        for base in _resolve(folder, bases):
            found.extend(os.path.join(base, os.path.expanduser(target)) for target in positional)
    return found


def _redirect_words(raw: list[str]) -> list[str]:
    """Targets of redirect words: `>x`, `2>>x`, or an operator word followed by its target."""
    found: list[str] = []
    for index, word in enumerate(raw):
        match = _REDIRECT_WORD.match(word)
        if match is None or ">" not in word[: len(word) - len(match.group(1))]:
            continue  # not a redirect, or an input-only one (<, <<, <<<)
        target = match.group(1) or (raw[index + 1] if index + 1 < len(raw) else "")
        if target and not target.startswith("&") and not target.isdigit():
            found.append(target)
    return found


def _segment_paths(segment: str, scan: _Scan, depth: int) -> set[str]:
    """Record the segment's paths; returns its words that a nested shell runs as scripts."""
    raw = shell_words.words(segment)
    if any(word.startswith("((") or word == "[[" for word in raw):
        scan.flag("(( )) and [[ ]] evaluate arithmetic")
    if any(_FOLLOWING_GLOB.search(word) for word in raw):
        scan.flag("a zsh ***/ glob follows symlinked folders")
    if any(word.startswith("CDPATH=") for word in raw):
        scan.flag("cd may search CDPATH")
    if _sets_space_variable(raw):
        scan.flag(
            "a command sets CLAUDE_PROJECT_DIR or PROJECT_CONTEXT_WORK_ROOT, which pick the "
            "project-context CLI's space"
        )
    if _exports_all(raw):
        scan.flag("set -a / allexport exports every assignment, including the CLI's space")
    variables = {word.split("=", 1)[0] for word in raw if shell_words.ASSIGNMENT.match(word)}
    if variables & _COMMAND_VARIABLES or any(
        variable.startswith(_COMMAND_VARIABLE_PREFIXES) for variable in variables
    ):
        scan.flag("a pager, editor, shell or git variable names a command or config to run")
    scripts: set[str] = set()  # words run by a nested shell, not paths themselves
    for split in _env_split_strings(raw):  # env -S splits its string into a command
        scripts.add(split)
        _shell(split, scan, depth + 1)
    commands = _commands(raw)
    for words in commands:
        name = os.path.basename(words[0].rstrip(")"))
        why = _evaluates(name, words[1:])
        if why:
            scan.flag(why)
        if name in _STDIN_RUNNERS:
            scan.flag(name + " builds commands from stdin or a file")
        if _paths_from_files(name, words[1:]):
            scan.flag(name + " reads its paths or settings from stdin or a file")
        if name == "git" and _git_runs_config(words[1:]):
            scan.flag("git config sets a command that git runs")
        if name in _AWKS and _awk_runs_commands(words[1:]):
            scan.flag("the awk program can run commands")
        for index, word in enumerate(words):
            program = os.path.basename(word)
            if program not in shell_words.SHELLS or name in _NAMES_ONLY:
                continue
            following = _without_redirects(words[index + 1 :])
            if shell_words.shell_invocation(following, program)[0] == "stdin":
                scan.flag("a shell reads its commands from stdin")
            for script in shell_words.shell_scripts(following, program):  # fish: -C and -c
                scripts.add(script)
                _shell(script, scan, depth + 1)
        if name in _STRING_RUNNERS:
            for arg in words[1:]:
                if not arg.startswith("-"):
                    scripts.add(arg)
                    _shell(arg, scan, depth + 1)
    # Quoted text is data (awk's `> 0)`); quoted redirect targets are raw words, scanned below.
    for target in shell_words.redirect_targets(_outside_quotes(segment)):
        _add(scan, target)
    for word in raw:  # raw words keep assignment values such as FOO=/abs/path
        if word in scripts:
            continue
        paths = _word_paths(word)
        for path in paths:
            _add(scan, path)
        bare = None if paths else _bare(word)
        if bare is not None and _is_link(bare, scan.bases):  # cat flink, grep -r x blink
            _add(scan, bare)
    for words in commands:
        if _follows_links(os.path.basename(words[0]), words[1:]):
            _walk_links(scan, [word for word in words[1:] if word not in scripts])
    # The CLI's space is its folder's: the folders it may run in (every folder a cd may have
    # reached, or a launcher's folder option), checked against the pin by _decide.
    cli, folders, unknown = _cli_launch(raw, scan)
    if unknown:
        scan.flag(unknown)
    if cli:
        if folders:
            scan.found.cli_bases.extend(
                f for folder in folders for f in _resolve(folder, scan.bases)
            )
        else:
            scan.found.cli_bases.extend(scan.bases)
    if _mentions_cli(raw, scripts, scan):
        scan.flag("a command's text names the project-context CLI, which a program may run")
    moved = scan.moved
    for words in commands:
        name = os.path.basename(words[0].rstrip(")"))
        if name == "popd":
            scan.flag("cd -, pushd and popd use the directory stack")
        elif name in _CHANGES_DIR:
            _change_dir(scan, name, words[1:])
        elif _word_paths(words[0]):  # zsh AUTO_CD: a bare folder as the command
            _move(scan, _resolve(words[0].rstrip(")"), scan.bases))
        if moved:
            for word in words[1:]:
                bare = _bare(word)
                if bare is not None and word not in scripts:
                    _add(scan, bare)
    return scripts


def _is_link(word: str, bases: list[str | None]) -> bool:
    """A bare word that names a symlink (dangling or not) in any folder it may start from."""
    return any(base and os.path.islink(os.path.join(base, word)) for base in bases)


def _short_options(args: list[str], letters: str) -> bool:
    return any(
        arg.startswith("-") and not arg.startswith("--") and set(letters) & set(arg[1:])
        for arg in args
    )


def _follows_links(name: str, args: list[str]) -> bool:
    """Recursive copies, archives and searches that follow symlinks inside their folders."""
    if name in ("grep", "egrep", "fgrep"):
        return _short_options(args, "R") or "--dereference-recursive" in args
    if name == "rg":
        return _short_options(args, "L") or "--follow" in args
    if name == "rsync":
        long = ("--copy-links", "--copy-unsafe-links", "--copy-dirlinks")
        return _short_options(args, "Lk") or any(arg in long for arg in args)
    if name in ("tar", "bsdtar", "gtar"):
        old_style = bool(args) and not args[0].startswith("-") and "h" in args[0]  # tar chf
        return old_style or _short_options(args, "h") or "--dereference" in args
    if name in ("cp", "gcp"):
        return _short_options(args, "L") or "--dereference" in args
    if name == "find":
        return "-L" in args or "-H" in args or "-follow" in args
    if name in ("ls", "gls", "du", "gdu"):
        return _short_options(args, "L") or "--dereference" in args
    if name == "tree":
        return _short_options(args, "l")
    if name in ("chmod", "chown", "chgrp"):
        return _short_options(args, "R") and _short_options(args, "LH")
    if name == "zip":  # zip -r follows links unless -y (--symlinks)
        return _short_options(args, "r") and not (_short_options(args, "y") or "--symlinks" in args)
    if name == "scp":
        return _short_options(args, "r")
    return False


def _walk_links(scan: _Scan, args: list[str]) -> None:
    """Report every symlink inside the folder arguments (or the bases, when none is named)."""
    folders = [
        form
        for arg in args
        if not arg.startswith("-")
        for path in (_word_paths(arg) or [_bare(arg) or ""])
        if path
        for form in _resolve(path, scan.bases)
        if os.path.isabs(form) and os.path.isdir(form)
    ]
    if not folders:  # grep -R x, find -L: the working directory
        folders = [base for base in scan.bases if base]
    _walk_folders(scan, folders)


def _walk_folders(scan: _Scan, folders: list[str]) -> None:
    """Report every symlink below folders; too many entries cannot be checked."""
    seen = 0
    for folder in dict.fromkeys(folders):
        for top, dirs, files in os.walk(folder):  # links are listed, never followed
            for entry in (*dirs, *files):
                seen += 1
                if seen > _LINK_WALK_LIMIT:
                    scan.flag("a link-following command or ** glob covers too many files to check")
                    return
                path = os.path.join(top, entry)
                if os.path.islink(path):
                    scan.found.paths.append(path)


def _shell(command: str, scan: _Scan, depth: int) -> None:
    if depth > _MAX_DEPTH:
        scan.flag("shells nested too deeply")
        return
    if shell_words.expands(command):
        scan.flag(_EXPANSION)
    # `>| file` (clobber) is split at the `|` into two segments, so its target is read here.
    for target in _CLOBBER.findall(_outside_quotes(command)):
        scan.found.writes.extend(_add(scan, target))
    for segment in shell_words.segments(command):
        _segment(segment, scan, depth)


def _strings(value: Any) -> list[str]:
    """Non-empty strings in a value, searching nested lists and objects."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _with_matches(paths: list[str], scan: _Scan) -> list[str]:
    """paths plus the matches of each absolute glob among them, deduplicated: the shell writes
    what a glob expands to (`rm ~/.project-c*/x`), so the matches share the glob's status."""
    found: list[str] = []
    for path in paths:
        if not path:
            continue
        found.append(path)
        if os.path.isabs(path) and glob.has_magic(path):
            matches = _expand(path)
            if matches is None:
                scan.flag("a glob matches too many paths")
            else:
                found.extend(matches)
    return list(dict.fromkeys(found))


def _generic(payload: dict[str, Any]) -> bool:
    """An MCP, namespaced (`fs.read`, `srv__read`) or unknown tool: what it does with the
    paths it names is not known, so every string argument is scanned."""
    name = tool_guard.tool_name(payload)
    return tool_guard.namespaced(payload) or (
        name not in _KNOWN_TOOLS | _TEXT_TOOLS | tool_guard.SHELL_TOOLS
    )


def targets(payload: dict[str, Any]) -> Targets:
    """Every path a tool call names, ~ expanded and joined to the call's base when relative."""
    name = tool_guard.tool_name(payload)
    args = tool_guard.tool_input(payload)
    found = Targets(base=_cwd(payload))
    for key in _BASE_KEYS:  # tool_input.cwd, then workdir (a string, or a list of one)
        folders = _strings(args.get(key))
        joined = ""
        for folder in folders:
            expanded = os.path.expanduser(folder)
            joined = os.path.join(found.base, expanded) if found.base else expanded
            found.paths.append(joined)
        if folders:
            single = len(folders) == 1 and os.path.isabs(joined)
            found.base = joined if single else None
    scan = _Scan(found, [found.base])
    items = [item for key in PATH_KEYS for item in _strings(args.get(key))]
    if _generic(payload):  # MCP and unknown tools: path-like lines of every string, at any depth
        items += [
            line
            for item in _strings(args)
            for line in (part.strip() for part in item.splitlines())
            if _path_like(line)
        ]
    for item in items:
        url = _file_url(item)
        if url is not None:
            found.paths.extend(url)
        elif "://" not in item:
            for form in _decoded(item):
                found.paths.extend(_resolve(form, scan.bases))
    pattern = args.get("pattern")
    if name == "glob" and isinstance(pattern, str) and pattern:
        root = args.get("path")  # a relative pattern starts from the tool's path argument
        roots: list[str | None] = (
            [*_resolve(root, scan.bases)] if isinstance(root, str) and root else scan.bases
        )
        prefix = _glob_base(pattern)
        if prefix:
            found.paths.extend(_resolve(prefix, roots))
        elif not os.path.isabs(os.path.expanduser(pattern)):
            found.paths.extend(_resolve(pattern, roots))  # the literal form, as for shell words
        for form in _resolve(pattern, roots):
            if os.path.isabs(form) and glob.has_magic(form):
                matches = _expand(form)
                if matches is None:
                    scan.flag("a glob matches too many paths")
                else:
                    found.paths.extend(matches)
    if name == "apply_patch":
        for path in secret_guard.patch_paths(secret_guard.patch_text(args)):
            found.paths.extend(_resolve(path, scan.bases))
    if _writes(name) and _writes_git_code(found.paths):
        scan.flag(_GIT_CODE_WRITE)
    if name in tool_guard.SHELL_TOOLS:
        text = tool_guard.command_text(args)
        _shell(text, scan, 0)
        # Codex shell ["apply_patch", PATCH] or `apply_patch <<EOF`: the headers are writes.
        patch = secret_guard.patch_text(args) + "\n" + text
        for path in secret_guard.patch_paths(patch):
            found.writes.extend(_resolve(path, scan.bases))
    found.writes = _with_matches(found.writes, scan)
    found.maybe_writes = _with_matches(found.maybe_writes, scan)
    every = [*found.paths, *found.writes, *found.maybe_writes]
    found.paths = [path for path in dict.fromkeys(every) if path]
    return found


def _path_like(text: str) -> bool:
    """Absolute, ~, ./ or ../ text, text with /../ in it, or a file: URL."""
    starts = text.startswith(("/", "~", "./", "../")) or text in (".", "..")
    return starts or "/../" in text or _FILE_URL.match(text) is not None


# --- Wall decisions -------------------------------------------------------------------------

DRIFT = (
    "Blocked by the space wall: this session belongs to space '{pinned}', but its working "
    "directory is now in space '{here}'. Return with `cd {root}` or start a new session there."
)
FOREIGN = (
    "Blocked by the space wall: {path} is inside space '{other}', and this session belongs to "
    "space '{own}'. Work on it in a session started in that space."
)
CONTAINS = (
    "Blocked by the space wall: {path} contains space '{other}', and this session belongs to "
    "space '{own}'. Name a folder inside your own space instead."
)
OUTSIDE = (
    "Blocked by the space wall: {path} is outside company space '{own}' ({root}). This session "
    "may use only that folder, scratch folders and toolchain read paths."
)
UNPARSEABLE = (
    "Blocked by the space wall: this command builds paths at run time ({why}), which cannot be "
    "checked against the space walls (session space '{own}'). Write the paths literally, or "
    "ask the user to run it."
)
CLI_OUTSIDE = (
    "Blocked by the space wall: the project-context CLI would run in {path}, which is not in "
    "this session's space '{own}'. The CLI reads the memory of the space it runs in, so run "
    "it from a folder of space '{own}' (scratch folders do not count)."
)
NO_BASE = (
    "Blocked by the space wall: {path} is relative but the call has no working directory, so "
    "its space cannot be checked (session space '{own}')."
)
WALLED = (
    "Blocked by the space wall: this session's space '{own}' is walled (a damaged pin, or a "
    "stray, nested, duplicate or unreadable .company marker), so it may use only scratch "
    "folders, and {path} is not one. Fix the marker, or start a new session in a space folder."
)
UNCHECKABLE = (
    "Blocked by the space wall: the call could not be checked ({why}), so it is denied "
    "(session space '{own}')."
)
STATE_LOCKED = (
    "Blocked by the space wall: {path} is in the project-context state store ({root}), which "
    "holds the space pins. While space walls exist only the `project-context` program may "
    "change it; tools and shell commands may not (session space '{own}')."
)
NO_SESSION = (
    "Blocked by the space wall: the call carries no session id{client}, so the session's space "
    "cannot be looked up. Retry, or ask the user to run it."
)
NO_START = (
    "Blocked by the space wall: this session has no space yet and the call has no working "
    "directory to take it from. Retry from the session's folder."
)
PIN_FAILED = (
    "Blocked by the space wall: this session's space could not be recorded or read ({why}), "
    "so the call is denied. Retry, or start a new session."
)
STORE_UNAVAILABLE = (
    "Blocked by the space wall: the session store (~/.project-context/spaces.sqlite) is busy "
    "or unreadable, so this session's space cannot be looked up and the call is denied. "
    "Retry in a moment; if it persists, ask the user to check that file."
)
_INVALID = "invalid:"
# Tools that search the working directory when they are given no path argument.
_CWD_TOOLS = frozenset({"grep", "glob", "ls"})

_Key = tuple[int, int]


@dataclass
class _Wall:
    space: Space
    contains: dict[_Key, str]  # identity of a foreign root, or of a folder above one -> its id

    @property
    def invalid(self) -> bool:
        return self.space.id.startswith(_INVALID)


def _lineage(path: Path | str, strict: bool = True) -> frozenset[_Key]:
    """Identities of path and every folder above it (case variants and symlinks match).

    Remembered per folder for the decision, so sibling paths share their parents' work.
    """
    text = str(path)

    def compute() -> frozenset[_Key]:
        key = spaces.folder_identity(text, strict)
        parent = os.path.dirname(text)
        above = frozenset() if parent == text else _lineage(parent, strict)
        return above if key is None else above | {key}

    found: frozenset[_Key] = spaces.once(("lineage", text, strict), compute)
    return found


def _root(root: Path | str) -> tuple[_Key | None, tuple[str, ...]]:
    """A root's identity, and its literal and resolved texts (for a root that does not exist)."""
    text = os.path.abspath(os.path.expanduser(str(root)))

    def compute() -> tuple[_Key | None, tuple[str, ...]]:
        return spaces.folder_identity(text), tuple({text, os.path.realpath(text)})

    found: tuple[_Key | None, tuple[str, ...]] = spaces.once(("root", text), compute)
    return found


def _within(path: Path, lineage: frozenset[_Key], root: Path | str) -> bool:
    """path is root or inside it: by identity when root exists, else component-wise."""
    key, texts = _root(root)
    if key is not None:
        return key in lineage
    text = str(path)
    return any(
        text == candidate or text.startswith(candidate.rstrip("/") + "/") for candidate in texts
    )


def _forms(raw: str, base: str | None) -> tuple[Path, Path] | None:
    """(literal, resolved) forms of a path; None when it is relative and there is no base.

    The resolved form is the realpath of the joined text, taken before any normalisation, so
    `link/..` is the link target's parent.
    """
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        if base is None:
            return None
        expanded = os.path.join(base, expanded)
    return Path(os.path.normpath(expanded)), Path(os.path.realpath(expanded))


def _children(folder: Path) -> list[Path]:
    """Entries of folder; none when it is missing. Other errors raise (deny)."""
    try:
        return [folder / name for name in sorted(os.listdir(folder))]
    except (FileNotFoundError, NotADirectoryError):
        return []


def _cabinet_folders() -> dict[str, Path]:
    """client -> the folder holding every space's cabinet (~/.claude-spaces, ~/.codex-spaces)."""

    def compute() -> dict[str, Path]:
        home = Path.home()
        return {client: home / item[2] for client, item in space_layout.CLIENT_HOMES.items()}

    found: dict[str, Path] = spaces.once("cabinet_folders", compute)
    return found


def _own_cabinet(cabinet: Path, client: str, space: Space) -> bool:
    own = spaces.cabinet_dirs(space).get(client)
    if own is None:
        return False
    if cabinet == own:
        return True
    key = spaces.folder_identity(cabinet)
    return key is not None and key == spaces.folder_identity(own)


def _cabinet_owner(path: Path, space: Space) -> str | None:
    """Id of the space whose cabinet holds path, unless it is space's own cabinet."""
    lineage = _lineage(path, strict=False)
    for client, cabinets in _cabinet_folders().items():
        if not _within(path, lineage, cabinets):
            continue
        key = spaces.folder_identity(cabinets)
        child = str(path)
        parent = os.path.dirname(child)
        while parent != child:
            if parent == str(cabinets) or (
                key is not None and spaces.folder_identity(parent) == key
            ):
                name = os.path.basename(child)
                return None if _own_cabinet(Path(child), client, space) else name.lower()
            child, parent = parent, os.path.dirname(parent)
    return None


def _foreign_roots(space: Space, survey: space_layout.Survey) -> list[tuple[str, Path]]:
    """Every folder walled off from space: other spaces, walled folders, other cabinets."""
    roots = [
        (entry["id"], Path(entry["root"]))
        for entry in survey.spaces
        if entry["id"] != space.id and (entry["kind"] == "company" or space.kind == "company")
    ]
    roots.extend((_INVALID + folder, Path(folder)) for folder in survey.walled)
    for client, cabinets in _cabinet_folders().items():
        for cabinet in _children(cabinets):
            if not _own_cabinet(cabinet, client, space):
                roots.append((cabinet.name.lower(), cabinet))
    return roots


def _contains(space: Space, survey: space_layout.Survey) -> dict[_Key, str]:
    """Identities of foreign roots and of every folder above them (literal and resolved)."""
    found: dict[_Key, str] = {}
    for space_id, root in _foreign_roots(space, survey):
        literal = Path(os.path.abspath(root))
        for folder in {literal, Path(os.path.realpath(literal))}:
            for key in _lineage(folder, strict=False):
                found.setdefault(key, space_id)
    return found


def _walls_exist(survey: space_layout.Survey) -> bool:
    """Any company, walled folder, other `.company` marker in the work root, or cabinet."""
    if survey.walled or any(entry["kind"] == "company" for entry in survey.spaces):
        return True
    for folder in _children(spaces.work_root()):
        if os.path.lexists(folder / space_layout.MARKER):
            key = spaces.folder_identity(folder)
            known = survey.legitimate.get(key) if key is not None else None
            if known is None or known["kind"] != "personal":
                return True  # e.g. two folders sharing an id: neither is a space, both walled
    return any(_children(cabinets) for cabinets in _cabinet_folders().values())


def _foreign(path: Path, space: Space) -> str | None:
    """Id of the space that walls path off from space. Checked before any allowlist."""
    marked = spaces.marker_space(path)
    if marked is not None and marked.id != space.id:
        return marked.id
    personal = spaces.personal_space().root
    if space.kind == "company" and _within(path, _lineage(path, strict=False), personal):
        return space_layout.PERSONAL_ID
    return _cabinet_owner(path, space)


def _shared_config() -> list[Path]:
    return spaces.shared_config_paths()


def _scratch_or_device(path: Path, lineage: frozenset[_Key]) -> bool:
    roots = [*shell_words.SCRATCH_ROOTS, *space_layout.DEVICES]
    return any(_within(path, lineage, root) for root in roots)


def _allowed(path: Path, lineage: frozenset[_Key], space: Space, write: bool) -> bool:
    if _scratch_or_device(path, lineage):
        return True
    read_write = [space.root, *spaces.cabinet_dirs(space).values()]
    if any(_within(path, lineage, root) for root in read_write):
        return True
    if write:
        return False
    home = Path.home()
    read_only: list[Path | str] = [
        *space_layout.SYSTEM_READ,
        *(home / relative for relative in space_layout.HOME_READ),
        *_shared_config(),
        *space_layout.environment_read(home),
    ]
    return any(_within(path, lineage, root) for root in read_only)


def _link_root(path: Path, lineage: frozenset[_Key], space: Space) -> bool:
    """Shared tooling (skills, rules, plugins) links to the canonical repo or tool caches."""
    home = Path.home()
    roots = [
        *spaces.cabinet_dirs(space).values(),
        home / ".agents/skills",
        home / ".project-context-tools",
        *_shared_config(),
    ]
    return any(_within(path, lineage, root) for root in roots)


def _config_roots() -> list[Path]:
    """Shared configuration on the read list: a write there by any program counts as a write."""
    home = Path.home()
    homes = [home / entry for entry in space_layout.HOME_READ if entry not in _TOOLCHAIN_CACHES]
    return [*homes, *_shared_config()]


def _state_root() -> Path:
    """spaces.state_dir() without creating it (the wall only compares paths)."""
    return spaces.state_path()


def _check_path(
    raw: str, base: str | None, wall: _Wall, write: bool | None, lock: bool = False
) -> str | None:
    """Reason to deny one path. write None: an unknown program's argument, a write only
    under shared configuration (and in the state store). lock: treat the path as a possible
    write to the state store even when write is False (MCP tools, a shell's own folder)."""
    space = wall.space
    forms = _forms(raw, base)
    if forms is None:
        return NO_BASE.format(path=raw, own=space.id)
    for form in forms:  # deny when EITHER the requested or the resolved path is walled
        other = _foreign(form, space)
        if other is not None:
            return FOREIGN.format(path=raw, other=other, own=space.id)
    for form in forms:  # a folder that holds a foreign space reaches into it
        key = spaces.folder_identity(form, strict=True)
        if key is not None and key in wall.contains:
            return CONTAINS.format(path=raw, other=wall.contains[key], own=space.id)
    literal, resolved = forms
    lineages = _lineage(literal), _lineage(resolved)
    # The state store holds every session's pin: locked to all sessions (user decision
    # 2026-12-10). Reads stay subject to the rules below; the CLI writes it as a program.
    state = _state_root()
    if (lock or write is not False) and any(
        _within(form, keys, state) for form, keys in zip(forms, lineages)
    ):
        return STATE_LOCKED.format(path=raw, root=state, own=space.id)
    if wall.invalid:
        scratch = all(_scratch_or_device(form, keys) for form, keys in zip(forms, lineages))
        return None if scratch else WALLED.format(own=space.id, path=raw)
    if space.kind != "company":
        return None
    if write is None:
        write = any(
            _within(form, keys, root)
            for form, keys in zip(forms, lineages)
            for root in _config_roots()
        )
    outside = OUTSIDE.format(path=raw, own=space.id, root=space.root)
    if not _allowed(literal, lineages[0], space, write):
        return outside
    linked_read = not write and _link_root(literal, lineages[0], space)
    if not linked_read and not _allowed(resolved, lineages[1], space, write):
        return outside
    return None


def _returns_to(payload: dict[str, Any], space: Space) -> bool:
    """A lone `cd <absolute folder in the pinned space>` is how a drifted session gets back.

    Only a plain command qualifies: no expansion anywhere, and the target is one literal word
    (no redirect, substitution, glob or other code character).
    """
    if tool_guard.tool_name(payload) not in tool_guard.SHELL_TOOLS:
        return False
    command = tool_guard.command_text(tool_guard.tool_input(payload))
    if shell_words.expands(command):
        return False
    parts = shell_words.segments(command)
    words = shell_words.words(parts[0]) if len(parts) == 1 else []
    if len(words) != 2 or words[0] != "cd":
        return False
    if _CODE_CHARS & set(words[1]) or glob.has_magic(words[1]) or "\\" in words[1]:
        return False
    target = os.path.expanduser(words[1])
    return os.path.isabs(target) and spaces.space_for_path(Path(target)).id == space.id


def _neutral_scratch(cwd: str) -> bool:
    """A scratch folder that belongs to no space (a space folder under /tmp is still a space)."""
    real = Path(os.path.realpath(cwd))
    if spaces.marker_space(real) is not None:
        return False
    lineage = _lineage(real)
    if _within(real, lineage, spaces.personal_space().root):
        return False
    return any(_within(real, lineage, root) for root in shell_words.SCRATCH_ROOTS)


def _decide(payload: dict[str, Any], space: Space) -> str | None:
    survey = spaces.current_survey()
    if space.kind != "company" and not _walls_exist(survey):
        return None  # no company folders, walled folders or cabinets: walls are inactive
    wall = _Wall(space, _contains(space, survey))
    name = tool_guard.tool_name(payload)
    cwd = _cwd(payload)
    returning = _returns_to(payload, space)
    if cwd is not None and not returning:
        here = spaces.space_for_path(Path(cwd))
        neutral = space.kind == "company" and _neutral_scratch(cwd)
        if here.id != space.id and not neutral:
            if wall.invalid:
                return WALLED.format(own=space.id, path=cwd)
            return DRIFT.format(pinned=space.id, here=here.id, root=space.root)
    found = targets(payload)
    if found.unparseable:  # every session once walls exist (user decision 2026-12-10)
        return UNPARSEABLE.format(why=found.unparseable, own=space.id)
    inherited = os.environ.get("CLAUDE_PROJECT_DIR")
    if found.cli_bases and inherited:
        # The CLI reads CLAUDE_PROJECT_DIR before its folder, and the shell passes ours on.
        if not os.path.isabs(inherited):
            return NO_BASE.format(path="CLAUDE_PROJECT_DIR", own=space.id)
        if spaces.space_for_path(Path(inherited)).id != space.id:
            return CLI_OUTSIDE.format(path=inherited, own=space.id)
    for base in dict.fromkeys(found.cli_bases):  # the CLI's space is its folder's space
        if base is None or not os.path.isabs(base):
            return NO_BASE.format(path="the project-context CLI's folder", own=space.id)
        if spaces.space_for_path(Path(base)).id != space.id:
            return CLI_OUTSIDE.format(path=base, own=space.id)
    write = _writes(name)
    generic = _generic(payload)  # an MCP tool may write any path it names (state-store lock)
    shell_writes, maybe = set(found.writes), set(found.maybe_writes)
    checks: list[tuple[str, bool | None, bool]] = [
        (raw, True if write or raw in shell_writes else None if raw in maybe else False, generic)
        for raw in found.paths
    ]
    # Shells, and searches without a path, act on the working directory itself (`rg x`).
    path_arg = _strings(tool_guard.tool_input(payload).get("path"))
    shell = name in tool_guard.SHELL_TOOLS
    if not returning and (shell or (name in _CWD_TOOLS and not path_arg)):
        if found.base is None:
            return NO_BASE.format(path="the working directory", own=space.id)
        checks.insert(0, (found.base, False, shell))  # a shell may write its own folder
    for raw, writes, lock in checks:
        reason = _check_path(raw, found.base, wall, writes, lock)
        if reason:
            return reason
    return None


def check(payload: dict[str, Any], space: Space) -> str | None:
    """Reason to deny the call under space's wall, or None to let it through.

    Any error (an unreadable folder, a failing stat or realpath) denies the call.
    """
    try:
        with spaces.one_view():  # one survey of the work root for the whole decision
            return _decide(payload, space)
    except Exception as error:  # noqa: BLE001 - fail closed on anything unexpected
        # The type alone: an exception's text can hold paths or stored values.
        return UNCHECKABLE.format(why=type(error).__name__, own=space.id)


class PinError(Exception):
    """The session's space could not be pinned or read: the call is denied with `reason`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def session_space(payload: dict[str, Any], engine: Any = None, client: str | None = None) -> Space:
    """The space pinned for (client, session); with no pin yet, the working directory's space
    is pinned now and returned (user decision 2026-12-10). Never falls back to the working
    directory without pinning: a damaged pin is the sealed `invalid:pin-corrupt` space, and a
    pin that cannot be read or written raises PinError (the call is denied)."""
    session = tool_guard.session_id(payload)
    if not client or not session:
        raise PinError(NO_SESSION.format(client="" if client else " or client"))
    try:
        pinned = spaces.pinned_space(engine, None, client, session)
    except Exception as error:  # fail closed on anything unexpected
        raise PinError(PIN_FAILED.format(why=type(error).__name__)) from error
    if pinned is not None and pinned.id == spaces.PIN_STORE_UNAVAILABLE:
        raise PinError(STORE_UNAVAILABLE)  # may clear on retry, unlike a damaged pin
    if pinned is not None:
        return pinned
    claude_start = os.environ.get("CLAUDE_PROJECT_DIR") if client == "claude-code" else None
    cwd = _cwd(payload)
    if not (claude_start or cwd):
        raise PinError(NO_START)  # never pin personal by default: a later call may have a cwd
    try:
        return spaces.pin_space(engine, None, client, session, cwd)
    except Exception as error:  # fail closed on anything unexpected
        raise PinError(PIN_FAILED.format(why=type(error).__name__)) from error


def walled_session_space(
    payload: dict[str, Any], engine: Any = None, client: str | None = None
) -> Space | None:
    """None while no walls exist (no company, walled folder, stray marker or cabinet), so
    nothing is pinned or looked up; otherwise session_space (PinError propagates). The one
    rule for which space a hook call belongs to, shared by the wall and memory scoping."""
    with spaces.one_view():
        if not walls_exist():
            return None
        return session_space(payload, engine, client)


def walls_exist() -> bool:
    """Whether any wall exists in the current work root: while none does, no session is
    pinned and every project is personal. Shared by the hooks and per-prompt retrieval."""
    return _walls_exist(spaces.current_survey())


# Memory of a session whose pin cannot be read or written (spec §4.6): sealed, it sees nothing.
MEMORY_UNPINNED = "invalid:memory-unpinned"
# Fixed text for SessionStart, UserPromptSubmit and Stop of a sealed session: it owns no
# project, so the verify gate cannot run on any store without crossing a wall.
SEALED_NOTICE = (
    "{why}: project context and Stop checks skipped for this session (no project memory is "
    "read or written and the verify gate does not run). Fix the space pin or .company marker, "
    "or start a new session in a space folder."
)


def sealed_notice(space: Space) -> str:
    """SEALED_NOTICE for a sealed memory space; never names a path or the stored pin."""
    why = "space pin unavailable" if space.id == MEMORY_UNPINNED else "space sealed"
    return SEALED_NOTICE.format(why=why)


def memory_space(
    payload: dict[str, Any], engine: Any = None, client: str | None = None
) -> Space | None:
    """The space a hook's memory reads are limited to: the session's pinned space, never the
    current cwd (a session that changes into another company keeps its own memory). None while
    no walls exist (unfiltered: every project is personal). Fails closed: a pin that cannot be
    read or written gives a sealed `invalid:` space, which sees no project."""
    try:
        return walled_session_space(payload, engine, client)
    except PinError:
        return spaces.make_space(MEMORY_UNPINNED, "company", Path(os.sep))


def guard(payload: dict[str, Any], engine: Any = None, client: str | None = None) -> str | None:
    """tool_guard's wall step: None while no walls exist, so nothing is pinned or looked up;
    otherwise the wall decision for the session's pinned space. One view of the work root
    serves the whole call."""
    with spaces.one_view():
        try:
            space = walled_session_space(payload, engine, client)
        except PinError as error:
            return error.reason
        if space is None:
            return None
        memory = _context_tool(payload, engine, space)
        if memory:
            return memory
        too_long = _oversized(payload)
        if too_long:  # parsing it could outlast the hook timeout (fix round 1, M1)
            return UNCHECKABLE.format(why=too_long, own=space.id)
        return check(payload, space)


MEMORY_WALL = (
    "Blocked by the space wall: this project-context tool names {what}, which is not in this "
    "session's space '{own}'. Use a project of that space, or start a session in the other one."
)
_CONTEXT_SERVER = ("mcp__project_context__", "project_context.")


def _context_tool(payload: dict[str, Any], engine: Any, space: Space) -> str | None:
    """Reason to deny a project-context MCP tool whose project (project_id, explicit_ref) or
    folder (root, workspace_roots) lies outside the pinned space. The server picks its space
    from its launch folder, so the pin is checked here (retrieval.space_projects decides)."""
    raw = str(payload.get("tool_name", "")).lower().replace("-", "_")
    if not raw.startswith(_CONTEXT_SERVER):
        return None
    from . import retrieval
    from .identity import Identity

    args = tool_guard.tool_input(payload)
    if engine is None:
        return UNCHECKABLE.format(why="no project registry to check it against", own=space.id)
    rows = Identity.projects(engine)
    allowed = retrieval.space_projects(engine, space, rows)
    for project in _strings(args.get("project_id")):
        if project not in allowed:
            return MEMORY_WALL.format(what=f"project {project}", own=space.id)
    for ref in _strings(args.get("explicit_ref")):
        named = [row for row in rows if ref in (row["project_id"], row["name"], row["root"])]
        if any(row["project_id"] not in allowed for row in named):
            return MEMORY_WALL.format(what=f"project {ref}", own=space.id)
    for folder in [*_strings(args.get("root")), *_strings(args.get("workspace_roots"))]:
        path = os.path.expanduser(folder)
        if not os.path.isabs(path) or not retrieval.in_space(space, Path(path)):
            return MEMORY_WALL.format(what=f"folder {folder}", own=space.id)
    return None


def _oversized(payload: dict[str, Any]) -> str | None:
    """Why a call is too long to check in time: a shell command over MAX_COMMAND characters,
    or any tool-input string over MAX_STRING characters."""
    command = tool_guard.oversized_command(payload, MAX_COMMAND)
    if command:
        return command
    if any(len(text) > MAX_STRING for text in _strings(tool_guard.tool_input(payload))):
        return f"a tool-input string is too long (over {MAX_STRING} characters)"
    return None
