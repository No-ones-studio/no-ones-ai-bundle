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


def _key(start: str, letters: str, count: str) -> str:
    """A key of this form, but not one that somebody made up for a test or an example. Only the key itself is looked at."""
    made_up = "|".join(("example", "Example", "EXAMPLE", "0000", "1234567", "xxxx", "XXXX", "fake", "FAKE", "dummy", "DUMMY",
                        "placeholder", "PLACEHOLDER", "your", "YOUR"))
    return f"{start}(?!{letters}*(?:{made_up})){letters}{count}"


# Between the rows of a key, also as an agent reads it: indented, in quotes, with line numbers, in a diff.
_GAP = r"(?:(?!-----)[^A-Za-z0-9+/=]){1,80}"
_ROW = _GAP + r"(?:\d{1,6}" + _GAP + r")?n?"
_HEADER = _ROW + r"[A-Z][A-Za-z-]{2,20}: [^\n\\]{1,100}"  # such as `Proc-Type: 4,ENCRYPTED`
PATTERN = "|".join((
    r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----(?:" + _HEADER + r"){0,4}(?:" + _ROW + r"[A-Za-z0-9+/=]{40,})+(?:" + _ROW
    + r"[A-Za-z0-9+/=]{1,64})?",
    r"(?<![A-Za-z0-9])(?:" + "|".join((
        _key("(?:AKIA|ASIA)", "[0-9A-Z]", "{16}"), _key("gh[pousr]_", "[A-Za-z0-9]", "{36,}"), _key("github_pat_", r"\w", "{40,}"),
        _key("glpat-", r"[\w-]", "{20,}"), _key("sk-(?:ant|proj|or|svcacct|admin)-", r"[\w-]", "{24,}"), _key("sk-", "[A-Za-z0-9]", "{40,}"),
        _key("(?:sk|rk)_live_", "[A-Za-z0-9]", "{20,}"), _key("whsec_", "[A-Za-z0-9+/=]", "{24,}"), _key("nvapi-", r"[\w-]", "{40,}"),
        _key("AIza", r"[\w-]", "{35}"), _key("gsk_", "[A-Za-z0-9]", "{40,}"), _key("hf_", "[A-Za-z0-9]", "{30,}"),
        _key("npm_", "[A-Za-z0-9]", "{36}"), _key("pypi-", r"[\w-]", "{50,}"), _key("xox[abeoprs]-", "[A-Za-z0-9-]", "{20,}"),
    )) + ")",
))
_COARSE = ("PRIVATE KEY|AKIA|ASIA|gh[pousr]_|github_pat_|glpat-|sk-|[sr]k_live_|whsec_|nvapi-|AIza|gsk_|hf_|npm_|pypi-|xox[abeoprs]-")
TEXT_BYTES = 8000  # git's own rule: a file with a zero byte this early is no text
_SECRET = re.compile(PATTERN)

Git = Callable[..., bytes]


def redact(text: str) -> str:
    """The text with ``MARK`` in the place of each key."""
    return _SECRET.sub(MARK, text)


def _listed(git: Git, root: Path, index: Path, *which: str) -> list[str]:
    """The files that git finds with the lines of ``DEFAULTS`` and of the project's own list."""
    try:
        own = (root / FILENAME).read_bytes()
    except FileNotFoundError:
        own = b""
    rules = index.with_name("ignore")
    rules.write_bytes("\n".join([*DEFAULTS, ""]).encode() + own + f"\n/{FILENAME}\n".encode())
    names = git(root, "-c", "core.ignorecase=true", "ls-files", *which, "--ignored", f"--exclude-from={rules}", "-z", index=index)
    return [os.fsdecode(name) for name in names.split(b"\0") if name]


def take_out(git: Git, root: Path, commit: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """The commit without the listed files, and with ``MARK`` for each key in the others. Also the names of both kinds.
    ``git`` is delegate._git. No branch points to the new commit, and the project is not touched."""
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        git(root, "read-tree", commit, index=index)
        listed = _listed(git, root, index, "--cached")
        listed += [name for name in _filtered(git, root, index) if name not in listed]
        if listed:
            git(root, "update-index", "--force-remove", "-z", "--stdin", stdin=b"\0".join(map(os.fsencode, listed)) + b"\0", index=index)
        found = git(root, "grep", "--cached", "--no-color", "--no-recurse-submodules", "-l", "-z", "-a", "-E", "-e", _COARSE,
                    index=index, allowed=(0, 1))
        cleaned = [name for name in map(os.fsdecode, filter(None, found.split(b"\0"))) if _clean(git, root, index, name)]
        if not listed and not cleaned:
            return commit, (), ()
        tree = git(root, "write-tree", index=index).decode().strip()
    # Without a parent: else `git show` prints what was taken out.
    new = git(root, "commit-tree", tree, "-m", "notostack: without private files").decode().strip()
    return new, tuple(name for name in listed if name != FILENAME), tuple(cleaned)


def _filtered(git: Git, root: Path, index: Path) -> list[str]:
    """Files that git stores in another form than it writes them, when they are encrypted there or hold a key."""
    names = git(root, "ls-files", "-z", index=index)
    parts = git(root, "check-attr", "--cached", "-z", "--stdin", "filter", stdin=names, index=index).split(b"\0") if names else []
    found = []
    for name, value in zip(map(os.fsdecode, parts[::3]), parts[2::3]):
        if value in (b"unspecified", b"unset", b"set", b""):
            continue
        # ponytail: one process for each filtered file; `cat-file --batch` when a project with thousands of them is slow
        if b"crypt" not in value:
            blob = _entry(git, root, index, name)[1]
            text = git(root, "cat-file", "--filters", f"--path={name}", blob, index=index).decode("utf-8", "surrogateescape")
            if redact(text) == text:
                continue
        found.append(name)
    return found


def _entry(git: Git, root: Path, index: Path, name: str) -> tuple[str, str]:
    mode, blob = git(root, "--literal-pathspecs", "ls-files", "--stage", "--", name, index=index).split(b"\t")[0].decode().split()[:2]
    return mode, blob


def _clean(git: Git, root: Path, index: Path, name: str) -> bool:
    mode, blob = _entry(git, root, index, name)
    if mode not in ("100644", "100755"):
        return False
    data = git(root, "cat-file", "blob", blob)
    text = data.decode("utf-8", "surrogateescape")
    clean = redact(text)
    if clean == text or b"\0" in data[:TEXT_BYTES]:
        return False
    new = git(root, "hash-object", "-w", "--stdin", stdin=clean.encode("utf-8", "surrogateescape")).decode().strip()
    git(root, "update-index", "--cacheinfo", mode, new, name, index=index)
    return True


def brings_mark(patch: bytes) -> bool:
    """Whether a change would write ``MARK`` into the project, where a key belongs."""
    mark = MARK.encode()
    return any(line.startswith(b"+") and mark in line for line in patch.split(b"\n"))


def listed_names(git: Git, root: Path, names: Sequence[str]) -> set[str]:
    """Which of these names are listed, whether such files exist or not."""
    if not names:
        return set()
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        empty = git(root, "hash-object", "-w", "--stdin").decode().strip()
        entries = b"\0".join(f"100644 {empty}\t".encode() + os.fsencode(name) for name in dict.fromkeys(names)) + b"\0"
        git(root, "update-index", "-z", "--index-info", stdin=entries, index=index)
        return {*_listed(git, root, index, "--cached")}


def new_files_kept_out(git: Git, root: Path, names: Sequence[str]) -> set[str]:
    """Which of these files, new to git, are listed."""
    if not names:
        return set()
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory, "index")
        return {*_listed(git, root, index, "--others")} & {*names}
