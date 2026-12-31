"""Finds the free models that the user's keys open, and tests what each can do: `notostack models --check`.

For each provider in free_providers.json that has a ``check`` entry and a stored key: read the provider's own model
list, keep what is free there, and send each candidate one request with a few questions of rising difficulty, to be answered through a tool.
The models that programs on this computer serve get the same questions (``check_local``). Of llama-swap's, the real names are looked up.
The result is ``<home>/found_models.json``. ``catalog.load_models`` adds its models to those of models.json, which is
never changed here. Keys go only to the provider they belong to, and no project text is sent.
"""

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from notostack import local_servers
from notostack.adapters import local_opener
from notostack.catalog import FOUND_FILENAME, LOCAL_TIER, is_small, read_found
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.free_providers import FreeProvider
from notostack.local_servers import LLAMA_SWAP, OLLAMA, Server
from notostack.ollama import OllamaError, configured_window, fetch_json
from notostack.settings import read

ANSWER_SECONDS = 150  # NVIDIA itself gives up after 125
LOCAL_SECONDS = 450
ANSWER_TOKENS = 8000
LOCAL_ANSWER_TOKENS = 16000  # a local model may think long first; a 35B writes these in about 5 minutes
LIST_SECONDS = 20
AT_ONCE = 3  # requests per provider
MAX_CANDIDATES = 24  # per provider
MAX_BYTES = 20_000_000
MIN_CONTEXT_TOKENS = 64_000
BUSY = 429
REFUSED = (400, 422)  # it does not know a field of the request
PASSING = (0, BUSY, 500, 502, 503, 504)  # it may answer later
RETRY_AFTER_SECONDS = 5
CONNECTION_ERRORS = (OSError, ValueError, http.client.HTTPException)  # the last one: an answer that breaks off
# Names of models that do something other than chat with tools.
OTHER_KINDS = re.compile(
    r"embed|guard|safety|reward|rerank|translat|detect|clip|whisper|tts|\bstt\b|audio|image|video|speech|retriev|pii|parse|"
    r"cosmos|calibration|deci[ds]|starcoder|topic|lyria|imagen|veo|robotics|live|preview-tts|aqa", re.IGNORECASE)
# Easy to hard, each with one right number. The share of right answers ranks the models.
QUESTIONS = (
    ("A shop sells pens in packs of 12. Mia buys 7 packs, gives away 25 pens and splits the rest equally between herself "
     "and one friend; a pen that is left over goes to the friend. How many pens does the friend get?", 30),
    ("What is the value of this Python expression: -2 ** 2 + 7 // -2 * 3 % 5", -1),
    ("What does f(20) return?\n\ndef f(n):\n    total = 0\n    for i in range(1, n + 1):\n        if i % 3 == 0:\n"
     "            continue\n        total += i * (-1) ** i\n    return total", 1),
    ("In Python, s = 'abracadabra'. How many pairs of positions i < j have s[i] == s[j]?", 12),
    ("What is the smallest positive integer n with n % 7 == 3, n % 11 == 5 and n % 13 == 1?", 885),
)
TASK = ("Answer these questions. Then call the tool `save_answers` once, with the numbers in this order. Do not answer in "
        "text.\n\n" + "\n\n".join(f"{n}. {question}" for n, (question, _) in enumerate(QUESTIONS, 1)))
TOOL = {"type": "function", "function": {
    "name": "save_answers", "description": "Save the final answers.",
    "parameters": {"type": "object", "required": ["numbers"], "properties": {
        "numbers": {"type": "array", "items": {"type": "integer"}}}}}}

Fetch = Callable[[str, str, dict | None, float], tuple[int, Any]]


@dataclass(frozen=True)
class Tested:
    provider: str
    upstream: str
    status: int  # 0: no answer in time or no connection
    seconds: float
    has_tools: bool = False
    score: int = 0  # right answers, of len(QUESTIONS)
    context_tokens: int | None = None
    effort: str | None = None  # the field that it was tested with
    name: str | None = None  # of a local model: the file it is in
    server: str | None = None  # of a local model: the program that has it (catalog.Model.server)
    is_unfinished: bool = False  # the answer was cut off at its token limit

    @property
    def is_usable(self) -> bool:
        """A busy model stays: the gateway passes over it and tries it again later."""
        return self.has_tools or self.status == BUSY

    @property
    def may_recover(self) -> bool:
        """It did not answer this time only. It stays in the catalog, after every model that did."""
        return self.has_tools or self.status in PASSING or self.is_unfinished


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any) -> None:  # the key must not follow to another address
        return None


