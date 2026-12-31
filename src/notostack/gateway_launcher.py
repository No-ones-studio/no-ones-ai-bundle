"""Serve LiteLLM's app on a socket that notostack already bound.

Run by the gateway venv's python, never imported by notostack at run time, so it uses only the
standard library and the venv's packages. Argument 1 is the descriptor of a listening socket on
127.0.0.1. LiteLLM's own command line is not used, so the port is always the one notostack bound.

The LiteLLM internals it relies on are the three constants below. LiteLLM reads CONFIG_FILE_PATH
and LITELLM_MASTER_KEY from the environment when the app starts. Upgrading LiteLLM means updating
these and rerunning the live handoff check.

Around the app sits ``Guard``. The gateway has two keys: the master key, and a local key that opens
the local models only. An agent working in a project that is not listed for free models gets the
local key, so its code cannot reach a free API. It also serves one model of its own, which stands for
whichever free model works (``Rotation``), and one that tries the local models after those. With the local key the
second one is the local models alone. ``LocalCheck`` keeps every request away from the local models while a
command of the user says so, for example during a game.
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import socket
import sys
import time
from collections import Counter, OrderedDict
from importlib import import_module, metadata

LITELLM_VERSION = "1.110.1"
APP_MODULE = "litellm.proxy.proxy_server"
APP_NAME = "app"
LOOPBACK = "127.0.0.1"
GUARD_ENV = "NOTOSTACK_GUARD"
MODEL_PATHS = frozenset({"/v1/models", "/models"})
CHAT_PATHS = frozenset({"/v1/chat/completions", "/chat/completions", "/v1/responses", "/responses"})
BEARER = b"bearer "
PAUSED = "the local models are paused (`notostack settings local-check`)"
NO_FREE = "this project is not listed for free models (`notostack free yes` there allows them; only the user may decide that)"
# The values of the settings `lead` and `helpers` (settings.ORDERS); any other value is the name of a model.
FREE_FIRST, LOCAL_FIRST, FREE_ONLY, LOCAL_ONLY = ORDERS = ("free-first", "local-first", "free-only", "local-only")


# What a failed model does before it is tried again, longer after each failure in a row.
REST_SECONDS = (300, 1800, 7200, 21600)
RATE_LIMIT_REST_SECONDS = 60
RATE_LIMITED = 429
LONGEST_LIMIT_SECONDS = 86400
# Where providers say in the text of an error when a day's limit ends: Gemini in seconds, OpenRouter as a time in ms.
RETRY_DELAY = re.compile(r"retryDelay\W+(\d+)")
RESET_TIME = re.compile(r"X-RateLimit-Reset\W+(\d{13})\b")
SHORTEST_KEY = 16  # a shorter one could be an ordinary word
SHARED_LIMIT = "free-models-per-day"  # OpenRouter: one limit for all its free models
# The request itself may be at fault (too long, a field this model does not know): try the next model, rest none.
REQUEST_FAULTS = frozenset({400, 413, 422})
# What agents ask for, as the values that NVIDIA's models know.
EFFORT_FIELD = "reasoning_effort"
EFFORTS = {"none": "low", "minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high", "ultra": "high"}
TOOL_FIELDS = frozenset({"tools", "tool_choice", "parallel_tool_calls"})
CLIENT_GONE = 499  # LiteLLM's status when the agent closed the connection: no model is at fault
CHECK_SECONDS = 5  # a check of the local models that takes longer counts as no
CHECK_KEPT_SECONDS = 2
# An overloaded free model often starts to answer only after a minute or two. While another model is ready, a streamed
# request does not wait for that.
PATIENCE_SECONDS = 45
WHOLE_ANSWER_SECONDS = 300  # some free models never stop writing
QUIET_SECONDS = 120  # an answer that has begun and then gives nothing for so long has stalled
TALK_SECONDS = 120  # a conversation without a request for that long does not count as running
MAX_TALKS = 500
# The questions of the check do not tell a good helper from a good leader. In our test projects, models of about 30
# billion parameters answered all of them and lost the thread as leaders; one with 120 billion did not.
LEADER_BILLIONS = 70
MIDDLE_SIZE_MALUS = 2
SCARCE_MALUS = 3  # so many conversations go to a provider with room before one goes to a provider with few requests a day
# What Hermes writes into the result of a call that repeats the ones before it (its agent/tool_guardrails.py). A model that
# goes on all the same is stuck, and each repeat can take it a minute.
REPEATED = re.compile(r"\[Tool loop steer: |\[hermes note: (?:this is the \w+ consecutive|the last \d+ rounds repeated)")
REPEATS_WITHOUT_TOOLS = 4  # after so many in a row, whichever model is asked can only end its answer
ANSWER_SECONDS = 180  # a rotating model that has not begun to answer by then has failed


class Rotation:
    """Which free models work, and which one a conversation gets.

    A conversation keeps its model until that fails, so the provider's prompt cache helps and the style stays, or until
    a clearly better one is there. ``facts`` says for each model who provides it and how it did in the last check
    (free_models.py). A new conversation gets one of the best (at most one point behind), and among those the provider with the fewest
    conversations at the moment, so tasks that run side by side use different providers and their limits. A provider that
    allows only a few requests a day comes after the others."""

    def __init__(self, ids, path, clock=time.time, facts=None, rest_seconds=REST_SECONDS[0], is_spread=True):
        self._rests = [rest_seconds * seconds // REST_SECONDS[0] for seconds in REST_SECONDS]
        self._is_spread = is_spread
        self._facts = facts or {}
        self._talks = OrderedDict()  # conversation: (model, time of its last request)
        self._stuck = OrderedDict()  # conversation: the models that repeated themselves in it
        self._ids = ids
        self._path = path
        self._clock = clock
        self._current = None
        self._models = {}

    def _provider(self, model_id):
        return self._facts.get(model_id, {}).get("provider") or model_id

    def _score(self, model_id, is_lead=False):
        facts = self._facts.get(model_id, {})
        size = facts.get("billions") or (0 if facts.get("is_light") else LEADER_BILLIONS)
        is_middle = is_lead and size < LEADER_BILLIONS
        return facts.get("score", 0) - (MIDDLE_SIZE_MALUS if is_middle else 0)

    def _good(self, is_lead):
        return max((self._score(i, is_lead) for i in self._ids if not self.rests(i)), default=0) - 1

    def is_as_good(self, model_id, is_lead):
        """Ready now, and no clearly worse than the best one that is."""
        return model_id in self._ids and not self.rests(model_id) and self._score(model_id, is_lead) >= self._good(is_lead)

    def order(self, talk=None, is_lead=False):
        """Every model in the order to try; those that rest come last, the first to wake up first. ``is_lead``: for a
        whole piece of work, not for one task of it."""
        now = self._clock()
        used = [model_id for other, (model_id, last) in self._talks.items()
                if self._is_spread and other != talk and now - last < TALK_SECONDS]
        busy, taken = Counter(map(self._provider, used)), Counter(used)
        mine = self._talks.get(talk, (None, 0))[0]
        good = self._good(is_lead)
        if self._score(mine, is_lead) < good:
            mine = None  # it got a weak model while the good ones rested

        def place(model_id):
            facts = self._facts.get(model_id, {})
            malus = SCARCE_MALUS if self._is_spread and facts.get("is_scarce") else 0
            return (self._retry_at(model_id) if self.rests(model_id) else 0, model_id != mine,
                    self._score(model_id, is_lead) < good, busy[self._provider(model_id)] + malus, taken[model_id],
                    -self._score(model_id, is_lead), facts.get("seconds", 0), model_id != self._current)

        return sorted(self._ids, key=place)

    def take(self, talk, model_id, is_running=True):
        """This conversation uses the model from now on. ``is_running``: more requests of it are to be expected."""
        self._talks[talk] = (model_id, self._clock() if is_running else float("-inf"))
        self._talks.move_to_end(talk)
        while len(self._talks) > MAX_TALKS:
            self._talks.popitem(last=False)

    def give_up(self, talk):
        """The model of this conversation repeats itself, so the conversation goes on with another one."""
        stuck, mine = self._stuck.setdefault(talk, set()), self.model_of(talk)
        if mine:
            stuck.add(mine)
        self._stuck.move_to_end(talk)
        while len(self._stuck) > MAX_TALKS:
            self._stuck.popitem(last=False)

    def is_stuck(self, model_id, talk):
        return model_id in self._stuck.get(talk, ())

    def model_of(self, talk):
        return self._talks.get(talk, (None, 0))[0]

    def is_busy(self, model_ids, talk):
        """True when another conversation used one of the models just now."""
        now = self._clock()
        return any(used in model_ids and other != talk and now - last < TALK_SECONDS
                   for other, (used, last) in self._talks.items())

    def _retry_at(self, model_id):
        return self._models.get(model_id, {}).get("retry_at", 0)

    def rests(self, model_id):
        return self._retry_at(model_id) > self._clock()

    def note(self, model_id, status, retry_after=None, is_shared=False):
        """Remember how a model answered. ``status`` None: it did not answer in time. ``is_shared``: the limit it
        reached is one for all free models of its provider."""
        entry = self._models.setdefault(model_id, {"served": 0, "failures": 0, "retry_at": 0, "error": None})
        if status is not None and status < 400:
            entry.update(served=entry["served"] + 1, failures=0, retry_at=0, error=None)
            if model_id in self._ids:
                self._current = model_id
        elif status in REQUEST_FAULTS or status == CLIENT_GONE:
            return
        else:
            rest = self._rests[min(entry["failures"], len(self._rests) - 1)] if status else self._rests[0]
            if status == RATE_LIMITED:
                # Without a hint: a minute, and then as long as after other failures, since it may be the day's limit.
                hint = retry_after or (self._rests[min(entry["failures"], len(self._rests)) - 1] if entry["failures"]
                                       else RATE_LIMIT_REST_SECONDS)
                rest = min(hint, LONGEST_LIMIT_SECONDS)
            entry.update(failures=entry["failures"] + 1, retry_at=self._clock() + rest,
                         error=f"HTTP {status}" if status else "no answer in time")
            for other in self._ids if is_shared else ():
                if other != model_id and self._provider(other) == self._provider(model_id):
                    same = self._models.setdefault(other, {"served": 0, "failures": 0, "retry_at": 0, "error": None})
                    same.update(retry_at=max(same["retry_at"], entry["retry_at"]), error=entry["error"])
        self._save()

    def _save(self):
        temporary = f"{self._path}.tmp"
        try:
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump({"current": self._current, "models": self._models}, handle)
            os.replace(temporary, self._path)
        except OSError as exc:
            print(f"cannot save which free models work: {type(exc).__name__}", file=sys.stderr)


class LocalCheck:
    """Whether the local models may be used now: a command of the user decides, exit 0 means yes."""

    def __init__(self, command, env, clock=time.monotonic):
        self._command = command
        self._env = env
        self._clock = clock
        self._until = None
        self._is_free = True

    async def __call__(self):
        if not self._command:
            return True
        if self._until is None or self._clock() >= self._until:
            self._is_free = await self._run()
            self._until = self._clock() + CHECK_KEPT_SECONDS
        return self._is_free

    async def _run(self):
        try:
            process = await asyncio.create_subprocess_exec(
                *self._command, env=self._env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as exc:
            print(f"cannot run the check for the local models: {type(exc).__name__}", file=sys.stderr)
            return False
        try:
            return await asyncio.wait_for(process.wait(), CHECK_SECONDS) == 0
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            print("the check for the local models took too long", file=sys.stderr)
            return False


class Guard:
    """ASGI wrapper: lists the models with their context windows, holds the local key to the local models, and
    passes a request for the rotating model on to the first free model that answers."""

    def __init__(self, app, master_key, local_key, models, rotating, rotation, answer_seconds=ANSWER_SECONDS,
                 auto=None, auto_local=(), helper=None, may_use_local=None, patience=PATIENCE_SECONDS,
                 whole=WHOLE_ANSWER_SECONDS, lead=FREE_FIRST, helpers=LOCAL_FIRST, efforts=(), private=None, mark=""):
        self._app = app
        self._private = private  # what never goes to a model, as a pattern (notostack's private.py)
        self._mark = mark
        self._master = master_key.encode()
        self._local = local_key.encode()
        self._models = models
        self._ids = {model["id"] for model in models}
        self._local_ids = {model["id"] for model in models if model["local"]}
        self._rotating = rotating
        self._rotation = rotation
        self._answer_seconds = answer_seconds
        self._auto = auto
        self._auto_local = list(auto_local)
        self._helper = helper
        self._patience = patience
        self._whole = whole
        self._rules = {auto: lead, helper: helpers}
        self._efforts = frozenset(efforts)
        self._refused = set()  # (model, effort): some models know only a few of the values
        self._may_use_local = may_use_local or LocalCheck(None, None)

    async def __call__(self, scope, receive, send):
        key = self._key(scope)
        is_local = hmac.compare_digest(key, self._local)
        is_master = hmac.compare_digest(key, self._master)
        if not (is_local or is_master):
            return await self._app(scope, receive, send)
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"] in MODEL_PATHS:
            return await _reply(send, 200, self._listing(is_local))
        is_chat = scope["type"] == "http" and scope["method"] == "POST" and scope["path"] in CHAT_PATHS
        if not is_chat and is_local:
            if scope["type"] != "http":
                return await send({"type": "websocket.close", "code": 1008})
            return await _refuse(send, "this key opens only the chat and responses endpoints")
        if not is_chat and (scope["type"] != "http" or scope["method"] != "POST"):
            return await self._app(scope, receive, send)
        body = await _body(receive)
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        clean = self._clean(data)
        if clean != data:
            data, body = clean, json.dumps(clean).encode()
            scope = _with_length(scope, body)
        if not is_chat:
            return await Attempt(self._app, scope, receive, send, body, None).run()
        refusal = self._refusal(data) if is_local else None
        if refusal:
            return await _refuse(send, refusal)
        headers = [pair for pair in scope["headers"] if pair[0].lower() != b"authorization"]
        scope = {**scope, "headers": [*headers, (b"authorization", b"Bearer " + self._master)]}
        model = data.get("model") if isinstance(data, dict) else None
        talk = _conversation(data)
        if model == self._rotating:
            return await self._rotate(scope, receive, send, data, self._rotation.order(talk, True), talk, True)
        own, wanted = self._named(model)
        if own:
            rule, is_lead = self._rules[own], own == self._auto
            free = [] if is_local or rule == LOCAL_ONLY else self._rotation.order(talk, is_lead)
            may_use_local = (rule != FREE_ONLY or wanted in self._local_ids) and await self._may_use_local()
            local = (self._auto_local if rule != FREE_ONLY else [wanted]) if may_use_local else []
            if wanted in self._local_ids and local and wanted not in local:
                local = [*local, wanted]
            if not (free or local):
                why = [NO_FREE] if is_local and rule != LOCAL_ONLY else []
                why += [PAUSED] if rule != FREE_ONLY and self._auto_local else []
                return await _refuse(send, "; ".join(why) or "no model fits the settings `lead` and `helpers`", 503)
            order = self._order(rule, wanted, free, local, talk, is_lead)
            return await self._rotate(scope, receive, send, data, order, talk, is_lead)
        if isinstance(model, str) and model in self._local_ids and not await self._may_use_local():
            return await _refuse(send, PAUSED, 503)
        if isinstance(model, str) and model in self._ids and EFFORT_FIELD in data:
            body = json.dumps(_with_effort({**data}, self._effort(data, model))).encode()
            scope = _with_length(scope, body)
        attempt = Attempt(self._app, scope, receive, send, body, None)
        await attempt.run()
        if isinstance(model, str) and model in self._ids and attempt.status is not None:
            self._rotation.note(model, attempt.status, attempt.retry_after())

    def _clean(self, data):
        """The request without keys. The agent gets a mark in their place, so it knows that something was there."""
        if self._private is None:
            return data
        if isinstance(data, str):
            return self._private.sub(self._mark, data)
        if isinstance(data, list):
            return [self._clean(item) for item in data]
        return {name: self._clean(item) for name, item in data.items()} if isinstance(data, dict) else data

    def _order(self, rule, wanted, free, local, talk, is_lead):
        """A free model that just failed comes last, then the one asked for or named in the settings comes first. When the
        one asked for has failed in this conversation, the next one keeps it: a change costs the provider's prompt cache."""
        mine = self._rotation.model_of(talk)
        if wanted and mine in local or wanted and mine in free and self._rotation.is_as_good(mine, is_lead):
            wanted = mine
        if rule not in ORDERS:
            wanted, rule = wanted or rule, LOCAL_FIRST if rule in local else FREE_FIRST
        if rule in (FREE_FIRST, FREE_ONLY):
            return sorted([*free, *local], key=lambda i: (i in free and self._rotation.rests(i), i != wanted, i in local))

        def place(i):
            rests = i in free and self._rotation.rests(i)
            # A task for a subagent does not queue behind another one while a free model is ready. The local models count
            # as one here: a computer has seldom room for two at once.
            is_taken = not is_lead and i in local and self._rotation.is_busy(local, talk)
            return (rests, i != wanted, not is_lead and i != mine, is_taken, i not in local)

        return sorted([*local, *free], key=place)

    def _named(self, model):
        """The own model that a request is for, and the model behind ``notostack-helper:MODEL`` or ``notostack-auto:MODEL``:
        tried first, and the others when it fails."""
        own, _, name = model.partition(":") if isinstance(model, str) else (None, "", "")
        if own not in (self._auto, self._helper) or own is None or model != own and name not in self._ids - {self._auto, self._helper, self._rotating}:
            return None, None
        return own, name or None

    async def _rotate(self, scope, receive, send, data, order, talk, is_lead):
        first, repeats = None, _repeats(data)
        if repeats:
            self._rotation.give_up(talk)
        if repeats >= REPEATS_WITHOUT_TOOLS:
            data = {name: value for name, value in data.items() if name not in TOOL_FIELDS}
        is_new = not self._rotation.model_of(talk) and ":" not in data["model"]
        if is_new and order:
            resting = sum(self._rotation.rests(i) for i in order)
            print(f"new conversation: {order[0]} comes first; {resting} of {len(order)} models rest", file=sys.stderr)
        if is_new and EFFORTS.get(str(data.get(EFFORT_FIELD))) == "high" and order and order[0] not in self._local_ids:
            # Hard work goes to a model that can be told to think long, when one of the good ones can.
            order = sorted(order, key=lambda i: not (self._effort(data, i) and self._rotation.is_as_good(i, is_lead)))
        if any(self._rotation.is_stuck(model_id, talk) for model_id in order):
            order = sorted(order, key=lambda i: (self._rotation.rests(i), self._rotation.is_stuck(i, talk)))
        headers = [pair for pair in scope["headers"] if pair[0].lower() != b"content-length"]
        for place, model_id in enumerate(order):
            # A leader waits for a good model instead of changing to a weaker one.
            is_other_ready = any(self._rotation.is_as_good(other, True) if is_lead and model_id not in self._local_ids
                                 else not self._rotation.rests(other) for other in order[place + 1:])
            seconds = min(self._patience, self._answer_seconds) if data.get("stream") and is_other_ready else self._answer_seconds
            self._rotation.take(talk, model_id, not _is_one_question(data))
            effort = self._effort(data, model_id)
            for asked in (effort, None) if effort else (None,):
                body = json.dumps(_with_effort({**data, "model": model_id}, asked)).encode()
                sized = {**scope, "headers": [*headers, (b"content-length", str(len(body)).encode())]}
                attempt = Attempt(self._app, sized, receive, send, body, seconds,
                                  None if model_id in self._local_ids else self._whole)
                await attempt.run()
                if attempt.status not in REQUEST_FAULTS:
                    break
            if effort and asked is None and attempt.is_passed:
                self._refused.add((model_id, effort))
            self._rotation.note(model_id, attempt.status, attempt.retry_after(), attempt.is_shared_limit())
            if attempt.is_passed:
                return
            if attempt.status == CLIENT_GONE:
                first = attempt
                break
            if attempt.is_shared_limit():  # the provider's other models would refuse too
                order[place + 1:] = sorted(order[place + 1:], key=self._rotation.rests)
            print(f"{model_id} failed (HTTP {attempt.status}); trying the next model", file=sys.stderr)
            first = first or attempt
        for message in first.held if first and first.held else ():
            await send(message)
        if not first or not first.held:
            await _reply(send, 503, {"error": {"message": "no model answered", "type": "notostack", "code": "503"}})

    def _effort(self, data, model_id):
        """The effort that the agent asks for, when this model knows it; others may refuse the field."""
        wanted = EFFORTS.get(str(data.get(EFFORT_FIELD)))
        return wanted if model_id in self._efforts and (model_id, wanted) not in self._refused else None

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

    def _refusal(self, data):
        """Why the local key may not send this request, or None."""
        if not isinstance(data, dict):
            return "the request is not a JSON object"
        model = data.get("model")
        if not isinstance(model, str) or (model not in self._local_ids and not self._named(model)[1]):
            return (f"{model!r} is not a local model, and this project is not listed for free models; "
                    "`notostack free yes` there allows them; only the user may decide that")
        if any(name.endswith("fallbacks") for name in data):
            return "fallback models are not allowed with this key"
        return None


