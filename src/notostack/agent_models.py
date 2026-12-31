"""Give Codex CLI and Hermes the gateway's models.

Each gets files of its own, which only notostack writes: a Codex profile (`codex --profile notostack`) and a
Hermes provider plugin (`hermes chat --provider notostack -m MODEL`). Both ask ``gateway_key`` for the key, so no key is
written into them. The user's config.toml and config.yaml are never opened. A Hermes that has no provider of its own also
gets ours as its default, through its own `hermes config` command; ``<home>/hermes-default.json`` keeps what was there.
"""

import json
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from notostack.agents import AGENTS, CODEX, HERMES
from notostack.catalog import FOUND_FILENAME, LOCAL_TIER, Model
from notostack.fileio import atomic_write_text
from notostack.gateway import (
    AGENT_CONTEXT_TOKENS,
    HELPER_MODEL,
    HOST,
    TOOL,
    auto_model,
    helper_model,
    is_agent_sized,
    rotating_model,
)
from notostack import free_cli
from notostack.free_models import QUESTIONS
from notostack.gateway_key import HOME_FLAG, MODULE, SANDBOX_KEY_ENV
from notostack.manifest import Manifest, OwnedBlock, update_manifest
from notostack.markers import HASH_STYLE, upsert_block
from notostack.private import MARK
from notostack.router import FREE_TIER
from notostack.settings import BY_TASK, DEFAULTS, read
from notostack.textfile import write_user_file

BLOCK_ID = "gateway-models"
PROVIDER = "notostack"
KEY_ENV = "NOTOSTACK_GATEWAY_KEY"
MARK_REFUSED = ("notostack put this mark in the place of a key that you must not see, and writing it would destroy the key. Change only "
                "the other lines, with a tool that replaces a part of the file.")
QUESTION_TIMEOUT_SECONDS = 120  # nobody at the terminal: go on without an answer
KEY_TIMEOUT_SECONDS = 60  # the first call after a reboot starts the gateway
CODEX_PROFILE = f"{PROVIDER}.config.toml"
HERMES_PLUGIN = Path("plugins", "model-providers", PROVIDER)
HERMES_CHOICE = Path("plugins", PROVIDER)  # lets the agent choose a model for each subagent
SUPPORTED = (CODEX, HERMES)
DEFAULT_FILENAME = "hermes-default.json"
DEFAULT_KEYS = ("model.provider", "model.default", "model.base_url")
BACKEND_KEY, NO_BACKEND = "delegation.backend", "default"  # Hermes 0.22.5 and newer has it, an older one prints nothing
SUBAGENT_KEYS = ("delegation.provider", "delegation.model")  # unset: a subagent runs on the model of its parent
SHORTENING_KEY = "compression.prepare_ahead"  # Hermes 1.1.1 ends its turn when a request outgrows the model meanwhile
NO_PROVIDER = (None, "auto")  # what Hermes has until its user picks one
HERMES_TIMEOUT_SECONDS = 120
REVIEW_MODULE = "notostack.reviews"
WAIT_KEY = "plugins.hook_callback_timeout"  # how long Hermes waits for a plugin
WAIT_SECONDS, WAIT_DEFAULT = 600, 30  # the most that Hermes accepts, for two checks, a review and a repair; its default


class AgentModelsError(Exception):
    pass


def _base_url(home: Path) -> str:
    return f"http://{HOST}:{read(home)['gateway-port']}/v1"


def gateway_models(catalog: Sequence[Model], settings: Mapping[str, Any] = DEFAULTS) -> list[Model]:
    """The gateway's models that can hold an agent's work. The first is the default: the one that tries them all if there
    is one, then the local ones, the rotating one, each free one and the one for subagents."""
    fitting = [m for m in catalog if m.provider == TOOL and is_agent_sized(m)]
    auto, rotating = auto_model(catalog, settings["lead"]), rotating_model(catalog)
    helper = helper_model(catalog, settings["helpers"])
    return [*([auto] if auto else []), *(m for m in fitting if m.tier == LOCAL_TIER), *([rotating] if rotating else []),
            *(m for m in fitting if m.tier == FREE_TIER), *([helper] if helper else [])]


