// A made-up run in the format of docs/OBSERVER.md, for showing the app without any agent at work.

const PLAN = { kind: "claude", provider: "anthropic", model: "claude-opus" };
const GLM = { kind: "free", provider: "zai", model: "glm-4.7-flash" };
const NEMOTRON = { kind: "free", provider: "nvidia", model: "nemotron-3-super" };
const QWEN = { kind: "local", provider: "local", model: "qwen3-coder" };

// Seconds from the start: when each one works, how many tokens a second it uses, and what it does.
const RUN = [
  { id: "claude", tool: "claude-code", kind: "session", source: PLAN, title: "Add a spend limit to the gateway", works: [[0, 96], [248, 380]], rate: 112,
    steps: [[0, "prompt", "", "Add a spend limit to the gateway"], [14, "tool", "Agent", "Find every caller of the router"], [62, "text", "", "The limit belongs in gateway.py, in front of the router."],
      [76, "tool", "Bash", "notostack delegate --to hermes --write"], [248, "result", "Bash", "patch saved, 4 files changed"], [262, "tool", "Agent", "Check the finished diff"],
      [356, "tool", "Bash", "git apply limit.patch"], [378, "text", "", "The spend limit is in, and all tests pass."]] },
  { id: "scout", parent: "claude", tool: "claude-code", kind: "subagent", source: PLAN, title: "Find router callers", works: [[22, 110]], rate: 62,
    steps: [[22, "prompt", "", "Find every caller of the router"], [30, "tool", "Grep", "route("], [58, "tool", "Read", "src/gateway.py"], [106, "text", "", "9 callers in 4 files."]] },
  { id: "hermes", parent: "claude", tool: "hermes", kind: "handover", source: GLM, title: "Build the change in its own copy", works: [[80, 252]], rate: 138,
    steps: [[80, "prompt", "", "Build the change in its own copy", true,
      "Build the change in its own copy.\n\nThe gateway must stop a request when its model has spent its limit. The check belongs in src/gateway.py, in front of the router. Add tests and a line in the README. Run all tests before you report."], [94, "tool", "delegate_task", "three tasks: code, tests, docs", true, { tasks: [{ goal: "Write the limit check" }, { goal: "Write the tests" }, { goal: "Update the docs" }] }], [208, "text", "", "All three are back. I put their work together."],
      [226, "tool", "terminal", "python -m unittest", true, { command: "python -m unittest" }],
      [244, "result", "terminal", "OK, 214 tests", true, "......................................................................\nRan 214 tests in 11.8s\n\nOK"], [250, "text", "", "Done: 4 files changed, all tests pass."]] },
  { id: "builder", parent: "hermes", tool: "hermes", kind: "subagent", source: QWEN, title: "Write the limit check", works: [[104, 210]], rate: 188,
    steps: [[104, "prompt", "", "Write the limit check"], [126, "tool", "patch", "src/gateway.py", true, { path: "src/gateway.py",
      old_string: "def answer(request):\n    model = route(request)\n    return send(model, request)",
      new_string: "def answer(request):\n    model = route(request)\n    if quota.is_spent(model):\n        raise LimitReached(model)\n    return send(model, request)" }], [128, "result", "patch", "1 change applied", true, { diff: "@@ -41,3 +41,5 @@\n def answer(request):\n     model = route(request)\n+    if quota.is_spent(model):\n+        raise LimitReached(model)\n     return send(model, request)" }], [168, "tool", "patch", "src/quota.py", true, { path: "src/quota.py",
      old_string: "def spent(model):\n    return ledger.total(model)",
      new_string: "def spent(model):\n    return ledger.total(model)\n\n\ndef is_spent(model):\n    return spent(model) > limits.get(model, inf)" }], [170, "result", "patch", "1 change applied", true, { diff: "@@ -18,2 +18,6 @@\n def spent(model):\n     return ledger.total(model)\n+\n+\n+def is_spent(model):\n+    return spent(model) > limits.get(model, inf)" }], [206, "text", "", "2 files changed."]] },
  { id: "tester", parent: "hermes", tool: "hermes", kind: "subagent", source: NEMOTRON, title: "Write the tests", works: [[120, 224]], rate: 150,
    steps: [[120, "prompt", "", "Write the tests"], [144, "tool", "write_file", "tests/test_limit.py", true, { path: "tests/test_limit.py",
      content: "class LimitTests(TestCase):\n    def test_a_spent_model_is_refused(self):\n        self.spend(\"glm\", 5)\n        with self.assertRaises(LimitReached):\n            answer(self.request(\"glm\"))" }],
      [145, "result", "write_file", "written", true, { created: true, lines: 5 }], [178, "tool", "terminal", "python -m unittest tests.test_limit"], [186, "result", "terminal", "2 tests failed", false], [212, "tool", "terminal", "python -m unittest tests.test_limit"], [218, "result", "terminal", "all tests pass"]] },
  { id: "writer", parent: "hermes", tool: "hermes", kind: "subagent", source: GLM, title: "Update the docs", works: [[136, 194]], rate: 88,
    steps: [[136, "prompt", "", "Update the docs"], [160, "tool", "patch", "README.md"], [190, "text", "", "README.md is up to date."]] },
  { id: "reviewer", parent: "claude", tool: "claude-code", kind: "subagent", source: PLAN, title: "Review the diff", works: [[264, 352]], rate: 75,
    steps: [[264, "prompt", "", "Check the finished diff"], [304, "text", "", "The limit is checked one request too late."], [330, "tool", "Edit", "src/quota.py", true, { file_path: "src/quota.py", old_string: "    return spent(model) > limits.get(model, inf)", new_string: "    return spent(model) >= limits.get(model, inf)" }], [331, "result", "Edit", "1 change applied", true, { diff: "@@ -22,2 +22,2 @@\n def is_spent(model):\n-    return spent(model) > limits.get(model, inf)\n+    return spent(model) >= limits.get(model, inf)" }], [350, "text", "", "Fixed. The rest is fine."]] },
];

