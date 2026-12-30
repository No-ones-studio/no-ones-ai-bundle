"""What the agents on this computer do, for `notostack observe`: one format for Claude Code, Hermes and the tasks handed over
with `notostack delegate`. Reads the logs that the agents keep anyway; writes only the logs of handed-over tasks.

- Claude Code: ``projects/<project>/<session>.jsonl``, subagents in ``<session>/subagents/agent-*.jsonl``.
- Hermes: its database ``state.db``, where subagents are sessions too. Opened read-only.
- Handed-over tasks: ``<home>/runs/<name>.jsonl``, written by `RunLog`, because neither agent keeps a log of them.
"""

import json
import os
import re
import sqlite3
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, field, fields, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from notostack.agent_models import PROVIDER
from notostack.agents import CLAUDE_CODE, HERMES
from notostack.catalog import LOCAL_TIER, CatalogError, load_models
from notostack.fileio import hold_lock, is_locked, release_lock
from notostack.free_tier import main_repository
from notostack.gateway import AUTO_MODEL, HELPER_MODEL, OWN_MODELS, ROTATING_MODEL
from notostack.gateway import TOOL as GATEWAY
from notostack.transcripts import META_SUFFIX, SUBAGENT_DIRNAME, model_name, parse_timestamp, transcript_paths, usage_counts

RUNS_DIRNAME = "runs"
LOCK_SUFFIX = ".lock"
RUN_KEEP_SECONDS = 7 * 86_400
RECENT_SECONDS = 86_400  # what the page shows
QUIET_SECONDS = 900  # an agent that wrote nothing for this long is not called working any more
HEAR_SECONDS = 15  # so long an agent can take to hear that one it started has ended
SEARCH_SECONDS = 1.0  # between two looks for new files
POLL_SECONDS = 0.25
SESSIONS_DIRNAME = "sessions"  # one file for each Claude Code process that runs
BUSY = "busy"
STOPPED_NOTE = "it was stopped"  # how `delegate` ends the log of a task that someone stopped
MAX_EVENTS = 5000
ODD = (TypeError, ValueError, AttributeError, KeyError, IndexError)  # what a log of an unknown form can raise
MAX_TEXT = 300
MAX_TITLE = 120
MAX_FULL = 20_000  # characters of one text that the page can open

SESSION, SUBAGENT, HANDOVER = "session", "subagent", "handover"
# WAITING: for an agent it started. IDLE: it finished its turn, and the next one is the person's.
# QUIET: it gave no sign for long, and nothing tells whether it still works.
# STOPPED: its process or its turn was ended from outside, so it never told a result.
HAND_BACK = "SubagentHandback"  # the last thing a subagent of newer Claude Code versions does
WORKING, WAITING, IDLE, DONE, FAILED, STOPPED, QUIET = "working", "waiting", "idle", "done", "failed", "stopped", "quiet"
OVER = (DONE, FAILED, STOPPED)
PROMPT, TEXT, TOOL, RESULT, END = "prompt", "text", "tool", "result", "end"
HANDOFF, RETURN = "handoff", "return"  # one agent started another, and that one ended
# Who pays for the tokens. MIXED: a gateway model that picks free or local ones by itself; the logs do not say which.
CLAUDE_PLAN, FREE, LOCAL, MIXED, OTHER = "claude", "free", "local", "mixed", "other"
API_KEY = "api-key"

SPAWN_TOOLS = ("Agent", "Task")
LAUNCHED = ("async_launched", "remote_launched", "teammate_spawned")  # the subagent goes on after the call has answered
PATCHED_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)
INTERRUPTED = "[Request interrupted"
NOTIFICATION = b"<task-notification>"  # Claude Code tells a conversation that something it started in the background ended
NOTIFIED = re.compile(r"<tool-use-id>([^<]+)</tool-use-id>.*?<status>([^<]+)</status>", re.DOTALL)
NOTIFIED_STATES = {"completed": DONE, "failed": FAILED, "killed": STOPPED, "stopped": STOPPED}
# The argument that says best what a tool call is about, for both agents' tools.
TELLING = ("file_path", "path", "command", "pattern", "query", "url", "goal", "description", "skill", "name", "prompt")
HERMES_FAILED = ("error", "agent_error", "content_filter")
HERMES_SESSION_COLUMNS = (
    "id", "source", "model", "parent_session_id", "started_at", "ended_at", "end_reason", "input_tokens", "output_tokens",
    "cache_read_tokens", "cache_write_tokens", "cwd", "title", "hidden", "billing_provider",
)
HERMES_MESSAGE_COLUMNS = (
    "id", "session_id", "role", "content", "tool_calls", "tool_name", "tool_call_id", "timestamp", "finish_reason", "active",
    "_compressed_summary", "message_uid",
)


