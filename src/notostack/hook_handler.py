"""Claude Code PreToolUse hook: deterministic routing for subagent (Agent) calls.

Claude Code runs ``python -I -m notostack.hook_handler --home <home>`` with the event JSON on stdin.
The hook routes only the subagent types that the ``subagents`` table in rules.json names. For those it may
lower the model to the tier the router picks, never raise it, and says so through ``additionalContext``.
Every other type keeps its model: a custom agent's own model is in its definition, which the event does not
show, and a model set here would override it. It fails open: any error of its own exits 0 with no output, so a
notostack bug never blocks Claude Code. It never exits 2 (Claude Code's "block" code) and never
returns a permission decision, so permission prompts are unchanged.
"""

import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from notostack import __version__
from notostack.catalog import CLAUDE_TIERS, TIERS, load_models, load_rules, load_subagents
from notostack.hook_log import append_record
from notostack.ledger import LEDGER_FILENAME, load_ledger
from notostack.paths import notostack_home
from notostack.router import route
from notostack.runner import estimate_tokens
from notostack.settings import BY_TASK, read

EVENT = "PreToolUse"
MODULE = "notostack.hook_handler"
HOME_FLAG = "--home"
PROMPT_EVENT, SORTING_MODULE = "UserPromptSubmit", "notostack.sorting"  # the other two hooks
HANDOVER_MODULE = "notostack.handover"
VAULT_MODULE, VAULT_EVENTS = "notostack.vault", ("SessionStart", "Stop")  # one hook for each event
SORTING_TIMEOUT_SECONDS = 30
DEFAULT_SUBAGENT = "general-purpose"  # what Claude Code runs when subagent_type is missing
FORK_SUBAGENT = "fork"  # always runs on its parent's model; Claude Code ignores a model set on the call
# Subagents are routed by type alone. The prompt's length says little about the work, so it is logged, not used.
ROUTE_SIZE_TOKENS = 0
LIGHT_TYPES = ("trivial", "explain")  # searching and reading: these think briefly, unless the call says otherwise

Output = dict[str, Any]


@dataclass(frozen=True)
class SubagentDecision:
    """What the routing decided, plus the fields the decision log needs. ``output`` is None when unchanged.
    ``routed`` and ``task_type`` are None for a subagent type the hook does not route."""

    output: Output | None
    requested: str | None
    routed: str | None
    subagent: str
    task_type: str | None
    size_tokens: int


def _quiet(_: str) -> None:
    pass


def _lowers(asked: str | None, routed: str) -> bool:
    """True when the hook should set the model: none was asked, or a Claude tier above the routed one."""
    if asked is None:
        return True
    return asked in CLAUDE_TIERS and TIERS.index(asked) > TIERS.index(routed)


def route_subagent(tool_input: dict[str, Any], home: Path, now: float) -> SubagentDecision:
    """Set a missing model, or lower one above the routed Claude tier. Otherwise no change."""
    asked = tool_input.get("model") or None
    subagent = tool_input.get("subagent_type") or DEFAULT_SUBAGENT
    prompt = tool_input.get("prompt")
    size = estimate_tokens(prompt if isinstance(prompt, str) else "")
    task_type = None if subagent == FORK_SUBAGENT else load_subagents(home).get(subagent)
    if task_type is None:
        return SubagentDecision(None, asked, None, subagent, None, size)
    claude_models = [model for model in load_models(home) if model.tier in CLAUDE_TIERS]
    ledger = load_ledger(home / LEDGER_FILENAME, _quiet)
    decision = route(
        task_type, ROUTE_SIZE_TOKENS, claude_models, load_rules(home, _quiet), ledger, now, min_tier=CLAUDE_TIERS[0]
    )
    changes, said = {}, []  # an alias outside the ladder, or already at or below the routed tier: no change
    if _lowers(asked, decision.tier):
        changes["model"] = decision.tier
        said.append(f"model to {decision.tier} (requested: {asked or 'none'})")
    if task_type in LIGHT_TYPES and not tool_input.get("effort") and read(home)["thinking"] == BY_TASK:
        changes["effort"] = "low"
        said.append("effort to low")
    output = _routed_output(tool_input, changes, (
        f"notostack routing set this subagent's {' and its '.join(said)}. "
        f"Task type {task_type} from subagent type {subagent}, {decision.reason}."
    )) if changes else None
    return SubagentDecision(output, asked, decision.tier, subagent, task_type, size)


def _routed_output(tool_input: dict[str, Any], changes: dict[str, str], context: str) -> Output:
    return {
        "hookSpecificOutput": {
            "hookEventName": EVENT,
            "updatedInput": {**tool_input, **changes},
            "additionalContext": context,
        }
    }


# Tool name to handler. The installed matcher is built from these keys, so routing another
# tool is one more entry here; install then replaces the recorded group.
HANDLERS: dict[str, Callable[[dict[str, Any], Path, float], SubagentDecision]] = {
    "Agent": route_subagent,
    "Task": route_subagent,  # the Agent tool's earlier name
}


def matcher() -> str:
    return "|".join(HANDLERS)


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _log_record(payload: dict[str, Any], decision: SubagentDecision, now: float) -> dict[str, Any]:
    return {
        "ts": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
        "session_id": _text_or_none(payload.get("session_id")),
        "tool_use_id": _text_or_none(payload.get("tool_use_id")),
        "tool_name": payload.get("tool_name"),
        "subagent_type": decision.subagent,
        "task_type": decision.task_type,
        "size_tokens": decision.size_tokens,
        "requested_model": _text_or_none(decision.requested),
        "routed_tier": decision.routed,
        "changed": decision.output is not None,
        "notostack_version": __version__,
    }


def _log_decision(payload: dict[str, Any], decision: SubagentDecision, home: Path, now: float) -> None:
    try:
        append_record(home, _log_record(payload, decision, now))
    except Exception:  # noqa: BLE001 - logging must never change the hook's output or exit code
        pass


def respond(payload: Any, home: Path, now: float) -> Output | None:
    if not isinstance(payload, dict) or payload.get("hook_event_name") != EVENT:
        return None
    handler = HANDLERS.get(payload.get("tool_name"))
    tool_input = payload.get("tool_input")
    if handler is None or not isinstance(tool_input, dict):
        return None
    decision = handler(tool_input, home, now)
    _log_decision(payload, decision, home, now)
    return decision.output


def run_hook(read: Callable[[], str], write: Callable[[str], Any], home: Path, now: float) -> int:
    try:
        output = respond(json.loads(read()), home, now)
        if output is not None:
            write(json.dumps(output))
    except Exception:  # noqa: BLE001 - fail open by design; output would surface in Claude Code
        pass
    return 0


def _home(args: list[str]) -> Path:
    if HOME_FLAG in args and args.index(HOME_FLAG) + 1 < len(args):
        return Path(args[args.index(HOME_FLAG) + 1])
    return notostack_home()


def main(argv: list[str] | None = None) -> int:
    try:
        home = _home(sys.argv[1:] if argv is None else argv)
    except Exception:  # noqa: BLE001 - fail open
        return 0
    return run_hook(lambda: sys.stdin.buffer.read().decode("utf-8"), sys.stdout.write, home, time.time())


if __name__ == "__main__":
    raise SystemExit(main())