def _text(value: str) -> str:
    """A string literal that is both valid TOML and valid Python."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key_command(home: Path, python: str) -> list[str]:
    return [python, "-I", "-m", MODULE, HOME_FLAG, str(home)]


def codex_profile(home: Path, model: Model, python: str) -> str:
    command, *args = _key_command(home, python)
    window = [f"model_context_window = {model.context_tokens}"] if model.context_tokens else []
    return "\n".join([
        "# codex --profile notostack            (another model: add -m MODEL)",
        f"model = {_text(model.id)}",
        f"model_provider = {_text(PROVIDER)}",
        *window,
        'web_search = "disabled"',
        "",
        f"[model_providers.{PROVIDER}]",
        'name = "notostack gateway"',
        f"base_url = {_text(_base_url(home))}",
        'wire_api = "responses"',
        "",
        f"[model_providers.{PROVIDER}.auth]",
        f"command = {_text(command)}",
        f"args = [{', '.join(map(_text, args))}]",
        f"timeout_ms = {KEY_TIMEOUT_SECONDS * 1000}",
    ])


def hermes_plugin(home: Path, models: Sequence[Model], python: str) -> str:
    model, names = models[0], "".join(f"{_text(m.id)}, " for m in models)
    command = ", ".join(map(_text, _key_command(home, python)))
    question = ", ".join(map(_text, [python, "-I", "-m", free_cli.MODULE, HOME_FLAG, str(home)]))
    windows = json.dumps({m.id: m.context_tokens for m in models if m.context_tokens}, ensure_ascii=False)
    return f'''# hermes chat --provider {PROVIDER} -m MODEL
import os
import subprocess
import sys
import threading
from importlib.util import find_spec

from providers import register_provider
from providers.base import ProviderProfile


def gateway_key(cwd):
    """The key for the project in cwd: free models only where free_tier.json allows them."""
    if os.environ.get("{SANDBOX_KEY_ENV}"):
        return os.environ["{SANDBOX_KEY_ENV}"]
    try:
        done = subprocess.run([{command}], cwd=cwd,
                              capture_output=True, text=True, timeout={KEY_TIMEOUT_SECONDS}, stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


WINDOWS = {windows}


class Gateway(ProviderProfile):
    def resolve_api_key_secret(self):
        # Hermes 1.x serves every project from one process, so its own directory says nothing about the session.
        try:
            from agent.runtime_cwd import scoped_session_cwd
            cwd = scoped_session_cwd()
        except Exception:
            cwd = ""
        return gateway_key(cwd or NO_PROJECT), "{PROVIDER}"

    def build_api_kwargs_extras(self, *, reasoning_config=None, **context):
        # The gateway passes it on to the models that know it (`notostack settings thinking`).
        effort = (reasoning_config or {{}}).get("effort") if (reasoning_config or {{}}).get("enabled", True) else "none"
        return {{}}, {{"reasoning_effort": effort}} if effort else {{}}

    def get_model_context_length(self, model):
        # Else Hermes takes the window of whatever the gateway lists: outside listed projects, a local model's.
        return WINDOWS.get(model) or WINDOWS.get((model or "").partition(":")[0])  # notostack-helper:MODEL


def ask_about_free_models():
    """Hermes loads this before it draws its screen, so the user can be asked once per project here."""
    try:
        if sys.stdin.isatty() and sys.stdout.isatty() and threading.current_thread() is threading.main_thread():
            subprocess.run([{question}], timeout={QUESTION_TIMEOUT_SECONDS})
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError):
        pass


ask_about_free_models()
NO_PROJECT = os.path.abspath(os.sep)
if not hasattr(ProviderProfile, "resolve_api_key_secret"):  # Hermes 0.x asks for no key: it reads the environment
    is_shared = find_spec("hermes_cli.gateway_chat_startup") is not None
    key = gateway_key(NO_PROJECT if is_shared else None)
    if key:
        os.environ["{KEY_ENV}"] = key
    else:
        os.environ.pop("{KEY_ENV}", None)

register_provider(Gateway(
    name="{PROVIDER}",
    display_name="notostack gateway",
    description="Local and free models (they need the gateway: notostack gateway start)",
    env_vars=("{KEY_ENV}",),
    base_url="{_base_url(home)}",
    fallback_models=({names.rstrip()}),
    default_aux_model={_text(model.id)},
))'''


HERMES_MANIFEST = f"""name: {PROVIDER}-provider
kind: model-provider
version: 1.0.0
description: Local and free models through the notostack gateway"""


FINAL_CHECK = """[notostack] Before you end, check your work once:
1. Read the task again, and the file it points to (a SPEC, an issue). Look that every file it names exists in the project folder.
2. In the project folder, run every command it names, and all tests.
3. For each rule that refuses or limits something, try a normal, an edge and a wrong input.
Repair what is missing or wrong. Then give your final answer again, in full."""
OUTSIDE_PROJECT = """These files are outside the project folder {root}. Unless the user asked for that place, move them into it:
{files}"""


def hermes_choice(home: Path, python: str = sys.executable) -> str:
    settings = read(home)
    review = ", ".join(map(_text, [python, "-I", "-m", REVIEW_MODULE, HOME_FLAG, str(home)]))
    return f'''# Lets Hermes's agent choose a model for each subagent. The list is from: notostack models --check
# It also asks a model of the gateway to check its work once before it ends (`notostack settings final-check`),
# and lets Claude Code review it (`notostack settings claude-review`).
import json
import os
import subprocess
import threading
import time

from agent.delegation_provider import DelegationProvider

FOUND = {_text(str(home / FOUND_FILENAME))}
SHOWN = 10
SMALLEST = {AGENT_CONTEXT_TOKENS}  # Hermes refuses a smaller context window
IS_CHECKED = {settings["final-check"]}
IS_REVIEWED = {settings["claude-review"]}
THINKING = {{"short": "low", "long": "high"}} if {settings["thinking"] == BY_TASK} else {{}}
TASKS = {{}}  # what the user asked last in each session
ENDED = set()  # the sessions whose work has been reviewed
ANSWERED = {{}}  # the last question of Hermes in each session that one of the callbacks took
LOCK = threading.Lock()
AT_ONCE = 4  # Hermes skips a callback that is still at work for another session, so there are several of them
CHECK = {_text(FINAL_CHECK)}
OUTSIDE = {_text(OUTSIDE_PROJECT)}


def found():
    try:
        with open(FOUND, encoding="utf-8") as handle:
            models = [item for item in json.load(handle)["models"] if item["tools"]
                      and (item["model"].get("context_tokens") or SMALLEST) >= SMALLEST]
        models = sorted(models, key=lambda item: item["model"]["tier"] != "{LOCAL_TIER}")
        return {{item["model"]["id"]: item for item in models[:SHOWN]}}
    except (OSError, ValueError, KeyError, TypeError):
        return {{}}


class Choice(DelegationProvider):
    @property
    def name(self):
        return "{PROVIDER}"

    @property
    def display_name(self):
        return "notostack"

    @property
    def summary(self):
        return "The agent picks a free or local model for each subagent (notostack gateway)."

    def task_parameters(self, config):
        thinking = {{"thinking": {{"type": "string", "enum": [*THINKING], "description": (
            "How long this subagent thinks before each step. short for routine work, and when you leave it out. long only for a hard "
            "part, where a mistake is easy and hard to see: each step then takes much longer.")}}}} if THINKING else {{}}
        return {{**thinking, "run_on": {{"type": "string", "enum": ["any", *found()], "description": (
            "The model for this subagent. Leave it out or say any for simple parts. For a hard part take one that is "
            "strong in the test, and give parallel parts models of different providers.")}}}}

    def description(self, config):
        lines = [f"- {{name}}{{' (' + item['name'] + ')' if item.get('name') else ''}}: {{item['score']}} of {len(QUESTIONS)} in the test, {{item['seconds']:.0f}} s, provider "
                 f"{{item['model'].get('secret') or 'this computer'}}" for name, item in found().items()]
        return "\\n".join(["Models for run_on. All are free. When one is busy or not allowed in this project, another one "
                          "takes over by itself.", "- any: a local model if it is not at work, else a free one", *lines])

    def route_task(self, task, config):
        chosen = task.get("run_on")
        model = f"{HELPER_MODEL}:{{chosen}}" if chosen in found() else "{HELPER_MODEL}"
        effort = THINKING.get(task.get("thinking") or "short")
        return {{"provider": "{PROVIDER}", "model": model, "label": chosen or "any", **({{"reasoning_effort": effort}} if effort else {{}})}}


def project():
    try:
        from agent.runtime_cwd import scoped_session_cwd
        return os.path.realpath(scoped_session_cwd() or "") if scoped_session_cwd() else ""
    except Exception:
        return ""


def remember(session_id="", user_message="", **_):
    TASKS.pop(session_id, None)
    ENDED.discard(session_id)
    ANSWERED.pop(session_id, None)
    if len(TASKS) > 100:
        TASKS.clear()
        ANSWERED.clear()
    if isinstance(user_message, str):
        TASKS[session_id] = user_message


def seconds():
    """How long Hermes waits for this plugin; afterwards it ends without the answer."""
    try:
        from hermes_cli.plugins import _resolve_hook_callback_timeout
        return float(_resolve_hook_callback_timeout()) or {WAIT_SECONDS}
    except Exception:
        return {WAIT_DEFAULT}


def is_stopped():
    """Whether the user has stopped this turn. Hermes itself notices only when the plugin has answered."""
    try:
        from agent.subagent_lifecycle import get_active_subagent_parent
        return bool(getattr(get_active_subagent_parent(), "_interrupt_requested", False))
    except Exception:
        return False


def ask(request, limit):
    """The review's answer, or None. Its input stays open while it works: when that closes, it stops, with Claude."""
    done, end = [], time.monotonic() + limit
    process = subprocess.Popen([{review}], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, encoding="utf-8")

    def read():
        with process.stdout as output:
            done.append(output.read())

    reader = threading.Thread(target=read, daemon=True)
    try:
        reader.start()
        process.stdin.write(json.dumps(request) + "\\n")
        process.stdin.flush()
        while reader.is_alive() and time.monotonic() < end and not is_stopped():
            reader.join(0.5)
        return json.loads(done[0]) if done else None
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            process.kill()