@lru_cache(maxsize=1024)
def project_of(folder: str) -> str:
    """The project that a folder belongs to: its git repository, else the folder itself."""
    try:
        return str(main_repository(Path(folder))) if folder else ""
    except (OSError, ValueError, RuntimeError):
        return folder


@dataclass
class Agent:
    id: str
    tool: str  # claude-code or hermes
    kind: str  # SESSION, SUBAGENT or HANDOVER
    parent: str | None = None  # the id of the agent that started it
    title: str = ""
    folder: str = ""
    model: str = ""
    provider: str = ""  # as the agent names it
    state: str = WORKING
    started: float = 0.0
    updated: float = 0.0
    now: str = ""  # the last thing it did
    last: str = ""  # the type of its last event
    tokens: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0})


@dataclass(frozen=True)
class Event:
    time: float
    agent: str
    type: str
    name: str = ""  # the tool
    text: str = ""
    ok: bool = True
    to: str | None = None  # HANDOFF and RETURN: the other agent
    tokens: int = 0  # what the agent had used by then, all kinds together
    output: int = 0  # those of them that it wrote
    call: str = ""  # TOOL and RESULT: what ties the two together
    added: int = 0  # RESULT of an edit: lines
    removed: int = 0
    full: Any = None  # the whole text, the arguments of a tool call, or a result with parts: output, diff, created


def short(text: Any, limit: int = MAX_TEXT) -> str:
    words = " ".join(str(text or "")[: limit * 4].split())
    return words if len(words) <= limit else words[: limit - 1] + "…"


def clip(value: Any) -> Any:
    """The same value, with each long text in it cut."""
    if isinstance(value, str) and len(value) > MAX_FULL:
        return f"{value[:MAX_FULL]}…\n[{len(value) - MAX_FULL:,} more characters]"
    if isinstance(value, dict):
        return {name: clip(part) for name, part in value.items()}
    return [clip(part) for part in value] if isinstance(value, list) else value


def about(arguments: Any) -> str:
    """One line on what a tool call does."""
    if not isinstance(arguments, dict):
        return short(arguments)
    if isinstance(arguments.get("patch"), str) and (names := PATCHED_FILE.findall(arguments["patch"])):
        return short(", ".join(names))
    found = next((arguments[name] for name in TELLING if isinstance(arguments.get(name), str) and arguments[name]), None)
    return short(found if found is not None else json.dumps(arguments, ensure_ascii=False) if arguments else "")


def _count_diff(diff: str) -> tuple[int, int]:
    """Added and removed lines of a unified diff."""
    lines = [line for line in diff.splitlines() if not line.startswith(("+++ ", "--- "))]
    return sum(line.startswith("+") for line in lines), sum(line.startswith("-") for line in lines)


def _claude_change(record: Mapping[str, Any]) -> tuple[dict[str, Any], int, int]:
    """What an edit changed, from the part of a result that Claude Code keeps for itself: diff or created, and the lines."""
    found = record.get("toolUseResult") or record.get("tool_use_result")
    if not isinstance(found, dict) or not isinstance(found.get("structuredPatch"), list):
        return {}, 0, 0
    if found.get("type") == "create":
        return {"created": True}, len(str(found.get("content") or "").splitlines()), 0
    lines = []
    for part in found["structuredPatch"]:
        if isinstance(part, dict) and isinstance(part.get("lines"), list):
            place = [part.get(name) for name in ("oldStart", "oldLines", "newStart", "newLines")]
            lines += ["@@ -{},{} +{},{} @@".format(*place), *map(str, part["lines"])]
    diff = "\n".join(lines)
    return ({"diff": diff}, *_count_diff(diff)) if diff else ({}, 0, 0)


