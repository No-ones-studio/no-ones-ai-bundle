"""Give Codex CLI and Hermes the gateway's models, as an extra choice beside the ones they have.

Each gets files of its own, which only notostack writes: a Codex profile (`codex --profile notostack`) and a
Hermes provider plugin (`hermes chat --provider notostack -m MODEL`). The user's config.toml and config.yaml are
never opened, so uninstall is deleting the files. Both ask ``gateway_key`` for the key at each start, so no key
is written into them.
"""

import json
import shutil
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from notostack.agents import AGENTS, CODEX, HERMES
from notostack.catalog import LOCAL_TIER, Model
from notostack.gateway import AGENT_CONTEXT_TOKENS, HOST, PORT, TOOL, is_agent_sized, rotating_model
from notostack.gateway_key import HOME_FLAG, MODULE
from notostack.manifest import Manifest, OwnedBlock, update_manifest
from notostack.markers import HASH_STYLE, upsert_block
from notostack.router import FREE_TIER
from notostack.textfile import write_user_file

BLOCK_ID = "gateway-models"
PROVIDER = "notostack"
KEY_ENV = "NOTOSTACK_GATEWAY_KEY"
BASE_URL = f"http://{HOST}:{PORT}/v1"
KEY_TIMEOUT_SECONDS = 10
CODEX_PROFILE = f"{PROVIDER}.config.toml"
HERMES_PLUGIN = Path("plugins", "model-providers", PROVIDER)
SUPPORTED = (CODEX, HERMES)


class AgentModelsError(Exception):
    pass


def gateway_models(catalog: Sequence[Model]) -> list[Model]:
    """The gateway's models that can hold an agent's work: the local ones, the rotating one, then each free one."""
    fitting = [m for m in catalog if m.provider == TOOL and is_agent_sized(m)]
    rotating = rotating_model(catalog)
    return [*(m for m in fitting if m.tier == LOCAL_TIER), *([rotating] if rotating else []),
            *(m for m in fitting if m.tier == FREE_TIER)]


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
        f"base_url = {_text(BASE_URL)}",
        'wire_api = "responses"',
        "",
        f"[model_providers.{PROVIDER}.auth]",
        f"command = {_text(command)}",
        f"args = [{', '.join(map(_text, args))}]",
        f"timeout_ms = {KEY_TIMEOUT_SECONDS * 1000}",
    ])


def hermes_plugin(home: Path, model: Model, python: str) -> str:
    command = ", ".join(map(_text, _key_command(home, python)))
    return f'''# hermes chat --provider {PROVIDER} -m MODEL
import os
import subprocess
from importlib.util import find_spec

from providers import register_provider
from providers.base import ProviderProfile


def gateway_key(cwd):
    """The key for the project in cwd: free models only where free_tier.json allows them."""
    try:
        done = subprocess.run([{command}], cwd=cwd,
                              capture_output=True, text=True, timeout={KEY_TIMEOUT_SECONDS}, stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


class Gateway(ProviderProfile):
    def resolve_api_key_secret(self):
        # Hermes 1.x serves every project from one process, so its own directory says nothing about the session.
        try:
            from agent.runtime_cwd import scoped_session_cwd
            cwd = scoped_session_cwd()
        except Exception:
            cwd = ""
        return gateway_key(cwd or NO_PROJECT), "{PROVIDER}"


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
    description="Local and free models (start it with: notostack gateway start)",
    env_vars=("{KEY_ENV}",),
    base_url="{BASE_URL}",
    fallback_models=({_text(model.id)},),
    default_aux_model={_text(model.id)},
))'''


HERMES_MANIFEST = f"""name: {PROVIDER}-provider
kind: model-provider
version: 1.0.0
description: Local and free models through the notostack gateway"""


def _contents(agent: str, root: Path, home: Path, model: Model, python: str) -> dict[Path, str]:
    if agent == CODEX:
        return {root / CODEX_PROFILE: codex_profile(home, model, python)}
    plugin = root / HERMES_PLUGIN
    return {plugin / "__init__.py": hermes_plugin(home, model, python), plugin / "plugin.yaml": HERMES_MANIFEST}


def _owned(manifest: Manifest) -> set[str]:
    return {block.path for block in manifest.blocks if block.block_id == BLOCK_ID}


def plan(
    home: Path, agent: str, root: Path, catalog: Sequence[Model], manifest: Manifest, python: str = sys.executable,
) -> list[tuple[Path, str, str]]:
    """Each file with its text before and after. Raises when a file of that name is not notostack's."""
    models = gateway_models(catalog)
    if not models:
        raise AgentModelsError(
            f"models.json has no gateway model with room for {AGENTS[agent].label} (a context window of at least "
            f"{AGENT_CONTEXT_TOKENS} tokens); add one, for example with `notostack keys`")
    planned = []
    for path, body in _contents(agent, root, home, models[0], python).items():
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


def remove_leftovers(manifest: Manifest) -> None:
    """After the files are gone: Python's cache in the Hermes plugin directory, and directories left empty."""
    for block in manifest.blocks:
        directory = Path(block.path).parent
        if block.block_id != BLOCK_ID or directory.parts[-3:] != HERMES_PLUGIN.parts:
            continue
        shutil.rmtree(directory / "__pycache__", ignore_errors=True)
        for empty in (directory, *list(directory.parents)[:2]):
            try:
                empty.rmdir()
            except OSError:
                break  # already gone, or it holds something that is not ours
