"""The Developer Toolkit: its MCP servers go on, off and away in a throwaway home, and the servers answer.

The server tests need the toolkit's own packages and are skipped without them (CONTRIBUTING.md has the command).
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from notostack import addons
from notostack.addons import AddonsError
from test_addons import AddonSandbox

NAME = "developer-toolkit"
SHIPPED = addons.SHIPPED / NAME
HAS_PACKAGES = all(importlib.util.find_spec(name) for name in ("mcp", "tiktoken", "tomlkit", "ruamel"))
OTHER = {"command": "mine", "args": []}


def load(path):
    spec = importlib.util.spec_from_file_location(path.parent.name.replace("-", "_") + "_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


clients = load(SHIPPED / "clients.py")


class ToolkitSandbox(AddonSandbox):
    def setUp(self):
        super().setUp()
        self.target = self.home / NAME
        self.config = Path.home() / ".config"
        self.assertTrue(self.config.is_relative_to(self.root), "the settings are outside the sandbox")
        patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.claude_json = Path.home() / ".claude.json"
        self.vscode = self.config / "Code" / "User" / "mcp.json"

    def run_command(self, args, cwd):
        super().run_command(args, cwd)
        if args[1:2] == ["venv"]:
            python = Path(args[-1]) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python.parent.mkdir(parents=True)
            python.touch()
        if len(args) > 2 and args[2].endswith("clients.py"):
            try:
                clients.main(args[3:])
            except SystemExit as exc:
                raise AddonsError(str(exc)) from None

    def with_vscode(self, text=None):
        self.vscode.parent.mkdir(parents=True)
        if text is not None:
            self.vscode.write_text(text, encoding="utf-8")

    def servers(self, path, *keys):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in keys:
            data = data.get(key, {})
        return data


@unittest.skipUnless(sys.platform == "linux", "the add-on is for Linux")
class InstallTests(ToolkitSandbox):
    def test_it_goes_on_off_and_away(self):
        self.claude_json.write_text(json.dumps({"numStartups": 3, "mcpServers": {"mine": OTHER}}), encoding="utf-8")
        before = self.servers(self.claude_json)
        self.assertEqual(self.state(NAME), "not installed")
        self.on(NAME)
        self.assertEqual(self.state(NAME), "on")
        entries = self.servers(self.claude_json, "mcpServers")
        self.assertEqual(len(entries), 8)
        self.assertTrue(Path(entries["dataset-mcp"]["args"][0]).is_file())
        self.off(NAME)
        self.assertEqual(self.state(NAME), "off")
        self.assertEqual(self.servers(self.claude_json), before)
        installs = len([call for call in self.calls if "pip install" in call])
        self.on(NAME)
        self.assertEqual(len([call for call in self.calls if "pip install" in call]), installs)
        self.off(NAME)
        self.remove(NAME)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.state(NAME), "not installed")

    def test_only_clients_that_are_there_are_touched(self):
        self.on(NAME)
        self.assertFalse(self.codex.exists() or self.hermes.exists() or self.config.exists())

    def test_vscode_and_opencode_get_their_own_layout(self):
        self.with_vscode('{"servers": {"docs": {"url": "https://example.org/mcp"}}}')
        (self.config / "opencode").mkdir()
        settings = self.config / "opencode" / "opencode.json"
        settings.write_text('{"$schema": "https://opencode.ai/config.json"}', encoding="utf-8")
        self.on(NAME)
        self.assertEqual(self.servers(self.vscode, "servers", "dataset-mcp")["type"], "stdio")
        self.assertIsInstance(self.servers(settings, "mcp", "servers", "dataset-mcp")["command"], list)
        self.remove(NAME)
        self.assertEqual(self.servers(self.vscode), {"servers": {"docs": {"url": "https://example.org/mcp"}}})
        self.assertEqual(self.servers(settings), {"$schema": "https://opencode.ai/config.json"})

    def test_settings_with_comments_are_left_and_the_others_connected(self):
        text = '{\n  // mine\n  "servers": {}\n}\n'
        self.with_vscode(text)
        self.assertIn("leave VS Code as it is", self.on(NAME))
        self.assertEqual(self.vscode.read_text(encoding="utf-8"), text)
        self.assertEqual(self.state(NAME), "on")

    def test_a_server_of_the_users_with_the_same_name_stays(self):
        self.with_vscode(json.dumps({"servers": {"dataset-mcp": OTHER}}))
        out = self.do("on", NAME, "--yes", "--accept-license", NAME, code=1)
        self.assertIn("VS Code was not connected", out)
        self.assertEqual(self.servers(self.vscode, "servers"), {"dataset-mcp": OTHER})
        self.remove(NAME)
        self.assertEqual(self.servers(self.vscode, "servers"), {"dataset-mcp": OTHER})
        self.assertFalse(self.target.exists())

    def test_a_failed_download_can_be_removed(self):
        self.fail_on = "pip install"
        self.do("on", NAME, "--yes", "--accept-license", NAME, code=1)
        self.assertFalse(self.claude_json.exists())
        self.fail_on = None
        self.remove(NAME)
        self.assertFalse(self.target.exists())

    def test_what_the_servers_saved_stays(self):
        self.on(NAME)
        saved = self.target / "servers" / "project-knowledge-mcp" / "data" / "project_knowledge.db"
        saved.write_text("notes", encoding="utf-8")
        self.assertIn("keep what the servers saved", self.remove(NAME))
        self.assertEqual([path for path in self.target.rglob("*") if path.is_file()], [saved])
        self.on(NAME)
        self.assertEqual(saved.read_text(encoding="utf-8"), "notes")

    def test_uninstall_undoes_it(self):
        self.on(NAME)
        self.uninstall()
        self.assertEqual(self.servers(self.claude_json), {})
        self.assertFalse(self.target.exists())

    def test_mistakes_in_a_definition_are_named(self):
        for part in ({"servers": ["nope"], "clients": ["codex"]}, {"servers": ["dataset-mcp"], "clients": []}):
            with self.assertRaisesRegex(AddonsError, "must be a list with some of"):
                addons.KINDS["mcp"].check(part, "parts[0]", frozenset())

    def test_every_package_is_pinned_with_its_hash(self):
        lines = (SHIPPED / "servers" / "requirements.txt").read_text(encoding="utf-8").splitlines()
        lock = (SHIPPED / "servers" / "lock.txt").read_text(encoding="utf-8")
        for line in lines:
            self.assertRegex(line, r"^[\w.-]+==[\d.]+")
            self.assertTrue(f"{line.split(' ')[0].replace('ruamel.yaml', 'ruamel-yaml')} " in lock, f"{line} is not in lock.txt")
        for entry in re.split(r"\n(?=\S)", lock.strip()):
            self.assertTrue("--hash=sha256:" in entry, f"no hash for {entry.splitlines()[0]}")


@unittest.skipUnless(HAS_PACKAGES, "needs the toolkit's packages")
class ServerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.servers = self.root / "servers"
        shutil.copytree(SHIPPED / "servers", self.servers)

    def ask(self, server, *calls):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run():
            settings = StdioServerParameters(command=sys.executable, args=[str(self.servers / server / "server.py")],
                                             env={**os.environ, "TIKTOKEN_CACHE_DIR": str(self.root / "no-words")})
            with open(os.devnull, "w", encoding="utf-8") as quiet:
                async with stdio_client(settings, errlog=quiet) as streams, ClientSession(*streams) as session:
                    await session.initialize()
                    return [(await session.call_tool(name, arguments)).content[0].text for name, arguments in calls]

        return asyncio.run(run())

    def project(self, count):
        folder = self.root / "project"
        (folder / ".hidden").mkdir(parents=True)
        for number in range(count):
            (folder / f"m{number}.py").write_text(f"import m{(number + 1) % count}\n", encoding="utf-8")
        (folder / ".hidden" / "a.py").write_text("import m0\n", encoding="utf-8")
        return str(folder)

    def test_every_server_starts_and_lists_its_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def count(path):
            with open(os.devnull, "w", encoding="utf-8") as quiet:
                async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(path)]), errlog=quiet) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        return len((await session.list_tools()).tools)

        found = {path.parent.name: asyncio.run(count(path)) for path in sorted(self.servers.glob("*/server.py"))}
        self.assertEqual(found, {"benchmark-mcp": 4, "context-optimizer-mcp": 4, "dataset-mcp": 1, "error-diagnostics-mcp": 9,
                                 "project-context-mcp": 2, "project-graph-mcp": 9, "project-knowledge-mcp": 11})

    def test_a_graph_of_more_than_a_thousand_files_is_whole(self):
        path = self.project(1100)
        _, graph, hidden = self.ask(
            "project-graph-mcp", ("scan_project", {"project_id": "p", "root_path": path}),
            ("get_project_graph", {"project_id": "p", "limit": 100000}),
            ("get_file_dependencies", {"project_id": "p", "file_path": ".hidden/a.py"}))
        graph = json.loads(graph)
        self.assertEqual((graph["returned_files"], graph["truncated"]), (1101, False))
        self.assertEqual(json.loads(hidden)["count"], 1)

    def test_a_project_is_synchronized_and_gives_context(self):
        path = self.project(10)
        done, context = map(json.loads, self.ask(
            "project-context-mcp", ("sync_project", {"project_id": "p", "name": "p", "root_path": path}),
            ("get_project_context", {"project_id": "p", "file_path": "m3.py"})))
        self.assertEqual((done["files_scanned"], done["relations_added"]), (11, 11))
        self.assertEqual(context["dependencies"][0]["file_path"], "m4.py")

    def test_secrets_in_errors_are_not_stored(self):
        text = "\n".join(["TypeError: x", "Authorization: Basic c2VjcmV0MQ==", "AWS_SECRET_ACCESS_KEY=secret2",
                          "postgres://me:secret3@host/db", 'token: "secret4"', "used ghp_secret5secret5"])
        _, stored = self.ask("error-diagnostics-mcp", ("record_error", {"project_id": "p", "source": "x", "error_text": text}),
                             ("get_error", {"error_id": 1}))
        raw = json.loads(stored)["raw_error"]
        self.assertNotRegex(raw, r"secret\d|c2VjcmV0MQ")
        self.assertIn("TypeError: x", raw)
        self.assertIn("host/db", raw)

    def test_cleaning_up_deletes_verified_fixes_last(self):
        server = load(self.servers / "error-diagnostics-mcp" / "server.py")
        server.CLEANUP_TARGET_MB = 1
        with contextlib.closing(server.get_connection()) as conn, conn:
            conn.executemany(
                "INSERT INTO errors (project_id, source, category, severity, fingerprint, summary, first_seen, last_seen, "
                "knowledge_status) VALUES ('p', 's', 'c', 'medium', ?, ?, '1', '1', ?)",
                [(str(number), "x" * 5000, "verified" if number < 100 else "pending") for number in range(400)])
        server.run_cleanup()
        with contextlib.closing(server.get_connection()) as conn:
            left = [tuple(row) for row in conn.execute("SELECT knowledge_status, COUNT(*) FROM errors GROUP BY 1")]
        self.assertIn(("verified", 100), left)

    def test_yaml_and_toml_settings_keep_their_comments(self):
        for client, name, text in (("codex", "config.toml", '# mine\nmodel = "x"\n'), ("hermes", "config.yaml", "# mine\nmodel: x\n")):
            path = self.root / name
            path.write_text(text, encoding="utf-8")
            arguments = [client, str(path), "python", str(self.servers), "dataset-mcp"]
            with contextlib.redirect_stdout(io.StringIO()):
                clients.main(["install", *arguments])
                self.assertIn("dataset-mcp", path.read_text(encoding="utf-8"))
                clients.main(["uninstall", *arguments])
            self.assertEqual(path.read_text(encoding="utf-8").strip(), text.strip())


if __name__ == "__main__":
    unittest.main()