def fetch(url: str, key: str, body: dict | None, seconds: float) -> tuple[int, Any]:
    """The status and the JSON of one request. Never raises; no error text is kept, since it could repeat the key."""
    if urlsplit(url).scheme != "https":
        return 0, None
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "notostack"})
    try:
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=seconds) as response:
            return response.status, json.loads(_read(response, time.monotonic() + seconds))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except CONNECTION_ERRORS:
        return 0, None


def _read(response: Any, deadline: float) -> bytes:
    """The whole body. The timeout of a request counts for each read only, and some providers send blanks to keep the
    connection open, so a model that never ends would hold up the check."""
    parts, size = [], 0
    while part := response.read1(65536):
        parts.append(part)
        size += len(part)
        if time.monotonic() > deadline or size > MAX_BYTES:
            raise TimeoutError
    return b"".join(parts)


def candidates(check: Mapping[str, Any], listing: Any) -> dict[str, int | None]:
    """The free chat models of a provider, with their context window where its list states it. A list does not say
    everywhere what is free, so for some providers free_providers.json names the models."""
    if isinstance(check["free"], list):
        return dict.fromkeys(check["free"])
    found = {}
    for item in listing.get("data", ()) if isinstance(listing, dict) else ():
        name = str(item.get("id", "")).removeprefix("models/")
        prices = item.get("pricing")
        window = item.get("context_length")
        window = window if isinstance(window, int) else None
        if not name or name.startswith("~") or OTHER_KINDS.search(name):
            continue
        if check["free"] == "priced":
            is_free = isinstance(prices, dict) and bool(prices) and name.endswith(":free") and all(
                float(price or 0) == 0 for price in prices.values() if isinstance(price, (str, int, float)))
        else:
            is_free = check["free"] == "all"
        takes_tools = "tools" in item.get("supported_parameters", ["tools"])
        if is_free and takes_tools and (window is None or window >= MIN_CONTEXT_TOKENS):
            found[name] = window
    return dict(list(found.items())[:MAX_CANDIDATES])


def _answer(data: Any) -> tuple[bool, int]:
    """Whether the reply calls the tool properly, and how many numbers are right."""
    try:
        call = data["choices"][0]["message"]["tool_calls"][0]["function"]
        given = [int(number) for number in json.loads(call["arguments"])["numbers"]]
        return call["name"] == "save_answers", sum(a == b for a, (_, b) in zip(given, QUESTIONS))
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):  # the last one: a number such as 1e999
        return False, 0


def _is_cut_off(data: Any) -> bool:
    try:
        return data["choices"][0]["finish_reason"] == "length"
    except (KeyError, IndexError, TypeError):
        return False


def test_model(provider: FreeProvider, name: str, window: int | None, key: str, ask: Fetch) -> Tested:
    def test(effort: str | None) -> Tested:
        return _test(provider.check["chat_url"], provider.secret, name, window, key, ask, ANSWER_SECONDS, effort)

    effort = provider.check.get("effort")
    tested = test(effort)
    if effort and tested.status in REFUSED:
        effort = None
        tested = test(None)
    if tested.status in PASSING and tested.status not in (0, BUSY):  # its server had no room at that moment
        time.sleep(RETRY_AFTER_SECONDS)
        tested = test(effort)
    return tested


def _test(url: str, provider: str, name: str, window: int | None, key: str, ask: Fetch, seconds: float,
          effort: str | None = None, tokens: int = ANSWER_TOKENS) -> Tested:
    started = time.monotonic()
    status, data = ask(url, key, {
        "model": name, "messages": [{"role": "user", "content": TASK}], "tools": [TOOL], "max_tokens": tokens,
        **({"reasoning_effort": effort} if effort else {}),
    }, seconds)
    has_tools, score = _answer(data)
    return Tested(provider, name, status, round(time.monotonic() - started, 1), has_tools, score if has_tools else 0, window, effort,
                  is_unfinished=not has_tools and _is_cut_off(data))


def _fetch_local(url: str, key: str, body: dict | None, seconds: float) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with local_opener().open(request, timeout=seconds) as response:
            return response.status, json.loads(_read(response, time.monotonic() + seconds))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except CONNECTION_ERRORS:
        return 0, None


def test_local(port: int, name: str) -> Tested:
    """The same questions for a model that a program on this computer serves. It has to be loaded first."""
    return _test(f"http://127.0.0.1:{port}/v1/chat/completions", "local", name, None, "", _fetch_local, LOCAL_SECONDS,
                 tokens=LOCAL_ANSWER_TOKENS)


