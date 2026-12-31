"""Provider adapters: send one prompt to one model and report what came back.

An adapter is any callable ``(model_id, prompt) -> Completion``. It raises ``AdapterError``
on failure. ``AdapterError.headers`` is the response headers when the provider answered
(the request counts against its quota) and ``None`` when nothing answered.
"""

import functools
import http.client
import ipaddress
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from notostack.catalog import TIMEOUT_SECONDS, load_models, read_data
from notostack.private import redact
from notostack.settings import DEFAULTS, read

PROVIDERS_FILENAME = "providers.json"
CHAT_PATH = "/chat/completions"
OLLAMA_PROVIDER = "ollama"  # the provider name that gets Ollama's own checks (notostack.ollama)
# For a model the catalog does not name. Each answer arrives in one piece, so this bounds the whole call.
REQUEST_TIMEOUT_SECONDS = float(TIMEOUT_SECONDS)
# Why the model stopped, when it was not done: it ran out of context or reached an output limit.
CUT_OFF = "length"
ALLOWED_SCHEMES = frozenset({"http", "https"})
LOCALHOST_NAMES = frozenset({"localhost"})
PROVIDER_FIELDS = frozenset({"base_url", "api_key_file"})
# The provider refused this prompt; another prompt may do. Any other HTTP error is about the model or its account.
PROMPT_REFUSED_CODES = frozenset({400, 413, 422})
# LiteLLM answers with the alias in "model" and names the upstream model in this header.
ACTUAL_MODEL_HEADER = "x-litellm-model-name"
# Whatever provider names this file gets the gateway's checks. Compared without case for macOS.
GATEWAY_KEY_FILE = "gateway/master.key"


class AdapterError(Exception):
    """A failed attempt. `headers` is set when the provider answered. `completion` is set when usable
    usage data came back with the failure (tokens, cost, model), so the runner counts the call. `is_model_down` is
    set when the model itself is failing (an HTTP error or a timeout), so the next prompt would likely fail too."""

    def __init__(
        self, message: str, headers: Mapping[str, str] | None = None, completion: "Completion | None" = None,
        is_model_down: bool = False,
    ) -> None:
        super().__init__(message)
        self.headers = headers
        self.completion = completion
        self.is_model_down = is_model_down


class ProviderConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    tokens: int
    headers: Mapping[str, str] = field(default_factory=dict)
    cost_usd: float = 0.0  # a list-price estimate when the provider reports one (the Claude tier), else 0


Adapter = Callable[[str, str], Completion]


def check_window(completion: Completion, window: int) -> None:
    """A local server may drop the start of a prompt that does not fit, or that no longer fits while it answers, and
    still report success. The tokens it counted are then more than the window."""
    if completion.tokens > window:
        raise AdapterError(
            f"prompt and answer took {completion.tokens} tokens, more than its context window of {window}, "
            "so part of the prompt was lost", completion.headers, completion,
        )


def is_loopback_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES or not parts.hostname:
        return False
    if parts.hostname.lower() in LOCALHOST_NAMES:
        return True
    try:
        return ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Provider:
    base_url: str
    api_key_file: str | None = None  # relative to <home>; read at every call


def _is_inside_home(key_file: Any) -> bool:
    # Both path flavours on every OS, so "C:\\x" and "..\\x" are refused on Linux too.
    if not isinstance(key_file, str) or not key_file:
        return False
    for flavour in (PurePosixPath, PureWindowsPath):
        path = flavour(key_file)
        if path.anchor or ".." in path.parts:
            return False
    return True


def _parse_provider(name: str, value: Any, source: str) -> Provider:
    if isinstance(value, str):
        value = {"base_url": value}
    if not isinstance(value, dict) or not value.keys() <= PROVIDER_FIELDS or "base_url" not in value:
        raise ProviderConfigError(f"{source}: provider {name!r} must be a URL or {{base_url, api_key_file?}}")
    url, key_file = value["base_url"], value.get("api_key_file")
    if not isinstance(url, str) or not is_loopback_url(url):
        raise ProviderConfigError(f"{source}: provider {name!r} must be an http(s) URL on localhost, got {url!r}")
    if key_file is not None and not _is_inside_home(key_file):
        raise ProviderConfigError(f"{source}: provider {name!r} api_key_file must be a path relative to the home")
    return Provider(base_url=url.rstrip("/"), api_key_file=key_file)


