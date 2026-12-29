"""Safe MCP configuration adapters for supported clients."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from collections.abc import MutableMapping

OWNER = "notostack-developer-toolkit"

CLIENTS = {
    "claude-code": ("json", "~/.claude.json", "mcpServers"),
    "codex": ("toml", "~/.codex/config.toml", "mcp_servers"),
    "opencode": ("jsonc", "~/.config/opencode/opencode.json", "mcp.servers"),
    "vscode": ("jsonc", "~/.config/Code/User/mcp.json", "mcpServers"),
    "hermes": ("yaml", "~/.hermes/config.yaml", "mcp_servers"),
}


def server_config(name: str, python: Path, server: Path, client: str) -> dict[str, Any]:
    common = {
        "command": str(python),
        "args": [str(server / "server.py")],
    }
    if client == "opencode":
        return {
            "type": "local",
            "command": [str(python), str(server / "server.py")],
            "environment": {"NOTOSTACK_MCP_OWNER": OWNER},
            "enabled": True,
        }
    if client == "codex":
        return {
            **common,
            "env": {"NOTOSTACK_MCP_OWNER": OWNER},
        }
    return {
        **common,
        "env": {"NOTOSTACK_MCP_OWNER": OWNER},
    }


def _read(path: Path, fmt: str):
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    if fmt == "json":
        return json.loads(raw)
    if fmt == "jsonc":
        # Never rewrite JSONC if doing so could discard comments or formatting.
        if re.search(r"//|/\*|,\s*[}\]]", raw):
            raise ValueError(
                f"Refusing to rewrite commented or trailing-comma JSONC file: {path}"
            )
        return json.loads(raw)
    if fmt == "toml":
        import tomlkit
        return tomlkit.parse(raw)
    if fmt == "yaml":
        from ruamel.yaml import YAML
        yaml = YAML()
        yaml.preserve_quotes = True
        return yaml.load(raw) or {}
    raise ValueError(f"Unsupported configuration format: {fmt}")


def _write(path: Path, fmt: str, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt in ("json", "jsonc"):
        raw = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    elif fmt == "toml":
        import tomlkit
        raw = tomlkit.dumps(data)
    elif fmt == "yaml":
        from ruamel.yaml import YAML
        from io import StringIO
        yaml = YAML()
        yaml.preserve_quotes = True
        stream = StringIO()
        yaml.dump(data, stream)
        raw = stream.getvalue()
    else:
        raise ValueError(f"Unsupported configuration format: {fmt}")

    temporary = path.with_suffix(path.suffix + ".notostack-tmp")
    temporary.write_text(raw, encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def _section(data, key: str, create: bool = False):
    current = data
    parts = key.split(".")
    for part in parts[:-1]:
        if part not in current:
            if not create:
                return None
            current[part] = {}
        if not isinstance(current[part], MutableMapping):
            raise ValueError(f"Cannot safely update configuration section: {key}")
        current = current[part]
    leaf = parts[-1]
    if leaf not in current:
        if not create:
            return None
        current[leaf] = {}
    if not isinstance(current[leaf], MutableMapping):
        raise ValueError(f"Configuration section is not an object: {key}")
    return current[leaf]


def install_client(
    client: str,
    python: Path,
    servers_dir: Path,
    server_names: list[str],
) -> Path:
    if client not in CLIENTS:
        raise ValueError(f"Unsupported MCP client: {client}")

    fmt, config_name, key = CLIENTS[client]
    path = Path(config_name).expanduser()
    data = _read(path, fmt)
    if not isinstance(data, MutableMapping):
        raise ValueError(f"Invalid client configuration: {path}")

    entries = _section(data, key, create=True)

    for name in server_names:
        previous = entries.get(name)
        if previous is not None:
            marker_key = "environment" if client == "opencode" else "env"
            marker_data = previous.get(marker_key, {}) if isinstance(previous, MutableMapping) else {}
            marker = (
                marker_data.get("NOTOSTACK_MCP_OWNER")
                if isinstance(marker_data, MutableMapping) else None
            )
            if marker != OWNER:
                raise ValueError(
                    f"Refusing to overwrite MCP server not owned by NoToStack: {name}"
                )
        entries[name] = server_config(
            name, python, servers_dir / name, client
        )

    _write(path, fmt, data)
    return path


def uninstall_client(client: str, server_names: list[str]) -> Path | None:
    if client not in CLIENTS:
        raise ValueError(f"Unsupported MCP client: {client}")

    fmt, config_name, key = CLIENTS[client]
    path = Path(config_name).expanduser()
    if not path.exists():
        return None

    data = _read(path, fmt)
    if not isinstance(data, MutableMapping):
        raise ValueError(f"Invalid client configuration: {path}")

    entries = _section(data, key)
    if entries is None:
        return None

    for name in server_names:
        entry = entries.get(name)
        if not isinstance(entry, MutableMapping):
            continue
        marker_key = "environment" if client == "opencode" else "env"
        marker = entry.get(marker_key, {})
        if isinstance(marker, MutableMapping) and marker.get("NOTOSTACK_MCP_OWNER") == OWNER:
            del entries[name]

    _write(path, fmt, data)
    return path


def main():
    import sys

    if len(sys.argv) < 6:
        raise SystemExit(
            "Usage: clients.py install|uninstall CLIENT PYTHON SERVERS_DIR SERVER..."
        )

    action, client = sys.argv[1:3]
    python = Path(sys.argv[3])
    servers_dir = Path(sys.argv[4])
    names = sys.argv[5:]

    if action == "install":
        print(install_client(client, python, servers_dir, names))
    elif action == "uninstall":
        print(uninstall_client(client, names))
    else:
        raise SystemExit(f"Unknown action: {action}")


if __name__ == "__main__":
    main()