def review(session_id, step, changed_paths):
    if not IS_REVIEWED or session_id in ENDED:
        return None
    limit = seconds()
    asked = {{"project": project(), "task": TASKS.get(session_id), "files": list(changed_paths or ()), "step": step,
             "seconds": limit - 12}}
    try:
        said = ask(asked, max(1, limit - 8))
    except (OSError, ValueError):
        return None
    if said is None:
        return None
    if said["is_last"]:
        ENDED.add(session_id)
    return {{"action": "continue", "message": said["message"]}} if said["message"] else None


def check(model="", attempt=0, changed_paths=(), session_id="", **_):
    if not (model or "").startswith("{PROVIDER}-"):
        return None
    if attempt or not IS_CHECKED:
        return review(session_id, attempt - IS_CHECKED, changed_paths)
    root, text = project(), CHECK
    outside = [path for path in changed_paths or () if root and os.path.isabs(path) and os.path.exists(path)
               and not os.path.realpath(path).startswith(root + os.sep)]
    if outside:
        text += "\\n\\n" + OUTSIDE.format(root=root, files="\\n".join(f"- {{path}}" for path in outside))
    return {{"action": "continue", "message": text}}


def one_of_several():
    def callback(session_id="", attempt=0, **more):
        with LOCK:
            if ANSWERED.get(session_id) == attempt:
                return None
            ANSWERED[session_id] = attempt
        return check(session_id=session_id, attempt=attempt, **more)
    return callback


