"""Finds the free models that the user's keys open, and tests what each can do: `notostack models --check`.

For each provider in free_providers.json that has a ``check`` entry and a stored key: read the provider's own model
list, keep what is free there, and send each candidate one request with a few questions of rising difficulty, to be answered through a tool.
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from notostack.adapters import local_opener
from notostack.catalog import FOUND_FILENAME, is_small, read_found
from notostack.fileio import atomic_write_text, make_private_dir
from notostack.free_providers import FreeProvider
from notostack.settings import read

ANSWER_SECONDS = 60
LOCAL_SECONDS = 300
LIST_SECONDS = 20
AT_ONCE = 3  # requests per provider
MAX_CANDIDATES = 24  # per provider
MAX_BYTES = 20_000_000
MIN_CONTEXT_TOKENS = 64_000
BUSY = 429
CONNECTION_ERRORS = (OSError, ValueError, http.client.HTTPException)  # the last one: an answer that breaks off
# Names of models that do something other than chat with tools.
OTHER_KINDS = re.compile(
    r"embed|guard|safety|reward|rerank|translat|detect|clip|whisper|tts|audio|image|video|speech|retriev|pii|parse|"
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

    @property
    def is_usable(self) -> bool:
        """A busy model stays: the gateway passes over it and tries it again later."""
        return self.has_tools or self.status == BUSY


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


def test_model(provider: FreeProvider, name: str, window: int | None, key: str, ask: Fetch) -> Tested:
    return _test(provider.check["chat_url"], provider.secret, name, window, key, ask, ANSWER_SECONDS)


def _test(url: str, provider: str, name: str, window: int | None, key: str, ask: Fetch, seconds: float) -> Tested:
    started = time.monotonic()
    status, data = ask(url, key, {
        "model": name, "messages": [{"role": "user", "content": TASK}], "tools": [TOOL], "max_tokens": 8000,
    }, seconds)
    has_tools, score = _answer(data)
    return Tested(provider, name, status, round(time.monotonic() - started, 1), has_tools, score if has_tools else 0, window)


def _fetch_local(url: str, key: str, body: dict | None, seconds: float) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with local_opener().open(request, timeout=seconds) as response:
            return response.status, json.loads(_read(response, time.monotonic() + seconds))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except CONNECTION_ERRORS:
        return 0, None


def test_local(port: int, name: str) -> Tested:
    """The same questions for a model that a program on this computer serves. It has to be loaded first."""
    return _test(f"http://127.0.0.1:{port}/v1/chat/completions", "local", name, None, "", _fetch_local, LOCAL_SECONDS)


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
        models.append({"model": entry, "is_usable": tested.is_usable, "tools": tested.has_tools, "score": tested.score,
                       "seconds": tested.seconds, "status": tested.status})
    models += [item for item in read_found(home).get("models", ())
               if item["model"].get("secret") in stored and item["model"]["secret"] not in providers]
    make_private_dir(home)
    atomic_write_text(home / FOUND_FILENAME, json.dumps({"checked_at": now, "providers": sorted(providers), "models": models}, indent=1, ensure_ascii=False) + "\n")


def is_due(home: Path, providers: Iterable[FreeProvider], stored: set[str], now: float) -> bool:
    """True when a provider with a key was never checked, or the last check is older than the setting ``check-days``."""
    days = read(home)["check-days"]
    can_check = {provider.secret for provider in providers if provider.check} & stored
    data = read_found(home)
    return bool(can_check and days) and (not data or now - data["checked_at"] > days * 86400 or bool(can_check - set(data["providers"])))
