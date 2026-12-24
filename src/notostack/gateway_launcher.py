"""Serve LiteLLM's app on a socket that notostack already bound.

Run by the gateway venv's python, never imported by notostack at run time, so it uses only the
standard library and the venv's packages. Argument 1 is the descriptor of a listening socket on
127.0.0.1. LiteLLM's own command line is not used, so the port is always the one notostack bound.

The LiteLLM internals it relies on are the three constants below. LiteLLM reads CONFIG_FILE_PATH
and LITELLM_MASTER_KEY from the environment when the app starts. Upgrading LiteLLM means updating
these and rerunning the live handoff check.

Around the app sits ``Guard``. The gateway has two keys: the master key, and a local key that opens
the local models only. An agent working in a project that is not listed for free models gets the
local key, so its code cannot reach a free API.
"""

import hmac
import json
import os
import socket
import sys
from importlib import import_module, metadata

LITELLM_VERSION = "1.110.1"
APP_MODULE = "litellm.proxy.proxy_server"
APP_NAME = "app"
LOOPBACK = "127.0.0.1"
GUARD_ENV = "NOTOSTACK_GUARD"
MODEL_PATHS = frozenset({"/v1/models", "/models"})
CHAT_PATHS = frozenset({"/v1/chat/completions", "/chat/completions", "/v1/responses", "/responses"})
BEARER = b"bearer "


class Guard:
    """ASGI wrapper: lists the models with their context windows, and holds the local key to the local models."""

    def __init__(self, app, master_key, local_key, models):
        self._app = app
        self._master = master_key.encode()
        self._local = local_key.encode()
        self._models = models
        self._local_ids = {model["id"] for model in models if model["local"]}

    async def __call__(self, scope, receive, send):
        key = self._key(scope)
        is_local = hmac.compare_digest(key, self._local)
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"] in MODEL_PATHS and (
                is_local or hmac.compare_digest(key, self._master)):
            return await _reply(send, 200, self._listing(is_local))
        if not is_local:
            return await self._app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        body = await _body(receive)
        refusal = self._refusal(scope, body)
        if refusal:
            return await _reply(send, 403, {"error": {"message": refusal, "type": "notostack", "code": "403"}})
        headers = [pair for pair in scope["headers"] if pair[0].lower() != b"authorization"]
        headers.append((b"authorization", b"Bearer " + self._master))
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self._app({**scope, "headers": headers}, replay, send)

    @staticmethod
    def _key(scope):
        values = [value for name, value in scope.get("headers", ()) if name.lower() == b"authorization"]
        if len(values) != 1 or values[0][:len(BEARER)].lower() != BEARER:
            return b""
        return values[0][len(BEARER):].strip()

    def _listing(self, is_local):
        # "models": Codex CLI looks for a list of its own there, and logs an error without it.
        return {"object": "list", "models": [], "data": [
            {"id": model["id"], "object": "model", "created": 0, "owned_by": "notostack",
             **({"context_length": model["context_tokens"]} if model["context_tokens"] else {})}
            for model in self._models if model["local"] or not is_local
        ]}

    def _refusal(self, scope, body):
        """Why the local key may not send this request, or None."""
        if scope["method"] != "POST" or scope["path"] not in CHAT_PATHS:
            return "this key opens only the chat and responses endpoints"
        try:
            data = json.loads(body)
        except ValueError:
            return "the request is not JSON"
        model = data.get("model") if isinstance(data, dict) else None
        if not isinstance(model, str) or model not in self._local_ids:
            return (f"{model!r} is not a local model, and this project is not listed for free models; "
                    "add it to free_tier.json (`notostack keys` offers to) or use a local model")
        if any(name.endswith("fallbacks") for name in data):
            return "fallback models are not allowed with this key"
        return None


async def _body(receive):
    parts = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return b""
        parts.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(parts)


async def _reply(send, status, data):
    body = json.dumps(data).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _fail(message: str) -> None:
    print(f"notostack gateway launcher: {message}", file=sys.stderr, flush=True)
    sys.exit(4)


def main(descriptor: int) -> None:
    listener = socket.socket(fileno=descriptor)
    if listener.getsockname()[0] != LOOPBACK:
        _fail(f"the socket is not bound to {LOOPBACK}")
    listener.set_inheritable(False)  # a child of the proxy must not keep the port after the proxy
    held = listener.dup()  # keeps the port taken until this process ends, server shutdown included
    try:
        found = metadata.version("litellm")
        if found != LITELLM_VERSION:
            _fail(f"expected LiteLLM {LITELLM_VERSION}, found {found}; reinstall the gateway")
        import uvicorn

        app = getattr(import_module(APP_MODULE), APP_NAME)
        config, server = uvicorn.Config, uvicorn.Server
    except (ImportError, AttributeError) as exc:
        _fail(f"LiteLLM {LITELLM_VERSION} internals are missing ({exc}); reinstall the gateway")
    guard = json.loads(os.environ.pop(GUARD_ENV))
    app = Guard(app, os.environ["LITELLM_MASTER_KEY"], guard["local_key"], guard["models"])
    try:
        server(config(app)).run(sockets=[listener])
    finally:
        held.close()


if __name__ == "__main__":
    main(int(sys.argv[1]))