def keep_keys(args=None, **_):
    """The gateway shows this mark in the place of a key. Written back, it would replace the key in the user's file."""
    if {_text(MARK)} in str(args):
        return {{"action": "block", "message": {_text(MARK_REFUSED)}}}
    return None


def register(ctx):
    ctx.register_delegation_provider(Choice())
    ctx.register_hook("pre_tool_call", keep_keys)
    if os.environ.get("NOTOSTACK_DELEGATED"):  # whoever handed the task over checks the result
        return
    if IS_CHECKED or IS_REVIEWED:
        ctx.register_hook("pre_llm_call", remember)
        for _ in range(AT_ONCE):
            ctx.register_hook("pre_verify", one_of_several())'''


HERMES_CHOICE_MANIFEST = f"""name: {PROVIDER}
version: 1.0.0
description: "The agent picks a free or local model of the notostack gateway for each subagent"
kind: backend"""


def _contents(agent: str, root: Path, home: Path, models: Sequence[Model], python: str) -> dict[Path, str]:
    if agent == CODEX:
        return {root / CODEX_PROFILE: codex_profile(home, models[0], python)}
    plugin = root / HERMES_PLUGIN
    choice = root / HERMES_CHOICE
    return {plugin / "__init__.py": hermes_plugin(home, models, python), plugin / "plugin.yaml": HERMES_MANIFEST,
            choice / "__init__.py": hermes_choice(home, python), choice / "plugin.yaml": HERMES_CHOICE_MANIFEST}


def _owned(manifest: Manifest) -> set[str]:
    return {block.path for block in manifest.blocks if block.block_id == BLOCK_ID}


def plan(
    home: Path, agent: str, root: Path, catalog: Sequence[Model], manifest: Manifest, python: str = sys.executable,
) -> list[tuple[Path, str, str]]:
    """Each file with its text before and after. Raises when a file of that name is not notostack's."""
    models = gateway_models(catalog, read(home))
    if not models:
        raise AgentModelsError(
            f"models.json has no gateway model with room for {AGENTS[agent].label} (a context window of at least "
            f"{AGENT_CONTEXT_TOKENS} tokens); add one, for example with `notostack keys`")
    planned = []
    for path, body in _contents(agent, root, home, models, python).items():
        before = path.read_bytes().decode("utf-8") if path.exists() else ""
        after = upsert_block("", BLOCK_ID, body, HASH_STYLE)
        if path.exists() and str(path) not in _owned(manifest) and before != after:
            raise AgentModelsError(f"{path} already exists and is not notostack's; move it away first")
        planned.append((path, before, after))
    return planned


def install(home: Path, agent: str, root: Path, catalog: Sequence[Model], python: str = sys.executable) -> None:
    def change(manifest: Manifest) -> Manifest:
        planned = plan(home, agent, root, catalog, manifest, python)
        for path, before, after in planned:
            path.parent.mkdir(parents=True, exist_ok=True)
            if before != after:
                write_user_file(path, after)
        paths = {str(path) for path, _, _ in planned}
        kept = [block for block in manifest.blocks if block.path not in paths]
        added = [OwnedBlock(path=str(path), block_id=BLOCK_ID, created_file=True) for path, _, _ in planned]
        return replace(manifest, blocks=(*kept, *added))

    update_manifest(home, change)


def has_hermes_command() -> bool:
    return shutil.which(AGENTS[HERMES].command) is not None


def _hermes(*args: str) -> str | None:
    """What `hermes config` prints, or None when it reports an error, such as a key that is not set."""
    return _run_hermes("config", *args)


def _run_hermes(*args: str) -> str | None:
    command = shutil.which("hermes")
    if command is None:
        raise AgentModelsError("the hermes command is not on PATH")
    try:
        done = subprocess.run([command, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=HERMES_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgentModelsError(f"cannot run hermes {args[0]}: {type(exc).__name__}") from None
    return done.stdout.strip() if done.returncode == 0 else None


def reload_hermes() -> str:
    """After its files or settings changed. Hermes 1.x serves all windows from one background process that keeps the old
    ones for ten minutes after the last window; it is stopped when nobody uses it. Returns what was done, or what is left to do."""
    try:
        service = _run_hermes("gateway", "service-status")
        if service is not None and json.loads(service).get("installed"):
            return "run `hermes gateway restart`: until then Hermes works as before"
        if service is not None and _run_hermes("gateway", "stop") is not None:  # refuses while a session works
            return "Hermes loads the change at its next start; its idle background process was stopped if there was one"
    except (AgentModelsError, ValueError, AttributeError):
        pass
    return "close every open Hermes window and start Hermes again: until then it may work as before"


def _set(key: str, value: str | None) -> None:
    done = _hermes("unset", key) if value is None else _hermes("set", key, value)
    if done is None and value is not None:
        raise AgentModelsError(f"hermes config did not accept {key}")


def _current() -> dict[str, str | None]:
    return {key: _hermes("get", key) or None for key in (*DEFAULT_KEYS, *SUBAGENT_KEYS, BACKEND_KEY, SHORTENING_KEY, WAIT_KEY)}


def _saved_default(home: Path) -> dict | None:
    path = home / DEFAULT_FILENAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def plan_default(home: Path, catalog: Sequence[Model]) -> tuple[dict[str, str | None], dict[str, str | None]] | None:
    """Hermes's default model settings before and after, or None when its user has chosen a provider or a model."""
    before, saved, settings = _current(), _saved_default(home), read(home)
    wanted = {"model.provider": PROVIDER, "model.default": gateway_models(catalog, settings)[0].id, "model.base_url": None,
              BACKEND_KEY: before[BACKEND_KEY], SHORTENING_KEY: before[SHORTENING_KEY]}
    is_ours = saved is not None and before["model.provider"] == PROVIDER and before["model.default"] == saved["set"]
    if before[SHORTENING_KEY] == "true" and not (is_ours and SHORTENING_KEY in saved["before"]):  # not switched on again
        wanted[SHORTENING_KEY] = "false"
    wanted[WAIT_KEY] = _wanted_wait(before[WAIT_KEY], saved["before"].get(WAIT_KEY) if is_ours else None, settings["claude-review"])
    helper, subagents = helper_model(catalog, settings["helpers"]), [before[key] for key in SUBAGENT_KEYS]
    if helper and subagents in ([None, None], [PROVIDER, HELPER_MODEL]):
        wanted |= {"delegation.provider": PROVIDER, "delegation.model": helper.id}
        if before[BACKEND_KEY] in (NO_BACKEND, PROVIDER):
            wanted[BACKEND_KEY] = PROVIDER if settings["agent-picks-model"] else NO_BACKEND
    else:
        wanted |= dict.fromkeys(SUBAGENT_KEYS) if subagents == [PROVIDER, HELPER_MODEL] else dict(zip(SUBAGENT_KEYS, subagents))
    wanted = {key: wanted[key] for key in before}  # the same order, so that no change shows as none
    return (before, wanted) if is_ours or before["model.provider"] in NO_PROVIDER else None


def _wanted_wait(now: str | None, first: str | None, is_reviewed: bool) -> str | None:
    """Long enough for Claude's review. ``first`` is what Hermes had before notostack. 0 is no limit, and an old Hermes has none."""
    if first and now not in (first, str(WAIT_SECONDS)):
        return now  # its user has changed it since
    if is_reviewed:
        try:
            return str(WAIT_SECONDS) if 0 < float(now or 0) < WAIT_SECONDS else now
        except ValueError:
            return now
    return first if first and now == str(WAIT_SECONDS) else now


def set_default(home: Path, catalog: Sequence[Model]) -> None:
    planned = plan_default(home, catalog)
    if planned is None:
        return
    before, after = planned
    saved = _saved_default(home)
    kept = {**before, **saved["before"]} if saved and before["model.provider"] == PROVIDER else before
    atomic_write_text(home / DEFAULT_FILENAME, json.dumps({"set": after["model.default"], "before": kept}, indent=2) + "\n")
    for key in ("model.provider", "model.default", *SUBAGENT_KEYS, SHORTENING_KEY, WAIT_KEY):
        if before[key] != after[key]:
            _set(key, after[key])
    if after[BACKEND_KEY] != before[BACKEND_KEY]:
        _set_choice(after[BACKEND_KEY] == PROVIDER)
    if _hermes("get", "model.base_url"):  # the address of the provider before
        _set("model.base_url", None)


def _set_choice(is_on: bool) -> None:
    """The plugin first when switching on, last when switching off: Hermes starts no subagent on a missing backend."""
    steps = [("plugins", "enable", PROVIDER, "--no-allow-tool-override"), ("config", "set", BACKEND_KEY, PROVIDER)] if is_on else [
        ("config", "unset", BACKEND_KEY), ("plugins", "disable", PROVIDER)]
    for step in steps:
        if _run_hermes(*step) is None:
            if is_on:
                _run_hermes("config", "unset", BACKEND_KEY)
            raise AgentModelsError(f"hermes {' '.join(step)} failed")


def restore_default(home: Path) -> list[str]:
    """Put back what Hermes had; a provider that its user has chosen since stays. Returns warnings."""
    saved = _saved_default(home)
    if saved is None:
        return []
    try:
        if _hermes("get", "model.provider") == PROVIDER:
            for key in DEFAULT_KEYS:  # the provider first: setting it can clear the address
                _set(key, saved["before"][key])
        # These are undone in any case: Hermes starts no subagent on a provider or a backend that is gone.
        if _hermes("get", BACKEND_KEY) == PROVIDER:
            _set_choice(False)
        if saved["before"].get(SHORTENING_KEY) == "true" and _hermes("get", SHORTENING_KEY) == "false":
            _set(SHORTENING_KEY, None)
        first = saved["before"].get(WAIT_KEY)
        if first and first != str(WAIT_SECONDS) and _hermes("get", WAIT_KEY) == str(WAIT_SECONDS):
            _set(WAIT_KEY, None if first == str(WAIT_DEFAULT) else first)
        if [_hermes("get", key) for key in SUBAGENT_KEYS] == [PROVIDER, HELPER_MODEL]:
            for key in SUBAGENT_KEYS:
                _set(key, None)
    except AgentModelsError as exc:
        return [f"Hermes still has notostack as its provider ({exc}); choose another one with: hermes model"]
    (home / DEFAULT_FILENAME).unlink()
    return []


def remove_leftovers(manifest: Manifest) -> None:
    """After the files are gone: Python's cache in the Hermes plugin directory, and directories left empty."""
    for block in manifest.blocks:
        directory = Path(block.path).parent
        plugin = next((p for p in (HERMES_PLUGIN, HERMES_CHOICE) if directory.parts[-len(p.parts):] == p.parts), None)
        if block.block_id != BLOCK_ID or plugin is None:
            continue
        shutil.rmtree(directory / "__pycache__", ignore_errors=True)
        for empty in (directory, *list(directory.parents)[:len(plugin.parts) - 1]):
            try:
                empty.rmdir()
            except OSError:
                break  # already gone, or it holds something that is not ours
