"""The gateway's second key opens the local models only, and what Codex CLI and Hermes run to get a key."""

import asyncio
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers_routing import model
from notostack import gateway, gateway_key, gateway_launcher, gateway_resume
from notostack.free_tier import allow_project
from notostack.gateway import GatewayError, gateway_dir, render_config, served_models, status
from notostack.gateway_launcher import Guard, Rotation
from notostack.private import MARK, PATTERN
from notostack.settings import save
from test_gateway import POSIX_ONLY, LifecycleTests

MASTER, LOCAL = "sk-master", "sk-local"
AUTO, HELPER = gateway.AUTO_MODEL, gateway.HELPER_MODEL
MODELS = [
    {"id": "qwen", "local": True, "context_tokens": 65536},
    {"id": "groq", "local": False, "context_tokens": None},
]
CHAT = "/v1/chat/completions"


def guard(app, ids=("groq",), path=None, clock=lambda: 0, seconds=5, check=None):
    rotation = Rotation(list(ids), path or os.devnull + "/none", clock)
    models = [*MODELS, *({"id": i, "local": False, "context_tokens": None} for i in ids if i != "groq"),
              {"id": AUTO, "local": True, "context_tokens": 65536},
              {"id": HELPER, "local": True, "context_tokens": 65536}]
    return Guard(app, MASTER, LOCAL, models, "notostack-free", rotation, seconds, AUTO, ["home"], HELPER, check)


