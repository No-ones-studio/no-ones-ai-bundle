"""What `notostack observe` reads: Claude Code transcripts, Hermes's database and the logs of handed-over tasks.

The lines and tables are shaped like those of Claude Code 2.1.358 and Hermes 1.1.1."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from notostack import activity
from notostack.activity import Agent, ClaudeReader, Feed, HermesReader, RunLog

START = 1_798_000_000.0


def stamp(seconds):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(START + seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def said(seconds, *blocks, stop="tool_use", number=1, output=5, **more):
    return {"type": "assistant", "timestamp": stamp(seconds), "requestId": f"r{number}", "cwd": "/w", "message": {
        "id": f"m{number}", "role": "assistant", "model": "claude-sonnet-5-6", "content": list(blocks), "stop_reason": stop,
        "usage": {"input_tokens": 10, "output_tokens": output, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 3},
    }, **more}


def heard(seconds, content, **more):
    return {"type": "user", "timestamp": stamp(seconds), "cwd": "/w", "message": {"role": "user", "content": content}, **more}


def text(words):
    return {"type": "text", "text": words}


def use(name, call="t1", **arguments):
    return {"type": "tool_use", "id": call, "name": name, "input": arguments}


def result(words, call="t1", **more):
    return {"type": "tool_result", "tool_use_id": call, "content": words, **more}


class FeedSandbox(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home, self.claude, self.hermes = (self.root / name for name in ("home", "claude", "hermes"))
        self.now = START + 60
        for name in ("SEARCH_SECONDS", "POLL_SECONDS"):
            patch = mock.patch.object(activity, name, 0)
            patch.start()
            self.addCleanup(patch.stop)
        self.feed = Feed(self.home, self.claude, self.hermes, lambda: self.now)
        self.number = 0

    def news(self):
        found = self.feed.since(self.number)
        self.number = found["number"]
        return {agent["id"]: agent for agent in found["agents"]}, [
            (e["type"], e["name"], e["text"]) for e in found["events"] if e["type"] not in ("handoff", "return")]

    def write(self, path, *records, end="\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(json.dumps(record, separators=(",", ":")) for record in records) + end)
        os.utime(path, (self.now, self.now))


class ClaudeTests(FeedSandbox):
    def setUp(self):
        super().setUp()
        self.main = self.claude / "projects" / "-w" / "s1.jsonl"

    def test_a_conversation_is_followed_as_it_is_written(self):
        self.write(self.main, {"type": "mode"}, heard(0, "fix the bug"))
        agents, events = self.news()
        self.assertEqual(events, [("prompt", "", "fix the bug")])
        agent = agents["claude-code:s1"]
        self.assertEqual((agent["title"], agent["folder"], agent["state"], agent["kind"]), ("fix the bug", "/w", "working", "session"))
        self.assertEqual(self.news(), ({}, []))
        self.write(self.main, said(1, text("I look.")), said(1, use("Read", file_path="/w/a.py")))
        agents, events = self.news()
        self.assertEqual(events, [("text", "", "I look."), ("tool", "Read", "/w/a.py")])
        self.assertEqual(agents["claude-code:s1"]["now"], "Read: /w/a.py")
        self.assertEqual(agents["claude-code:s1"]["tokens"], {"input": 10, "output": 5, "cache_read": 7, "cache_write": 3})
        self.write(self.main, heard(2, [result("no such file", is_error=True)]), said(3, text("Done."), stop="end_turn", number=2))
        agents, events = self.news()
        self.assertEqual(events, [("result", "Read", "no such file"), ("text", "", "Done.")])
        self.assertEqual((agents["claude-code:s1"]["state"], agents["claude-code:s1"]["tokens"]["output"]), ("idle", 10))

    def test_a_step_can_be_opened_in_full(self):
        long = "line\n" * 10_000
        self.write(self.main, heard(0, "fix\nthe bug"), said(1, use("Edit", file_path="/w/a.py", old_string="a\n", new_string=long)),
                   heard(2, [result("one\ntwo")]))
        prompt, call, answer = self.feed.since(0)["events"]
        self.assertNotIn("full", call)
        self.assertEqual((call["call"], answer["call"], prompt["call"]), ("t1", "t1", ""))
        self.assertEqual((self.feed.step(prompt["id"]), self.feed.step(answer["id"])), ("fix\nthe bug", "one\ntwo"))
        arguments = self.feed.step(call["id"])
        self.assertEqual((arguments["file_path"], arguments["old_string"]), ("/w/a.py", "a\n"))
        self.assertEqual(arguments["new_string"], long[:activity.MAX_FULL] + "…\n[30,000 more characters]")
        with self.assertRaises(LookupError):
            self.feed.step(999)

    def test_an_edit_comes_with_its_diff_and_counts(self):
        part = {"oldStart": 4, "oldLines": 2, "newStart": 4, "newLines": 3, "lines": [" a", "-b", "+c", "+--- d"]}
        self.write(self.main, said(1, use("Write", "t1", file_path="/w/n.py", content="x\ny\n"), use("Edit", "t2", file_path="/w/a.py")),
                   heard(2, [result("created", "t1")], toolUseResult={"type": "create", "content": "x\ny\n", "structuredPatch": []}),
                   heard(3, [result("updated", "t2")], toolUseResult={"structuredPatch": [part, "odd"]}),
                   heard(4, [result("plain", "t3")], toolUseResult="a text"))
        created, edited, plain = [event for event in self.feed.since(0)["events"] if event["type"] == "result"]
        self.assertEqual([(e["added"], e["removed"]) for e in (created, edited, plain)], [(2, 0), (2, 1), (0, 0)])
        self.assertEqual(self.feed.step(created["id"]), {"output": "created", "created": True})
        self.assertEqual(self.feed.step(edited["id"]), {"output": "updated", "diff": "@@ -4,2 +4,3 @@\n a\n-b\n+c\n+--- d"})
        self.assertEqual(self.feed.step(plain["id"]), "plain")
        self.assertEqual(edited["output"], 5)

    def test_a_line_that_is_half_written_waits_for_its_end(self):
        line = json.dumps(heard(0, "hé"), ensure_ascii=False).encode()
        self.main.parent.mkdir(parents=True)
        self.main.write_bytes(line[:-8])
        os.utime(self.main, (self.now, self.now))
        self.assertEqual(self.news(), ({}, []))
        with self.main.open("ab") as file:
            file.write(line[-8:] + b"\nnot json\n")
        self.assertEqual(self.news()[1], [("prompt", "", "hé")])

    def test_subagents_belong_to_the_agent_that_started_them(self):
        folder = self.main.with_suffix("") / "subagents"
        self.write(self.main, heard(0, "go"), said(1, use("Agent", "t1", description="look", prompt="x")))
        self.write(folder / "agent-a.jsonl", heard(2, "x", isSidechain=True), said(3, use("Agent", "t2", prompt="y")))
        self.write(folder / "agent-b.jsonl", heard(4, "y"), said(5, text("found"), stop="end_turn"))
        agents, _ = self.news()
        self.assertEqual(agents["claude-code:s1:agent-b"]["parent"], "claude-code:s1")
        for name, call, title in (("a", "t1", "look"), ("b", "t2", "deeper")):  # these files can come later
            (folder / f"agent-{name}.meta.json").write_text(json.dumps({"toolUseId": call, "description": title}), encoding="utf-8")
        agents, _ = self.news()
        first, second = agents["claude-code:s1:agent-a"], agents["claude-code:s1:agent-b"]
        self.assertEqual((first["parent"], first["title"], first["kind"], first["state"]), ("claude-code:s1", "look", "subagent", "working"))
        self.assertEqual([(e["type"], e["agent"][-7:], e["to"][-7:], e["text"]) for e in self.feed.since(0)["events"] if e["to"]], [
            ("handoff", "code:s1", "agent-a", "look"), ("handoff", "code:s1", "agent-b", "y"), ("return", "agent-b", "code:s1", "found")])
        self.assertEqual((second["parent"], second["title"], second["state"]), ("claude-code:s1:agent-a", "deeper", "done"))

    def test_a_subagent_that_hands_its_report_back_is_done(self):
        back = said(1, use("SubagentHandback", report="x"))
        for records in ((back,), (back, heard(2, [result("ok")]))):
            reader = ClaudeReader(Agent("a", "claude-code", "subagent"))
            for record in records:
                reader.take(record, START)
            self.assertEqual(reader.agent.state, "done")

    def test_a_subagent_ends_when_its_starter_hears_so(self):
        folder = self.main.with_suffix("") / "subagents"
        self.write(self.main, heard(0, "go"), *(said(1, use("Agent", call, prompt="x"), number=n) for n, call in enumerate(("t1", "t2", "t3"))),
                   heard(2, [result("started", "t2")], toolUseResult={"status": "async_launched"}),
                   heard(2, [result("started", "t3")], toolUseResult={"status": "async_launched"}))
        for call in ("t1", "t2", "t3"):
            self.write(folder / f"agent-{call}.jsonl", heard(3, "x"), said(4, use("Bash", "b", command="x")))
            (folder / f"agent-{call}.meta.json").write_text(json.dumps({"toolUseId": call}), encoding="utf-8")
        states = lambda: {name[-2:]: agent["state"] for name, agent in self.news()[0].items() if "agent-" in name}
        self.assertEqual(states(), {"t1": "working", "t2": "working", "t3": "working"})
        ended = "<task-notification>\n<task-id>a</task-id>\n<tool-use-id>{}</tool-use-id>\n<status>{}</status>\n</task-notification>"
        self.write(self.main, heard(5, [result("found", "t1")], toolUseResult={"status": "completed"}), heard(6, ended.format("t2", "killed")),
                   {"type": "queue-operation", "timestamp": stamp(6), "content": ended.format("t3", "failed")})
        self.assertEqual(states(), {"t1": "done", "t2": "stopped", "t3": "failed"})
        self.write(folder / "agent-t2.jsonl", heard(9, "go on"))
        self.assertEqual(states(), {"t2": "working"})

    def test_an_odd_line_does_not_stop_the_others(self):
        self.write(self.main, {"type": "assistant", "message": {"content": [], "usage": {"input_tokens": "x"}, "id": []}}, heard(1, "go"))
        self.assertEqual(self.news()[1], [("prompt", "", "go")])

    def test_who_waits_for_whom(self):
        self.write(self.main, heard(0, "go"), said(1, use("Agent", prompt="x")), said(1, text("Meanwhile."), stop="end_turn"))
        path = self.main.with_suffix("") / "subagents" / "agent-a.jsonl"
        self.write(path, heard(2, "x"))
        self.assertEqual(self.news()[0]["claude-code:s1"]["state"], "waiting")
        self.write(path, said(9, text("ok"), stop="end_turn"))
        self.now = START + 10
        self.assertNotIn("claude-code:s1", self.news()[0])  # it has not heard so yet
        self.now += activity.HEAR_SECONDS
        agents = {agent["id"]: agent for agent in self.feed.since(0)["agents"]}
        self.assertEqual((agents["claude-code:s1"]["state"], agents["claude-code:s1"]["ended"]), ("idle", None))
        self.assertEqual((agents["claude-code:s1:agent-a"]["state"], agents["claude-code:s1:agent-a"]["ended"]), ("done", START + 9))

    @unittest.skipIf(os.name == "nt", "the file has to do there")
    def test_a_conversation_whose_window_was_closed_is_over(self):
        process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        self.addCleanup(process.stdin.close)
        self.write(self.main, heard(0, "go"))
        self.write(self.main.with_suffix("") / "subagents" / "agent-a.jsonl", heard(0, "x"))
        self.write(self.main.with_name("s2.jsonl"), heard(0, "go"), said(1, text("ok"), stop="end_turn"))
        self.write(self.main.with_name("s3.jsonl"), heard(0, "go"))
        for name in ("s1", "s2"):
            self.write(self.claude / "sessions" / f"{name}.json", {"pid": process.pid, "sessionId": name, "status": "busy"})
        self.write(self.claude / "sessions" / "odd.json", [])
        states = lambda: {name[12:]: agent["state"] for name, agent in self.news()[0].items()}
        self.assertEqual(states(), {"s1": "working", "s1:agent-a": "working", "s2": "idle", "s3": "working"})
        self.now += activity.QUIET_SECONDS + 1
        self.assertEqual(states(), {"s1:agent-a": "quiet", "s3": "quiet"})
        process.kill()
        process.wait()
        self.assertEqual(states(), {"s1": "stopped", "s1:agent-a": "stopped", "s2": "done"})

    def test_the_plan_pays_unless_there_is_a_key(self):
        self.write(self.main, heard(0, "go"))
        self.assertEqual(self.news()[0]["claude-code:s1"]["source"]["kind"], "claude")
        self.write(self.main, {"type": "api-request-route", "provider": "customEndpoint", "credential": "key"})
        self.assertEqual(self.news()[0]["claude-code:s1"]["source"]["kind"], "other")

    def test_only_what_a_person_wrote_is_a_prompt(self):
        reader = ClaudeReader(Agent("x", "claude-code", "session"))
        for record in (heard(0, "skill text", isMeta=True), heard(0, "<task-notification>x"), heard(0, "summary", isCompactSummary=True)):
            self.assertEqual(reader.take(record, START), [])
        self.assertEqual(reader.agent.title, "")
        reader.take({"type": "ai-title", "aiTitle": "Named"}, START)
        reader.take(heard(1, "do it"), START)
        self.assertEqual((reader.agent.title, reader.agent.state), ("Named", "working"))
        reader.take({"type": "custom-title", "customTitle": "Mine"}, START)
        reader.take({"type": "ai-title", "aiTitle": "Other"}, START)
        reader.take(heard(2, [text("[Request interrupted by user]")]), START)
        self.assertEqual((reader.agent.title, reader.agent.state), ("Mine", "stopped"))

    def test_an_error_that_ends_the_turn_is_a_failure(self):
        reader = ClaudeReader(Agent("x", "claude-code", "session", model="m"))
        events = reader.take(said(1, text("limit reached"), stop="stop_sequence", isApiErrorMessage=True), START)
        self.assertEqual((events[0].ok, reader.agent.state, reader.agent.model), (False, "failed", "m"))

    def test_an_agent_that_went_quiet_is_not_working_and_later_disappears(self):
        self.write(self.main, heard(0, "go"))
        self.assertEqual(self.news()[0]["claude-code:s1"]["state"], "working")
        self.now += activity.QUIET_SECONDS + 1
        self.assertEqual(self.news()[0]["claude-code:s1"]["state"], "quiet")
        self.now += activity.RECENT_SECONDS
        self.assertEqual(self.feed.since(self.number)["gone"], ["claude-code:s1"])
        self.assertEqual(Feed(self.home, self.claude, self.hermes, lambda: self.now).since(0)["agents"], [])


class HermesTests(FeedSandbox):
    def setUp(self):
        super().setUp()
        self.hermes.mkdir()
        self.run_sql("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT, parent_session_id TEXT, started_at REAL, "
                     "ended_at REAL, end_reason TEXT, input_tokens INT, output_tokens INT, cache_read_tokens INT, "
                     "cache_write_tokens INT, billing_provider TEXT, cwd TEXT, title TEXT, hidden INT DEFAULT 0)")
        self.run_sql("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, "
                     "tool_calls TEXT, tool_name TEXT, tool_call_id TEXT, timestamp REAL, finish_reason TEXT, "
                     "active INT DEFAULT 1, _compressed_summary INT DEFAULT 0, message_uid TEXT)")

    def run_sql(self, statement, *values):
        with closing(sqlite3.connect(self.hermes / "state.db")) as database, database:
            database.execute(statement, values)

    def add(self, table, **row):
        self.run_sql(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", *row.values())

    def test_sessions_and_subagents(self):
        self.add("sessions", id="a", source="cli", model="m", started_at=START, input_tokens=20, output_tokens=5, cwd="/w")
        self.add("sessions", id="b", source="subagent", parent_session_id="a", started_at=START + 2)
        self.add("messages", session_id="a", role="user", content="go", timestamp=START)
        call = json.dumps([{"id": "c", "function": {"name": "delegate_task", "arguments": json.dumps({"goal": "look"})}}])
        self.add("messages", session_id="a", role="assistant", content="", tool_calls=call, finish_reason="tool_calls", timestamp=START + 1)
        self.add("messages", session_id="b", role="user", content="CONTEXT:\nx\n\nTASK:\nlook", timestamp=START + 2)
        agents, events = self.news()
        self.assertEqual(events, [("prompt", "", "go"), ("tool", "delegate_task", "look"), ("prompt", "", "look")])
        self.assertEqual((agents["hermes:a"]["state"], agents["hermes:a"]["tokens"]["input"], agents["hermes:a"]["model"]), ("waiting", 20, "m"))
        self.assertEqual((agents["hermes:b"]["parent"], agents["hermes:b"]["kind"], agents["hermes:b"]["title"]), ("hermes:a", "subagent", "look"))
        self.add("messages", session_id="b", role="tool", tool_name="read_file", content='{"error": "gone"}', timestamp=START + 3)
        self.add("messages", session_id="b", role="assistant", content="Nothing.", finish_reason="stop", timestamp=START + 4)
        self.run_sql("UPDATE sessions SET ended_at = ? WHERE id = 'b'", START + 5)
        self.assertEqual([self.feed.step(event["id"]) for event in self.feed.since(0)["events"] if not event["to"]][1:3],
                         [{"goal": "look"}, "CONTEXT:\nx\n\nTASK:\nlook"])
        failed = self.feed.since(self.number)["events"][0]
        self.assertEqual((failed["type"], failed["ok"]), ("result", False))
        self.assertEqual(self.news()[0]["hermes:b"]["state"], "done")
        self.assertEqual(self.news(), ({}, []))

    def test_an_edit_by_hermes_has_counts(self):
        self.add("sessions", id="a", source="cli", started_at=START)
        calls = [("c1", "write_file", {"path": "n.py", "content": "x\ny\n"}), ("c2", "patch", {"patch": "*** Begin Patch\n*** Update File: a.py\n-b"})]
        self.add("messages", session_id="a", role="assistant", timestamp=START, tool_calls=json.dumps(
            [{"id": call, "function": {"name": name, "arguments": json.dumps(given)}} for call, name, given in calls]))
        diff = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-b\n+c\n"
        for call, name, answer in (("c1", "write_file", {"bytes_written": 4}), ("c2", "patch", {"success": True, "diff": diff})):
            self.add("messages", session_id="a", role="tool", tool_name=name, tool_call_id=call, content=json.dumps(answer), timestamp=START + 1)
        events = self.feed.since(0)["events"]
        self.assertEqual([event["text"] for event in events[:2]], ["n.py", "a.py"])
        self.assertEqual([(event["added"], event["removed"]) for event in events[2:]], [(2, 0), (1, 1)])
        self.assertEqual(self.feed.step(events[3]["id"])["diff"], diff)

    def test_a_tool_that_hermes_does_not_have_is_a_failure(self):
        self.add("sessions", id="a", source="cli", started_at=START)
        for words in ("Tool 'terminal' does not exist in this session. Available tools: x", "Tool 'x' ran"):
            self.add("messages", session_id="a", role="tool", tool_name="t", content=words, timestamp=START + len(words))
        self.assertEqual([event["ok"] for event in self.feed.since(0)["events"]], [True, False])

    def test_who_pays(self):
        self.home.mkdir()
        local = {"id": "loc", "tier": "local", "provider": "litellm", "upstream": "l", "context_tokens": 65536,
                 "limits": {"requests_per_window": 5, "window_seconds": 3600}}
        free = {"id": "fre", "tier": "free", "provider": "litellm", "upstream": "zai/x", "secret": "zai"}
        (self.home / "models.json").write_text(json.dumps([local, free, {"id": "sonnet", "tier": "sonnet", "provider": "anthropic"}]))
        for number, (provider, model) in enumerate([
                ("notostack", "loc"), ("notostack", "fre"), ("notostack", "notostack-free"), ("notostack", "notostack-auto"), ("nous", "fre"), (None, "loc"),
                ("notostack", "notostack-helper:loc"), ("notostack", "notostack-helper:gone"), ("notostack", "notostack-auto:loc")]):
            self.add("sessions", id=str(number), source="cli", started_at=START, billing_provider=provider, model=model)
            self.add("messages", session_id=str(number), role="user", content="x", timestamp=START)
        agents, _ = self.news()
        self.assertEqual([agents[f"hermes:{n}"]["source"]["kind"] for n in range(9)],
                         ["local", "free", "free", "mixed", "other", "local", "local", "mixed", "local"])
        self.assertEqual(agents["hermes:1"]["source"], {"kind": "free", "provider": "zai", "model": "fre"})

    def test_a_shortened_conversation_is_not_told_twice(self):
        self.add("sessions", id="a", source="cli", started_at=START)
        for words, more in (("go", {}), ("go", {}), ("sum", {"_compressed_summary": 1}), ("old", {"active": 0})):
            self.add("messages", session_id="a", role="user", content=words, timestamp=START, message_uid="u-" + words, **more)
        self.assertEqual(self.news()[1], [("prompt", "", "go")])

    def test_hidden_and_old_sessions_stay_out(self):
        self.add("sessions", id="h", source="cli", started_at=START, hidden=1)
        self.add("messages", session_id="h", role="user", content="x", timestamp=START)
        self.add("sessions", id="o", source="cli", started_at=1.0)
        self.add("messages", session_id="o", role="user", content="x", timestamp=1.0)
        self.assertEqual(self.news(), ({}, []))

    def test_other_databases_give_nothing(self):
        self.assertEqual(HermesReader(self.root / "none.db", 0).poll(), [])
        for name, content in (("empty.db", b""), ("text.db", b"not a database, but long enough to be read as one" * 30)):
            (self.root / name).write_bytes(content)
            self.assertEqual(HermesReader(self.root / name, 0).poll(), [])

    def test_a_hermes_with_fewer_columns(self):
        for column in ("hidden", "cache_read_tokens"):
            self.run_sql(f"ALTER TABLE sessions DROP COLUMN {column}") if sqlite3.sqlite_version_info >= (3, 35) else self.skipTest("old SQLite")
        self.run_sql("ALTER TABLE messages DROP COLUMN message_uid")
        self.add("sessions", id="a", source="cli", started_at=START)
        self.add("messages", session_id="a", role="user", content="go", timestamp=START)
        self.assertEqual(self.news()[1], [("prompt", "", "go")])

    def test_the_subagents_of_a_handed_over_task_are_shown(self):
        self.feed._hermes = self.root / "elsewhere"
        self.add("sessions", id="a", source="cli", model="notostack-auto:x", started_at=START, input_tokens=20)
        self.add("sessions", id="b", source="subagent", parent_session_id="a", started_at=START + 2, input_tokens=5)
        self.add("messages", session_id="a", role="assistant", content="Two parts.", finish_reason="tool_calls", timestamp=START + 1)
        self.add("messages", session_id="b", role="user", content="look", timestamp=START + 2)
        self.add("messages", session_id="b", role="assistant", content="Nothing.", finish_reason="stop", timestamp=START + 3)
        log = RunLog(self.home, "1-a", Agent("handover:1-a", "hermes", "handover", "hermes:s"), lambda: self.now)
        log.agent.tokens["input"] = 100
        poll = log.hermes_poll(self.hermes / "state.db")
        poll(), poll()
        log.end(False, "stopped")
        agents, events = self.news()
        self.assertEqual({name: (a["parent"], a["kind"], a["state"], a["tokens"]["input"]) for name, a in agents.items()}, {
            "handover:1-a": ("hermes:s", "handover", "failed", 120), "handover:1-a/b": ("handover:1-a", "subagent", "done", 5)})
        self.assertEqual(events, [("text", "", "Two parts."), ("prompt", "", "look"), ("text", "", "Nothing."), ("end", "", "stopped")])


class RunTests(FeedSandbox):
    def log(self, tool="claude-code"):
        return RunLog(self.home, "1-a", Agent("handover:1-a", tool, "handover", "hermes:s"), lambda: self.now)

    def test_a_handed_over_task_is_followed(self):
        log = self.log()
        log.note("prompt", "do it")
        self.assertEqual(self.news()[1], [("prompt", "", "do it")])
        take = log.claude_line()
        for record in ({"type": "system"}, heard(1, "do it and report"), said(2, use("Read", path="a"), stop=None, output=1),
                       {"type": "result", "usage": {"input_tokens": 20, "output_tokens": 9}}):
            take(json.dumps(record) + "\n")
        take("no json\n")
        log.end(True, "All fine")
        agents, events = self.news()
        self.assertEqual(events, [("tool", "Read", "a"), ("end", "", "All fine")])
        self.assertEqual([self.feed.step(event["id"]) for event in self.feed.since(0)["events"] if event["type"] == "tool"], [{"path": "a"}])
        agent = agents["handover:1-a"]
        self.assertEqual((agent["state"], agent["parent"], agent["title"], agent["tokens"]["output"]), ("done", "hermes:s", "do it", 9))

    def test_a_folder_that_cannot_be_written_does_not_stop_the_task(self):
        self.home.mkdir()
        (self.home / "runs").write_bytes(b"")
        self.log().end(False, "x")

    def test_a_killed_task_is_shown_as_stopped(self):
        code = ("import os, signal, sys; from pathlib import Path; from notostack.activity import *; "
                "log = RunLog(Path(sys.argv[1]), '1-k', Agent('handover:1-k', 'hermes', 'handover', started=1.0), lambda: float(sys.argv[2])); "
                "log.note('prompt', 'x'); print('ready', flush=True); sys.stdin.read()")
        source = str(Path(activity.__file__).parents[1])
        process = subprocess.Popen([sys.executable, "-c", code, str(self.home), str(self.now)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   env={**os.environ, "PYTHONPATH": source})
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        process.stdout.readline()
        path = self.home / "runs" / "1-k.jsonl"
        self.assertEqual((self.news()[0]["handover:1-k"]["state"], activity.is_running(path)), ("working", True))
        self.now += activity.QUIET_SECONDS + 1
        self.assertEqual(self.news()[0], {})
        process.kill()
        process.wait()
        end = time.monotonic() + 10
        while activity.is_running(path) and time.monotonic() < end:  # Windows frees the lock of a killed process a moment later
            time.sleep(0.05)
        agent = self.news()[0]["handover:1-k"]
        self.assertEqual((agent["state"], agent["ended"], activity.is_running(path)), ("stopped", self.now, False))
        self.assertEqual([event["type"] for event in self.feed.since(0)["events"]], ["prompt"])

    def test_a_task_that_was_stopped_is_not_a_failure(self):
        log = self.log()
        log.note("prompt", "x")
        log.end(False, activity.STOPPED_NOTE)
        self.assertEqual(self.news()[0]["handover:1-a"]["state"], "stopped")

    def test_a_log_without_a_lock_goes_by_its_last_sign(self):
        self.write(self.home / "runs" / "2.jsonl", {"agent": {"id": "h", "tool": "x", "kind": "handover", "updated": START}})
        self.assertEqual(self.news()[0]["h"]["state"], "working")

    def test_half_an_emoji_does_not_stop_the_task(self):
        log = self.log()
        log.note("text", "a\ud83d")
        self.assertEqual(self.news()[1], [("text", "", "a\ud83d")])

    def test_old_logs_are_removed_and_new_ones_are_private(self):
        self.write(self.home / "runs" / "0-old.jsonl", {})
        self.now += activity.RUN_KEEP_SECONDS + 1
        log = self.log()
        log.note("prompt", "x")
        log.end(True)
        self.assertEqual([path.name for path in (self.home / "runs").iterdir()], ["1-a.jsonl"])
        if os.name != "nt":
            self.assertEqual((self.home / "runs" / "1-a.jsonl").stat().st_mode & 0o777, 0o600)

    def test_a_log_from_another_version_is_read_as_far_as_possible(self):
        self.write(self.home / "runs" / "2.jsonl", {"agent": {"id": "h", "tool": "x", "kind": "handover", "updated": START, "new": 1}},
                   {"event": {"unknown": 1}}, {"agent": None}, [], {"event": {"time": START, "agent": "h", "type": "text"}})
        agents, events = self.news()
        self.assertEqual((list(agents), events), (["h"], [("text", "", "")]))


if __name__ == "__main__":
    unittest.main()
