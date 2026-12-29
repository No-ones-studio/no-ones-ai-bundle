"""Add-ons: optional tools, skills, plugins, agents and presets, each described by one JSON file and never by code.

An add-on is a list of parts, and each kind of part (``KINDS``) knows how to look, turn itself on and undo itself. The
shipped ones are in ``data/addons``; one the user added is in ``<home>/addons/NAME`` (docs/ADDONS.md has the format).
Nothing is ever read from the project a command runs in. ``<home>/addons/state.json`` holds what was done, with the part
as it was then, so that undoing needs no definition. Nothing here asks or prints (addons_cli.py does).
"""

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from notostack import settings, shared_rules
from notostack.agents import AGENTS, HERMES, Agent, agent_root
from notostack.ccusage import MACHINES, SYSTEMS
from notostack.claude_hooks import SETTINGS_FILENAME
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.free_tier import project_root
from notostack.jsonkey import parse_object, remove_json_key_in_file, set_json_key_in_file
from notostack.manifest import PINNED_VERSION_PATTERN, OwnedBlock, update_manifest
from notostack.markers import block_style, remove_block, upsert_block
from notostack.registry import LICENSE_URL_PREFIX, ToolSpec, load_bundled_registry
from notostack.skills import fetch_commit
from notostack.textfile import apply_to_file

FORMAT = 1
DIRNAME = "addons"
FILENAME = "addon.json"
STATE_FILENAME = "state.json"
CATALOG_DIRNAME = "_catalog"  # not a possible name of an add-on
MARKETPLACE = "notostack-addons"
SHIPPED = Path(__file__).with_name("data") / DIRNAME
ON, OFF, MISSING, OLD, ABSENT = "on", "off", "not installed", "update available", "not for this computer"
USER, PROJECT = SCOPES = ("user", "project")
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
PLACE = re.compile(r"\{(\w+)\}")
COMMAND_TIMEOUT_SECONDS = 1_800
MAX_FILE_BYTES = 200_000_000

Json = dict[str, Any]


class AddonsError(Exception):
    pass


@dataclass(frozen=True)
class Addon:
    name: str
    title: str
    about: str
    scope: str
    parts: tuple[Json, ...]
    agents: Mapping[str, Agent]
    folder: Path  # holds the files that parts name
    is_shipped: bool
    version: str | None = None
    license: str | None = None
    license_url: str | None = None
    platforms: tuple[str, ...] = ()
    suggest_from_files: int | None = None

    @property
    def spec(self) -> ToolSpec | None:
        """What the license question shows; None when it installs nothing of someone else's."""
        if self.license is None:
            return None
        return ToolSpec(self.name, self.version, self.license, self.license_url, needs_node=False)


