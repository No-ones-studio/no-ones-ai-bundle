import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from notostack import free_models
from notostack.catalog import FOUND_FILENAME, load_models, read_found
from notostack.free_models import QUESTIONS, Tested, candidates, check, is_due, save
from notostack.free_providers import FreeProvider, load_free_providers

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


class ShippedTests(unittest.TestCase):
    def test_the_shipped_providers_can_be_checked(self):
        for item in load_free_providers(Path("/nonexistent")):
            if item.check:
                self.assertEqual(set(item.check), {"list_url", "chat_url", "prefix", "free"})
                self.assertTrue(all(item.check[name].startswith("https://") for name in ("list_url", "chat_url")))
                self.assertTrue(all(model["upstream"].startswith(item.check["prefix"]) for model in item.models))

    def test_a_tested_model_that_is_only_busy_stays(self):
        self.assertTrue(Tested("one", "x", 429, 1.0).is_usable)
        self.assertFalse(Tested("one", "x", 200, 1.0).is_usable)


if __name__ == "__main__":
    unittest.main()