def _real_name(port: int, name: str) -> tuple[str | None, int | None]:
    """The file and the context window of a llama-swap model, from the llama.cpp server behind it, which this loads."""
    _, data = _fetch_local(f"http://127.0.0.1:{port}/upstream/{quote(name, safe='')}/props", "", None, LOCAL_SECONDS)
    try:
        file = re.split(r"[/\\]", str(data.get("model_path") or ""))[-1]
        window = data.get("default_generation_settings", {}).get("n_ctx")
        return re.sub(r"\.gguf$", "", file) or None, window if isinstance(window, int) and window > 0 else None
    except AttributeError:
        return None, None


def _window_before(server: Server, name: str) -> int | None:
    """What is known of the window without loading the model."""
    if server.kind != OLLAMA:
        return local_servers.window(server, name)
    try:
        # Not the one it is loaded with now: another program may have asked for that.
        return configured_window(f"http://127.0.0.1:{server.port}", name, fetch_json)
    except OllamaError:
        return None


def check_local(server: Server, may_run: Callable[[], bool], write: Callable[[str], None] = print) -> list[Tested]:
    """Test the chat models that this program has, one after the other: it loads each for its test. ``may_run`` is asked
    before each one, so that a game that starts meanwhile gets the graphics card."""
    results: list[Tested] = []
    for name in server.names:
        if OTHER_KINDS.search(name):
            continue
        if not may_run():
            write("the setting local-check says that local models may not run now, so the others were not tested")
            break
        file, window = _real_name(server.port, name) if server.kind == LLAMA_SWAP else (None, _window_before(server, name))
        if file and OTHER_KINDS.search(file):
            continue
        is_roomy = window is None or window >= MIN_CONTEXT_TOKENS  # a long thought does not fit into a small window
        tested = test_local(server.port, name) if is_roomy else Tested("local", name, 200, 0)
        if is_roomy and server.kind != LLAMA_SWAP:  # now that it is loaded, its real window can be seen
            window = local_servers.window(server, name) or window
        # Ollama cuts a longer prompt without a word, so a model with a window that nobody knows is not for an agent.
        is_roomy = is_roomy and (window or (0 if server.kind == OLLAMA else MIN_CONTEXT_TOKENS)) >= MIN_CONTEXT_TOKENS
        tested = replace(tested, name=file, context_tokens=window, server=server.address, has_tools=tested.has_tools and is_roomy)
        write(f"local: {name} is {file or f'on {server.kind}'}, {window or 'an unknown number of'} tokens of context: "
              + (f"{tested.score} of {len(QUESTIONS)} right in {tested.seconds:.0f} s" if tested.has_tools else "no usable answer"
                 if is_roomy else f"not used, since an agent needs {MIN_CONTEXT_TOKENS}"))
        results.append(tested)
    return results


def make_room(server: Server, results: Iterable[Tested]) -> None:
    """Let go of what the test has loaded, so that the next server's models find a free graphics card. Only Ollama and
    llama-swap have a request for that; if it fails, the next model is only slower."""
    base = f"http://127.0.0.1:{server.port}"
    if server.kind == LLAMA_SWAP:
        _fetch_local(f"{base}/unload", "", None, LIST_SECONDS)
    elif server.kind == OLLAMA:
        for tested in results:
            if tested.seconds:
                _fetch_local(f"{base}/api/generate", "", {"model": tested.upstream, "keep_alive": 0}, LIST_SECONDS)


def save_local(home: Path, results: Iterable[Tested]) -> None:
    """Write the results beside those of the free models. Of several names for one file, and of one name on
    several servers, the usable one with the largest window is kept. A
    model that was not tested this time, or that did not answer in time although it has passed before, keeps its last
    result."""
    results, best, taken = list(results), [], set()
    for tested in sorted(results, key=lambda t: (t.has_tools, t.context_tokens or 0), reverse=True):
        names = {tested.upstream, tested.name or tested.upstream}
        if not names & taken:
            best.append(tested)
            taken |= names
    ranked = sorted(best, key=lambda t: (is_small(t.name or t.upstream), -t.score, t.seconds))
    if not ranked:
        return
    data = read_found(home) or {"checked_at": 0, "providers": [], "models": []}
    old = {key: item for item in data["models"] if item["model"]["tier"] == LOCAL_TIER and item.get("tools")
           for key in (item["model"]["upstream"], item.get("name")) if key}
    seen = {tested.upstream for tested in results} | {tested.name for tested in ranked}
    models = [{"model": {"id": tested.upstream, "tier": LOCAL_TIER, "provider": "litellm", "upstream": tested.upstream,
                         **({"context_tokens": tested.context_tokens} if tested.context_tokens else {}),
                         **({"server": tested.server} if tested.server else {})},
               "name": tested.name, "is_usable": tested.has_tools, "tools": tested.has_tools, "score": tested.score,
               "seconds": tested.seconds, "status": tested.status} for tested in ranked]
    models = [_passed_before(old, tested) or model for tested, model in zip(ranked, models)]
    kept = [item for item in data["models"] if not (item["model"]["tier"] == LOCAL_TIER
                                                    and {item["model"]["upstream"], item.get("name")} & seen)]
    _write(home, {**data, "models": [*kept, *models]})