def run_command(args: Sequence[str], cwd: Path | None) -> None:
    """One command of an add-on, without a shell and without input, so it cannot stop at a question."""
    env = {**os.environ, "PATH": os.pathsep.join([os.environ.get("PATH", ""), str(bin_dir())])}
    try:
        done = subprocess.run(list(args), cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=COMMAND_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AddonsError(f"{' '.join(args)}: {type(exc).__name__}") from None
    if done.returncode:
        raise AddonsError(f"{' '.join(args)} failed (exit {done.returncode}): {(done.stderr or done.stdout).strip()[-600:]}")


@dataclass(frozen=True)
class Env:
    """Where the parts of one add-on work, and what they use to do it."""

    home: Path
    claude: Path
    fetch: Callable[[str], bytes]
    change_settings: Callable[[Mapping[str, Any]], Any]
    project: Path | None = None
    folder: Path = SHIPPED
    agents: Mapping[str, Agent] = field(default_factory=lambda: AGENTS)
    run: Callable[[Sequence[str], Path | None], None] = run_command
    fetch_repo: Callable[[str, str, Path], None] = fetch_commit

    def root(self, name: str) -> Path:
        return agent_root(self.agents[name], self.claude)

    def fill(self, text: str, part: Json) -> str:
        places = {"user": str(Path.home()), "project": str(self.project)}
        if "agent" in part:
            places["root"] = str(self.root(part["agent"]))
        return PLACE.sub(lambda found: places[found[1]], text)


def bin_dir() -> Path:
    """Where `uv tool install` puts commands, notostack's own included."""
    configured = os.environ.get("UV_TOOL_BIN_DIR") or os.environ.get("XDG_BIN_HOME")
    return Path(configured) if configured else Path.home() / ".local" / "bin"


def find_command(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name, path=str(bin_dir()))


def _command(name: str) -> str:
    found = find_command(name)
    if found is None:
        raise AddonsError(f"the {name} command is not on PATH")
    return found


def _platform() -> str:
    return f"{SYSTEMS.get(platform.system())}-{MACHINES.get(platform.machine().lower())}"


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


# Checks of a definition. Each message names the place, because contributors read them.

def _object(value: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> Json:
    if not isinstance(value, dict):
        raise AddonsError(f"{where} must be an object")
    missing, unknown = set(required) - value.keys(), value.keys() - set(required) - set(optional)
    if missing or unknown:
        raise AddonsError(f"{where}: " + "; ".join(
            f"{what} {', '.join(sorted(names))}" for what, names in (("missing", missing), ("unknown", unknown)) if names))
    return value


def _text(value: Any, where: str, pattern: re.Pattern[str] | None = None, is_multiline: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or (pattern and pattern.fullmatch(value) is None):
        raise AddonsError(f"{where} must be text{f' of the form {pattern.pattern}' if pattern else ''}")
    if any(ord(char) < 32 and not (is_multiline and char in "\n\t") or ord(char) == 127 for char in value):
        raise AddonsError(f"{where} must not have control characters")  # it could hide a line of the plan
    return value


def _relative(value: Any, where: str) -> str:
    _text(value, where)
    for flavour in (PurePosixPath, PureWindowsPath):
        path = flavour(value)
        if path.anchor or ".." in path.parts or not path.parts:
            raise AddonsError(f"{where} must be a path inside its folder, got {value!r}")
    return value


def _https(value: Any, where: str) -> str:
    if not _text(value, where).startswith(LICENSE_URL_PREFIX):
        raise AddonsError(f"{where} must start with {LICENSE_URL_PREFIX}")
    return value


def _places(text: str, where: str, allowed: frozenset[str]) -> None:
    for name in PLACE.findall(text):
        if name not in allowed:
            raise AddonsError(f"{where}: {{{name}}} is not known here; there is {', '.join(sorted(allowed))}")


def _commands(value: Any, where: str, allowed: frozenset[str]) -> None:
    if not isinstance(value, list) or not value:
        raise AddonsError(f"{where} must be a list of commands")
    for command in value:
        if not isinstance(command, list) or not command:
            raise AddonsError(f"{where}: each command is a list of words, for example [\"tool\", \"install\"]")
        for word in command:
            _places(_text(word, where), where, allowed)


# The kinds of parts. ``made`` is what an earlier `turn_on` returned, and None when notostack did nothing.

class Kind:
    fields: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())  # required, optional
    needs_agent = False
    is_program = False  # stays when the add-on is only switched off

    def check(self, part: Json, where: str, places: frozenset[str]) -> None: ...

    def is_foreign(self, part: Json) -> bool:
        """It brings software of someone else, so there must be a license to accept."""
        return False

    def state(self, part: Json, env: Env, made: Json | None) -> str: ...

    def plan_on(self, part: Json, env: Env, made: Json | None) -> list[str]: ...

    def turn_on(self, part: Json, env: Env, made: Json | None, keep: Callable[[Json], None]) -> Json: ...

    def plan_off(self, part: Json, env: Env, made: Json | None, is_removal: bool) -> list[str]: ...

    def turn_off(self, part: Json, env: Env, made: Json | None, is_removal: bool) -> None: ...


class Program(Kind):
    """A command on PATH: downloaded and checked against its SHA-256, or installed by another installer."""

    fields = (("command",), ("downloads", "install", "remove"))
    is_program = True

    def check(self, part, where, places):
        _text(part["command"], f"{where}.command", re.compile(r"[A-Za-z0-9._-]+"))
        if ("downloads" in part) == ("install" in part) or ("install" in part) != ("remove" in part):
            raise AddonsError(f"{where} needs either downloads, or install and remove")
        if "install" in part:
            for name in ("install", "remove"):
                _commands(part[name], f"{where}.{name}", frozenset())
            return
        if not isinstance(part["downloads"], dict) or not part["downloads"]:
            raise AddonsError(f"{where}.downloads must be an object")
        for target, entry in part["downloads"].items():
            here = f"{where}.downloads.{target}"
            if target not in {f"{system}-{machine}" for system in SYSTEMS.values() for machine in MACHINES.values()}:
                raise AddonsError(f"{here}: a platform is for example linux-x64, darwin-arm64 or win32-x64")
            _object(entry, here, ("url", "sha256", "member"))
            _https(entry["url"], f"{here}.url")
            _text(entry["sha256"], f"{here}.sha256", SHA256)
            _relative(entry["member"], f"{here}.member")

    def is_foreign(self, part):
        return True

    def state(self, part, env, made):
        if find_command(part["command"]):
            return OLD if made and made["source"] != self._source(part) else ON
        return ABSENT if "downloads" in part and _platform() not in part["downloads"] else MISSING

    def _source(self, part: Json) -> Any:
        return part["install"] if "install" in part else part["downloads"][_platform()]["sha256"]

    def _target(self, part: Json) -> Path:
        return bin_dir() / (part["command"] + (".exe" if os.name == "nt" else ""))

    def plan_on(self, part, env, made):
        if "install" in part:
            return [f"run {' '.join(command)}" for command in part["install"]]
        entry = part["downloads"][_platform()]
        is_on_path = str(bin_dir()) in os.environ.get("PATH", "").split(os.pathsep)
        return [f"download {entry['url']} (SHA-256 pinned) and put {entry['member']} at {self._target(part)}",
                *([] if is_on_path else [f"note: {bin_dir()} is not on your PATH; add it, or agents will not find the command"])]

    def turn_on(self, part, env, made, keep):
        if "install" in part:
            for command in part["install"]:
                env.run([_command(command[0]), *command[1:]], None)
            _command(part["command"])
            return {"source": self._source(part)}
        entry, target = part["downloads"][_platform()], self._target(part)
        content = env.fetch(entry["url"])
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise AddonsError(f"{entry['url']} does not have the pinned SHA-256; nothing was installed")
        program = _member(content, entry["url"], entry["member"])
        if target.exists() and not made:
            raise AddonsError(f"{target} exists and is not notostack's")
        target.parent.mkdir(parents=True, exist_ok=True)
        done = {"path": str(target), "source": self._source(part)}
        keep(done)
        new = target.with_name(f"{target.name}.new")  # the old one may be running
        new.write_bytes(program)
        new.chmod(0o755)
        new.replace(target)
        return done

    def plan_off(self, part, env, made, is_removal):
        if not is_removal:
            return []
        if "remove" in part:
            return [f"run {' '.join(command)}" for command in part["remove"]]
        if made:
            return [f"delete {made['path']}"]
        found = find_command(part["command"])
        return [f"delete {found} (you installed it without notostack)" if found == str(self._target(part))
                else f"leave {found}: remove it the way you installed it"]

    def turn_off(self, part, env, made, is_removal):
        if not is_removal:
            return
        if "remove" in part:
            for command in part["remove"]:
                env.run([_command(command[0]), *command[1:]], None)
        elif made or find_command(part["command"]) == str(self._target(part)):
            (Path(made["path"]) if made else self._target(part)).unlink(missing_ok=True)


def _member(content: bytes, url: str, member: str) -> bytes:
    try:
        if url.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(content)) as archive, archive.open(member) as found:
                data = found.read(MAX_FILE_BYTES + 1)
        elif url.endswith((".tar.gz", ".tgz")):
            with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as archive:
                data = archive.extractfile(member).read(MAX_FILE_BYTES + 1)
        else:
            data = content
    except (tarfile.TarError, zipfile.BadZipFile, KeyError, AttributeError, EOFError, OSError) as exc:
        raise AddonsError(f"{url} has no {member}: {exc}") from None
    if len(data) > MAX_FILE_BYTES:
        raise AddonsError(f"{member} in {url} is too large")
    return data


class Command(Kind):
    """A tool's own set-up commands, with a file that shows whether it is set up."""

    fields = (("on", "off", "check"), ("remove",))
    needs_agent = True

    def check(self, part, where, places):
        for name in ("on", "off", *(("remove",) if "remove" in part else ())):
            _commands(part[name], f"{where}.{name}", places)
        found = _object(part["check"], f"{where}.check", ("file",), ("contains",))
        _places(_text(found["file"], f"{where}.check.file"), f"{where}.check.file", places)
        if "contains" in found:
            _text(found["contains"], f"{where}.check.contains")

    def state(self, part, env, made):
        try:
            text = Path(env.fill(part["check"]["file"], part)).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return OFF
        return ON if part["check"].get("contains", "") in text else OFF

    def _filled(self, part: Json, env: Env, name: str) -> list[list[str]]:
        return [[env.fill(word, part) for word in command] for command in part[name]]

    def _run(self, part: Json, env: Env, name: str) -> None:
        for command in self._filled(part, env, name):
            env.run([_command(command[0]), *command[1:]], env.project)

    def plan_on(self, part, env, made):
        return [f"run {' '.join(command)}" for command in self._filled(part, env, "on")]

    def turn_on(self, part, env, made, keep):
        keep({})  # the first command may work and the second fail
        self._run(part, env, "on")
        if self.state(part, env, {}) != ON:
            raise AddonsError(f"{' '.join(part['on'][-1])} ran, but {env.fill(part['check']['file'], part)} does not show it")
        return {}

    def plan_off(self, part, env, made, is_removal):
        name = "remove" if is_removal and "remove" in part else "off"
        return [f"run {' '.join(command)}" for command in self._filled(part, env, name)]

    def turn_off(self, part, env, made, is_removal):
        self._run(part, env, "remove" if is_removal and "remove" in part else "off")


class ClaudePlugin(Kind):
    """A Claude Code plugin from one commit of a repository. One the user has from elsewhere is only switched."""

    fields = (("plugin", "repo", "commit"), ())

    def check(self, part, where, places):
        _text(part["plugin"], f"{where}.plugin", re.compile(r"[A-Za-z0-9._-]+"))
        _text(part["repo"], f"{where}.repo", REPO)
        _text(part["commit"], f"{where}.commit", COMMIT)

    def is_foreign(self, part):
        return True

    def _known(self, part: Json, env: Env) -> dict[str, bool]:
        path = env.claude / SETTINGS_FILENAME
        enabled = parse_object(path.read_bytes().decode("utf-8")).get("enabledPlugins") if path.exists() else {}
        return {key: bool(value) for key, value in (enabled if isinstance(enabled, dict) else {}).items()
                if key.startswith(f"{part['plugin']}@")}

    def state(self, part, env, made):
        if not env.claude.is_dir():
            return ABSENT
        known = self._known(part, env)
        if made and made.get("commit") not in (None, part["commit"]):
            return OLD
        return ON if any(known.values()) else OFF if known else MISSING

    def _present(self, part: Json, env: Env, made: Json | None) -> str | None:
        """The plugin that only has to be switched on: the user's own copy, or ours of this same commit."""
        known, ours = self._known(part, env), f"{part['plugin']}@{MARKETPLACE}"
        if made and made["commit"] == part["commit"] and ours in known:
            return ours
        return next((key for key in known if key != ours), None)

    def plan_on(self, part, env, made):
        present = self._present(part, env, made)
        if present:
            return [f"switch on the Claude Code plugin {present}"]
        return [f"install the Claude Code plugin {part['plugin']}@{MARKETPLACE} (from {part['repo']}, commit "
                f"{part['commit'][:12]})"]

    def turn_on(self, part, env, made, keep):
        claude, present, ours = _command("claude"), self._present(part, env, made), f"{part['plugin']}@{MARKETPLACE}"
        if present:
            env.run([claude, "plugin", "enable", present], None)
            return {"id": present, "commit": part["commit"] if present == ours else None}
        _write_catalog(env, part)
        env.run([claude, "plugin", "marketplace", "add", str((env.home / DIRNAME / CATALOG_DIRNAME).resolve())], None)
        if ours in self._known(part, env):  # of another commit
            env.run([claude, "plugin", "uninstall", ours], None)
        env.run([claude, "plugin", "install", ours], None)
        return {"id": ours, "commit": part["commit"]}

    def _id(self, part: Json, env: Env, made: Json | None) -> str:
        return made["id"] if made else next((key for key, value in self._known(part, env).items() if value), part["plugin"])

    def _uninstalls(self, made: Json | None, is_removal: bool) -> bool:
        return bool(is_removal and made and made["commit"])

    def plan_off(self, part, env, made, is_removal):
        return [f"{'uninstall' if self._uninstalls(made, is_removal) else 'switch off'} the Claude Code plugin "
                f"{self._id(part, env, made)}"]

    def turn_off(self, part, env, made, is_removal):
        claude, plugin_id = _command("claude"), self._id(part, env, made)
        if not self._uninstalls(made, is_removal):
            if self._known(part, env).get(plugin_id):
                env.run([claude, "plugin", "disable", plugin_id], None)
            return
        if plugin_id in self._known(part, env):
            env.run([claude, "plugin", "uninstall", plugin_id], None)
        if not _write_catalog(env, part, is_removal=True):
            env.run([claude, "plugin", "marketplace", "remove", MARKETPLACE], None)
            shutil.rmtree(env.home / DIRNAME / CATALOG_DIRNAME, ignore_errors=True)


def _write_catalog(env: Env, part: Json, is_removal: bool = False) -> bool:
    """Put the plugin in the one catalog of all add-ons, or take it out. False when none is left."""
    path = env.home / DIRNAME / CATALOG_DIRNAME / ".claude-plugin" / "marketplace.json"
    try:
        plugins = json.loads(path.read_text(encoding="utf-8"))["plugins"]
    except (OSError, ValueError, KeyError, TypeError):
        plugins = []
    plugins = [plugin for plugin in plugins if plugin["name"] != part["plugin"]]
    if not is_removal:
        plugins.append({"name": part["plugin"], "description": f"From {part['repo']}",
                        "source": {"source": "github", "repo": part["repo"], "sha": part["commit"]}})
    atomic_write_text(path, json.dumps({
        "name": MARKETPLACE, "owner": {"name": "notostack"},
        "metadata": {"description": "Plugins of notostack add-ons, each pinned to one commit"}, "plugins": plugins,
    }, indent=2) + "\n")
    return bool(plugins)


class Files(Kind):
    """Files and folders for an agent, such as skills: from one commit of a repository, or from beside the definition."""

    fields = (("copy",), ("repo", "commit"))
    needs_agent = True

    def check(self, part, where, places):
        if ("repo" in part) != ("commit" in part):
            raise AddonsError(f"{where} needs both repo and commit, or neither")
        if "repo" in part:
            _text(part["repo"], f"{where}.repo", REPO)
            _text(part["commit"], f"{where}.commit", COMMIT)
        if not isinstance(part["copy"], dict) or not part["copy"]:
            raise AddonsError(f"{where}.copy must be an object: from, to")
        for source, target in part["copy"].items():
            _relative(source, f"{where}.copy")
            _relative(target, f"{where}.copy.{source}")

    def is_foreign(self, part):
        return "repo" in part

    def _targets(self, part: Json, env: Env) -> dict[str, Path]:
        return {source: env.root(part["agent"]) / target for source, target in part["copy"].items()}

    def _source(self, part: Json, env: Env) -> str:
        """What tells one version of the files from another."""
        if "repo" in part:
            return part["commit"]
        found = hashlib.sha256()
        for source in part["copy"]:
            for path in _tree(env.folder / source):
                found.update(f"{path.relative_to(env.folder).as_posix()}\0".encode() + path.read_bytes() + b"\0")
        return found.hexdigest()

    def state(self, part, env, made):
        targets = self._targets(part, env).values()
        if not all(path.exists() for path in targets):
            return MISSING
        return OLD if made and made["paths"] and made["source"] != self._source(part, env) else ON

    def _to_copy(self, part: Json, env: Env, made: Json | None) -> dict[str, Path]:
        ours = set(made["paths"]) if made else set()
        return {source: path for source, path in self._targets(part, env).items() if not path.exists() or str(path) in ours}

    def plan_on(self, part, env, made):
        origin = f"{part['repo']}, commit {part['commit'][:12]}" if "repo" in part else str(env.folder)
        copies = self._to_copy(part, env, made)
        return [f"copy {source} to {path} (from {origin})" if source in copies
                else f"leave {path} as it is: it is not notostack's" for source, path in self._targets(part, env).items()]

    def turn_on(self, part, env, made, keep):
        copies = self._to_copy(part, env, made)
        paths = [str(path) for path in copies.values()]
        with tempfile.TemporaryDirectory(prefix="notostack-") as directory:
            folder = env.folder
            if "repo" in part:
                folder = Path(directory)
                env.fetch_repo(part["repo"], part["commit"], folder)
            for source in copies:
                _tree(folder / source)  # before anything is written
            keep({"paths": paths, "source": None})
            for source, path in copies.items():
                _remove(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                copy_tree(folder / source, path)
        return {"paths": paths, "source": self._source(part, env)}

    def plan_off(self, part, env, made, is_removal):
        if made:
            return [f"delete {path}" for path in made["paths"]]
        return [f"leave {path}: it is not notostack's" for path in self._targets(part, env).values()]

    def turn_off(self, part, env, made, is_removal):
        for path in made["paths"] if made else ():
            _remove(Path(path))


def _tree(source: Path) -> list[Path]:
    """Every file of it. A link could bring in a file from elsewhere on this computer, so there may be none."""
    found = [source, *(sorted(source.rglob("*")) if source.is_dir() and not source.is_symlink() else ())]
    if not source.exists() and not source.is_symlink():
        raise AddonsError(f"{source} does not exist")
    for path in found:
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise AddonsError(f"{path} is a link or a special file, which an add-on cannot have")
    return [path for path in found if path.is_file()]


def copy_tree(source: Path, target: Path) -> None:
    files = _tree(source)
    if source.is_file():
        shutil.copyfile(source, target)
        return
    for path in files:
        to = target / path.relative_to(source)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, to)


class Rules(Kind):
    """Text for an agent's own instructions file, in a marked block. ``template: routing`` is notostack's own advice,
    which is how an agent that notostack does not know gets it."""

    fields = ((), ("text", "file", "template"))
    needs_agent = True

    def check(self, part, where, places):
        given = [name for name in ("text", "file", "template") if name in part]
        if len(given) != 1:
            raise AddonsError(f"{where} needs one of text, file or template")
        if given == ["template"] and part["template"] != shared_rules.BLOCK_ID:
            raise AddonsError(f"{where}.template can only be {shared_rules.BLOCK_ID!r}")
        if given == ["file"]:
            _relative(part["file"], f"{where}.file")
        if given == ["text"]:
            _text(part["text"], f"{where}.text", is_multiline=True)

    def _path(self, part: Json, env: Env) -> Path:
        return env.root(part["agent"]) / env.agents[part["agent"]].rules_file

    def _body(self, part: Json, env: Env) -> str:
        if "template" in part:
            return shared_rules.render(env.home, part["agent"])
        if "file" in part:
            path = env.folder / part["file"]
            _tree(path)
            return path.read_text(encoding="utf-8-sig").rstrip("\n")
        return part["text"].rstrip("\n")

    def _texts(self, part: Json, env: Env) -> tuple[Path, str, str]:
        path = self._path(part, env)
        before = path.read_bytes().decode("utf-8") if path.exists() else ""
        if part["agent"] == HERMES and not before.strip():
            raise AddonsError(f"{path} is missing or empty; start `hermes` once to create it")
        return path, before, upsert_block(before, part["block"], self._body(part, env), block_style(path))

    def state(self, part, env, made):
        path = self._path(part, env)
        before = path.read_bytes().decode("utf-8") if path.exists() else ""
        if remove_block(before, part["block"], block_style(path)) == before:
            return OFF
        return ON if self._texts(part, env)[2] == before else OLD

    def plan_on(self, part, env, made):
        path, _, _ = self._texts(part, env)
        return [f"put this in {path}:", *(f"  | {line}" for line in self._body(part, env).splitlines())]

    def turn_on(self, part, env, made, keep):
        path, before, after = self._texts(part, env)
        created = made["created"] if made else not path.exists()
        keep({"path": str(path), "created": created})
        apply_to_file(path, lambda _: after)
        block = OwnedBlock(path=str(path), block_id=part["block"], created_file=created)
        update_manifest(env.home, lambda m: replace(m, blocks=(*self._others(m, block), block)))
        return {"path": str(path), "created": created}

    def _others(self, manifest: Any, block: OwnedBlock) -> tuple[OwnedBlock, ...]:
        return tuple(b for b in manifest.blocks if (b.path, b.block_id) != (block.path, block.block_id))

    def plan_off(self, part, env, made, is_removal):
        return [f"take its text out of {made['path'] if made else self._path(part, env)}"]

    def turn_off(self, part, env, made, is_removal):
        path = Path(made["path"]) if made else self._path(part, env)
        block = OwnedBlock(path=str(path), block_id=part["block"], created_file=bool(made and made["created"]))
        shared_rules.remove_owned(block)
        update_manifest(env.home, lambda m: replace(m, blocks=self._others(m, block)))


class Preset(Kind):
    """Values for the settings of notostack: a workflow in one step."""

    fields = (("values",), ())

    def check(self, part, where, places):
        if not isinstance(part["values"], dict) or not part["values"]:
            raise AddonsError(f"{where}.values must be an object")
        for name, value in part["values"].items():
            try:
                settings.check(name, value)
            except settings.SettingsError as exc:
                raise AddonsError(f"{where}.values: {exc}") from None

    def _values(self, part: Json) -> dict[str, Any]:
        return {name: settings.check(name, value) for name, value in part["values"].items()}

    def state(self, part, env, made):
        now = settings.read(env.home)
        return ON if all(now[name] == value for name, value in self._values(part).items()) else OFF

    def plan_on(self, part, env, made):
        now = settings.read(env.home)
        return [f"setting {name}: {settings.text(name, now[name]) or 'none'} becomes {settings.text(name, value) or 'none'}"
                for name, value in self._values(part).items() if now[name] != value]

    def turn_on(self, part, env, made, keep):
        now, values = settings.read(env.home), self._values(part)
        before = {**{name: now[name] for name in values}, **(made["before"] if made else {})}
        keep({"before": before})
        env.change_settings(values)
        return {"before": before}

    def _back(self, part: Json, env: Env, made: Json | None) -> dict[str, Any]:
        """The values that are still the preset's, with what they were before (else the default)."""
        now, before = settings.read(env.home), made["before"] if made else {}
        return {name: before.get(name, settings.DEFAULTS[name]) for name, value in self._values(part).items()
                if now[name] == value}

    def plan_off(self, part, env, made, is_removal):
        return [f"setting {name}: back to {settings.text(name, value) or 'none'}"
                for name, value in self._back(part, env, made).items()]

    def turn_off(self, part, env, made, is_removal):
        env.change_settings(self._back(part, env, made))


class ClaudeSkills(Kind):
    """The skills that are switched off in Claude Code's settings (`/skills`), and the ones of the claude.ai account."""

    fields = ((), ())
    OVERRIDES, SYNC = "skillOverrides", "syncClaudeAiSkills"

    def _found(self, env: Env) -> tuple[dict[str, Any], list[str], bool]:
        path = env.claude / SETTINGS_FILENAME
        data = parse_object(path.read_bytes().decode("utf-8")) if path.exists() else {}
        overrides = data.get(self.OVERRIDES)
        overrides = overrides if isinstance(overrides, dict) else {}
        return overrides, [name for name, value in overrides.items() if value == "off"], data.get(self.SYNC) is False

    def state(self, part, env, made):
        if not env.claude.is_dir():
            return ABSENT
        _, off, has_no_sync = self._found(env)
        return OFF if off or has_no_sync else ON if made else ABSENT  # without a memory there is nothing to switch

    def plan_on(self, part, env, made):
        _, off, has_no_sync = self._found(env)
        return [*([f"switch on {len(off)} skills in Claude Code: {', '.join(off)}"] if off else []),
                *(["let Claude Code load the skills of your claude.ai account again"] if has_no_sync else [])]

    def turn_on(self, part, env, made, keep):
        overrides, off, has_no_sync = self._found(env)
        made = {"skills": sorted({*(made or {}).get("skills", ()), *off}),
                "sync": has_no_sync or bool(made and made["sync"])}
        keep(made)
        path, kept = env.claude / SETTINGS_FILENAME, {k: v for k, v in overrides.items() if k not in off}
        if off and kept:
            set_json_key_in_file(path, self.OVERRIDES, kept)
        elif off:
            remove_json_key_in_file(path, self.OVERRIDES)
        if has_no_sync:
            remove_json_key_in_file(path, self.SYNC)
        return made

    def plan_off(self, part, env, made, is_removal):
        if not made:
            return []
        return [*([f"switch off again in Claude Code: {', '.join(made['skills'])}"] if made["skills"] else []),
                *(["stop loading new skills of your claude.ai account"] if made["sync"] else [])]

    def turn_off(self, part, env, made, is_removal):
        if not made:
            raise AddonsError("choose the skills to switch off in Claude Code with /skills; notostack can then switch "
                              "them on and off together")
        path = env.claude / SETTINGS_FILENAME
        if made["skills"]:
            set_json_key_in_file(path, self.OVERRIDES, {**self._found(env)[0], **dict.fromkeys(made["skills"], "off")})
        if made["sync"]:
            set_json_key_in_file(path, self.SYNC, False)


class McpServers(Kind):
    """The MCP servers of the Developer Toolkit, in one environment of their own, connected to the MCP clients found here.

    What the servers save is in ``servers/NAME/data``, and stays when the rest is updated or removed.
    """

    fields = (("servers", "clients"), ())
    FOLDER = "developer-toolkit"
    MARK = "notostack-developer-toolkit"  # in every entry of ours, see clients.py
    LABELS = {"claude-code": "Claude Code", "codex": "Codex CLI", "opencode": "OpenCode", "vscode": "VS Code",
              "hermes": "Hermes"}

    def check(self, part, where, places):
        known = {path.parent.name for path in (SHIPPED / self.FOLDER / "servers").glob("*/server.py")}
        for key, allowed in (("servers", known), ("clients", set(self.LABELS))):
            names = part[key]
            if not isinstance(names, list) or not names or len(set(map(str, names))) != len(names) or not set(map(str, names)) <= allowed:
                raise AddonsError(f"{where}.{key} must be a list with some of: {', '.join(sorted(allowed))}")

    def is_foreign(self, part):
        return True

    def _target(self, env: Env) -> Path:
        return env.home / self.FOLDER

    def _python(self, env: Env) -> Path:
        return self._target(env) / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def _source(self) -> str:
        found = hashlib.sha256()
        for path in _tree(SHIPPED / self.FOLDER):
            if "__pycache__" not in path.parts:
                found.update(f"{path.relative_to(SHIPPED).as_posix()}\0".encode() + path.read_bytes() + b"\0")
        return found.hexdigest()

    def _configs(self, part: Json, env: Env) -> dict[str, Path]:
        """The settings file of each client that is on this computer."""
        user = Path.home()
        config = Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config")
        claude = user if env.claude == user / ".claude" else env.claude
        files = {"claude-code": (env.claude, claude / ".claude.json"),
                 "codex": (env.root("codex"), env.root("codex") / "config.toml"),
                 "opencode": (config / "opencode", config / "opencode" / "opencode.json"),
                 "vscode": (config / "Code" / "User", config / "Code" / "User" / "mcp.json"),
                 "hermes": (env.root("hermes"), env.root("hermes") / "config.yaml")}
        return {client: files[client][1] for client in part["clients"] if files[client][0].is_dir()}

    def _is_plain(self, path: Path) -> bool:
        """Whether it can be written back without losing anything: JSON with comments cannot."""
        if path.suffix != ".json" or not path.exists():
            return True
        try:
            text = path.read_text(encoding="utf-8")
            return not text.strip() or isinstance(json.loads(text), dict)
        except (OSError, ValueError):
            return False

    def _is_connected(self, path: Path) -> bool:
        try:
            return self.MARK in path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False

    def _client(self, env: Env, action: str, client: str, path: Path, servers: Sequence[str]) -> None:
        python = str(self._python(env))
        env.run([python, "-I", str(SHIPPED / self.FOLDER / "clients.py"), action, client, str(path), python,
                 str(self._target(env) / "servers"), *servers], None)

    def state(self, part, env, made):
        if not self._configs(part, env) and not made:
            return ABSENT
        if not made or not self._python(env).exists():
            return MISSING
        if made["source"] != self._source():
            return OLD
        return ON if any(self._is_connected(Path(path)) for path in made["configs"].values()) else OFF

    def plan_on(self, part, env, made):
        lines = []
        if self.state(part, env, made) != OFF:
            lines.append(f"install {len(part['servers'])} MCP servers and their Python packages in {self._target(env)} "
                         "(from PyPI, about 320 MB)")
        for client, path in self._configs(part, env).items():
            lines.append(f"connect them to {self.LABELS[client]} ({path})" if self._is_plain(path) else
                         f"leave {self.LABELS[client]} as it is: {path} has comments or is not valid JSON")
        return lines

    def turn_on(self, part, env, made, keep):
        target, configs = self._target(env), self._configs(part, env)
        usable = {client: path for client, path in configs.items() if self._is_plain(path)}
        if not usable:
            raise AddonsError("found no MCP client whose settings can be changed")
        done = {"source": self._source(), "configs": {**(made["configs"] if made else {}),
                                                       **{client: str(path) for client, path in usable.items()}}}
        if self.state(part, env, made) != OFF:
            uv = _command("uv")
            keep({**done, "source": None})
            self._clear(env)
            copy_tree(SHIPPED / self.FOLDER / "servers", target / "servers")
            env.run([uv, "venv", "--no-project", "--python", sys.executable, str(target / "env")], None)
            env.run([uv, "pip", "install", "--python", str(self._python(env)), "--require-hashes", "-r",
                     str(target / "servers" / "lock.txt")], None)
        keep(done)
        failed = []
        for client, path in usable.items():
            try:
                self._client(env, "install", client, path, part["servers"])
            except AddonsError as exc:
                failed.append(f"{self.LABELS[client]} was not connected: {str(exc).splitlines()[-1]}")
        if failed:
            raise AddonsError("; ".join(failed))
        return done

    def _clear(self, env: Env) -> None:
        """Delete everything but what the servers saved."""
        target = self._target(env)
        shutil.rmtree(target / "env", ignore_errors=True)
        saved = set(self._saved(env))
        for path in sorted((target / "servers").rglob("*"), reverse=True):
            if path.is_dir() and not path.is_symlink():
                if not any(path.iterdir()):
                    path.rmdir()
            elif path not in saved:
                path.unlink()
        for path in (target / "servers", target):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()

    def _saved(self, env: Env) -> list[Path]:
        return [path for path in (self._target(env) / "servers").glob("*/data/*") if path.name != ".gitkeep"]

    def plan_off(self, part, env, made, is_removal):
        lines = [f"disconnect {self.LABELS[client]} ({path})" for client, path in (made["configs"] if made else {}).items()
                 if self._is_connected(Path(path))]
        if is_removal:
            lines.append(f"delete the servers and their Python packages in {self._target(env)}")
            if self._saved(env):
                lines.append(f"keep what the servers saved ({self._target(env) / 'servers'}); delete it yourself if you do not need it")
        return lines

    def turn_off(self, part, env, made, is_removal):
        for client, path in (made["configs"] if made else {}).items():
            if self._is_connected(Path(path)):
                if not self._python(env).exists():
                    raise AddonsError(f"{self._python(env)} is gone; run `notostack addons on {self.FOLDER}` first")
                self._client(env, "uninstall", client, Path(path), part["servers"])
        if is_removal:
            self._clear(env)


KINDS: dict[str, Kind] = {
    "program": Program(), "command": Command(), "claude-plugin": ClaudePlugin(), "files": Files(), "rules": Rules(),
    "settings": Preset(), "claude-skills": ClaudeSkills(), "mcp": McpServers(),
}


# Definitions.

def _parse_agent(value: Any, where: str) -> Agent:
    _object(value, where, ("name", "label", "command", "root", "rules_file"))
    if _text(value["name"], f"{where}.name", NAME) in AGENTS:
        raise AddonsError(f"{where}: notostack knows {value['name']} already")
    root = _text(value["root"], f"{where}.root")
    if not root.startswith("~/"):
        raise AddonsError(f"{where}.root must start with ~/")
    _relative(root[2:], f"{where}.root")
    return Agent(value["name"], _text(value["label"], f"{where}.label"), _text(value["command"], f"{where}.command"),
                 lambda: Path.home() / root[2:], _relative(value["rules_file"], f"{where}.rules_file"))


def _parse_agents(value: Any) -> dict[str, Agent]:
    if not isinstance(value, list):
        raise AddonsError("agents must be a list")
    agents = [_parse_agent(entry, f"agents[{index}]") for index, entry in enumerate(value)]
    return {agent.name: agent for agent in agents}


def _parse_part(value: Any, index: int, name: str, scope: str, agents: Mapping[str, Agent]) -> Json:
    where = f"parts[{index}]"
    if not isinstance(value, dict) or value.get("kind") not in KINDS:
        raise AddonsError(f"{where}.kind must be one of: {', '.join(KINDS)}")
    kind = KINDS[value["kind"]]
    required, optional = kind.fields
    _object(value, where, ("kind", *required, *(("agent",) if kind.needs_agent else ())), optional)
    if kind.needs_agent and value["agent"] not in agents:
        raise AddonsError(f"{where}.agent must be one of: {', '.join(agents)} (or one that the add-on lists in agents)")
    places = {"user", *(("root",) if kind.needs_agent else ()), *(("project",) if scope == PROJECT else ())}
    kind.check(value, where, frozenset(places))
    return {**value, "block": f"addon-{name}-{index}"} if value["kind"] == "rules" else dict(value)


def parse(text: str, folder: Path, is_shipped: bool = False) -> Addon:
    """The add-on of a definition. Raises AddonsError with what is wrong and where."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise AddonsError(f"not valid JSON: {exc}") from None
    _object(data, "the add-on", ("format", "name", "title", "about", "parts"),
            ("scope", "agents", "version", "license", "license_url", "platforms", "suggest_from_files"))
    if data["format"] != FORMAT:
        raise AddonsError(f"format must be {FORMAT}; a higher one needs a newer notostack")
    name, scope = _text(data["name"], "name", NAME), data.get("scope", USER)
    if scope not in SCOPES:
        raise AddonsError(f"scope must be one of: {', '.join(SCOPES)}")
    if not isinstance(data["parts"], list) or not data["parts"]:
        raise AddonsError("parts must be a list with at least one part")
    agents = {**AGENTS, **_parse_agents(data.get("agents", []))}
    parts = tuple(_parse_part(part, index, name, scope, agents) for index, part in enumerate(data["parts"]))
    if any(_is_same(one, other) for index, one in enumerate(parts) for other in parts[:index]):
        raise AddonsError("two parts change the same thing; make them one")
    is_foreign = any(KINDS[part["kind"]].is_foreign(part) for part in parts)
    if is_foreign or any(key in data for key in ("version", "license", "license_url")):
        missing = [key for key in ("version", "license", "license_url") if key not in data]
        if missing:
            raise AddonsError(f"missing {', '.join(missing)}: it installs software, so the user has to accept a license")
        _text(data["version"], "version", PINNED_VERSION_PATTERN)
        _text(data["license"], "license")
        _https(data["license_url"], "license_url")
    platforms, suggested = data.get("platforms", []), data.get("suggest_from_files")
    if not isinstance(platforms, list) or not set(map(str, platforms)) <= set(SYSTEMS.values()):
        raise AddonsError(f"platforms must be a list with some of: {', '.join(SYSTEMS.values())}")
    if suggested is not None and (type(suggested) is not int or suggested < 1):
        raise AddonsError("suggest_from_files must be a whole number above 0")
    return Addon(name, _text(data["title"], "title"), _text(data["about"], "about"), scope, parts, agents, folder,
                 is_shipped, data.get("version"), data.get("license"), data.get("license_url"), tuple(platforms), suggested)


def load_file(path: Path, is_shipped: bool = False) -> Addon:
    """From a JSON file, or from a folder with an addon.json. Also checks that the files its parts name are there."""
    path = path / FILENAME if path.is_dir() else path
    try:
        found = parse(path.read_text(encoding="utf-8-sig"), path.parent, is_shipped)
        for part in found.parts:
            sources = [part["file"]] if "file" in part else part["copy"] if "copy" in part and "repo" not in part else ()
            for source in sources:
                _tree(path.parent / source)
    except (OSError, UnicodeDecodeError) as exc:
        raise AddonsError(f"cannot read {path}: {type(exc).__name__}") from None
    except AddonsError as exc:
        raise AddonsError(f"{path}: {exc}") from None
    return found


def load(home: Path) -> tuple[dict[str, Addon], list[str]]:
    """Every add-on by its name, the shipped ones first, and a line for each one of the user's that is broken."""
    found = [load_file(path, is_shipped=True) for path in sorted(SHIPPED.glob("*.json"))]
    broken = []
    for path in sorted((home / DIRNAME).glob(f"*/{FILENAME}")):
        try:
            found.append(load_file(path))
        except AddonsError as exc:
            broken.append(str(exc))
    addons: dict[str, Addon] = {}
    for addon in found:
        addons.setdefault(addon.name, addon)
    return addons, broken


def add(home: Path, source: Path) -> Addon:
    """Copy the user's add-on to notostack's home. Runs nothing of it. Raises AddonsError when it cannot be used."""
    addon = load_file(source)
    if addon.name in {path.stem for path in SHIPPED.glob("*.json")} | {spec.tool for spec in load_bundled_registry()}:
        raise AddonsError(f"the name {addon.name} belongs to notostack; give it another one")
    target = home / DIRNAME / addon.name
    make_private_dir(target.parent)
    with tempfile.TemporaryDirectory(prefix="new-", dir=target.parent) as directory:
        new = Path(directory) / addon.name
        new.mkdir()
        shutil.copyfile(source / FILENAME if source.is_dir() else source, new / FILENAME)
        for part in addon.parts:  # only what it names, not the whole folder around it
            for name in [part["file"]] if "file" in part else part["copy"] if "copy" in part and "repo" not in part else ():
                (new / name).parent.mkdir(parents=True, exist_ok=True)
                copy_tree(source_folder(source) / name, new / name)
        load_file(new)
        _remove(target)
        new.replace(target)
    return load_file(target)


def source_folder(source: Path) -> Path:
    return source if source.is_dir() else source.parent


def forget(home: Path, addon: Addon) -> None:
    if not addon.is_shipped:
        shutil.rmtree(home / DIRNAME / addon.name, ignore_errors=True)
    _tidy(home)


# What was done.

def _state_path(home: Path) -> Path:
    return home / DIRNAME / STATE_FILENAME


def read_state(home: Path) -> list[Json]:
    """[{"name", "project", "parts": [{"part", "made"}]}], oldest first."""
    path = _state_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if all(isinstance(entry["name"], str) and all(part["part"]["kind"] in KINDS for part in entry["parts"])
               and "project" in entry for entry in data):
            return data
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise AddonsError(f"{path} is not valid, or from a newer notostack")


def _write_state(home: Path, state: list[Json]) -> None:
    if state:
        make_private_dir(home)
        make_private_dir(home / DIRNAME)
        atomic_write_text(_state_path(home), json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    else:
        _state_path(home).unlink(missing_ok=True)
        _tidy(home)


def _tidy(home: Path) -> None:
    try:
        (home / DIRNAME).rmdir()  # only when empty
    except OSError:
        pass


def _is_same(one: Json, other: Json) -> bool:
    """The same place in the same tool, maybe in another version."""
    return all(one.get(key) == other.get(key) for key in ("kind", "agent", "command", "plugin", "block")) and (
        one["kind"] != "files" or set(one["copy"].values()) == set(other["copy"].values()))


def _records(home: Path, addon: Addon, env: Env) -> list[Json]:
    """What was done for this add-on: everywhere, and in this repository."""
    return [done for entry in read_state(home) if entry["name"] == addon.name
            and entry["project"] in (None, str(env.project)) for done in entry["parts"]]


def _made(records: Sequence[Json], part: Json) -> Json | None:
    return next((done["made"] for done in records if _is_same(done["part"], part)), None)


def _keep(env: Env, name: str, part: Json, made: Json | None) -> None:
    """Record what a part did, or with None that it is undone. A program serves every repository."""
    home, state = env.home, read_state(env.home)
    project = str(env.project) if env.project and not KINDS[part["kind"]].is_program else None
    entry = next((entry for entry in state if (entry["name"], entry["project"]) == (name, project)),
                 {"name": name, "project": project, "parts": []})
    parts = [done for done in entry["parts"] if not _is_same(done["part"], part)]
    if made is not None:
        parts.append({"part": part, "made": made})
    others = [other for other in state if other is not entry]
    _write_state(home, [*others, *([{**entry, "parts": parts}] if parts else [])])


# One add-on on this computer.

@dataclass(frozen=True)
class Status:
    addon: Addon
    state: str  # ON, OFF, MISSING, OLD or ABSENT
    note: str = ""
    parts: tuple[tuple[Json, str], ...] = ()  # the parts for this computer, each with its state

    @property
    def actions(self) -> tuple[str, ...]:
        """What the user can do now: "on", "off", "remove"."""
        if self.state == ABSENT:
            return ()
        kinds = {part["kind"] for part, _ in self.parts}
        is_there = [state in (ON, OLD) for part, state in self.parts]
        can_on = self.state != ON
        can_off = kinds != {"files"} and any(there and not KINDS[part["kind"]].is_program for (part, _), there in zip(self.parts, is_there))
        can_remove = (any(is_there) or any(part["kind"] == "mcp" and state == OFF for part, state in self.parts)) and (
            kinds != {"claude-skills"})
        return tuple(name for name, can in (("on", can_on), ("off", can_off), ("remove", can_remove)) if can)


def in_project(env: Env, directory: Path | None) -> Env:
    """For the repository around the directory; without one, a per-repository add-on has nowhere to go."""
    root = project_root(directory) if directory else None
    return replace(env, project=root if root and (root / ".git").exists() else None)


def _env(addon: Addon, env: Env) -> Env:
    return replace(env, folder=addon.folder, agents=addon.agents, project=env.project if addon.scope == PROJECT else None)


def count_files(project: Path) -> int:
    try:
        done = subprocess.run(["git", "-C", str(project), "ls-files", "-z"], capture_output=True, timeout=30)
        return done.stdout.count(b"\0")
    except (OSError, subprocess.SubprocessError):
        return 0


def status(addon: Addon, env: Env) -> Status:
    env = _env(addon, env)
    if addon.platforms and SYSTEMS.get(platform.system()) not in addon.platforms:
        return Status(addon, ABSENT, f"only for {', '.join(addon.platforms)}")
    if addon.scope == PROJECT and env.project is None:
        return Status(addon, ABSENT, "set up per repository: run this inside one")
    records, states = _records(env.home, addon, env), []
    for part in addon.parts:
        if "agent" in part and not env.root(part["agent"]).is_dir():
            continue
        found = KINDS[part["kind"]].state(part, env, _made(records, part))
        if found == ABSENT and part["kind"] == "program":
            return Status(addon, ABSENT, "no build for this computer")
        if found != ABSENT:
            states.append((part, found))
    if not [part for part, _ in states if not KINDS[part["kind"]].is_program] and any(
            not KINDS[part["kind"]].is_program for part in addon.parts):
        return Status(addon, ABSENT, "its agent was not found, or there is nothing to change")
    found = {state for _, state in states}
    whole = found.pop() if len(found) == 1 else OLD if OLD in found else MISSING if MISSING in {
        state for part, state in states if KINDS[part["kind"]].is_program} else OFF
    notes = []
    settable = {state for part, state in states if not KINDS[part["kind"]].is_program}
    if whole == OFF and ON in settable:
        notes.append("partly on")
    if addon.scope == PROJECT:
        notes.append(f"in {env.project}")
        if addon.suggest_from_files and whole != ON:
            notes.append(f"{count_files(env.project)} files; suggested from {addon.suggest_from_files}")
    return Status(addon, whole, "; ".join(notes), tuple(states))


def _stale(addon: Addon, env: Env) -> list[Json]:
    """What an older version of the add-on did and this one no longer has."""
    return [done for done in _records(env.home, addon, env) if not any(_is_same(done["part"], p) for p in addon.parts)]


def plan_on(found: Status, env: Env) -> list[str]:
    env = _env(found.addon, env)
    lines = [line for done in _stale(found.addon, env)
             for line in KINDS[done["part"]["kind"]].plan_off(done["part"], env, done["made"], True)]
    records = _records(env.home, found.addon, env)
    return lines + [line for part, state in found.parts if state != ON
                    for line in KINDS[part["kind"]].plan_on(part, env, _made(records, part))]


def turn_on(found: Status, env: Env) -> None:
    """Do the plan. After an error, what was done stays recorded: it can be repeated or undone."""
    addon, env = found.addon, _env(found.addon, env)
    for done in _stale(addon, env):
        KINDS[done["part"]["kind"]].turn_off(done["part"], env, done["made"], True)
        _keep(env, addon.name, done["part"], None)
    for part, state in found.parts:
        if state == ON:
            continue
        made = _made(_records(env.home, addon, env), part)
        done = KINDS[part["kind"]].turn_on(part, env, made, lambda so_far: _keep(env, addon.name, part, so_far))
        _keep(env, addon.name, part, done)


def _to_undo(found: Status, env: Env, is_removal: bool) -> list[tuple[Json, Json | None]]:
    """The parts that are on or that notostack set up, last one first. A program that other repositories use stays."""
    records = _records(env.home, found.addon, env)
    is_shared = any(entry["name"] == found.addon.name and entry["project"] not in (None, str(env.project))
                    for entry in read_state(env.home))
    undone = [(part, _made(records, part)) for part, now in found.parts if now in (ON, OLD) or _made(records, part) is not None]
    undone += [(done["part"], done["made"]) for done in records if not any(_is_same(done["part"], part) for part, _ in undone)]
    return [(part, made) for part, made in reversed(undone)
            if not KINDS[part["kind"]].is_program or is_removal and not is_shared]


def plan_off(found: Status, env: Env, is_removal: bool) -> list[str]:
    env = _env(found.addon, env)
    return [line for part, made in _to_undo(found, env, is_removal)
            for line in KINDS[part["kind"]].plan_off(part, env, made, is_removal)]


def turn_off(found: Status, env: Env, is_removal: bool) -> None:
    env = _env(found.addon, env)
    for part, made in _to_undo(found, env, is_removal):
        KINDS[part["kind"]].turn_off(part, env, made, is_removal)
        if is_removal or part["kind"] not in ("claude-plugin", "claude-skills", "mcp"):  # these remember what to switch on
            _keep(env, found.addon.name, part, None)


def undo_lines(env: Env) -> list[str]:
    """What `notostack uninstall` takes back: only what notostack did."""
    return [line for entry, done in _recorded(env.home)
            for line in KINDS[done["part"]["kind"]].plan_off(done["part"], _recorded_env(env, entry), done["made"], True)]


def _recorded(home: Path) -> list[tuple[Json, Json]]:
    found = [(entry, done) for entry in reversed(read_state(home)) for done in reversed(entry["parts"])]
    return sorted(found, key=lambda one: KINDS[one[1]["part"]["kind"]].is_program)  # their commands are needed until then


def _recorded_env(env: Env, entry: Json) -> Env:
    addon = load(env.home)[0].get(entry["name"])
    env = replace(env, agents=addon.agents, folder=addon.folder) if addon else env
    return replace(env, project=Path(entry["project"]) if entry["project"] else None)


def undo_all(env: Env) -> list[str]:
    """Undo every add-on, the last one first. Returns warnings."""
    warnings, names = [], {entry["name"] for entry in read_state(env.home)}
    for entry, done in _recorded(env.home):
        part, here = done["part"], _recorded_env(env, entry)
        try:
            if here.project is None or here.project.is_dir():
                KINDS[part["kind"]].turn_off(part, here, done["made"], True)
        except Exception as exc:  # whatever it is, the rest of the uninstall has to go on
            warnings.append(f"{entry['name']} was not undone completely: {exc}")
    _write_state(env.home, [])
    names |= {path.parent.name for path in (env.home / DIRNAME).glob(f"*/{FILENAME}")} | {
        path.stem for path in SHIPPED.glob("*.json")}
    update_manifest(env.home, lambda m: replace(m, tools=tuple(tool for tool in m.tools if tool.tool not in names)))
    shutil.rmtree(env.home / DIRNAME / CATALOG_DIRNAME, ignore_errors=True)
    _tidy(env.home)
    return warnings
