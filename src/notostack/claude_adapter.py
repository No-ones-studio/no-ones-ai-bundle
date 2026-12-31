"""Claude tier adapter: one prompt through `claude -p`, using the user's own Claude Code login.

notostack makes no network call here. The `claude` child process talks to Anthropic with the
user's subscription login, which notostack never reads or proxies. The child gets a scrubbed
environment, the prompt on stdin, and no tools, hooks, plugins, skills or project files.
"""

import json
import math
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from notostack.adapters import REQUEST_TIMEOUT_SECONDS, Adapter, AdapterError, Completion
from notostack.fileio import make_private_dir
from notostack.ledger import Warn, warn_stderr
from notostack.private import redact

CLAUDE_COMMAND = ("claude",)
WORKDIR_NAME = "claude"
LANG_VALUE = "C.UTF-8"
ERROR_SNIPPET_CHARS = 200
UNKNOWN_OPTION_PATTERN = re.compile(r"unknown option '([^']+)'")
# --restricted ignores user, project and local settings (so no hooks or plugins), --tools "" gives the
# model no tools, and the rest keep MCP servers, skills and session files out of a scripted call.
CLAUDE_FLAGS = (
    "--no-session-persistence", "--restricted", "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
)
# Only these are copied from the user's environment (DECISIONS cv). The Windows names are what a
# process there needs to start; claude itself was verified on Linux only.
ENV_NAMES = ("PATH", "HOME", "TMPDIR")
STARTED_ENV = "NOTOSTACK_STARTED"  # tells notostack's own hooks that notostack gave this prompt, not the user
ENV_NAMES_WINDOWS = ("SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")
# Every flag the call uses. The doctor checks Claude Code's help text for these, so an update that drops
# one is reported before it is needed. A flag in CLAUDE_FLAGS with an empty value ("--tools", "") counts once.
REQUIRED_FLAGS = ("-p", "--model", "--output-format", *(flag for flag in CLAUDE_FLAGS if flag.startswith("-")))


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    names = ENV_NAMES + (ENV_NAMES_WINDOWS if os.name == "nt" else ())
    # Windows environment names are case-insensitive.
    source = {key.upper(): value for key, value in environ.items()} if os.name == "nt" else dict(environ)
    return {**{name: source[name] for name in names if name in source}, "LANG": LANG_VALUE, STARTED_ENV: "1"}


def _snippet(text: str) -> str:
    return " ".join(text.split())[:ERROR_SNIPPET_CHARS]


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _cost(data: Mapping[str, Any], warn: Warn) -> float:
    value = data.get("total_cost_usd")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        warn("claude reported no valid total_cost_usd; recording a cost of 0")
        return 0.0
    return float(value)


def parse_result(stdout: str, requested: str, warn: Warn, failure: str | None = None) -> Completion:
    """Turn `--output-format json` output into a Completion.

    Raises AdapterError. When usable usage data came back (a JSON object with a non-empty modelUsage)
    the error carries it as `completion`, so the call is counted even though the attempt failed.
    `failure` is a reason the attempt failed regardless of the output (a non-zero exit).
    """
    try:
        data = json.loads(stdout)
    except ValueError:
        raise AdapterError(failure or "claude output is not JSON") from None
    if not isinstance(data, dict):
        raise AdapterError(failure or "claude output is not a JSON object")
    usage = data.get("modelUsage")
    if not isinstance(usage, dict) or not usage or not all(isinstance(entry, dict) for entry in usage.values()):
        raise AdapterError(failure or "claude output lists no model that ran (modelUsage is missing or empty)")
    ran = sorted(usage)
    if any(requested.lower() not in name.lower() for name in ran):
        warn(f"asked claude for {requested!r} but it ran {', '.join(ran)}")
    tokens = sum(_count(entry.get("inputTokens")) + _count(entry.get("outputTokens")) for entry in usage.values())
    text = data.get("result")
    answered = Completion(
        text=text if isinstance(text, str) else "", model=",".join(ran), tokens=tokens, headers={},
        cost_usd=_cost(data, warn),
    )
    if failure:
        raise AdapterError(failure, {}, answered)
    if data.get("is_error", False) is not False:
        raise AdapterError(f"claude reported an error: {_snippet(str(data.get('result', '')))}", {}, answered)
    if not isinstance(text, str):
        raise AdapterError("claude output has no text result", {}, answered)
    return answered


def _exit_failure(returncode: int, stderr: str) -> str | None:
    """Why a non-zero exit is a failed attempt, or None when claude exited 0."""
    if returncode == 0:
        return None
    match = UNKNOWN_OPTION_PATTERN.search(stderr)
    if match is not None:
        return (f"this Claude Code version does not accept {match.group(1)}, a flag notostack needs; "
                f"an update may have removed it (claude exit {returncode})")
    return f"claude exit {returncode}: {_snippet(stderr)}"


def _workdir(home: Path) -> Path:
    path = home / WORKDIR_NAME
    try:
        make_private_dir(home)
        path.mkdir(exist_ok=True)
    except OSError as exc:
        raise AdapterError(f"cannot create the claude working directory {path}: {type(exc).__name__}") from None
    return path


def claude_cli(
    home: Path,
    *,
    command: Sequence[str] = CLAUDE_COMMAND,
    warn: Warn = warn_stderr,
    environ: Mapping[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
    timeouts: Mapping[str, float] | None = None,
) -> Adapter:
    """Adapter for the Claude tiers. `command` is the claude launcher (a stub in tests)."""

    def complete(model_id: str, prompt: str) -> Completion:
        executable = shutil.which(command[0])
        if executable is None:
            raise AdapterError(f"{command[0]} not found on PATH (is Claude Code installed?)")
        argv = [executable, *command[1:]]
        env = child_environment(os.environ if environ is None else environ)
        cwd = _workdir(home)
        wait = (timeouts or {}).get(model_id, timeout)
        call = [*argv, "-p", "--model", model_id, "--output-format", "json", *CLAUDE_FLAGS]
        try:
            # The prompt goes on stdin, so claude never waits on an inherited stdin (DECISIONS cu).
            done = subprocess.run(
                call, input=redact(prompt), capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=env, cwd=cwd, timeout=wait,
            )
        except subprocess.TimeoutExpired:
            raise AdapterError(f"claude timed out after {wait:g} s") from None
        except OSError as exc:
            raise AdapterError(f"cannot run claude: {type(exc).__name__}") from None
        failure = _exit_failure(done.returncode, done.stderr)
        return parse_result(done.stdout, model_id, warn, failure)

    return complete
