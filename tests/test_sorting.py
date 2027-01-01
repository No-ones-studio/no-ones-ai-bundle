"""The hook that sorts the user's messages, with a stand-in for the model."""

import io
import json
import os
import unittest
from dataclasses import replace
from unittest import mock

from notostack import gateway, limits, sorting
from notostack.adapters import AdapterError
from notostack.free_tier import allow_project
from notostack.hook_log import read_records
from notostack.manifest import OwnedBlock, update_manifest
from notostack.reviews import Change, Tools, _wait
from notostack.settings import save
from test_setup import Sandbox
from test_gateway import POSIX_ONLY

WORK = "Write unit tests for the parser in src/parser.py, one for each rule."


class SortingSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.home.mkdir()
        self.cooperate()
        for name in (sorting.STARTED_ENV, sorting.RUNNING_ENV):
            os.environ.pop(name, None)
        which = mock.patch("notostack.sorting.shutil.which", lambda name: f"/bin/{name}")
        which.start()
        self.addCleanup(which.stop)
        self.models({"id": "loc", "tier": "local", "provider": "litellm", "upstream": "l", "context_tokens": 65536})
        self.asked = []

    def models(self, *entries):
        (self.home / "models.json").write_text(json.dumps(entries), encoding="utf-8")

    def cooperate(self):
        block = OwnedBlock(path=str(self.claude / "CLAUDE.md"), block_id="cooperation", created_file=True)
        update_manifest(self.home, lambda manifest: replace(manifest, blocks=(block,)))

    def respond(self, prompt=WORK, answer="HAND", now=1_000_000.0, **payload):
        def ask(home, project, model, text):
            self.asked.append(text)
            if isinstance(answer, Exception):
                raise answer
            return answer

        found = sorting.respond({"hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": str(self.repo),
                                 "session_id": "s", **payload}, self.home, now, ask)
        return found and found["hookSpecificOutput"]["additionalContext"]


