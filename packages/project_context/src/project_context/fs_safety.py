"""Path-safety predicates shared by every module that reads files inside a project.

`inside` is moved here from continuity. `is_secret_path` is the one list of files whose
content must never be indexed or injected; the installer's SECRET_DENY and the gitignore
guard cannot import this package, so tests assert that both stay covered by it.
"""

import hashlib
import os
from pathlib import Path

from .secret_guard import is_env_file

SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SECRET_NAMES = (".envrc", "secrets.json", ".netrc")
SECRET_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa")
DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")  # `credentials.md` is documentation
SECRET_DIRECTORIES = (".ssh", ".aws")  # a project's own copy of a credential directory
SECRET_HOME_DIRS = ((".ssh",), (".aws",), (".config", "gh"))


def inside(path: Path, root: Path) -> bool:
    """Whether path, with every symlink followed, stays under root."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def file_sha256(path: Path) -> str:
    """Hex SHA-256 of a file read in chunks; raises OSError when it cannot be read."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _lower_parts(path: Path) -> tuple[str, ...]:
    return tuple(part.lower() for part in path.parts)


def _under_home_dir(path: Path) -> bool:
    """Compared case-insensitively (APFS) against HOME as given and with symlinks resolved."""
    try:
        homes = {Path.home(), Path.home().resolve()}
        candidates = {path, path.resolve()}
    except (OSError, RuntimeError):
        return False
    for home in homes:
        for sub in SECRET_HOME_DIRS:
            base = _lower_parts(home) + tuple(part.lower() for part in sub)
            for candidate in candidates:
                parts = _lower_parts(candidate)
                if parts[: len(base)] == base:
                    return True
    return False


def is_secret_path(path: str | Path, root: Path | None = None) -> bool:
    """Whether the path names a credential file or sits under a credential directory.

    Case-insensitive. With `root`, the `.git`/`.ssh`/`.aws` component checks apply only to the
    path below the project root, so a project that lives under such a directory is not rejected.
    """
    text = str(path)
    if text.startswith("~"):
        text = os.path.expanduser(text)
    candidate = Path(text)
    name = candidate.name.lower()
    if is_env_file(candidate.as_posix().lower()):
        return True
    if name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES):
        return True
    if name.startswith(SECRET_PREFIXES):
        return True
    if name.startswith("credentials") and not name.endswith(DOC_SUFFIXES):
        return True
    below = candidate
    if root is not None:
        try:
            below = candidate.relative_to(root)
        except ValueError:
            pass
    parts = _lower_parts(below)
    if ".git" in parts or any(part in parts for part in SECRET_DIRECTORIES):
        return True
    return _under_home_dir(candidate)
