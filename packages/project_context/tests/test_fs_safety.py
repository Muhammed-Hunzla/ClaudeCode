import importlib.util
import re
from pathlib import Path

import pytest

from project_context import continuity, fs_safety, secret_guard

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.local",
        ".ENV",
        ".envrc",
        "a/b/server.pem",
        "k.KEY",
        "store.p12",
        "store.pfx",
        "secrets.json",
        "credentials",
        "credentials.json",
        ".netrc",
        "id_rsa",
        "id_rsa.pub",
        "id_ed25519",
        "id_ecdsa",
        ".git/config",
        "sub/.git/HEAD",
    ],
)
def test_secret_paths_are_recognised(name):
    assert fs_safety.is_secret_path(name)


@pytest.mark.parametrize(
    "name",
    [
        ".GIT/notes.md",
        "Sub/.Git/HEAD",
        ".ENVRC",
        "ID_RSA",
        "Id_Ed25519.pub",
        "K.PEM",
        "SECRETS.JSON",
        ".NETRC",
        "Credentials.JSON",
        "credentials.yml",
        ".SSH/config",
        ".Aws/credentials",
    ],
)
def test_case_variants_and_project_credential_directories_are_secret(name):
    assert fs_safety.is_secret_path(name)


@pytest.mark.parametrize(
    "name", ["README.md", "docs/ROADMAP.md", ".env.example", "docs/key-notes.md", "gitignore.md"]
)
def test_ordinary_paths_are_not_secret(name):
    assert not fs_safety.is_secret_path(name)


@pytest.mark.parametrize("name", ["docs/credentials.md", "credentials.rst", "Credentials.MD"])
def test_credentials_documents_stay_indexable(name):
    assert not fs_safety.is_secret_path(name)


def test_git_component_is_judged_relative_to_the_project_root(tmp_path):
    root = tmp_path / ".git" / "checkout"
    (root / "docs").mkdir(parents=True)
    assert not fs_safety.is_secret_path(root / "docs/ROADMAP.md", root)
    assert fs_safety.is_secret_path(root / "docs/ROADMAP.md")
    assert fs_safety.is_secret_path(root / ".git/config", root)
    assert fs_safety.is_secret_path(root / ".SSH/id", root)


def test_home_directories_match_case_insensitively_and_through_a_symlinked_home(
    monkeypatch, tmp_path
):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("HOME", str(link))
    assert fs_safety.is_secret_path(real / ".ssh/known")
    assert fs_safety.is_secret_path(link / ".AWS/credentials")
    assert fs_safety.is_secret_path(real / ".Config/GH/hosts.yml")


def test_home_credential_directories_are_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for sub in (".ssh/known", ".aws/credentials", ".config/gh/hosts.yml"):
        assert fs_safety.is_secret_path(tmp_path / sub)
        assert fs_safety.is_secret_path("~/" + sub)
    assert not fs_safety.is_secret_path(tmp_path / ".config/other/x.md")


def test_inside_follows_symlinks(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "out.md").write_text("x")
    (root / "link.md").symlink_to(tmp_path / "out.md")
    (root / "in.md").write_text("x")
    assert fs_safety.inside(root / "in.md", root)
    assert not fs_safety.inside(root / "link.md", root)
    assert continuity.inside is fs_safety.inside