class RotationTests(unittest.TestCase):
    """The upstream here answers each model with the status ``replies`` gives it; None is silence."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        gateway_dir(self.home).mkdir()
        self.now, self.asked, self.replies, self.delay, self.errors = 1000.0, [], {}, 0, {}
        self.guard = guard(self.app, ("a", "b", "c"), str(gateway_dir(self.home) / gateway.ROTATION_FILENAME),
                           lambda: self.now, 0.2)

    async def app(self, scope, receive, send):
        body = (await receive())["body"]
        self.assertEqual(int(dict(scope["headers"])[b"content-length"]), len(body))
        name = json.loads(body)["model"]
        self.asked.append(name)
        status = self.replies.get(name, 200)
        if status is None:
            await asyncio.sleep(60)
        await asyncio.sleep(self.delay if status == 200 else 0)
        if status == "crash":
            raise RuntimeError("upstream")
        headers = [(b"Retry-After", b"7")] if status == 429 else []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        said = self.errors.get(name, f"{name} ") if status != 200 else f"{name} "
        await send({"type": "http.response.body", "body": said.encode(), "more_body": True})
        await send({"type": "http.response.body", "body": b"end"})

    def ask(self, model="notostack-free", key=MASTER, path=CHAT, **more):
        self.asked, sent = [], []
        body = json.dumps({"model": model, **more}).encode()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "path": path, "headers": [
            (b"authorization", f"Bearer {key}".encode()), (b"content-length", str(len(body)).encode())]}
        asyncio.run(self.guard(scope, receive, send))
        return sent[0]["status"], b"".join(message.get("body", b"") for message in sent)

    def health(self):
        return gateway.model_health(self.home)

    def test_a_failed_model_is_passed_over_and_the_working_one_stays(self):
        self.replies = {"a": 404, "b": "crash"}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(), (200, b"c end"))
        self.assertEqual(self.asked, ["a", "b", "c"])
        self.ask()
        self.assertEqual(self.asked, ["c"])
        health = self.health()
        self.assertEqual((health["a"].error, health["a"].retry_at, health["c"].served), ("HTTP 404", 1300.0, 2))

    def test_no_model_gets_a_key_that_is_in_a_request(self):
        key, seen = "gh" + "p_q7Zt9KfL2mXw8RbV4nYc6HdJ3sGp5TaE1uQo", []
        self.guard._private, self.guard._mark = re.compile("own-key|" + PATTERN), MARK

        async def app(scope, receive, send):
            seen.append((await receive())["body"].decode())
            self.assertEqual(int(dict(scope["headers"])[b"content-length"]), len(seen[-1]))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        self.guard._app = app
        for model in ("notostack-free", "a", "home"):
            for key_name in (MASTER, LOCAL):
                self.ask(model, key_name, messages=[{"role": "tool", "content": [{"type": "text", "text": f"x {key} own-key"}]}])
        self.ask("a", path="/v1/messages", messages=[{"role": "user", "content": f"{key} own-key"}])
        self.assertEqual(len(seen), 4)
        self.assertFalse([body for body in seen if key in body or "own-key" in body or MARK not in body])

    def test_a_silent_model_is_given_up(self):
        self.replies = {"a": None}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(), (200, b"b end"))
        self.assertEqual(self.health()["a"].error, "no answer in time")

    def test_a_rested_model_is_tried_again_and_rests_longer_each_time(self):
        self.replies = {"a": 500}
        with redirect_stderr(io.StringIO()):
            self.ask()
            self.now += 301
            self.replies = {"a": 500, "b": 500}
            self.ask()
        self.assertEqual(self.asked, ["b", "a", "c"])
        self.assertEqual(self.health()["a"].retry_at, self.now + 1800)
        self.now += 1801
        self.replies = {"c": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(), (200, b"a end"))
        self.assertEqual((self.health()["a"].error, self.health()["a"].retry_at), (None, 0))

    def test_when_all_rest_they_are_still_tried_and_the_first_error_is_shown(self):
        self.replies = {"a": 404, "b": 429, "c": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(), (404, b"a end"))
            self.assertEqual(self.health()["b"].retry_at, 1007.0)
            self.ask()
        self.assertEqual(self.asked, ["b", "c", "a"])

    def test_a_days_limit_rests_the_model_until_it_ends(self):
        self.replies, self.errors = {"a": 429}, {"a": json.dumps({"error": {"message": '{"retryDelay": "52000s"}'}})}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask(), (200, b"b end"))
        self.assertEqual({name: health.retry_at for name, health in self.health().items()}, {"a": 53000.0, "b": 0})

    def test_a_limit_for_all_free_models_of_a_provider_rests_them_all(self):
        self.guard._rotation._facts = {"a": {"provider": "one"}, "b": {"provider": "one"}, "c": {"provider": "two"}}
        reset = str(int((time.time() + 7200) * 1000))
        limit = {"message": "Rate limit exceeded: free-models-per-day", "metadata": {"headers": {"X-RateLimit-Reset": reset}}}
        self.replies, self.errors = {"a": 429}, {"a": json.dumps({"error": {"message": json.dumps(limit)}})}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(), self.asked), ((200, b"c end"), ["a", "c"]))
        for name in "ab":
            self.assertAlmostEqual(self.health()[name].retry_at, self.now + 7200, delta=5)

    def test_a_bad_request_rests_nobody(self):
        self.replies = {"a": 400, "b": 400, "c": 400}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask()[0], 400)
        self.assertEqual(self.health(), {})

    def test_an_agent_that_hung_up_rests_nobody_and_no_other_model_is_asked(self):
        self.replies = {"a": 499}
        self.assertEqual((self.ask()[0], self.asked, self.health()), (499, ["a"], {}))
        self.ask("a")
        self.assertEqual(self.health(), {})

    def test_a_named_model_is_not_replaced_but_its_answer_is_remembered(self):
        self.replies = {"b": 404}
        self.assertEqual(self.ask("b"), (404, b"b end"))
        self.assertEqual((self.asked, self.health()["b"].error), (["b"], "HTTP 404"))

    def test_the_local_key_cannot_use_the_rotating_model(self):
        self.assertEqual((self.ask(key=LOCAL)[0], self.asked), (403, []))

    def test_the_automatic_model_tries_the_free_ones_and_then_the_local_ones(self):
        self.assertEqual((self.ask(AUTO), self.asked), ((200, b"a end"), ["a"]))
        self.replies = {"a": 500, "b": 404, "c": 429}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(AUTO), self.asked), ((200, b"home end"), ["a", "b", "c", "home"]))
        self.assertEqual(self.health()["home"].served, 1)

    def test_the_automatic_model_prefers_a_local_model_to_a_free_one_that_rests(self):
        self.replies = {"a": 500, "b": 500}
        with redirect_stderr(io.StringIO()):
            self.ask()
        self.replies = {"c": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(AUTO), self.asked), ((200, b"home end"), ["c", "home"]))
            self.assertEqual((self.ask(AUTO), self.asked), ((200, b"home end"), ["home"]))
            self.replies = {"home": 500}
            self.assertEqual((self.ask(AUTO), self.asked), ((200, b"a end"), ["home", "a"]))

    def test_a_streamed_request_leaves_a_slow_model_while_another_is_ready(self):
        self.guard._patience, self.guard._answer_seconds = 0.05, 1
        self.replies = {"a": None}
        started = time.monotonic()
        self.assertEqual((self.ask(stream=True), self.asked), ((200, b"b end"), ["a", "b"]))
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(self.health()["a"].retry_at, self.now + 300)

    def test_the_last_ready_model_and_a_request_without_streaming_get_the_full_time(self):
        self.guard._patience, self.guard._answer_seconds = 0.01, 5
        self.delay = 0.2
        self.replies = {"a": 404, "b": 404}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(stream=True), self.asked), ((200, b"c end"), ["a", "b", "c"]))
        self.now += 10_000
        self.replies = {}
        self.assertEqual((self.ask(), self.asked), ((200, b"c end"), ["c"]))

    def talk(self, name, model="notostack-free", key=MASTER):
        self.ask(model, key, messages=[{"role": "system", "content": "s"}, {"role": "user", "content": name}])
        return self.asked

    def test_conversations_side_by_side_use_different_providers_and_keep_their_model(self):
        self.guard._rotation._facts = {"a": {"provider": "one", "score": 5}, "b": {"provider": "one", "score": 4},
                                       "c": {"provider": "two", "score": 4}}
        self.assertEqual([self.talk(name) for name in ("lead", "first", "lead", "first")], [["a"], ["c"], ["a"], ["c"]])
        self.now += 121
        self.assertEqual(self.talk("later"), ["a"], "conversations that ended no longer count")
        self.replies = {"a": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.talk("lead"), ["a", "c"])
        self.assertNotIn("a", self.talk("lead"), "it stays with the model that answered")

    def test_the_better_and_then_the_faster_model_comes_first(self):
        self.guard._rotation._facts = {"a": {"score": 3, "seconds": 1}, "b": {"score": 5, "seconds": 9}, "c": {"score": 5, "seconds": 2}}
        self.assertEqual(self.guard._rotation.order(), ["c", "b", "a"])

    def test_a_second_subagent_does_not_wait_for_the_busy_local_model(self):
        self.assertEqual([self.talk(name, HELPER) for name in ("one", "two", "one", "two")], [["home"], ["a"], ["home"], ["a"]])
        self.assertEqual(self.talk("three", HELPER, LOCAL), ["home"], "without free models it waits")

    def test_a_subagents_chosen_model_comes_first_and_the_others_step_in(self):
        self.assertEqual(self.talk("one", f"{HELPER}:b"), ["b"])
        self.replies = {"b": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.talk("one", f"{HELPER}:b"), ["b", "home"])
        self.assertEqual(self.talk("two", f"{HELPER}:b", LOCAL), ["home"], "the local key opens no free model")
        self.assertEqual(self.ask(f"{HELPER}:unknown", LOCAL)[0], 403)

    def test_a_leader_named_with_the_automatic_model_comes_first_and_the_others_step_in(self):
        self.assertEqual(self.talk("one", f"{AUTO}:c"), ["c"])
        self.replies = {"c": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.talk("two", f"{AUTO}:c"), ["c", "a"])
        self.assertEqual(self.talk("three", f"{AUTO}:b", LOCAL), ["home"], "the local key opens no free model")
        for name in ("unknown", "", AUTO, HELPER):
            self.assertEqual(self.ask(f"{AUTO}:{name}", LOCAL)[0], 403, name)

    def test_a_conversation_stays_with_the_model_that_stepped_in(self):
        for model in (AUTO, HELPER):
            with self.subTest(model=model):
                self.replies = {"c": 500}
                with redirect_stderr(io.StringIO()):
                    used = self.talk("one", f"{model}:c")[-1]
                self.now += 30_000
                self.replies = {}
                self.assertEqual((self.talk("one", f"{model}:c"), self.talk("new", f"{model}:c")), ([used], ["c"]))
                self.now += 30_000

    def test_a_named_local_model_works_under_every_rule_unless_paused(self):
        self.guard._local_ids.add("other")
        self.guard._ids.add("other")
        for rule, asked in {"free-only": ["other", "a"], "local-first": ["other", "home"]}.items():
            self.guard._rules[HELPER] = rule
            self.replies = {"other": 500}
            with redirect_stderr(io.StringIO()):
                self.assertEqual(self.talk(rule, f"{HELPER}:other"), asked)
        self.pause("raise SystemExit(1)")
        self.assertNotIn("other", self.talk("paused", f"{HELPER}:other"))

    def test_the_local_models_count_as_one_that_is_busy(self):
        self.guard._auto_local = ["home", "second"]
        self.assertEqual([self.talk("one", HELPER), self.talk("two", HELPER)], [["home"], ["a"]])

    def test_a_provider_with_few_requests_a_day_gets_work_only_when_the_others_have_much(self):
        facts = {"many": {"provider": "n", "score": 5}, "few": {"provider": "o", "score": 5, "is_scarce": True}}
        rotation = Rotation(["few", "many"], os.devnull + "/none", lambda: 0, facts)
        firsts = []
        for name in "12345":
            firsts.append(rotation.order(name)[0])
            rotation.take(name, firsts[-1])
        self.assertEqual(firsts, ["many", "many", "many", "few", "many"])

    def test_an_answer_without_end_is_cut_and_the_model_rests(self):
        async def endless(scope, receive, send):
            name = json.loads((await receive())["body"])["model"]
            self.asked.append(name)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            while name == "a":
                await send({"type": "http.response.body", "body": b".", "more_body": True})
                await asyncio.sleep(0.01)

        self.guard._app, self.guard._whole = endless, 0.1
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.ask()[0], 200)
            self.assertEqual(self.asked, ["a"])
            self.ask()
        self.assertEqual((self.asked, self.health()["a"].error), (["b"], "no answer in time"))

    def test_an_answer_that_goes_silent_is_cut(self):
        async def silent(scope, receive, send):
            name = json.loads((await receive())["body"])["model"]
            self.asked.append(name)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            if name == "a":
                await asyncio.sleep(30)

        self.guard._app = silent
        with redirect_stderr(io.StringIO()), mock.patch("notostack.gateway_launcher.QUIET_SECONDS", 0.1):
            started = time.monotonic()
            self.ask()
        self.assertEqual((time.monotonic() - started < 10, self.health()["a"].error), (True, "no answer in time"))

    def order(self, model, key=MASTER, **rules):
        """The models that are asked when each of them fails."""
        self.guard._rules.update(rules)
        self.guard._rotation = Rotation(["a", "b", "c"], os.devnull + "/none", lambda: self.now)
        self.replies = {**dict.fromkeys("abc", 500), "home": 500}
        with redirect_stderr(io.StringIO()):
            status = self.ask(model, key)[0]
        return "".join(name[0] for name in self.asked), status

    def test_the_settings_say_who_leads_and_who_helps(self):
        cases = {"free-first": "abch", "local-first": "habc", "free-only": "abc", "local-only": "h", "b": "bach", "home": "habc"}
        for model in (AUTO, HELPER):
            for rule, asked in cases.items():
                with self.subTest(model=model, rule=rule):
                    self.assertEqual(self.order(model, **{model: rule}), (asked, 500))
        self.assertEqual(self.order(f"{HELPER}:c", **{HELPER: "local-first"}), ("chab", 500))
        self.assertEqual(self.order(f"{HELPER}:c", **{HELPER: "local-only"}), ("h", 500), "the setting is stricter")

    def test_a_rule_that_leaves_no_model_is_refused_with_the_reason(self):
        self.assertEqual(self.order(AUTO, LOCAL, **{AUTO: "local-first"}), ("h", 500))
        asked, status = self.order(AUTO, LOCAL, **{AUTO: "free-only"})
        self.assertEqual((asked, status), ("", 503))
        self.assertIn(b"notostack free yes", self.ask(AUTO, LOCAL)[1])

    def test_without_spreading_every_conversation_gets_the_same_model(self):
        for is_spread, expected in ((True, ["a", "b"]), (False, ["a", "a"])):
            rotation = Rotation(["a", "b"], os.devnull + "/none", lambda: 0, is_spread=is_spread)
            first = rotation.order("one")[0]
            rotation.take("one", first)
            self.assertEqual([first, rotation.order("two")[0]], expected)

    def test_a_weak_model_leads_only_while_the_good_ones_rest(self):
        facts = {"good": {"provider": "n", "score": 5}, "fine": {"provider": "n", "score": 5}, "weak": {"provider": "z", "score": 3}}
        now = [0]
        rotation = Rotation(["weak", "good", "fine"], os.devnull + "/none", lambda: now[0], facts)
        rotation.take("helper", "good")
        self.assertEqual(rotation.order("lead"), ["fine", "good", "weak"], "a busy provider is no reason for a weaker model")
        with redirect_stderr(io.StringIO()):
            rotation.note("good", 500), rotation.note("fine", 500)
        self.assertEqual(rotation.order("lead")[0], "weak")
        rotation.take("lead", "weak")
        now[0] = 301
        self.assertNotEqual(rotation.order("lead")[0], "weak")

    def test_a_middle_sized_model_helps_and_leads_only_when_no_larger_one_is_ready(self):
        self.guard._rotation._facts = {"a": {"score": 5, "seconds": 1, "billions": 30}, "b": {"score": 5, "seconds": 9, "billions": 120},
                                       "c": {"score": 1, "seconds": 1, "billions": None}}
        self.assertEqual((self.talk("work", AUTO), self.talk("task")), (["b"], ["b"]))
        self.assertEqual(self.guard._rotation.order("part")[0], "a")
        self.guard._patience, self.guard._answer_seconds, self.delay = 0.01, 5, 0.1
        self.ask(AUTO, stream=True)
        self.assertEqual(self.asked, ["b"], "a leader waits for the good model")
        self.replies = {"b": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.talk("work", AUTO), ["b", "a"])
        self.replies = {}
        self.assertEqual(self.talk("work", AUTO), ["a"])
        self.now += 301
        self.assertEqual(self.talk("work", AUTO), ["b"], "back to the larger one when it is ready")

    def test_the_quick_edition_of_a_model_leads_only_when_no_other_is_ready(self):
        rotation = Rotation(["light", "large"], os.devnull + "/none", lambda: 0, {
            "light": {"score": 5, "seconds": 1, "billions": None, "is_light": True}, "large": {"score": 5, "seconds": 9, "billions": None}})
        self.assertEqual((rotation.order("a", True)[0], rotation.order("b")[0]), ("large", "light"))

    def test_the_rest_after_a_failure_follows_the_setting(self):
        rotation = Rotation(["a"], os.devnull + "/none", lambda: 0, rest_seconds=10)
        with redirect_stderr(io.StringIO()):
            rests = [rotation.note("a", 500) or rotation._retry_at("a") for _ in range(5)]
            self.assertEqual(rests, [10, 60, 240, 720, 720])

    def pause(self, *command):
        self.guard._may_use_local = gateway_launcher.LocalCheck([sys.executable, "-c", *command], dict(os.environ))

    def test_while_the_check_says_no_the_local_models_are_left_alone(self):
        self.pause("raise SystemExit(1)")
        self.assertEqual((self.ask(HELPER), self.asked), ((200, b"a end"), ["a"]))
        self.replies = dict.fromkeys("abc", 500)
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(AUTO)[0], self.asked), (500, ["b", "c", "a"]))
        for model_id in (AUTO, HELPER):
            status, body = self.ask(model_id, LOCAL)
            self.assertEqual((status, self.asked), (503, []))
            self.assertIn(b"paused", body)

    def test_a_check_that_says_yes_changes_nothing(self):
        self.pause("raise SystemExit(0)")
        self.assertEqual((self.ask(HELPER), self.asked), ((200, b"home end"), ["home"]))

    def test_a_check_that_cannot_run_or_hangs_means_no(self):
        with redirect_stderr(io.StringIO()):
            self.guard._may_use_local = gateway_launcher.LocalCheck(["/nowhere/at/all"], {})
            self.assertEqual(self.ask(HELPER, LOCAL)[0], 503)
            with mock.patch.object(gateway_launcher, "CHECK_SECONDS", 0.2):
                self.pause("import time; time.sleep(30)")
                self.assertEqual(self.ask(HELPER, LOCAL)[0], 503)

    def test_the_check_runs_once_for_requests_in_a_row(self):
        now, runs = [0.0], []
        check = gateway_launcher.LocalCheck(["x"], {}, lambda: now[0])

        async def run():
            runs.append(now[0])
            return False

        check._run = run
        for now[0] in (0.0, 1.0, 2.5):
            self.assertFalse(asyncio.run(check()))
        self.assertEqual(runs, [0.0, 2.5])

    def repeat(self, times, note="[Tool loop steer: repeated_successful_call_steer; count=6; Not run again]"):
        call = [{"role": "assistant", "tool_calls": [{"id": "1"}]}, {"role": "tool", "tool_call_id": "1", "content": f"done {note}"}]
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}, *call * times]

    def test_a_conversation_whose_model_repeats_itself_goes_on_with_another(self):
        for wanted in (AUTO, HELPER, "notostack-free", f"{HELPER}:a"):
            with self.subTest(model=wanted):
                self.setUp()
                self.ask(wanted, messages=self.repeat(0))
                before = self.asked[-1]
                self.ask(wanted, messages=self.repeat(1, ""))
                self.assertEqual(self.asked, [before], "a call that is no repeat changes nothing")
                self.ask(wanted, messages=self.repeat(1))
                second = self.asked[0]
                self.ask(wanted, messages=self.repeat(2, "[hermes note: this is the 3rd consecutive call to x]"))
                self.assertEqual(len({before, second, self.asked[0]}), 3)
                last = self.asked[0]
                self.ask(wanted, messages=[*self.repeat(2), {"role": "user", "content": "go on"}])
                self.assertNotIn(self.asked[0], (before, second), "it does not go back to a model that was stuck")
                self.assertEqual(self.asked[0], last)

    def test_after_some_repeats_the_model_gets_no_tools_so_that_it_ends(self):
        seen, app = [], self.guard._app

        async def look(scope, receive, send):
            message = await receive()
            seen.append(set(json.loads(message["body"])))

            async def again():
                return message

            await app(scope, again, send)

        self.guard._app = look
        for times, has_tools in ((3, True), (4, False)):
            self.ask(HELPER, messages=self.repeat(times), tools=[{"type": "function"}], tool_choice="auto")
            self.assertEqual({"tools", "tool_choice"} <= seen[-1], has_tools)
            self.assertEqual("tools" in seen[-1], has_tools)

    def test_the_effort_that_an_agent_asks_for_reaches_the_models_that_know_it(self):
        self.guard._efforts, bodies, app = frozenset("b"), [], self.guard._app

        async def look(scope, receive, send):
            message = await receive()
            bodies.append(json.loads(message["body"]))

            async def again():
                return message

            await app(scope, again, send)

        self.guard._app, self.replies = look, {"a": 500}
        with redirect_stderr(io.StringIO()):
            for asked, sent in (("high", "high"), ("xhigh", "high"), ("none", "low"), (None, None), ("odd", None)):
                self.now += 301
                self.ask(messages=[{"role": "user", "content": str(asked)}], **({"reasoning_effort": asked} if asked else {}))
                self.assertTrue(all("reasoning_effort" not in body for body in bodies))
                self.assertEqual(bodies[-1]["model"], "b")
                self.assertEqual(bodies[-1].get("extra_body"), {"reasoning_effort": sent} if sent else None)
        self.assertTrue(all("extra_body" not in body for body in bodies if body["model"] == "a"))
        bodies.clear()
        self.ask("b", reasoning_effort="high")
        self.ask("c", reasoning_effort="high")
        self.assertEqual([(body.get("extra_body"), "reasoning_effort" in body) for body in bodies],
                         [({"reasoning_effort": "high"}, False), (None, False)], "a model asked for by its name")

    def test_a_single_question_leaves_the_provider_free_for_the_next_task(self):
        question = [{"role": "user", "content": "HAND or KEEP?"}]
        self.ask(messages=question)
        self.assertEqual((self.asked, self.talk("work")), (["a"], ["a"]))
        self.assertNotEqual(self.talk("other work"), ["a"], "an agent at work counts")

    def test_hard_work_begins_with_a_model_that_can_think_longer(self):
        self.guard._efforts = frozenset("b")
        for effort, model in (("low", "a"), ("high", "b")):
            self.setUp()
            self.guard._efforts = frozenset("b")
            self.ask(messages=[{"role": "user", "content": effort}], reasoning_effort=effort)
            self.assertEqual(self.asked, [model])
        self.guard._rotation._facts = {"a": {"score": 5}, "b": {"score": 2}, "c": {"score": 5}}
        self.ask(messages=[{"role": "user", "content": "x"}], reasoning_effort="high")
        self.assertNotEqual(self.asked, ["b"], "but not with a weak one")
        self.ask(f"{AUTO}:c", messages=[{"role": "user", "content": "y"}], reasoning_effort="high")
        self.assertEqual(self.asked, ["c"], "nor instead of the one that was named")

    def test_a_model_that_refuses_an_effort_is_asked_without_it_and_not_again(self):
        self.guard._efforts, asked = frozenset("a"), []

        async def app(scope, receive, send):
            body = json.loads((await receive())["body"])
            effort = body.get("extra_body", {}).get("reasoning_effort")
            asked.append((body["model"], effort))
            await send({"type": "http.response.start", "status": 400 if effort == "medium" or self.is_broken else 200, "headers": []})
            await send({"type": "http.response.body", "body": b"x"})

        self.guard._app, self.is_broken = app, True
        with redirect_stderr(io.StringIO()):
            self.ask(reasoning_effort="medium")
            self.assertEqual(asked, [("a", "medium"), ("a", None), ("b", None), ("c", None)])
            self.is_broken = False
            asked.clear()
            for effort in ("medium", "medium", "high"):
                self.ask(reasoning_effort=effort, messages=[{"role": "user", "content": "another"}])
        self.assertEqual(asked, [("a", "medium"), ("a", None), ("a", None), ("a", "high")])

    def test_the_helper_model_tries_the_local_ones_and_then_the_free_ones(self):
        self.assertEqual((self.ask(HELPER), self.asked), ((200, b"home end"), ["home"]))
        self.replies = {"home": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(HELPER), self.asked), ((200, b"a end"), ["home", "a"]))
            self.assertEqual((self.ask(HELPER, LOCAL), self.asked), ((500, b"home end"), ["home"]))

    def test_with_the_local_key_the_automatic_model_never_leaves_this_machine(self):
        self.assertEqual((self.ask(AUTO, LOCAL), self.asked), ((200, b"home end"), ["home"]))
        self.replies = {"home": 500}
        with redirect_stderr(io.StringIO()):
            self.assertEqual((self.ask(AUTO, LOCAL), self.asked), ((500, b"home end"), ["home"]))


class GuardTests(unittest.TestCase):
    def test_a_named_local_model_is_refused_while_the_check_says_no(self):
        async def no():
            return False

        async def ask(model_id):
            sent = []

            async def send(message):
                sent.append(message)

            async def receive():
                return {"type": "http.request", "body": json.dumps({"model": model_id}).encode(), "more_body": False}

            async def app(scope, receive, send):
                await send({"type": "http.response.start", "status": 200, "headers": []})

            await guard(app, check=no)({"type": "http", "method": "POST", "path": CHAT, "headers": [
                (b"authorization", b"Bearer " + MASTER.encode())]}, receive, send)
            return sent[0]["status"]

        self.assertEqual([asyncio.run(ask(model_id)) for model_id in ("qwen", "groq")], [503, 200])

    def test_the_check_comes_from_the_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            home, rendered = Path(directory), render_config((), "laptop", set())
            self.assertEqual(gateway.guard_settings(home, (), rendered)["check"], [])
            save(home, {"local-check": "busy 'status now'"})
            self.assertEqual(gateway.guard_settings(home, (), rendered)["check"], ["busy", "status now"])

    def request(self, key, path=CHAT, method="POST", data=None, body=None, headers=None, kind="http"):
        """The status sent (None: the app got the request) and what the app or the client received."""
        passed, sent = [], []
        parts = [body if body is not None else json.dumps(data or {}).encode()]
        parts = [parts[0][:5], parts[0][5:]]

        async def app(scope, receive, send):
            message = await receive() if scope["type"] == "http" else {}
            passed.append((dict(scope["headers"]), message.get("body")))

        async def receive():
            return {"type": "http.request", "body": parts.pop(0), "more_body": bool(parts)}

        async def send(message):
            sent.append(message)

        if headers is None:
            headers = [(b"Authorization", f"Bearer {key}".encode())]
        scope = {"type": kind, "method": method, "path": path, "headers": headers}
        asyncio.run(guard(app)(scope, receive, send))
        if passed:
            return None, passed[0]
        if kind != "http":
            return sent[0]["code"], None
        return sent[0]["status"], json.loads(sent[1]["body"])

    def test_the_local_key_reaches_a_local_model_as_the_master_key(self):
        for path in gateway_launcher.CHAT_PATHS:
            with self.subTest(path=path):
                code, (headers, body) = self.request(LOCAL, path, data={"model": "qwen", "x": 1})
                self.assertIsNone(code)
                self.assertEqual(headers, {b"authorization": b"Bearer sk-master"})
                self.assertEqual(json.loads(body), {"model": "qwen", "x": 1})

    def test_the_local_key_is_refused_everywhere_else(self):
        cases = {
            "free model": {"data": {"model": "groq"}},
            "no model": {"data": {"x": 1}},
            "a list as model": {"data": {"model": ["qwen"]}},
            "not an object": {"body": b'["qwen"]'},
            "not JSON": {"body": b"model=qwen"},
            "fallbacks": {"data": {"model": "qwen", "fallbacks": ["groq"]}},
            "context fallbacks": {"data": {"model": "qwen", "context_window_fallbacks": []}},
            "another endpoint": {"path": "/v1/messages", "data": {"model": "qwen"}},
            "the admin API": {"path": "/model/info", "method": "GET"},
        }
        for name, case in cases.items():
            with self.subTest(name):
                code, answer = self.request(LOCAL, **case)
                self.assertEqual(code, 403)
                self.assertNotIn(MASTER, json.dumps(answer))
        self.assertEqual(self.request(LOCAL, kind="websocket")[0], 1008)

    def test_every_other_key_is_left_to_litellm(self):
        for headers in ([], [(b"authorization", b"Basic x")], [(b"x-api-key", LOCAL.encode())],
                        [(b"authorization", b"Bearer sk-local"), (b"authorization", b"Bearer sk-local")]):
            with self.subTest(headers=headers):
                self.assertIsNone(self.request("", headers=headers, data={"model": "groq"})[0])
        self.assertIsNone(self.request(MASTER, data={"model": "groq"})[0])
        self.assertIsNone(self.request("sk-wrong", "/v1/models", "GET")[0])

    def test_the_model_list_names_context_windows_and_hides_free_models_from_the_local_key(self):
        def listed(key):
            code, answer = self.request(key, "/v1/models", "GET")
            self.assertEqual(code, 200)
            return {entry["id"]: entry.get("context_length") for entry in answer["data"]}

        self.assertEqual(listed(MASTER), {"qwen": 65536, "groq": None, AUTO: 65536, HELPER: 65536})
        self.assertEqual(listed(LOCAL), {"qwen": 65536, AUTO: 65536, HELPER: 65536})

    def test_the_launcher_and_the_gateway_agree(self):
        self.assertEqual(gateway_launcher.GUARD_ENV, gateway.GUARD_ENV)
        catalog = (model("qwen", "local", 65536, provider="litellm"), model("open", "free", provider="litellm"),
                   model("other", "local", provider="ollama"))
        self.assertEqual(served_models(catalog, render_config(catalog, "laptop", set())), [
            {"id": "qwen", "local": True, "context_tokens": 65536},
            {"id": "open", "local": False, "context_tokens": None},
            {"id": "notostack-free", "local": False, "context_tokens": None},
            {"id": "notostack-auto", "local": True, "context_tokens": 65536},
            {"id": "notostack-helper", "local": True, "context_tokens": 65536},
        ])
        for name in gateway.OWN_MODELS:
            with self.assertRaisesRegex(GatewayError, "rename"):
                render_config((model(name, "free", provider="litellm"),), "laptop", set())


@POSIX_ONLY
class AgentKeyTests(unittest.TestCase):
    CATALOG, SECRET = LifecycleTests.CATALOG, LifecycleTests.SECRET
    setUp, tearDown, start = LifecycleTests.setUp, LifecycleTests.tearDown, LifecycleTests.start

    def run_module(self, project):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {gateway_key.PROJECT_ENV: str(project)}), \
                redirect_stdout(out), redirect_stderr(err):
            code = gateway_key.main([gateway_key.HOME_FLAG, str(self.home)])
        return code, out.getvalue().strip(), err.getvalue()

    def test_a_listed_project_gets_the_master_key_and_any_other_the_local_key(self):
        self.start()
        with tempfile.TemporaryDirectory() as listed, tempfile.TemporaryDirectory() as other:
            allow_project(self.home, Path(listed))
            keys = [self.run_module(path)[1] for path in (listed, other)]
        base = gateway_dir(self.home)
        self.assertEqual(keys, [(base / name).read_text() for name in ("master.key", "local.key")])
        self.assertNotEqual(*keys)
        self.assertEqual((base / "local.key").stat().st_mode & 0o777, 0o600)
        gateway.stop(self.home)
        self.assertFalse((base / "local.key").exists())

    def test_when_the_gateway_was_stopped_it_fails_and_prints_no_key(self):
        gateway_resume.mark_stopped(self.home, True)
        code, out, err = self.run_module(self.home)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("error:", err)

    def test_a_gateway_that_stops_meanwhile_gives_no_key(self):
        self.start()
        with mock.patch("notostack.gateway_key.key_for", return_value=("sk", lambda: False)), \
                self.assertRaises(GatewayError):
            gateway_key.agent_key(self.home, None)
        self.assertTrue(status(self.home).running)


class UsageTests(unittest.TestCase):
    def test_wrong_arguments_are_a_usage_error(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(gateway_key.main([]), 2)


if __name__ == "__main__":
    unittest.main()