def _plain(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return " ".join(str(part.get("text") or "") for part in parts if isinstance(part, dict) and part.get("type") == "text")


def _texts(record: Mapping[str, Any]) -> Iterable[str]:
    """The texts of a line that Claude Code itself adds to a conversation, and not those that a tool answered."""
    message, attached = record.get("message"), record.get("attachment")
    if isinstance(message, dict):
        yield _plain(message.get("content"))
    for part in (record.get("content"), *(attached.values() if isinstance(attached, dict) else ())):
        yield _plain(part)


def _note(agent: Agent, event: Event) -> Event:
    """Bring the agent up to date with something it did."""
    agent.started = agent.started or event.time
    agent.updated = max(agent.updated, event.time)
    if event.type == PROMPT:
        agent.title = agent.title or short(event.text, MAX_TITLE)
    elif event.type == TOOL:
        agent.now = f"{event.name}: {event.text}" if event.text else event.name
    elif event.type == TEXT:
        agent.now = event.text
    agent.state, agent.last = WORKING, event.type
    return replace(event, tokens=sum(agent.tokens.values()), output=agent.tokens["output"])


class ClaudeReader:
    """Follows one Claude Code conversation, from its transcript or from `claude -p --output-format stream-json`."""

    def __init__(self, agent: Agent) -> None:
        self.agent = agent
        self.spawned: set[str] = set()  # ids of the tool calls that started subagents
        self.returned: dict[str, tuple[float, str]] = {}  # such a call -> when its subagent ended, and how
        self._tools: dict[str, str] = {}
        self._usage: dict[Any, tuple[int, int, int, int]] = {}
        self._is_named = False

    def take(self, record: Mapping[str, Any], now: float) -> list[Event]:
        kind = record.get("type")
        self._hear(record, now)
        if kind in ("ai-title", "custom-title"):
            title = record.get("customTitle") or record.get("aiTitle")
            if title and (kind == "custom-title" or not self._is_named):
                self.agent.title, self._is_named = short(title, MAX_TITLE), kind == "custom-title"
            return []
        if kind == "api-request-route" and record.get("credential") == "key":
            self.agent.provider = API_KEY
        message = record.get("message")
        if kind not in ("user", "assistant") or not isinstance(message, dict) or record.get("isMeta"):
            return []
        moment = parse_timestamp(record.get("timestamp"))
        moment = now if moment is None else moment
        if isinstance(record.get("cwd"), str):
            self.agent.folder = self.agent.folder or record["cwd"]
        content = message.get("content")
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        if kind == "user":
            return self._user(record, content, blocks, moment)
        return self._assistant(record, message, blocks, moment)

    def _hear(self, record: Mapping[str, Any], now: float) -> None:
        """A background subagent ended. The kind of line that says so differs, the words in it do not."""
        words = next((text for text in _texts(record) if NOTIFICATION.decode() in text), "")
        for call, status in NOTIFIED.findall(words):
            if call in self.spawned and status in NOTIFIED_STATES:
                moment = parse_timestamp(record.get("timestamp"))
                self.returned[call] = (now if moment is None else moment, NOTIFIED_STATES[status])

    def _user(self, record: Mapping[str, Any], content: Any, blocks: list[dict[str, Any]], moment: float) -> list[Event]:
        found = []
        change, added, removed = _claude_change(record)
        for block in blocks:
            if block.get("type") == "tool_result":
                call, text = str(block.get("tool_use_id")), _plain(block.get("content"))
                is_over = self._tools.get(call) == HAND_BACK
                launched = record.get("toolUseResult")
                if call in self.spawned and not (isinstance(launched, dict) and launched.get("status") in LAUNCHED):
                    self.returned[call] = (moment, STOPPED if block.get("is_error") is True else DONE)
                found.append(_note(self.agent, Event(moment, self.agent.id, RESULT, self._tools.pop(call, ""), short(text),
                                                     block.get("is_error") is not True, call=call, added=added, removed=removed,
                                                     full=clip({"output": text, **change} if change else text))))
                if is_over:
                    self.agent.state = DONE
        text = _plain(content).strip()
        if text.startswith(INTERRUPTED):
            self.agent.state = STOPPED
        elif text and not found and not record.get("isCompactSummary") and not text.startswith("<"):  # < starts what Claude Code itself adds
            found.append(_note(self.agent, Event(moment, self.agent.id, PROMPT, text=short(text), full=clip(text))))
        return found

    def _assistant(self, record: Mapping[str, Any], message: dict[str, Any], blocks: list[dict[str, Any]],
                   moment: float) -> list[Event]:
        is_error = record.get("isApiErrorMessage") is True
        if not is_error:
            model = model_name(message)
            self.agent.model = self.agent.model if model.startswith("<") else model  # <synthetic>: Claude Code wrote it itself
            counts = usage_counts(message.get("usage"))
            # Each part of an answer is a line of its own that repeats the counts.
            key = (message.get("id"), record.get("requestId") or record.get("request_id"))
            old = self._usage.get(key, (0, 0, 0, 0))
            new = (counts.input, counts.output, counts.cache_read, counts.cache_write_5m + counts.cache_write_1h)
            new = max(old, new, key=lambda count: count[1])
            self._usage[key] = new
            for name, before, after in zip(self.agent.tokens, old, new):
                self.agent.tokens[name] += after - before
        found = []
        for block in blocks:
            if block.get("type") == "text" and str(block.get("text") or "").strip():
                found.append(Event(moment, self.agent.id, TEXT, text=short(block["text"]), ok=not is_error, full=clip(block["text"])))
            elif block.get("type") == "tool_use":
                name, call = str(block.get("name") or ""), str(block.get("id"))
                self._tools[call] = name
                if name in SPAWN_TOOLS:
                    self.spawned.add(call)
                found.append(Event(moment, self.agent.id, TOOL, name, about(block.get("input")), call=call, full=clip(block.get("input"))))
        found = [_note(self.agent, event) for event in found]
        if is_error:
            self.agent.state = FAILED
        elif any(event.type == TOOL and event.name == HAND_BACK for event in found):  # its report goes out through a tool
            self.agent.state = DONE
        elif message.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens", "refusal"):
            self.agent.state = DONE if self.agent.kind == SUBAGENT else IDLE
        return found


class HermesReader:
    """Follows the sessions in one Hermes database."""

    def __init__(self, path: Path, since: float, prefix: str = f"{HERMES}:") -> None:
        self.path = path
        self.agents: dict[str, Agent] = {}
        self._since, self._prefix, self._last = since, prefix, 0
        self._seen: set[Any] = set()
        self._finish: dict[str, str] = {}
        self._written: dict[str, int] = {}  # call that writes a file -> its lines

    def poll(self) -> list[Event]:
        """What is new. A database that is missing, locked or from another Hermes version gives nothing."""
        if not self.path.is_file():
            return []
        try:
            with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)) as database:
                database.row_factory = sqlite3.Row
                newest = database.execute("SELECT max(id) FROM messages").fetchone()[0] or 0
                start = self._last if newest >= self._last else 0  # less than before: it is another database now
                rows = database.execute(
                    f"SELECT {self._columns(database, 'messages', HERMES_MESSAGE_COLUMNS)} FROM messages "
                    "WHERE id > ? AND id <= ? AND timestamp >= ? ORDER BY id", (start, newest, self._since)).fetchall()
                wanted = sorted({str(row["session_id"]) for row in rows} | set(self.agents))
                sessions = [
                    session for first in range(0, len(wanted), 500) for part in [wanted[first:first + 500]]
                    for session in database.execute(
                        f"SELECT {self._columns(database, 'sessions', HERMES_SESSION_COLUMNS)} FROM sessions "
                        f"WHERE id IN ({','.join('?' * len(part))})", part)
                ]
        except sqlite3.Error:
            return []
        self._last = newest
        hidden = {session["id"] for session in sessions if session["hidden"]}
        for session in sessions:
            if session["id"] not in hidden:
                self._session(session)
        found: list[Event] = []
        for row in rows:
            if row["session_id"] in self.agents and row["active"] != 0 and not row["_compressed_summary"]:
                try:
                    found += self._message(row)
                except ODD:
                    continue
        for session in sessions:
            if session["id"] in self.agents:
                self._state(session)
        return found

    @staticmethod
    def _columns(database: sqlite3.Connection, table: str, wanted: Iterable[str]) -> str:
        present = {row["name"] for row in database.execute(f"PRAGMA table_info({table})")}
        return ", ".join(name if name in present else f"NULL AS {name}" for name in wanted)

    def _session(self, row: sqlite3.Row) -> None:
        is_subagent = row["source"] == SUBAGENT
        agent = self.agents.setdefault(row["id"], Agent(
            f"{self._prefix}{row['id']}", HERMES, SUBAGENT if is_subagent else SESSION,
            f"{self._prefix}{row['parent_session_id']}" if is_subagent and row["parent_session_id"] else None,
            started=row["started_at"] or 0.0, updated=row["started_at"] or 0.0,
        ))
        agent.folder, agent.model = row["cwd"] or agent.folder, row["model"] or agent.model
        agent.provider = row["billing_provider"] or agent.provider
        agent.title = short(row["title"], MAX_TITLE) or agent.title
        for name in agent.tokens:
            agent.tokens[name] = row[f"{name}_tokens"] or 0

    def _message(self, row: sqlite3.Row) -> list[Event]:
        key = row["message_uid"] or (row["session_id"], row["role"], row["timestamp"], row["tool_call_id"])
        if key in self._seen:  # Hermes writes messages again when it shortens a conversation
            return []
        self._seen.add(key)
        agent, moment = self.agents[row["session_id"]], float(row["timestamp"])
        self._finish[row["session_id"]] = (row["finish_reason"] or "") if row["role"] == "assistant" else ""
        found = []
        if row["role"] == "user":
            text = str(row["content"] or "")
            found.append(Event(moment, agent.id, PROMPT, text=short(text.rpartition("TASK:\n")[2] if agent.kind == SUBAGENT else text),
                               full=clip(text)))
        elif row["role"] == "tool":
            call, data, is_ok = row["tool_call_id"] or "", _loads(row["content"], dict), not _is_error(row["content"])
            added, removed = _count_diff(str(data.get("diff") or ""))
            added = self._written.pop(call, 0) or added
            found.append(Event(moment, agent.id, RESULT, row["tool_name"] or "", short(row["content"]), is_ok, call=call,
                               added=added if is_ok else 0, removed=removed, full=clip(data or str(row["content"] or ""))))
        elif row["role"] == "assistant":
            if str(row["content"] or "").strip():
                found.append(Event(moment, agent.id, TEXT, text=short(row["content"]), full=clip(str(row["content"]))))
            for call in _loads(row["tool_calls"], list):
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict):
                    arguments = _loads(function.get("arguments"), dict)
                    if function.get("name") == "write_file" and isinstance(arguments.get("content"), str):
                        self._written[str(call.get("id") or "")] = len(arguments["content"].splitlines())
                    found.append(Event(moment, agent.id, TOOL, str(function.get("name") or ""), about(arguments),
                                       call=str(call.get("id") or ""), full=clip(arguments)))
        return [_note(agent, event) for event in found]

    def _state(self, row: sqlite3.Row) -> None:
        agent, finish = self.agents[row["id"]], self._finish.get(row["id"], "")
        if finish in HERMES_FAILED:
            agent.state = FAILED
        elif row["ended_at"]:
            agent.state, agent.updated = DONE, max(agent.updated, row["ended_at"])
        elif finish and finish != "tool_calls":
            agent.state = DONE if agent.kind == SUBAGENT else IDLE