def parse_providers(text: str, source: str = PROVIDERS_FILENAME) -> dict[str, Provider]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProviderConfigError(f"{source}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderConfigError(f"{source}: top level must be an object of provider name to base URL")
    return {name: _parse_provider(name, value, source) for name, value in data.items()}


def _is_gateway(provider: Provider) -> bool:
    return provider.api_key_file is not None and PurePosixPath(provider.api_key_file).as_posix().lower() == GATEWAY_KEY_FILE


def _on_chosen_port(home: Path, provider: Provider) -> Provider:
    """The gateway's entry names its usual port; the setting ``gateway-port`` moves it."""
    parts, usual = urlsplit(provider.base_url), DEFAULTS["gateway-port"]
    if not _is_gateway(provider) or parts.port != usual:
        return provider
    return replace(provider, base_url=provider.base_url.replace(f":{usual}", f":{read(home)['gateway-port']}", 1))


def load_providers(home: Path) -> dict[str, Provider]:
    text, source = read_data(home, PROVIDERS_FILENAME)
    return {name: _on_chosen_port(home, provider) for name, provider in parse_providers(text, source).items()}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect could leave localhost, so 3xx is returned as an HTTPError instead of followed.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _CheckedConnection(http.client.HTTPConnection):
    """Connects, then asks whether the peer may be trusted, before a single byte is written."""

    def __init__(self, *args: Any, check: Callable[[], bool], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._check = check

    def connect(self) -> None:
        super().connect()
        if not self._check():
            self.close()
            raise OSError("the gateway process is gone; the key was not sent")


class _CheckedHandler(urllib.request.HTTPHandler):
    def __init__(self, check: Callable[[], bool]) -> None:
        super().__init__()
        self._check = check

    def http_open(self, request: urllib.request.Request) -> Any:
        return self.do_open(functools.partial(_CheckedConnection, check=self._check), request)


def local_opener(check: Callable[[], bool] | None = None) -> urllib.request.OpenerDirector:
    # Empty ProxyHandler: environment proxies are never used, so requests stay on localhost.
    handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if check is not None:
        handlers.append(_CheckedHandler(check))
    return urllib.request.build_opener(*handlers)


def _parse_completion(body: bytes, requested: str, headers: Mapping[str, str]) -> Completion:
    try:
        data = json.loads(body)
        choice = data["choices"][0]
        text = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AdapterError(f"malformed response: {exc}", headers) from exc
    if not isinstance(text, str):
        raise AdapterError("malformed response: content is not text", headers)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    tokens = usage.get("total_tokens")
    lowered = {key.lower(): value for key, value in headers.items()}
    model = lowered.get(ACTUAL_MODEL_HEADER) or data.get("model")
    completion = Completion(
        text=text,
        model=model if isinstance(model, str) and model else requested,
        tokens=tokens if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0 else 0,
        headers=headers,
    )
    if choice.get("finish_reason") == CUT_OFF:
        raise AdapterError("the answer was cut off (finish_reason: length)", headers, completion)
    return completion


def _read_key(path: Path) -> str:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise AdapterError(f"no API key at {path} (is the gateway running?): {type(exc).__name__}") from None
    if not key:
        raise AdapterError(f"API key file {path} is empty")
    return key


def _gateway_credential(home: Path, url: str, key_file: str) -> tuple[str, Callable[[], bool]]:
    from notostack.gateway import GatewayError, key_for  # imported here: gateway imports this module

    parts = urlsplit(url)
    if parts.scheme != "http":
        raise AdapterError(f"refusing to send the gateway key over {parts.scheme}; the gateway is plain http")
    try:
        return key_for(home, parts.hostname or "", parts.port, key_file)
    except (GatewayError, OSError) as exc:
        raise AdapterError(str(exc)) from None


def openai_compatible(
    base_url: str,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
    api_key_file: Path | None = None,
    gateway_home: Path | None = None,
    timeouts: Mapping[str, float] | None = None,
    gateway_key: str = "master.key",
) -> Adapter:
    """Adapter for an OpenAI-compatible chat endpoint on localhost (Ollama, LiteLLM proxy).

    ``timeouts`` is seconds per model id; ``timeout`` is for a model it does not name."""
    if not is_loopback_url(base_url):
        raise ProviderConfigError(f"refusing non-localhost provider URL {base_url!r}")
    url = base_url.rstrip("/") + CHAT_PATH

    def complete(model_id: str, prompt: str) -> Completion:
        payload = {"model": model_id, "messages": [{"role": "user", "content": redact(prompt)}], "stream": False}
        headers = {"Content-Type": "application/json"}
        check = None
        if gateway_home is not None:
            key, check = _gateway_credential(gateway_home, url, gateway_key)
            headers["Authorization"] = f"Bearer {key}"
        elif api_key_file is not None:
            headers["Authorization"] = f"Bearer {_read_key(api_key_file)}"
        request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with local_opener(check).open(request, timeout=(timeouts or {}).get(model_id, timeout)) as response:
                headers = dict(response.headers.items())
                body = response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                raise AdapterError(
                    f"HTTP {exc.code} from {url}", dict(exc.headers.items()),
                    is_model_down=exc.code not in PROMPT_REFUSED_CODES,
                ) from exc
        except (urllib.error.URLError, OSError) as exc:
            is_timeout = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
            raise AdapterError(f"cannot reach {url}: {exc}", is_model_down=is_timeout) from exc
        return _parse_completion(body, model_id, headers)

    return complete


def build_adapters(home: Path) -> dict[str, Adapter]:
    from notostack.claude_adapter import claude_cli  # imported here: it needs this module's types

    from notostack.ollama import checked

    catalog = load_models(home)
    timeouts = {model.id: model.timeout for model in catalog}
    declared = {model.id: model.context_tokens for model in catalog}

    def adapter(provider: Provider) -> Adapter:
        if provider.api_key_file is None:
            return openai_compatible(provider.base_url, timeouts=timeouts)
        if _is_gateway(provider):
            return openai_compatible(provider.base_url, gateway_home=home, timeouts=timeouts)
        return openai_compatible(provider.base_url, api_key_file=home / provider.api_key_file, timeouts=timeouts)

    providers = load_providers(home)
    built = {name: adapter(provider) for name, provider in providers.items()}
    if OLLAMA_PROVIDER in built:
        base_url = providers[OLLAMA_PROVIDER].base_url
        built = {**built, OLLAMA_PROVIDER: checked(built[OLLAMA_PROVIDER], base_url, declared)}
    return {**built, "anthropic": claude_cli(home, timeouts=timeouts)}
