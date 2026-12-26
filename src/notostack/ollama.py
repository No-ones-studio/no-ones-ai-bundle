"""What Ollama says about a model, and the adapter check built on it. Nothing here loads a model.

Ollama cuts a prompt that is larger than the context window and still reports success, so a ``context_tokens`` that is
larger than the real window would turn a cut prompt into an answer. ``checked`` makes that a failed attempt.
"""

import http.client
import json
import re
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from notostack.adapters import Adapter, AdapterError, Completion, check_window, local_opener

TIMEOUT_SECONDS = 3
NUM_CTX_PATTERN = re.compile(r"^num_ctx\s+(\d+)\s*$", re.MULTILINE)
TRAINED_SUFFIX = ".context_length"

Fetch = Callable[[str, dict | None], Any]  # (url, JSON to POST or None to GET) -> parsed reply, or OllamaError


class OllamaError(Exception):
    pass


def fetch_json(url: str, payload: dict | None) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with local_opener().open(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read())
    except (OSError, ValueError, http.client.HTTPException) as exc:  # URLError and HTTPError are OSErrors
        raise OllamaError(str(exc)) from exc


def api_base(base_url: str) -> str:
    return base_url.rstrip("/").removesuffix("/v1")


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def configured_window(base: str, model_id: str, fetch: Fetch) -> int | None:
    """The model's own ``num_ctx``, at most what it was trained for. None: it sets none, so Ollama picks at load."""
    reply = fetch(f"{base}/api/show", {"model": model_id})
    if not isinstance(reply, dict) or not isinstance(reply.get("parameters"), str):
        return None
    found = NUM_CTX_PATTERN.search(reply["parameters"])
    if not found:
        return None
    info = reply.get("model_info")
    info = info if isinstance(info, dict) else {}
    trained = [_count(value) for key, value in info.items() if key.endswith(TRAINED_SUFFIX)]
    return min([int(found.group(1)), *(value for value in trained if value)])


def loaded_models(base: str, fetch: Fetch) -> dict[str, dict]:
    """The models in memory now, by full name."""
    reply = fetch(f"{base}/api/ps", None)
    entries = reply.get("models") if isinstance(reply, dict) else None
    if not isinstance(entries, list):
        return {}
    return {entry["name"]: entry for entry in entries if isinstance(entry, dict) and isinstance(entry.get("name"), str)}


def full_name(model_id: str) -> str:
    return model_id if ":" in model_id else f"{model_id}:latest"


def checked(
    adapter: Adapter, base_url: str, declared: Mapping[str, int | None], fetch: Fetch = fetch_json
) -> Adapter:
    """``adapter`` for an Ollama server, failing when ``declared`` (context_tokens per model id) is more than the real
    window, or when prompt and answer took more than that window. The window is looked up once per process."""
    base = api_base(base_url)
    windows: dict[str, int | None] = {}

    def refuse_if_wrong(model_id: str, window: int, completion: Completion | None = None) -> None:
        wanted = declared.get(model_id)
        if wanted is not None and wanted > window:
            raise AdapterError(
                f"models.json declares {wanted} context_tokens, but the real context window in Ollama is {window}; "
                "set context_tokens to that, or make a variant with a larger num_ctx (docs/MODELS.md, Local models)",
                completion.headers if completion else None, completion,
            )

    def complete(model_id: str, prompt: str) -> Completion:
        try:
            if model_id not in windows:
                windows[model_id] = configured_window(base, model_id, fetch)
            window = windows[model_id]
        except OllamaError as exc:
            raise AdapterError(f"cannot ask Ollama at {base} for the context window: {exc}") from exc
        if window is not None:
            refuse_if_wrong(model_id, window)
        completion = adapter(model_id, prompt)
        if window is None:  # no num_ctx of its own: only now that it is loaded is there a window to look at
            try:
                window = _count(loaded_models(base, fetch).get(full_name(model_id), {}).get("context_length"))
            except OllamaError:
                window = None
            if window is None:
                raise AdapterError(
                    "cannot confirm its context window, so the prompt may have been cut; make a variant with num_ctx "
                    "(docs/MODELS.md, Local models)", completion.headers, completion,
                )
            windows[model_id] = window
            refuse_if_wrong(model_id, window, completion)
        check_window(completion, window)
        return completion

    return complete