class Attempt:
    """One request to the app. With ``seconds`` a failure is held back, so that another model can be tried."""

    def __init__(self, app, scope, receive, send, body, seconds, whole=None):
        self._whole = whole
        self._app, self._scope, self._receive, self._send = app, scope, receive, send
        self._body = body
        self._seconds = seconds
        self._began = asyncio.Event()
        self._headers = []
        self._sent_bytes = 0
        self._last = time.monotonic()
        self.status = None
        self.is_passed = False
        self.held = []

    async def _replay(self):
        if self._body is None:
            return await self._receive()
        body, self._body = self._body, None
        return {"type": "http.request", "body": body, "more_body": False}

    async def _relay(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self._headers = message.get("headers", [])
            self.is_passed = self._seconds is None or self.status < 400
            self._began.set()
        self._sent_bytes += len(message.get("body", b""))
        self._last = time.monotonic()
        if self.is_passed:
            await self._send(message)
        else:
            self.held.append(message)

    def retry_after(self):
        value = next((value for name, value in self._headers if name.lower() == b"retry-after"), b"")
        said, delay, reset = [int(value)] if value.isdigit() else [], *(p.search(self._error()) for p in (RETRY_DELAY, RESET_TIME))
        said += [int(delay[1])] if delay else []
        said += [int(int(reset[1]) / 1000 - time.time())] if reset else []
        return max((seconds for seconds in said if seconds > 0), default=None)

    def is_shared_limit(self):
        return self.status == RATE_LIMITED and SHARED_LIMIT in self._error()

    def _error(self):
        return b"".join(message.get("body", b"") for message in self.held).decode("utf-8", "replace")

    async def _unless_quiet(self, task):
        """A local model may think long without a word, and has no ``whole`` either."""
        while self._whole and not task.done():
            left = self._last + QUIET_SECONDS - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError
            await asyncio.wait({task}, timeout=left)
        await task

    async def run(self):
        if self._seconds is None:
            return await self._app(self._scope, self._replay, self._relay)
        task = asyncio.ensure_future(self._app(self._scope, self._replay, self._relay))
        began = asyncio.ensure_future(self._began.wait())
        try:
            await asyncio.wait({task, began}, timeout=self._seconds, return_when=asyncio.FIRST_COMPLETED)
            if self._began.is_set() or task.done():
                await asyncio.wait_for(self._unless_quiet(task), self._whole)
        except asyncio.TimeoutError:  # it answers without end: the agent sees a broken answer and asks again
            print(f"a free model went silent or did not come to an end; cut after {self._sent_bytes} bytes", file=sys.stderr)
            self.status = None
        except Exception as exc:
            if self.is_passed:
                raise
            print(f"a free model failed: {type(exc).__name__}", file=sys.stderr)
            self.status = self.status or 500
        finally:
            for pending in (task, began):
                pending.cancel()
            await asyncio.gather(task, began, return_exceptions=True)


def _with_length(scope, body):
    headers = [pair for pair in scope["headers"] if pair[0].lower() != b"content-length"]
    return {**scope, "headers": [*headers, (b"content-length", str(len(body)).encode())]}


def _with_effort(data, effort):
    """It goes beside the fields that LiteLLM knows, because it drops or refuses this one for some providers."""
    data.pop(EFFORT_FIELD, None)
    if effort:
        more = data.get("extra_body")
        data["extra_body"] = {**(more if isinstance(more, dict) else {}), EFFORT_FIELD: effort}
    return data


def _conversation(data):
    """The same for every request of one conversation: its start does not change while it grows."""
    if not isinstance(data, dict):
        return None
    messages = data.get("messages") or data.get("input")
    start = messages[:2] if isinstance(messages, list) else messages
    text = json.dumps([data.get("model"), data.get("instructions"), start], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _is_one_question(data):
    """Such as the sorting of a message: over with its answer, so its provider has room for the next task."""
    messages = data.get("messages")
    return isinstance(messages, list) and len(messages) == 1 and not data.get("tools")


def _repeats(data):
    """How many of the last tool calls in a row only repeated the one before."""
    messages, count = data.get("messages") or data.get("input"), 0
    for message in reversed(messages if isinstance(messages, list) else []):
        if not isinstance(message, dict):
            break
        if message.get("role") == "tool" or message.get("type") == "function_call_output":
            if not REPEATED.search(json.dumps(message.get("content") or message.get("output"), default=str)):
                break
            count += 1
        elif message.get("role") != "assistant" and message.get("type") not in ("function_call", "reasoning"):
            break
    return count


async def _body(receive):
    parts = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return b""
        parts.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(parts)


async def _refuse(send, why, status=403):
    await _reply(send, status, {"error": {"message": why, "type": "notostack", "code": str(status)}})


async def _reply(send, status, data):
    body = json.dumps(data).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _fail(message: str) -> None:
    print(f"notostack gateway launcher: {message}", file=sys.stderr, flush=True)
    sys.exit(4)


def main(descriptor: int, host: str = LOOPBACK) -> None:
    listener = socket.socket(fileno=descriptor)
    if listener.getsockname()[0] != host:
        _fail(f"the socket is not bound to {host}")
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
    limits = guard["limits"]
    rotation = Rotation(guard["rotate"], guard["state"], facts=guard["facts"], rest_seconds=limits["rest"],
                        is_spread=guard["is_spread"])
    own = [re.escape(os.environ[name]) for name in guard["own_keys"] if len(os.environ.get(name, "")) >= SHORTEST_KEY]
    private = re.compile("|".join([*own, guard["private"]]))  # the providers' own keys first, whatever they look like
    app = Guard(app, os.environ["LITELLM_MASTER_KEY"], guard["local_key"], guard["models"], guard["rotating"], rotation,
                answer_seconds=limits["answer"], patience=limits["patience"], whole=limits["whole"], auto=guard["auto"],
                auto_local=guard["auto_local"], helper=guard["helper"], lead=guard["lead"], helpers=guard["helpers"], efforts=guard["efforts"],
                private=private, mark=guard["mark"],
                may_use_local=LocalCheck(guard["check"], guard["check_env"]))
    try:
        server(config(app)).run(sockets=[listener])
    finally:
        held.close()


if __name__ == "__main__":
    main(int(sys.argv[1]))
