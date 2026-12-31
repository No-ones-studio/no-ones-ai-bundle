"""What never goes to a model outside this computer: the files that `.notoignore` lists, and text that looks like a key.

Both are taken out of the copy that an agent works in, so it cannot send what it does not have. The gateway takes keys out
of every request as well (gateway_launcher.Guard gets ``PATTERN``), because Hermes can read files outside its copy.
Only forms that a provider gives its keys are found. A password such as "hunter2" looks like any other word."""

import os
import re
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

FILENAME = ".notoignore"
# Before the project's own lines, so that a line such as `!.env` there takes one away again.
DEFAULTS = (
    ".env", ".env.*", "!.env.example", "!.env.sample", "!.env.template", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", ".git-credentials", ".pypirc", "credentials.json",
    "service-account*.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml", "*.tfstate", "*.tfstate.*",
)
MARK = "[REMOVED BY NOTOSTACK: looks like a secret]"
# Not a key that somebody made up for a test or an example.
_REAL = r"(?![\w./+-]*(?:[Ee]xample|EXAMPLE|0000|1234567|[Xx]{4}|(?i:fake|dummy|placeholder|your)))"
_ROW = r"[^A-Za-z0-9+/=]{1,12}(?:\d{1,6}[^A-Za-z0-9+/=]{1,3})?n?"  # between the rows of a key, also as an agent reads it, with line numbers
PATTERN = "|".join((
    r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----(?:" + _ROW + r"[A-Za-z0-9+/=]{40,})+(?:" + _ROW + r"[A-Za-z0-9+/=]{1,64})?",
    r"(?<![A-Za-z0-9])(?:"
    r"(?:AKIA|ASIA)" + _REAL + r"[0-9A-Z]{16}"
    r"|gh[pousr]_" + _REAL + r"[A-Za-z0-9]{36,}|github_pat_" + _REAL + r"\w{40,}|glpat-" + _REAL + r"[\w-]{20,}"
    r"|sk-" + _REAL + r"(?:(?:ant|proj|or|svcacct|admin)-[\w-]{24,}|[A-Za-z0-9]{40,})"
    r"|(?:sk|rk)_live_" + _REAL + r"[A-Za-z0-9]{20,}|whsec_" + _REAL + r"[A-Za-z0-9+/=]{24,}"
    r"|nvapi-" + _REAL + r"[\w-]{40,}|AIza" + _REAL + r"[\w-]{35}|gsk_" + _REAL + r"[A-Za-z0-9]{40,}"
    r"|hf_" + _REAL + r"[A-Za-z0-9]{30,}|npm_" + _REAL + r"[A-Za-z0-9]{36}|pypi-" + _REAL + r"[\w-]{50,}"
    r"|xox[abeoprs]-" + _REAL + r"[A-Za-z0-9-]{20,})",
))
_COARSE = ("PRIVATE KEY-----|AKIA|ASIA|gh[pousr]_|github_pat_|glpat-|sk-|[sr]k_live_|whsec_|nvapi-|AIza|gsk_|hf_|npm_|pypi-|xox[abeoprs]-")
_SECRET = re.compile(PATTERN)

Git = Callable[..., bytes]


def redact(text: str) -> str:
    return _SECRET.sub(MARK, text)


def _listed(git: Git, root: Path, index: Path, *which: str) -> list[str]:
    """The files that git finds with the lines of ``DEFAULTS`` and of the project's own list."""
    try:
        own = (root / FILENAME).read_bytes()
    except FileNotFoundError:
        own = b""
    rules = index.with_name("ignore")
    rules.write_bytes("\n".join([*DEFAULTS, ""]).encode() + own + f"\n/{FILENAME}\n".encode())
    names = git(root, "ls-files", *which, "--ignored", f"--exclude-from={rules}", "-z", index=index)
    return [os.fsdecode(name) for name in names.split(b"\0") if name]


def take_out(git: Git, root: Path, commit: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """The commit without the listed files, and with ``MARK`` for each key in the others. Also the names of both kinds.
    ``git`` is delegate._git. No branch points to the new commit, and the project is not touched."""
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        git(root, "read-tree", commit, index=index)
        listed = _listed(git, root, index, "--cached")
        for start in range(0, len(listed), 200):
            git(root, "--literal-pathspecs", "rm", "--cached", "--quiet", "-f", "--", *listed[start:start + 200], index=index)
        # Without --text, git leaves out what it takes for binary.
        found = git(root, "grep", "--cached", "-l", "-z", "-I", "-E", "-e", _COARSE, index=index, allowed=(0, 1))
        cleaned = [name for name in map(os.fsdecode, filter(None, found.split(b"\0"))) if _clean(git, root, index, name)]
        if not listed and not cleaned:
            return commit, (), ()
        tree = git(root, "write-tree", index=index).decode().strip()
    new = git(root, "commit-tree", tree, "-p", commit, "-m", "notostack: without private files").decode().strip()
    return new, tuple(name for name in listed if name != FILENAME), tuple(cleaned)


def _clean(git: Git, root: Path, index: Path, name: str) -> bool:
    mode, blob = git(root, "--literal-pathspecs", "ls-files", "--stage", "--", name, index=index).split(b"\t")[0].decode().split()[:2]
    if mode not in ("100644", "100755"):
        return False
    text = git(root, "cat-file", "blob", blob).decode("utf-8", "surrogateescape")
    clean = redact(text)
    if clean == text:
        return False
    new = git(root, "hash-object", "-w", "--stdin", stdin=clean.encode("utf-8", "surrogateescape")).decode().strip()
    git(root, "update-index", "--cacheinfo", mode, new, name, index=index)
    return True


def brings_mark(patch: bytes) -> bool:
    """Whether a change would write ``MARK`` into the project, where a key belongs."""
    mark = MARK.encode()
    return any(line.startswith(b"+") and mark in line for line in patch.split(b"\n"))


def new_files_kept_out(git: Git, root: Path, names: Sequence[str]) -> set[str]:
    """Which of these files, new to git, are listed."""
    if not names:
        return set()
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        return {*_listed(git, root, index, "--others")} & {*names}
