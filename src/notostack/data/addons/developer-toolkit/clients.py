"""Add the toolkit's servers to one MCP client's configuration, or take them out. Runs in the toolkit's own environment.

    clients.py install|uninstall CLIENT CONFIG PYTHON SERVERS_DIR SERVER...
"""

import json
import os
import sys
import tempfile
from collections.abc import MutableMapping
from io import StringIO
from pathlib import Path

OWNER = "notostack-developer-toolkit"
SECTIONS = {
    "claude-code": ("mcpServers",),
    "codex": ("mcp_servers",),
    "opencode": ("mcp", "servers"),
    "vscode": ("servers",),
    "hermes": ("mcp_servers",),
}


def server_config(client, python, script):
    if client == "opencode":
        return {"type": "local", "command": [python, script], "environment": {"NOTOSTACK_MCP_OWNER": OWNER}}
    entry = {"command": python, "args": [script], "env": {"NOTOSTACK_MCP_OWNER": OWNER}}
    return {"type": "stdio", **entry} if client in ("claude-code", "vscode") else entry


def _yaml():
    from ruamel.yaml import YAML

    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    return yaml


def read(path):
    raw = path.read_text(encoding="utf-8") if path.exists() else ""
    if path.suffix == ".toml":
        import tomlkit

        data = tomlkit.parse(raw)
    elif path.suffix in (".yaml", ".yml"):
        data = _yaml().load(raw) or {}
    else:
        data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, MutableMapping):
        raise ValueError(f"{path} does not hold settings by name")
    return data


def write(path, data):
    if path.suffix == ".toml":
        import tomlkit

        raw = tomlkit.dumps(data)
    elif path.suffix in (".yaml", ".yml"):
        stream = StringIO()
        _yaml().dump(data, stream)
        raw = stream.getvalue()
    else:
        raw = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path = path.resolve()  # a link to a file kept elsewhere stays a link
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    handle, temporary = tempfile.mkstemp(prefix=path.name, dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(raw)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def is_ours(entry):
    if not isinstance(entry, MutableMapping):
        return False
    marks = entry.get("env") or entry.get("environment")
    return isinstance(marks, MutableMapping) and marks.get("NOTOSTACK_MCP_OWNER") == OWNER


def install(client, path, python, servers_dir, names):
    data = read(path)
    section = data
    for key in SECTIONS[client]:
        if section.get(key) is None:
            section[key] = {}
        section = section[key]
        if not isinstance(section, MutableMapping):
            raise ValueError(f"{key} in {path} does not hold settings by name")
    taken = [name for name in names if name in section and not is_ours(section[name])]
    if taken:
        raise ValueError(f"{path} has its own {', '.join(taken)}")
    for name in names:
        section[name] = server_config(client, python, str(Path(servers_dir) / name / "server.py"))
    write(path, data)


def uninstall(client, path):
    if not path.exists():
        return
    data = read(path)
    sections = [data]
    for key in SECTIONS[client]:
        found = sections[-1].get(key)
        if not isinstance(found, MutableMapping):
            return
        sections.append(found)
    ours = [name for name, entry in sections[-1].items() if is_ours(entry)]
    if not ours:
        return
    for name in ours:
        del sections[-1][name]
    for key, parent, section in reversed(list(zip(SECTIONS[client], sections, sections[1:]))):
        if not section:
            del parent[key]
    write(path, data)


def main(args):
    action, client, config, python, servers_dir, *names = args
    try:
        if action == "install":
            install(client, Path(config), python, servers_dir, names)
        else:
            uninstall(client, Path(config))
    except Exception as exc:
        raise SystemExit(f"{type(exc).__name__}: {exc}") from None


if __name__ == "__main__":
    main(sys.argv[1:])