def _passed_before(old: dict[str, dict], tested: Tested) -> dict | None:
    """The last result of a model that only failed to answer this time, with the same window as then or an unknown one."""
    before = old.get(tested.upstream) or old.get(tested.name or "")
    is_same = before and tested.context_tokens in (None, before["model"].get("context_tokens"))
    if not is_same or tested.has_tools or not tested.may_recover:
        return None
    model = {key: value for key, value in before["model"].items() if key != "server"}
    return {**before, "model": {**model, **({"server": tested.server} if tested.server else {})}}  # it may have moved


def _write(home: Path, data: dict[str, Any]) -> None:
    make_private_dir(home)
    atomic_write_text(home / FOUND_FILENAME, json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def check(providers: Iterable[FreeProvider], read_key: Callable[[str], str | None], ask: Fetch = fetch,
          write: Callable[[str], None] = print) -> list[tuple[FreeProvider, Tested]]:
    """Test every free model of the providers that have a key. Several run at once."""
    jobs = []
    for provider in providers:
        key = read_key(provider.secret) if provider.check else None
        if not key:
            continue
        is_named = isinstance(provider.check["free"], list)
        status, listing = (200, None) if is_named else ask(provider.check["list_url"], key, None, LIST_SECONDS)
        names = candidates(provider.check, listing)
        write(f"{provider.label}: {len(names)} free models to test" if status == 200 else
              f"{provider.label}: its model list is not available ({f'HTTP {status}' if status else 'no answer'})")
        jobs.append((provider, key, names))
    pools = [ThreadPoolExecutor(AT_ONCE) for _ in jobs]
    try:
        waiting = [(provider, pool.submit(test_model, provider, name, window, key, ask))
                   for pool, (provider, key, names) in zip(pools, jobs) for name, window in names.items()]
        return [(provider, future.result()) for provider, future in waiting]
    finally:
        for pool in pools:
            pool.shutdown(cancel_futures=True)


def model_id(provider: FreeProvider, name: str) -> str:
    short = re.sub(r"[^a-z0-9.]+", "-", name.lower().rpartition("/")[2].removesuffix(":free")).strip("-")
    return f"{provider.secret}-{short.removeprefix(f'{provider.secret}-')}"


def save(home: Path, results: Iterable[tuple[FreeProvider, Tested]], now: float, stored: Collection[str] = ()) -> None:
    """Write the results. A provider in ``stored`` (the keys there are) without any, because its list was not available,
    keeps the models of the last check, and the next `install` checks again."""
    results = list(results)
    models, seen, providers = [], set(), {provider.secret for provider, _ in results}
    before = {item["model"].get("upstream"): item for item in read_found(home).get("models", ())}
    ranked = sorted(results, key=lambda pair: (is_small(pair[1].upstream), -pair[1].score, not pair[1].has_tools, pair[1].seconds))
    for provider, tested in ranked:
        name = model_id(provider, tested.upstream)
        if name in seen:
            continue
        seen.add(name)
        entry = {"id": name, "tier": "free", "provider": "litellm", "secret": provider.secret,
                 "upstream": provider.check["prefix"] + tested.upstream}
        if tested.context_tokens:
            entry["context_tokens"] = tested.context_tokens
        if tested.effort:
            entry["effort"] = tested.effort
        old = before.get(entry["upstream"], {})
        if not tested.has_tools and tested.may_recover and old.get("tools"):  # what it could do before counts
            models.append({**old, "model": {**old["model"], "id": name}})
            continue
        models.append({"model": entry, "is_usable": tested.may_recover, "tools": tested.has_tools, "score": tested.score,
                       "seconds": tested.seconds, "status": tested.status})
    models += [item for item in read_found(home).get("models", ())
               if item["model"]["tier"] == LOCAL_TIER
               or item["model"].get("secret") in stored and item["model"]["secret"] not in providers]
    _write(home, {"checked_at": now, "providers": sorted(providers), "models": models})


def is_due(home: Path, providers: Iterable[FreeProvider], stored: set[str], now: float) -> bool:
    """True when a provider with a key was never checked, or the last check is older than the setting ``check-days``."""
    days = read(home)["check-days"]
    can_check = {provider.secret for provider in providers if provider.check} & stored
    data = read_found(home)
    return bool(can_check and days) and (not data or now - data["checked_at"] > days * 86400 or bool(can_check - set(data["providers"])))
