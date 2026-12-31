import io
import json
import shlex
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from notostack import free_models, gateway, models_cli
from notostack.catalog import FOUND_FILENAME, Model, load_models, read_found
from notostack.free_models import QUESTIONS, Tested, candidates, check, is_due, save
from notostack.free_providers import FreeProvider, load_free_providers
from notostack.local_servers import Server
from notostack.settings import save as save_settings

RIGHT = [number for _, number in QUESTIONS]


def provider(name="one", free="all"):
    check = {"list_url": f"https://{name}/models", "chat_url": f"https://{name}/chat", "prefix": f"{name}_x/", "free": free}
    model = {"id": f"{name}-shipped", "tier": "free", "provider": "litellm", "upstream": f"{name}_x/shipped", "secret": name}
    return FreeProvider(name, name.title(), "", "", "", (model,), check)


def reply(numbers, tool="save_answers"):
    call = {"function": {"name": tool, "arguments": json.dumps({"numbers": numbers})}}
    return {"choices": [{"message": {"tool_calls": [call]}}]}


class CandidateTests(unittest.TestCase):
    def test_only_free_chat_models_with_tools_and_room(self):
        def item(name, price="0", tools=("tools",), window=200_000):
            return {"id": name, "pricing": {"prompt": price, "completion": price}, "context_length": window,
                    "supported_parameters": list(tools)}

        listing = {"data": [item("a/good:free"), item("a/paid"), item("a/odd:free", "0.1"), item("a/mute:free", tools=()),
                            item("a/small:free", window=32_000), item("a/embed-1:free"), item("~a/latest:free")]}
        self.assertEqual(candidates({"free": "priced"}, listing), {"a/good:free": 200_000})

    def test_a_list_without_prices(self):
        listing = {"data": [{"id": "x/chat"}, {"id": "x/nv-embed"}, {"id": "x/llama-guard"}]}
        self.assertEqual(candidates({"free": "all"}, listing), {"x/chat": None})
        self.assertEqual(candidates({"free": ["named"]}, None), {"named": None})
        self.assertEqual(candidates({"free": "all"}, None), {})


class CheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.calls = []

    def ask(self, url, key, body, seconds):
        self.calls.append((url, key))
        if body is None:
            return 200, {"data": [{"id": f"x/{name}"} for name in ("best", "weak", "busy", "gone", "talker")]}
        name = body["model"].partition("/")[2]
        return {"best": (200, reply(RIGHT)), "weak": (200, reply([30, 0])), "busy": (429, None), "gone": (404, None),
                "talker": (200, {"choices": [{"message": {"content": "30"}}]})}[name]

    def run_check(self):
        return check([provider(), provider("two")], {"one": "key-1"}.get, self.ask, lambda _: None)

    def test_what_a_model_can_do_is_found_out_and_saved(self):
        save(self.home, self.run_check(), 5.0)
        found = {item["model"]["id"]: item for item in read_found(self.home)["models"]}
        self.assertEqual({name: (item["is_usable"], item["score"]) for name, item in found.items()}, {
            "one-best": (True, 5), "one-weak": (True, 1), "one-busy": (True, 0), "one-gone": (False, 0),
            "one-talker": (False, 0)})
        self.assertEqual(found["one-best"]["model"]["upstream"], "one_x/x/best")
        self.assertTrue({"one-best", "one-weak", "one-busy"} <= {model.id for model in load_models(self.home)})
        self.assertNotIn("one-gone", {model.id for model in load_models(self.home)})

    def test_a_provider_whose_list_is_not_available_keeps_its_models(self):
        save(self.home, self.run_check(), 5.0)
        other = [(provider("two"), Tested("two", "x/new", 200, 1.0, True, 4))]
        save(self.home, other, 6.0, {"one", "two"})
        self.assertEqual({item["model"]["id"] for item in read_found(self.home)["models"] if item["is_usable"]},
                         {"two-new", "one-best", "one-weak", "one-busy"})
        self.assertTrue(is_due(self.home, [provider(), provider("two")], {"one", "two"}, 7.0))
        save(self.home, other, 8.0, {"two"})
        self.assertEqual([item["model"]["id"] for item in read_found(self.home)["models"]], ["two-new"], "its key is gone")

    def test_a_model_that_does_not_answer_this_time_keeps_its_last_result(self):
        save(self.home, self.run_check(), 5.0)
        for status, expected in ((0, (True, 5)), (503, (True, 5)), (404, (False, 0))):
            save(self.home, [(provider(), Tested("one", "x/best", status, 1.0)), (provider(), Tested("one", "x/new", 0, 1.0))], 6.0)
            found = {item["model"]["id"]: (item["is_usable"], item["score"]) for item in read_found(self.home)["models"]}
            self.assertEqual(found, {"one-best": expected, "one-new": (True, 0)}, status)

    def test_a_provider_that_does_not_know_the_effort_field_is_asked_without_it(self):
        one = provider()
        one.check["effort"] = "low"
        for statuses, efforts, status in (([200], ["low"], 200), ([400, 200], ["low", None], 200), ([422, 200], ["low", None], 200),
                                          ([503, 200], ["low", "low"], 200), ([429], ["low"], 429), ([0], ["low"], 0)):
            asked, left = [], list(statuses)

            def ask(url, key, body, seconds):
                asked.append(body.get("reasoning_effort"))
                return left.pop(0), reply(RIGHT) if not left else None

            with self.subTest(statuses=statuses), mock.patch("notostack.free_models.time.sleep"):
                tested = free_models.test_model(one, "x", None, "k", ask)
                self.assertEqual((asked, tested.status, tested.effort), (efforts, status, efforts[-1]))
        save(self.home, [(one, Tested("one", "x", 200, 1.0, True, 5, effort="low"))], 1.0)
        self.assertEqual(read_found(self.home)["models"][0]["model"]["effort"], "low")

    def test_a_key_goes_only_to_its_own_provider_and_into_no_file(self):
        save(self.home, self.run_check(), 5.0)
        self.assertEqual({(url.split("/")[2], key) for url, key in self.calls}, {("one", "key-1")})
        self.assertNotIn("key-1", (self.home / FOUND_FILENAME).read_text(encoding="utf-8"))

    def test_the_users_own_entry_for_a_model_wins(self):
        mine = {"id": "mine", "tier": "free", "provider": "litellm", "secret": "one", "upstream": "one_x/x/best"}
        (self.home / "models.json").write_text(json.dumps([mine]), encoding="utf-8")
        save(self.home, self.run_check(), 5.0)
        self.assertEqual([model.id for model in load_models(self.home)][0], "mine")
        self.assertNotIn("one-best", [model.id for model in load_models(self.home)])

    def test_a_damaged_result_counts_as_none(self):
        for text in ("", "[]", '{"models": [{}]}', '{"models": [{"model": 1, "is_usable": true}]}'):
            (self.home / FOUND_FILENAME).write_text(text, encoding="utf-8")
            self.assertEqual(read_found(self.home), {})
            self.assertTrue(load_models(self.home))

    def test_a_check_is_due_for_a_new_key_and_after_a_week(self):
        providers = [provider(), provider("two")]
        self.assertFalse(is_due(self.home, providers, set(), 0))
        self.assertTrue(is_due(self.home, providers, {"one"}, 0))
        save(self.home, self.run_check(), 1000.0)
        self.assertFalse(is_due(self.home, providers, {"one"}, 1001.0))
        self.assertTrue(is_due(self.home, providers, {"one", "two"}, 1001.0))
        self.assertTrue(is_due(self.home, providers, {"one"}, 1000.0 + 8 * 86400))

    def test_an_answer_that_breaks_off_is_no_answer(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def serve():
            for _ in range(2):
                connection, _ = server.accept()
                with connection:
                    connection.recv(65536)
                    connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{\"da")

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        port = server.getsockname()[1]
        with mock.patch("notostack.free_models.urlsplit", lambda url: mock.Mock(scheme="https")):
            self.assertEqual(free_models.fetch(f"http://127.0.0.1:{port}/", "k", {}, 5), (0, None))
        self.assertEqual(free_models.test_local(port, "m").status, 0)
        thread.join()

    def test_a_number_without_end_is_a_wrong_answer(self):
        call = {"function": {"name": "save_answers", "arguments": '{"numbers": [1e999]}'}}
        self.assertEqual(free_models._answer({"choices": [{"message": {"tool_calls": [call]}}]}), (False, 0))

    def test_only_https_is_used(self):
        with mock.patch("urllib.request.build_opener", side_effect=AssertionError):
            self.assertEqual(free_models.fetch("http://one/models", "k", None, 1), (0, None))


class LocalTests(unittest.TestCase):
    FILES = {"boss": ("/m/Qwen3.6-35B-Q4.gguf", 131072), "tiny": ("C:\\m\\gemma-4-E4B.gguf", 65536), "twin": ("/m/gemma-4-E4B.gguf", 16384),
             "vector": ("/m/Qwen3-Embedding.gguf", 8192), "narrow": ("/m/gemma-4-12B.gguf", 8192)}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home, self.tested = Path(directory.name), []

    def check(self, names, may_run=lambda: True, score=5):
        def fetch(url, key, body, seconds):
            if body is None:
                file, window = self.FILES[url.split("/")[-2]]
                return 200, {"model_path": file, "default_generation_settings": {"n_ctx": window}}
            self.tested.append(body["model"])
            return 200, reply(RIGHT[:score])

        with mock.patch("notostack.free_models._fetch_local", fetch):
            return free_models.check_local(Server("llama-swap", 1, tuple(names)), may_run, lambda _: None)

    def saved(self):
        return [(item["model"]["id"], item["name"], item["model"]["context_tokens"], item["score"]) for item in read_found(self.home)["models"]]

    def test_local_models_get_their_real_names_and_one_entry_for_each_file(self):
        free_models.save_local(self.home, self.check(["tiny", "twin", "boss", "vector", "my-embed"]))
        self.assertEqual(self.tested, ["tiny", "boss"])
        self.assertEqual(self.saved(), [("boss", "Qwen3.6-35B-Q4", 131072, 5), ("tiny", "gemma-4-E4B", 65536, 5)])
        self.assertEqual([m.id for m in load_models(self.home) if m.tier == "local"], ["boss", "tiny"])
        free_models.save_local(self.home, self.check(["tiny"], score=3))
        self.assertEqual({row[0]: row[3] for row in self.saved()}, {"boss": 5, "tiny": 3}, "the other keeps its result")
        self.assertTrue(is_due(self.home, [provider()], {"one"}, 1.0), "the free models are still to be checked")

    def test_a_slow_load_does_not_drop_a_model_that_passed_before(self):
        free_models.save_local(self.home, self.check(["boss"]))
        for tested in (Tested("local", "boss", 0, 300.0, name="Qwen3.6-35B-Q4", context_tokens=131072),
                       Tested("local", "boss", 502, 300.0)):
            free_models.save_local(self.home, [tested])
            self.assertEqual(self.saved(), [("boss", "Qwen3.6-35B-Q4", 131072, 5)])
        free_models.save_local(self.home, [Tested("local", "boss", 0, 300.0, name="Qwen3.6-35B-Q4", context_tokens=65536)])
        self.assertEqual([m.id for m in load_models(self.home) if m.tier == "local"], [], "another window")

    def test_an_answer_cut_off_at_its_limit_keeps_an_earlier_pass(self):
        free_models.save_local(self.home, self.check(["boss"]))
        sent = []

        def fetch(url, key, body, seconds):
            sent.append((body["max_tokens"], seconds))
            return 200, {"choices": [{"finish_reason": "length", "message": {"content": "hm"}}]}

        with mock.patch("notostack.free_models._fetch_local", fetch):
            cut = free_models.test_local(1, "boss")
        free_models.save_local(self.home, [cut])
        self.assertEqual((sent, cut.is_unfinished, self.saved()), ([(16000, 450)], True, [("boss", "Qwen3.6-35B-Q4", 131072, 5)]))

    def test_a_check_of_the_free_models_keeps_them(self):
        free_models.save_local(self.home, self.check(["boss"]))
        save(self.home, [(provider(), Tested("one", "x/new", 200, 1.0, True, 4))], 6.0)
        self.assertEqual({item["model"]["id"] for item in read_found(self.home)["models"]}, {"boss", "one-new"})

    def test_a_game_that_starts_meanwhile_ends_the_check(self):
        answers = [True, False]
        self.assertEqual([t.upstream for t in self.check(["boss", "tiny"], lambda: answers.pop(0))], ["boss"])

    def test_the_strongest_local_model_comes_first(self):
        free_models.save_local(self.home, self.check(["tiny", "boss"]))
        models = [Model(name, "local", "litellm", 65536, None, upstream=name) for name in ("tiny", "other", "boss")]
        self.assertEqual([m.id for m in gateway._best_local(self.home, models)], ["boss", "other", "tiny"])

    def test_the_command_shows_the_real_names(self):
        rows = [mock.patch("notostack.models_cli.choose_options", lambda *_: ("pc", 1)),
                mock.patch("notostack.models_cli.find", lambda ports: [Server("llama-swap", 1, ("boss",))]),
                mock.patch("notostack.models_cli.check_local", lambda server, *_: self.check(server.names))]
        with rows[0], rows[1], rows[2], redirect_stderr(io.StringIO()):
            self.assertEqual(models_cli.run_local_check(self.home), 1)
        out = io.StringIO()
        with redirect_stdout(out):
            models_cli._show(self.home)
        self.assertRegex(out.getvalue(), r"boss = Qwen3\.6-35B-Q4 .*5 of 5")

    def test_the_window_is_the_one_seen_after_loading(self):
        for kind, before, after, expected in (("LM Studio", None, 70000, (70000, True)), ("LM Studio", None, 4096, (4096, False)),
                                              ("vLLM", 4096, 4096, (4096, False)), ("another server", None, None, (None, True)),
                                              ("ollama", None, None, (None, False)), ("ollama", None, 65536, (65536, True))):
            with self.subTest(kind=kind, after=after):
                windows, self.tested = [before, after], []
                with (mock.patch("notostack.free_models.local_servers.window", lambda server, name: windows.pop(0)),
                      mock.patch("notostack.free_models.configured_window", lambda *_: windows.pop(0)),
                      mock.patch("notostack.free_models._fetch_local", lambda *_: (200, reply(RIGHT)))):
                    [tested] = free_models.check_local(Server(kind, 1234, ("m",)), lambda: True, lambda _: None)
                self.assertEqual((tested.context_tokens, tested.has_tools), expected)
        free_models.save_local(self.home, [tested])
        [model] = [m for m in load_models(self.home) if m.tier == "local"]
        self.assertEqual((model.server, model.local_port, model.context_tokens), ("ollama:1234", 1234, 65536))

    def test_one_name_on_two_servers_keeps_the_usable_one(self):
        def found(server, window, works, file=None):
            return Tested("local", "gemma", 200, 1.0, works, 5 if works else 0, window, name=file, server=server)

        for results, expected in (([found("openai:8080", 131072, True, "gemma-4-Q4"), found("openai:1234", 70000, True)], "openai:8080"),
                                  ([found("openai:8000", None, True), found("openai:1234", 4096, False)], "openai:8000")):
            free_models.save_local(self.home, results)
            self.assertEqual([m.server for m in load_models(self.home) if m.tier == "local"], [expected])
        late = Tested("local", "gemma", 0, 450.0, server="openai:9292")
        free_models.save_local(self.home, [late])
        self.assertEqual([m.server for m in load_models(self.home) if m.tier == "local"], ["openai:9292"], "it moved, and was slow")

    def test_an_unknown_program_is_used_only_where_the_user_named_its_port(self):
        servers = [Server("another server", 8000, ("m",)), Server("ollama", 11434, ("o",)), Server("vLLM", 4000, ("own",))]
        asked, sent = [], []
        with (mock.patch("notostack.models_cli.choose_options", lambda *_: ("pc", None)),
              mock.patch("notostack.models_cli.find", lambda ports: servers),
              mock.patch("notostack.free_models._fetch_local", lambda url, key, body, seconds: (sent.append((url, body)), (200, None))[1]),
              mock.patch("notostack.models_cli.check_local", lambda server, *_: (asked.append(server.port), [Tested("local", server.names[0], 200, 1.0)])[1]),
              redirect_stderr(io.StringIO()) as err):
            models_cli.run_local_check(self.home)
            self.assertEqual(asked, [11434])
            self.assertIn("local-port 8000", err.getvalue())
            save_settings(self.home, {"local-port": 8000})
            servers.reverse()
            models_cli.run_local_check(self.home)
        self.assertEqual(asked, [11434, 11434, 8000])
        self.assertEqual(sent, [("http://127.0.0.1:11434/api/generate", {"model": "o", "keep_alive": 0})], "room for the next server")

    def test_a_model_with_a_small_window_is_only_named(self):
        free_models.save_local(self.home, self.check(["narrow"]))
        self.assertEqual((self.tested, [m.id for m in load_models(self.home) if m.tier == "local"]), ([], []))
        out = io.StringIO()
        with redirect_stdout(out):
            models_cli._show(self.home)
        self.assertRegex(out.getvalue(), r"narrow = gemma-4-12B .*8K +too small")

    def test_the_users_command_decides_whether_local_models_are_loaded(self):
        for code, expected in ((None, True), ("raise SystemExit(0)", True), ("raise SystemExit(1)", False)):
            save_settings(self.home, {"local-check": shlex.join([sys.executable, "-c", code]) if code else ""})
            self.assertEqual(models_cli._may_run_local(self.home), expected)
        save_settings(self.home, {"local-check": "/nowhere/at/all"})
        self.assertFalse(models_cli._may_run_local(self.home))


class ShippedTests(unittest.TestCase):
    def test_the_shipped_providers_can_be_checked(self):
        for item in load_free_providers(Path("/nonexistent")):
            if item.check:
                self.assertEqual(set(item.check) - {"effort"}, {"list_url", "chat_url", "prefix", "free"})
                self.assertTrue(all(item.check[name].startswith("https://") for name in ("list_url", "chat_url")))
                self.assertTrue(all(model["upstream"].startswith(item.check["prefix"]) for model in item.models))

    def test_a_tested_model_that_is_only_busy_stays(self):
        self.assertTrue(Tested("one", "x", 429, 1.0).is_usable)
        self.assertFalse(Tested("one", "x", 200, 1.0).is_usable)


if __name__ == "__main__":
    unittest.main()