def _load_installer():
    path = REPO / "scripts" / "install-environment.py"
    if not path.exists():
        pytest.skip("installer script not available")
    spec = importlib.util.spec_from_file_location("install_environment_for_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_installer_read_denies_are_covered_by_is_secret_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    installer = _load_installer()
    for rule in installer.SECRET_DENY:
        inner = rule[rule.index("(") + 1 : -1]
        if inner.startswith("!"):
            continue
        sample = inner.replace("//**/*", "x").replace("/**", "/x").replace(".*", ".x")
        if inner.startswith("~/"):
            sample = str(tmp_path / sample[2:])
        assert fs_safety.is_secret_path(sample), (rule, sample)
        assert fs_safety.is_secret_path(
            sample.upper().replace(str(tmp_path).upper(), str(tmp_path))
        ), rule


PARITY_SAMPLES = [
    ".env",
    ".env.local",
    ".ENV",
    ".env.example",
    ".env.Sample",
    ".envrc",
    "a/b/server.pem",
    "k.KEY",
    "store.p12",
    "store.pfx",
    "secrets.json",
    "SECRETS.JSON",
    "credentials",
    "credentials.json",
    "credentials.md",
    "Credentials.RST",
    ".netrc",
    "id_rsa",
    "id_rsa.pub",
    "id_ed25519",
    "ID_ECDSA",
    ".git/config",
    "sub/.Git/HEAD",
    ".SSH/config",
    ".aws/credentials",
    "README.md",
    "docs/key-notes.md",
    "skills/understand/SKILL.md",
    "settings.json",
    ".claude.json",
    ".mcp.json",
]


def test_installer_secret_file_agrees_with_is_secret_path(tmp_path, monkeypatch):
    """The installer runs on python3.9 and cannot import this package, so it mirrors it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    installer = _load_installer()
    samples = PARITY_SAMPLES + [
        str(tmp_path / sub) for sub in (".ssh/known", ".AWS/x", ".config/gh/hosts.yml", "a.md")
    ]
    for sample in samples:
        assert installer.secret_file(sample) == fs_safety.is_secret_path(sample), sample
    # Quoted input: only the env check strips quotes, in both implementations.
    for sample in ("'.env'", '".env.local"', " .env ", "'id_rsa'", '"server.pem"', "'k.key"):
        assert installer.secret_file(sample) == fs_safety.is_secret_path(sample), sample
    root = tmp_path / ".git" / "checkout"
    for sample in (root / "docs/x.md", root / ".git/config"):
        assert installer.secret_file(sample, root) == fs_safety.is_secret_path(sample, root)


def test_installer_secret_constants_mirror_fs_safety(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    installer = _load_installer()
    assert installer.SECRET_FILE_SUFFIXES == fs_safety.SECRET_SUFFIXES
    assert installer.SECRET_FILE_NAMES == fs_safety.SECRET_NAMES
    assert installer.SECRET_FILE_PREFIXES == fs_safety.SECRET_PREFIXES
    assert installer.SECRET_DOC_SUFFIXES == fs_safety.DOC_SUFFIXES
    assert installer.SECRET_HOME_DIRS == fs_safety.SECRET_HOME_DIRS
    # fs_safety checks `.git` on its own; the installer folds it into one tuple.
    assert installer.SECRET_DIRS == (".git",) + fs_safety.SECRET_DIRECTORIES
    assert installer.ENV_FILE.pattern == secret_guard._ENV_FILE.pattern
    assert installer.ENV_TEMPLATE.pattern == secret_guard._ENV_TEMPLATE.pattern
    generated = []
    for suffix in fs_safety.SECRET_SUFFIXES:
        generated += ["a/x" + suffix, "x" + suffix.upper()]
    for name in fs_safety.SECRET_NAMES:
        generated += [name, "a/" + name.upper()]
    for prefix in fs_safety.SECRET_PREFIXES:
        generated += [prefix, prefix.upper() + ".pub"]
    for directory in (".git",) + fs_safety.SECRET_DIRECTORIES:
        generated += [directory + "/x", "a/" + directory.upper() + "/x"]
    for doc in fs_safety.DOC_SUFFIXES:
        generated += [
            "credentials" + doc,
            "Credentials" + doc.upper(),
            "credentials" + doc + ".bak",
        ]
    for sub in fs_safety.SECRET_HOME_DIRS:
        generated += [str(tmp_path.joinpath(*sub, "x")), str(tmp_path.joinpath(*sub).parent / "y")]
    for sample in generated:
        assert installer.secret_file(sample) == fs_safety.is_secret_path(sample), sample


def test_gitignore_guard_secret_patterns_are_covered_by_is_secret_path():
    guard = REPO / "home" / "hooks" / "gitignore-guard.sh"
    if not guard.exists():
        pytest.skip("gitignore guard not available")
    patterns = re.findall(r'^ensure "([^"]+)"', guard.read_text(), flags=re.MULTILINE)
    secret_patterns = [p for p in patterns if not p.startswith("!") and p not in {"_to_delete/"}]
    assert {".env", "*.pem", "*.key", "*.p12", "*.pfx", "secrets.json"} <= set(secret_patterns)
    for pattern in secret_patterns:
        sample = pattern.replace("*", "x")
        assert fs_safety.is_secret_path(sample), pattern
        assert fs_safety.is_secret_path(sample.upper()), pattern