class SortingTests(SortingSandbox):
    def test_claude_gets_the_command_only_for_work_that_can_be_handed_over(self):
        self.assertIn("notostack delegate --to hermes --apply", self.respond())
        self.assertIn(WORK, self.asked[0])
        self.assertIn("delegate", self.respond(answer="Is it KEEP? No: the files are named.\n**HAND**"))
        self.assertIsNone(self.respond(answer="KEEP"))
        self.assertEqual([item["sorted"] for item in read_records(self.home)[0]], ["hand", "hand", "keep"])
        self.assertNotIn("parser", (self.home / "hook_log.jsonl").read_text(encoding="utf-8"))

    def test_more_goes_to_hermes_as_the_plan_fills(self):
        sizes = {"LARGE piece": sorting.LARGE, "half an hour": sorting.MIDDLE, "also when it is small": sorting.ALL}
        for pace, expected in (("fast", (0, 1, 2)), ("balanced", (1, 2, 3)), ("saving", (2, 3, 3))):
            save(self.home, {"pace": pace})
            for used, size in zip((None, 60, 85), expected):
                with self.subTest(pace=pace, used=used):
                    limits.save(self.home, {} if used is None else {"seven_day": limits.Window(used, 2_000_000.0, 1.0),
                                                                    "five_hour": limits.Window(3, 2_000_000.0, 1.0)}, 1_000_000.0)
                    self.asked.clear()
                    text = self.respond()
                    self.assertEqual([number for words, number in sizes.items() if self.asked and words in self.asked[0]], [size] if size else [])
                    self.assertEqual(bool(text), bool(size))
                    self.assertEqual("large piece" in (text or ""), size == sorting.LARGE)
                    self.assertEqual("also about the size" in "".join(self.asked), size in (sorting.LARGE, sorting.MIDDLE))
                    self.assertEqual(f"{used}% of the Claude plan's weekly limit" in (text or ""), size > max(expected[0], 1))
            (self.home / limits.FILENAME).unlink()

    def test_small_is_no_way_out_when_small_work_goes_too(self):
        save(self.home, {"hand-over": "advice"})
        self.assertIn("or that it is small", self.respond())
        limits.save(self.home, {"seven_day": limits.Window(90, 2_000_000.0, 1.0)}, 1_000_000.0)
        text = self.respond()
        self.assertNotIn("small, ignore", text)
        self.assertIn("cannot do it, ignore this", text)

    def test_the_projects_own_check_is_named(self):
        (self.home / "projects.json").write_text(json.dumps({"projects": {str(self.repo): {"check": "make test"}}}), encoding="utf-8")
        self.assertIn("make test", self.respond())

    def test_no_model_is_asked_where_the_answer_is_clear(self):
        for prompt in ("yes, go on", "/clear and then start over with all of the files", "<task-notification> a task has ended now </task-notification>"):
            self.assertIsNone(self.respond(prompt))
        self.assertIsNone(self.respond(permission_mode="plan"))
        self.assertIsNone(self.respond(cwd=str(self.root)))
        for name in (sorting.STARTED_ENV, sorting.RUNNING_ENV):
            with mock.patch.dict(os.environ, {name: "1"}):
                self.assertIsNone(self.respond())
        with mock.patch("notostack.sorting.shutil.which", lambda name: None):
            self.assertIsNone(self.respond())
        save(self.home, {"hand-over": "off"})
        self.assertIsNone(self.respond())
        self.assertEqual(self.asked, [])

    def test_nothing_happens_without_the_cooperation(self):
        (self.home / "manifest.json").unlink()
        self.assertIsNone(self.respond())
        self.assertEqual(self.asked, [])

    def test_after_a_failure_it_rests(self):
        for answer in (AdapterError("timed out"), "I cannot say"):
            with self.subTest(answer=answer):
                self.asked.clear()
                (self.home / sorting.REST_FILENAME).unlink(missing_ok=True)
                self.assertIn("decide yourself", self.respond(answer=answer))
                now = (self.home / sorting.REST_FILENAME).stat().st_mtime
                self.assertIn("decide yourself", self.respond(now=now + 1))
                self.assertEqual(len(self.asked), 1)
                self.assertIsNotNone(self.respond(now=now + sorting.REST_SECONDS + 1))

    def test_claude_is_told_once_in_a_session_of_reviews_that_wait(self):
        _wait(self.home, Change(self.repo, "t", ("a.py",)), Tools(clock=lambda: 1.0))
        self.assertIn("a.py", self.respond(answer="KEEP"))
        self.assertIsNone(self.respond(answer="KEEP"))
        self.assertIn("a.py", self.respond(answer="KEEP", session_id="other"))

    def test_any_fault_leaves_claude_code_alone(self):
        for text in ("", "[]", "{", json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": 3})):
            stdin = mock.Mock(buffer=io.BytesIO(text.encode()))
            with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(sorting.main(["--home", str(self.home)]), 0)
            self.assertEqual(out.getvalue(), "")

    def test_where_only_free_models_exist_and_are_not_allowed_nobody_reads_the_message(self):
        free = {"id": "fre", "tier": "free", "provider": "litellm", "upstream": "zai/x", "secret": "zai"}
        self.models(free)
        self.assertIsNone(self.respond())
        self.assertEqual((self.asked, (self.home / sorting.REST_FILENAME).exists()), ([], False))
        allow_project(self.home, self.repo)
        self.assertEqual(sorting.pick_model(self.home, self.repo).id, "fre")
        self.models(free, {"id": "loc", "tier": "local", "provider": "litellm", "upstream": "l"})
        self.assertEqual(sorting.pick_model(self.home, self.repo).id, "notostack-auto")

    def test_the_fastest_good_free_model_reads_the_message(self):
        names = {"slow": (5, 40), "quick": (4, 3), "weak": (2, 1), "scarce": (5, 2)}
        self.models(*({"id": name, "tier": "free", "provider": "litellm", "upstream": f"p/{name}",
                       "secret": "gemini" if name == "scarce" else "nvidia"} for name in names))
        allow_project(self.home, self.repo)
        self.assertEqual(sorting.pick_model(self.home, self.repo).id, "notostack-auto")
        (self.home / "found_models.json").write_text(json.dumps({"checked_at": 1, "providers": [], "models": [
            {"model": {"id": name, "tier": "free", "provider": "litellm", "upstream": f"p/{name}"}, "is_usable": True, "score": score,
             "seconds": seconds} for name, (score, seconds) in names.items()]}), encoding="utf-8")
        self.assertEqual(sorting.pick_model(self.home, self.repo).id, "notostack-auto:quick")
        rests = {"quick": gateway.Health(0, 9e12, "HTTP 500")}
        with mock.patch("notostack.sorting.gateway.model_health", lambda home: rests):
            self.assertEqual(sorting.pick_model(self.home, self.repo).id, "notostack-auto:slow")

    @POSIX_ONLY
    def test_a_message_goes_to_free_models_only_where_the_user_allowed_them(self):
        keys = []

        def connect(url, timeout, gateway_home, gateway_key):
            keys.append((gateway_key, timeout))
            return lambda model, prompt: mock.Mock(text="KEEP")

        healthy = gateway.Status(running=True, healthy=True, pid=1, port=4000)
        with mock.patch("notostack.sorting.gateway.status", lambda home: healthy), \
                mock.patch("notostack.sorting.openai_compatible", connect):
            sorting.ask_gateway(self.home, self.repo, "loc", "x")
            allow_project(self.home, self.repo)
            sorting.ask_gateway(self.home, self.repo, "loc", "x")
        self.assertEqual(keys, [("local.key", 20), ("master.key", 20)])


class InstallTests(Sandbox):
    @POSIX_ONLY
    def test_all_hooks_go_in_and_out_of_the_settings(self):
        settings = self.claude / "settings.json"
        (self.root / ".hermes").mkdir()
        (self.root / ".hermes" / "SOUL.md").write_text("Hermes\n")
        for before in (None, '{\n  "model": "x"\n}\n'):
            for order in (("hook", "cooperate"), ("cooperate", "hook"), ("hook", "cooperate", "hook")):
                with self.subTest(before=before, order=order):
                    settings.write_text(before) if before else settings.unlink(missing_ok=True)
                    for item in order:
                        code, out, err = self.run_cli("install", "--yes", "--only", item)
                        self.assertEqual(code, 0, out + err)
                    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
                    self.assertEqual({name: len(groups) for name, groups in hooks.items()}, {"PreToolUse": 2, "UserPromptSubmit": 1, "SessionStart": 1, "Stop": 1})
                    self.assertTrue(any({"Edit", "Bash", "Agent"} <= set(group["matcher"].split("|")) for group in hooks["PreToolUse"]))
                    group = hooks["UserPromptSubmit"][0]
                    self.assertEqual((group["hooks"][0]["args"][:3], "matcher" in group), (["-I", "-m", "notostack.sorting"], False))
                    self.assertEqual(self.run_cli("uninstall", "--yes")[0], 0)
                    self.assertEqual(settings.read_text() if settings.exists() else None, before)


if __name__ == "__main__":
    unittest.main()