const changed = ({ diff, lines }) => ({ added: lines ?? diff?.match(/^\+/gm)?.length ?? 0, removed: diff?.match(/^-/gm)?.length ?? 0 });

export const DEMO_SECONDS = 384;

/** The run as { agents, events }, beginning at `start` (seconds since 1970). */
export function demoRun(start) {
  const agents = new Map(), events = [];
  for (const { steps, works, rate, ...about } of RUN) {
    const used = (at) => Math.round(works.reduce((sum, [from, to]) => sum + rate * Math.max(0, Math.min(at, to) - from), 0));
    const written = (tokens) => Math.round(tokens * (about.source.kind === "claude" ? .15 : .3)); // Claude reads a long conversation again and again
    const end = works.at(-1)[1], total = used(end);
    agents.set(about.id, {
      parent: null, folder: "/home/you/gateway", model: about.source.model, state: about.parent ? "done" : "idle", now: steps.at(-1)[3], ...about,
      started: start + works[0][0], updated: start + end, ended: about.parent ? start + end : null,
      tokens: { input: total - written(total), output: written(total), cache_read: 0, cache_write: 0 },
    });
    const calls = {}; // tool -> its latest call, which the next result of that tool answers
    for (const [at, type, name, text, ok = true, full = text] of steps) {
      if (type === "tool") calls[name] = `${about.id} ${at}`;
      const call = ["tool", "result"].includes(type) ? calls[name] ?? "" : "";
      events.push({ time: start + at, agent: about.id, type, name, text, ok, to: null, tokens: used(at), output: written(used(at)), call, full, ...changed(full) });
    }
    if (about.parent) {
      events.push({ time: start + works[0][0] - 2, agent: about.parent, type: "handoff", name: "", text: about.title, ok: true, to: about.id, tokens: 0 });
      events.push({ time: start + end, agent: about.id, type: "return", name: "", text: steps.at(-1)[3], ok: true, to: about.parent, tokens: total, output: written(total) });
    }
  }
  return { agents, events: events.sort((a, b) => a.time - b.time) };
}
