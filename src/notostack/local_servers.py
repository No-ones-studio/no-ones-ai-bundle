"""The programs on this computer that serve local models: which ones answer, what they serve, and with which window.

Every program is asked at its usual port and at the one of the setting ``local-port``. The window is the one that the
program says it really uses. What a model was trained for is more than that, so it never stands in for it: a window that
the program does not tell is None, which is shown as unknown. Ollama's cloud models are left out.
"""

import http.client
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from notostack.adapters import local_opener
from notostack.ollama import full_name

HOST = "127.0.0.1"
PROBE_SECONDS = 2.0
OLLAMA, LLAMA_SWAP, LLAMA_CPP, LM_STUDIO, VLLM, OTHER = "ollama", "llama-swap", "llama.cpp", "LM Studio", "vLLM", "another server"
PORTS = (11434, 8080, 1234, 8000)  # Ollama; llama-swap and llama.cpp; LM Studio; vLLM

Get = Callable[[int, str], Any]  # (port, path) -> the parsed answer, or None


@dataclass(frozen=True)
class Server:
    kind: str
    port: int
    names: tuple[str, ...]

    @property
    def address(self) -> str:
        """For the field ``server`` of a model: Ollama has its own interface, and all others speak OpenAI's."""
        return f"{OLLAMA if self.kind == OLLAMA else 'openai'}:{self.port}"


def get(port: int, path: str) -> Any:
    try:
        with local_opener().open(f"http://{HOST}:{port}{path}", timeout=PROBE_SECONDS) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _entries(answer: Any, field: str = "data") -> list[dict]:
    entries = answer.get(field) if isinstance(answer, dict) else None
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _kind(port: int, listed: list[dict], ask: Get) -> str:
    owners = {entry.get("owned_by") for entry in listed}
    if "vllm" in owners:
        return VLLM
    if "llamacpp" in owners:
        return LLAMA_CPP
    running = ask(port, "/running")  # first: llama-swap answers for Ollama's version too
    if isinstance(running, dict) and isinstance(running.get("running"), list):
        return LLAMA_SWAP
    version = ask(port, "/api/version")
    if isinstance(version, dict) and isinstance(version.get("version"), str):
        return OLLAMA
    if any("state" in entry for entry in _entries(ask(port, "/api/v0/models"))):
        return LM_STUDIO
    return OTHER


def _elsewhere(port: int, names: Iterable[str], ask: Get) -> set[str]:
    """Models that Ollama lists here and runs on its own servers."""
    tags = _entries(ask(port, "/api/tags"), "models")
    return {entry.get("name") for entry in tags if entry.get("remote_host") or entry.get("remote_model")} | {
        name for name in names if name.endswith(("-cloud", ":cloud"))}


def find(more_ports: Iterable[int] = (), ask: Get = get) -> list[Server]:
    """Every program that lists models now, the ones at ``more_ports`` first."""
    found = []
    for port in dict.fromkeys((*more_ports, *PORTS)):
        listed = [entry for entry in _entries(ask(port, "/v1/models")) if isinstance(entry.get("id"), str)]
        if listed:
            kind, names = _kind(port, listed, ask), [entry["id"] for entry in listed]
            gone = _elsewhere(port, names, ask) if kind == OLLAMA else set()
            found.append(Server(kind, port, tuple(name for name in names if name not in gone)))
    return found


def window(server: Server, name: str, ask: Get = get) -> int | None:
    """The context window that the model really has there. Ollama and LM Studio know it only while the model is loaded."""
    if server.kind == OLLAMA:
        loaded = {entry.get("name"): entry for entry in _entries(ask(server.port, "/api/ps"), "models")}
        return _count(loaded.get(full_name(name), {}).get("context_length"))
    if server.kind == LM_STUDIO:
        entry = _entry(_entries(ask(server.port, "/api/v0/models")), name)
        return _count(entry.get("loaded_context_length")) if entry.get("state") == "loaded" else None
    if server.kind == VLLM:
        return _count(_entry(_entries(ask(server.port, "/v1/models")), name).get("max_model_len"))
    if server.kind == LLAMA_CPP:  # with several models, a server that is asked for one loads it
        props = ask(server.port, "/props" if len(server.names) == 1 else f"/props?model={quote(name, safe='')}")
        settings = props.get("default_generation_settings") if isinstance(props, dict) else None
        return _count(settings.get("n_ctx")) if isinstance(settings, dict) else None
    return None


def _entry(entries: list[dict], name: str) -> dict:
    return next((entry for entry in entries if entry.get("id") == name), {})