def _loads(text: Any, kind: type) -> Any:
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _is_error(result: Any) -> bool:
    """Hermes keeps no flag for it: its tools answer with JSON that has an error text or an exit code, and to a
    tool it does not have, it answers itself."""
    if str(result or "").startswith("Tool '") and "' does not exist" in str(result)[:200]:
        return True
    data = _loads(result, dict)
    return bool(data.get("error")) or bool(data.get("exit_code"))


class RunLog:
    """The log of one handed-over task. A problem here never stops the task."""

    def __init__(self, home: Path, name: str, agent: Agent, clock: Callable[[], float]) -> None:
        self.agent, self._clock, self._path = agent, clock, home / RUNS_DIRNAME / f"{name}.jsonl"
        self._lock, self._last = threading.Lock(), {}
        self._helpers: dict[str, Agent] = {}  # the subagents that the agent itself started
        self._held: int | None = None
        try:
            self._held = hold_lock(self._path.with_suffix(LOCK_SUFFIX))
            for old in self._path.parent.glob("*.jsonl"):
                if clock() - old.stat().st_mtime > RUN_KEEP_SECONDS:
                    old.with_suffix(LOCK_SUFFIX).unlink(missing_ok=True)
                    old.unlink()
        except OSError:
            pass

    def add(self, *events: Event) -> None:
        with self._lock:
            states = [asdict(agent) for agent in (self.agent, *self._helpers.values())]
            lines = [json.dumps({"agent": state}) for state in states if state != self._last.get(state["id"])]
            lines += [json.dumps({"event": asdict(event)}) for event in events]
            self._last = {state["id"]: state for state in states}
            try:
                with open(self._path, "a", encoding="utf-8", newline="\n",
                          opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
                    file.writelines(line + "\n" for line in lines)
            except OSError:
                pass

    def helpers_at_work(self) -> list[Agent]:
        return [agent for agent in list(self._helpers.values()) if agent.state == WORKING]

    def note(self, type_: str, text: str = "", ok: bool = True) -> None:
        self.add(_note(self.agent, Event(self._clock(), self.agent.id, type_, text=short(text), ok=ok, full=clip(text))))

    def claude_line(self) -> Callable[[str], None]:
        """What to call with each line of Claude's stream."""
        reader = ClaudeReader(self.agent)

        def take(line: str) -> None:
            record = _loads(line, dict)
            # The first line the agent gets is the task, which the log has already.
            if record.get("type") in ("user", "assistant"):
                events = [event for event in reader.take(record, self._clock()) if event.type != PROMPT]
                self.agent.state = WORKING
                self.add(*events)
            elif record.get("type") == "result":  # the lines before it count only the start of each answer
                counts = usage_counts(record.get("usage"))
                self.agent.tokens = {"input": counts.input, "output": counts.output, "cache_read": counts.cache_read,
                                     "cache_write": counts.cache_write_5m + counts.cache_write_1h}

        return take

    def hermes_poll(self, database: Path) -> Callable[[], None]:
        """What to call again and again while Hermes works in a home of its own."""
        reader = HermesReader(database, 0.0, f"{self.agent.id}/")
        spent = dict(self.agent.tokens)  # by an attempt before this one

        def poll() -> None:
            events, own = reader.poll(), set()
            for agent in reader.agents.values():
                if agent.kind == SESSION:
                    own.add(agent.id)
                    self.agent.model = agent.model or self.agent.model
                    self.agent.tokens = {name: spent[name] + count for name, count in agent.tokens.items()}
                    self.agent.provider = agent.provider or self.agent.provider
                else:
                    self._helpers[agent.id] = agent
            for agent in self._helpers.values():
                if agent.parent in own or agent.parent is None:
                    agent.parent = self.agent.id
            self.add(*[_note(self.agent, replace(event, agent=self.agent.id)) if event.agent in own else event
                       for event in events if event.agent not in own or event.type != PROMPT])

        return poll

    def end(self, ok: bool, text: str = "") -> None:
        event = _note(self.agent, Event(self._clock(), self.agent.id, END, text=short(text), ok=ok, full=clip(text)))
        self.agent.state = DONE if ok else FAILED
        for agent in self._helpers.values():  # they end with it
            agent.state = DONE if agent.state in (DONE, IDLE) else FAILED
        self.add(event)
        if self._held is not None:
            try:
                release_lock(self._held)
                self._path.with_suffix(LOCK_SUFFIX).unlink(missing_ok=True)
            except OSError:
                pass
            self._held = None


def _is_alive(pid: Any, started: Any) -> bool:
    """Whether the process that wrote a file still runs. On Windows the file itself has to do: asking there would end the process."""
    if os.name == "nt" or not isinstance(pid, int) or pid <= 0:
        return os.name == "nt"
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    try:
        now = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return True
    return not str(started).isdigit() or str(started) == now  # else another program has the number now


def open_sessions(claude: Path) -> dict[str, str]:
    """The conversations that a Claude Code process has open, with what it says of them: busy, idle or nothing."""
    found = {}
    for path in (claude / SESSIONS_DIRNAME).glob("*.json"):
        try:
            data = _loads(path.read_text(encoding="utf-8"), dict)
        except (OSError, ValueError):
            continue
        if isinstance(data.get("sessionId"), str) and _is_alive(data.get("pid"), data.get("procStart")):
            found[data["sessionId"]] = str(data.get("status") or "")
    return found


def is_running(log: Path) -> bool | None:
    """Whether the process of a handed-over task still lives; None when its log does not tell, or when it ended by itself."""
    return is_locked(log.with_suffix(LOCK_SUFFIX))


@dataclass
class _Tail:
    path: Path
    offset: int = 0

    def lines(self) -> list[bytes]:
        """The complete lines written since the last call."""
        try:
            size = self.path.stat().st_size
            if size < self.offset:
                self.offset = 0
            if size == self.offset:
                return []
            with self.path.open("rb") as file:
                file.seek(self.offset)
                data = file.read()
        except OSError:
            return []
        end = data.rfind(b"\n") + 1
        self.offset += end
        return data[:end].split(b"\n")[:-1]


class Feed:
    """Everything the agents did lately, numbered, so that a page can ask for what came after the last number it has."""

    def __init__(self, home: Path, claude: Path, hermes: Path, clock: Callable[[], float] = time.time) -> None:
        self._home, self._claude, self._hermes, self._clock = home, claude, hermes, clock
        self._lock = threading.Lock()
        self._number = 0
        self._events: deque[tuple[int, dict[str, Any], bytes]] = deque(maxlen=MAX_EVENTS)  # number, what the page gets, the whole step
        self._sent: dict[str, tuple[int, dict[str, Any]]] = {}  # agent id -> the number of its last change, and how it was
        self._gone: dict[str, int] = {}
        self._claudes: dict[Path, tuple[_Tail, ClaudeReader]] = {}
        self._parents: dict[Path, tuple[str, str]] = {}  # subagent file -> its session and the call that started it
        self._runs: dict[Path, tuple[_Tail, dict[str, Agent]]] = {}
        self._killed: set[Path] = set()  # runs whose process is gone
        self._ran: set[Path] = set()  # runs that were seen alive
        self._alive: set[str] = set()  # the agents of those that live now
        self._databases: dict[Path, HermesReader] = {}
        self._open: dict[str, str] = {}
        self._were_open: set[str] = set()
        self._handed: dict[str, bool] = {}  # started agents already told about -> whether their return was told too
        self._sources: dict[str, dict[str, str]] = {}
        self._searched = self._polled = float("-inf")

    def since(self, number: int) -> dict[str, Any]:
        with self._lock:
            if time.monotonic() - self._polled >= POLL_SECONDS / 2:
                self._poll()
                self._polled = time.monotonic()
            return {
                "number": self._number,
                "agents": [agent for changed, agent in self._sent.values() if changed > number],
                "gone": [name for name, changed in self._gone.items() if changed > number],
                "events": sorted((event for added, event, _ in self._events if added > number), key=lambda event: event["time"]),
            }

    def step(self, number: int) -> Any:
        """The whole text or the arguments of an event. Raises LookupError when it is not kept any more."""
        with self._lock:
            packed = next((packed for added, _, packed in self._events if added == number), None)
        if packed is None:
            raise LookupError(number)
        return json.loads(zlib.decompress(packed))

    def _poll(self) -> None:
        now = self._clock()
        if time.monotonic() - self._searched >= SEARCH_SECONDS:
            self._search(now - RECENT_SECONDS)
            self._searched = time.monotonic()
        events = [event for tail, reader in self._claudes.values() for event in self._read_claude(tail, reader, now)]
        events += [event for reader in self._databases.values() for event in reader.poll()]
        events += [event for tail, agents in self._runs.values() for event in self._read_run(tail, agents)]
        agents = {agent.id: agent for agent in self._agents() if now - agent.updated <= RECENT_SECONDS}
        states = {name: self._state(agent, now) for name, agent in agents.items()}
        busy = {agent.parent for name, agent in agents.items() if states[name] == WORKING}
        for agent in agents.values():  # one that waits for a result is not done before it has read it
            if states[agent.id] in OVER and now - agent.updated < HEAR_SECONDS and agent.parent in agents \
                    and agents[agent.parent].updated <= agent.updated:
                busy.add(agent.parent)
        events += self._handoffs(agents, states)
        for event in sorted((event for event in events if event.agent in agents or event.to in agents), key=lambda event: event.time):
            self._number += 1
            about_it = {item.name: getattr(event, item.name) for item in fields(Event) if item.name != "full"}
            full = event.text if event.full is None else event.full
            self._events.append((self._number, {"id": self._number, **about_it}, zlib.compress(json.dumps(full).encode(), 1)))
        for name, agent in agents.items():
            state = asdict(agent)
            del state["provider"], state["last"]
            state["source"], state["project"] = self._source(agent), project_of(agent.folder)
            is_waiting = name in busy and (states[name] in (IDLE, QUIET) or states[name] == WORKING and agent.last == TOOL)
            state["state"] = WAITING if is_waiting else states[name]
            state["ended"] = agent.updated if states[name] in OVER else None
            if name not in self._sent or self._sent[name][1] != state:
                self._number += 1
                self._sent[name] = (self._number, state)
                self._gone.pop(name, None)
        for name in self._sent.keys() - agents.keys():
            self._number += 1
            self._gone[name] = self._number
            del self._sent[name]

    def _state(self, agent: Agent, now: float) -> str:
        if agent.tool == CLAUDE_CODE and agent.kind != HANDOVER:
            session = agent.id.split(":")[1]
            if session in self._were_open and session not in self._open:  # its window was closed
                return {WORKING: STOPPED, IDLE: DONE}.get(agent.state, agent.state)
            if agent.kind == SESSION and agent.state == WORKING and self._open.get(session) == BUSY:
                return WORKING  # however long one step takes
        if agent.id in self._alive and agent.kind == HANDOVER and agent.state == WORKING:
            return WORKING  # its process lives, and ends it by itself when the time is over
        return QUIET if agent.state == WORKING and now - agent.updated > QUIET_SECONDS else agent.state

    def _source(self, agent: Agent) -> dict[str, str]:
        if agent.tool == CLAUDE_CODE:
            return {"kind": OTHER if agent.provider == API_KEY else CLAUDE_PLAN, "provider": "anthropic", "model": agent.model}
        found = None
        if agent.provider in (PROVIDER, ""):  # "": Hermes has no answer yet
            helper, _, picked = agent.model.partition(":")  # notostack-helper:MODEL or notostack-auto:MODEL
            found = self._sources.get(agent.model) or (self._sources.get(picked) or self._sources.get(helper) if helper in (AUTO_MODEL, HELPER_MODEL) else None)
        return found or {"kind": OTHER, "provider": agent.provider, "model": agent.model}

    def _read_sources(self) -> dict[str, dict[str, str]]:
        try:
            models = [model for model in load_models(self._home) if model.provider == GATEWAY]
        except (CatalogError, OSError):
            return {}
        found = {}
        for model in models:
            kind = LOCAL if model.tier == LOCAL_TIER else FREE
            maker = (model.upstream or "").partition("/")[0] if kind == FREE else LOCAL
            found[model.id] = {"kind": kind, "provider": maker, "model": model.id}
        kinds = {source["kind"] for source in found.values()}
        own = kinds.pop() if len(kinds) == 1 else MIXED
        return {**found, **{name: {"kind": FREE if name == ROTATING_MODEL else own, "provider": GATEWAY, "model": name}
                            for name in OWN_MODELS}}

    def _handoffs(self, agents: Mapping[str, Agent], states: Mapping[str, str]) -> Iterable[Event]:
        unnamed = {reader.agent.id for path, (_, reader) in self._claudes.items() if self._parents.get(path, ("", "x"))[1] == ""}
        for name, agent in agents.items():
            is_over = states[name] in OVER
            if agent.parent is None or (name in unnamed and not is_over):  # its parent can still change
                continue
            if name not in self._handed:
                self._handed[name] = False
                yield Event(agent.started, agent.parent, HANDOFF, text=agent.title, to=name)
            if is_over and not self._handed[name]:
                self._handed[name] = True
                yield Event(agent.updated, name, RETURN, text=agent.now, ok=states[name] == DONE, to=agent.parent,
                            tokens=sum(agent.tokens.values()), output=agent.tokens["output"])

    def _agents(self) -> Iterable[Agent]:
        owners = {call: reader.agent.id for _, reader in self._claudes.values() for call in reader.spawned}
        returned = {call: end for _, reader in self._claudes.values() for call, end in reader.returned.items()}
        for path, (_, reader) in self._claudes.items():
            if path in self._parents:
                session, call = self._parents[path]
                reader.agent.parent = owners.get(call, session)
                ended, state = returned.get(call, (0.0, ""))
                if reader.agent.state not in OVER and ended >= reader.agent.updated:  # later signs: it was given more to do
                    reader.agent.state, reader.agent.updated = state, ended
            if reader.agent.updated:
                yield reader.agent
        for database in self._databases.values():
            yield from database.agents.values()
        self._alive.clear()
        for path, (_, agents) in self._runs.items():
            if path not in self._killed and any(agent.state not in OVER for agent in agents.values()):
                lives = is_running(path)
                if lives:
                    self._ran.add(path)
                    self._alive |= agents.keys()
                elif lives is False:
                    self._killed.add(path)
            for agent in agents.values():
                if path in self._killed and agent.state not in OVER:
                    agent.state = STOPPED
                    if path in self._ran:  # it ended just now, not at its last sign
                        agent.updated = self._clock()
                yield agent

    def _search(self, oldest: float) -> None:
        def is_recent(path: Path) -> bool:
            try:
                return path.stat().st_mtime >= oldest
            except OSError:
                return False

        self._sources = self._read_sources()
        self._open = open_sessions(self._claude)
        self._were_open |= self._open.keys()
        for path in transcript_paths(self._claude):
            if path not in self._claudes and is_recent(path):
                self._claudes[path] = (_Tail(path), ClaudeReader(self._claude_agent(path)))
        for path, (_, call) in list(self._parents.items()):
            if not call:
                self._read_meta(path, self._claudes[path][1].agent)
        for path in (self._home / RUNS_DIRNAME).glob("*.jsonl"):
            if path not in self._runs and is_recent(path):
                self._runs[path] = (_Tail(path), {})
        for path in (self._hermes / "state.db", *self._hermes.glob("profiles/*/state.db")):
            if path not in self._databases and path.is_file():
                self._databases[path] = HermesReader(path, oldest)

    def _claude_agent(self, path: Path) -> Agent:
        if SUBAGENT_DIRNAME not in path.parts[len(self._claude.parts):]:
            return Agent(f"{CLAUDE_CODE}:{path.stem}", CLAUDE_CODE, SESSION)
        folder = next(parent for parent in path.parents if parent.name == SUBAGENT_DIRNAME)
        session = f"{CLAUDE_CODE}:{folder.parent.name}"
        self._parents[path] = (session, "")
        return Agent(f"{session}:{path.stem}", CLAUDE_CODE, SUBAGENT, session)

    def _read_meta(self, path: Path, agent: Agent) -> None:
        """What the file beside a subagent's transcript says. It can appear after the transcript."""
        try:
            meta = _loads(path.with_name(path.stem + META_SUFFIX).read_text(encoding="utf-8"), dict)
        except (OSError, ValueError):
            return
        self._parents[path] = (self._parents[path][0], str(meta.get("toolUseId") or ""))
        agent.title = short(meta.get("description") or meta.get("agentType"), MAX_TITLE) or agent.title

    @staticmethod
    def _read_claude(tail: _Tail, reader: ClaudeReader, now: float) -> list[Event]:
        found = []
        for line in tail.lines():
            # Most of a transcript is other kinds of lines, some of them large.
            if b'"user"' in line or b'"assistant"' in line or b'-title"' in line or b'"api-request-route"' in line or NOTIFICATION in line:
                try:
                    found += reader.take(_loads(line, dict), now)
                except ODD:  # one odd line must not stop the page
                    continue
        return found

    @staticmethod
    def _read_run(tail: _Tail, agents: dict[str, Agent]) -> list[Event]:
        names, found = {item.name for item in fields(Agent)}, []
        for line in tail.lines():
            record = _loads(line, dict)
            try:
                if "agent" in record:
                    agent = Agent(**{name: value for name, value in record["agent"].items() if name in names})
                    agents[agent.id] = agent
                elif "event" in record:
                    event = Event(**record["event"])
                    found.append(event)
                    if event.type == END and event.text == STOPPED_NOTE and event.agent in agents:
                        for agent in agents.values():
                            agent.state = STOPPED if agent.state == FAILED else agent.state
            except (TypeError, AttributeError):
                continue
        return found
