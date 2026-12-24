"""The coding agents notostack can set up, and where each keeps its global instructions.

Claude Code also gets the routing hook and the idle handoff. The others get only the marked rules block:
the one edit their docs support that uninstall can undo byte for byte (docs/ARCHITECTURE.md, Agents).
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from notostack.claude_hooks import claude_dir, missing_claude_message

CLAUDE_CODE = "claude-code"
CODEX = "codex"
HERMES = "hermes"
CODEX_OVERRIDE = "AGENTS.override.md"


@dataclass(frozen=True)
class Agent:
    name: str
    label: str
    command: str
    root: Callable[[], Path]  # must already exist: notostack never creates an agent's directory
    rules_file: str


def _codex_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _hermes_dir() -> Path:
    configured = os.environ.get("HERMES_HOME", "").strip()
    if configured:
        return Path(os.path.expandvars(configured)).expanduser()
    local = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    return Path(local) / "hermes" if local else Path.home() / ".hermes"


AGENTS: dict[str, Agent] = {
    agent.name: agent for agent in (
        Agent(CLAUDE_CODE, "Claude Code", "claude", claude_dir, "CLAUDE.md"),
        Agent(CODEX, "Codex CLI", "codex", _codex_dir, "AGENTS.md"),
        Agent(HERMES, "Hermes", "hermes", _hermes_dir, "SOUL.md"),
    )
}


def agent_root(agent: Agent, claude: Path) -> Path:
    return claude if agent.name == CLAUDE_CODE else agent.root()


def found_agents(claude: Path) -> tuple[Agent, ...]:
    return tuple(agent for agent in AGENTS.values() if agent_root(agent, claude).is_dir())


def missing_message(agent: Agent, root: Path) -> str:
    if agent.name == CLAUDE_CODE:
        return missing_claude_message(root)
    return (f"{root} not found: is {agent.label} installed? If it is, start `{agent.command}` once to create the "
            "directory, then run `notostack install` again")
