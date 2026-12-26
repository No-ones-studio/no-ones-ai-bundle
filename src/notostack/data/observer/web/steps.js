// What an agent did, step by step, and the files it changed. A step opens to all of it: an edit as a diff, a command with its
// output, a message in full.

import { allNew, compare, counts, linesNode, parseDiff, plainLines } from "./diff.js";
import { el } from "./dom.js";
import { api } from "./server.js";

const EDIT = "Edit", WRITE = "Write", RUN = "Run", READ = "Read", SEARCH = "Search", START = "Hand over";
const VERBS = {
  write: WRITE, write_file: WRITE, edit: EDIT, multiedit: EDIT, notebookedit: EDIT, patch: EDIT, bash: RUN, terminal: RUN, powershell: RUN,
  read: READ, read_file: READ, grep: SEARCH, glob: SEARCH, search_files: SEARCH, agent: START, task: START, delegate_task: START,
};
const TITLES = { prompt: "Task", text: "Message", result: "Result", end: "Report" };
const OLD = ["old_string", "old_text", "old_str"], NEW = ["new_string", "new_text", "new_str"];
const verbOf = (event) => event.type === "tool" ? VERBS[event.name.toLowerCase()] ?? event.name : TITLES[event.type] ?? event.type;
const isChange = (event) => event.type === "tool" && [EDIT, WRITE].includes(verbOf(event));
const hasPath = (event) => isChange(event) || (event.type === "tool" && verbOf(event) === READ);

/** Text as one line without the marks of Markdown. */
export const bare = (text) => text.replace(/!?\[([^\]]*)\]\([^)\s]*\)?/g, "$1").replace(/(\*\*|__|`)/g, "").replace(/^#+\s+/, "");

/** A path from the agent's folder on; outside of it, its end. */
export function shortPath(path, folder) {
  const [one, base] = [path, folder ?? ""].map((text) => text.replaceAll("\\", "/"));
  if (base && one.startsWith(`${base.replace(/\/$/, "")}/`)) return one.slice(base.replace(/\/$/, "").length + 1);
  const parts = one.split("/");
  return one.includes(", ") || parts.length <= 4 ? one : `…/${parts.slice(-3).join("/")}`;
}

/** The events up to place `last` as steps, oldest first. A call and its result are one step. */
export function stepsOf(events, last) {
  const found = [], calls = new Map();
  for (const event of events.slice(0, last + 1)) {
    if (event.type === "return") continue;
    if (event.type === "end" && event.ok && found.at(-1)?.event.text === event.text) continue; // the report is the last message
    const step = event.type === "result" && calls.get(event.call);
    if (step && !step.result) { step.result = event; continue; }
    found.push({ event, result: null });
    if (event.type === "tool" && event.call) calls.set(event.call, found.at(-1));
  }
  return found;
}

/** The files that the steps changed, in the order of their first change. */
export function changesOf(steps) {
  const files = new Map();
  for (const step of steps) {
    if (!isChange(step.event) || !step.result?.ok) continue;
    const file = files.get(step.event.text) ?? { path: step.event.text, steps: [], added: 0, removed: 0 };
    file.steps.push(step);
    file.added += step.result.added ?? 0;
    file.removed += step.result.removed ?? 0;
    files.set(file.path, file);
  }
  return [...files.values()];
}

const loaded = new WeakMap(); // event -> the promise of all of it

function whole(event) {
  if (!loaded.has(event)) {
    const asked = event.full !== undefined ? Promise.resolve(event.full) : api("GET", `/api/step/${event.id}`).then((answer) => answer.full);
    loaded.set(event, asked);
    asked.catch(() => loaded.delete(event)); // the next opening tries again
  }
  return loaded.get(event);
}

/** A message: paragraphs, with bold words, `code` and blocks of code. */
function rich(text) {
  const inline = (words) => words.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((part) =>
    /^`.+`$/.test(part) ? el("code", {}, part.slice(1, -1)) : /^\*\*.+\*\*$/.test(part) ? el("b", {}, part.slice(2, -2)) : part.replace(/\[([^\]\n]*)\]\([^)\s]*\)/g, "$1"));
  return el("div", { className: "rich", dir: "auto" }, ...text.trim().split(/^```.*$/m).flatMap((part, i) =>
    i % 2 ? [linesNode(plainLines(part.replace(/^\n/, "")))] : part.trim() ? [el("p", {}, ...inline(part.trim()))] : []));
}

const note = (text) => el("p", { className: "none" }, text);
const failure = (text) => el("p", { className: "failure", dir: "auto" }, text);
const output = (text, options) => text.trim() ? linesNode(plainLines(text), options) : note("No output");
const frame = (...body) => el("div", { className: "frame" }, ...body);

/** A result in parts, whatever the tool answered with. */
function partsOf(full) {
  let data = full;
  if (typeof full === "string" && full[0] === "{") try { data = JSON.parse(full); } catch { /* it only looked like JSON, or it was cut */ }
  if (!data || typeof data !== "object") return { text: String(data ?? "") };
  const matches = Array.isArray(data.matches) ? data.matches.map((one) => `${one.path}:${one.line ?? one.line_number ?? ""}: ${one.content ?? ""}`).join("\n") : data.matches_text ?? undefined;
  const files = Array.isArray(data.files) ? data.files.join("\n") : undefined;
  const text = data.output ?? data.content ?? matches ?? files ?? data.result ?? data.summary;
  return { text: typeof text === "string" ? text : "", diff: data.diff, isNew: data.created === true, error: data.error, exit: data.exit_code, data: typeof text === "string" ? null : data };
}

/** Names with their values: what is left for tools that the page does not know. */
function values(data) {
  return Object.entries(data).filter(([, value]) => value !== null && value !== "" && value !== false).map(([name, value]) => {
    const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    return text.length > 80 || text.includes("\n") ? el("div", { className: "long" }, el("span", {}, name), output(text, { first: 12 }))
      : el("p", { className: "value" }, el("span", {}, name), el("code", { dir: "auto" }, text));
  });
}

function editLines(given, parts) {
  if (parts?.diff) return parseDiff(parts.diff);
  if (typeof given.content === "string") return allNew(given.content);
  const edits = Array.isArray(given.edits) ? given.edits : [given];
  const found = edits.flatMap((edit) => {
    const [before, after] = [OLD, NEW].map((names) => names.map((name) => edit[name]).find((text) => typeof text === "string"));
    return before === undefined || after === undefined ? [] : [{ sign: "@", text: "@@" }, ...compare(before, after)];
  });
  if (found.length) return edits.length > 1 ? found : found.slice(1);
  return typeof given.patch === "string" ? parseDiff(given.patch.replace(/^\*\*\* (Begin|End) Patch\n?/gm, "")) : [];
}

async function changeNode({ event, result }) {
  const given = await whole(event), parts = result && partsOf(await whole(result)), isBad = result && !result.ok;
  const lines = editLines(given && typeof given === "object" ? given : {}, parts);
  return frame(...(isBad ? [failure(parts.error || parts.text || result.text)] : []), ...(lines.length ? [linesNode(lines)] : [note("The log has no lines of this change.")]));
}

async function stepBody(step) {
  const { event, result } = step;
  if (event.type === "result") return [resultNode(partsOf(await whole(event)), event)];
  if (event.type !== "tool") return [rich(String(await whole(event)))];
  if (isChange(event)) return [await changeNode(step)];
  const full = await whole(event), given = full && typeof full === "object" ? full : { input: full }, parts = result && partsOf(await whole(result));
  const verb = verbOf(event), waiting = note("No result so far");
  if (verb === RUN && typeof given.command === "string") {
    const isBad = result && !result.ok, tag = isBad ? [el("small", { className: "bad" }, parts.exit ? `exit code ${parts.exit}` : "failed")] : [];
    return [frame(el("header", { className: "command" }, el("code", { dir: "ltr" }, given.command), ...tag),
      ...(parts ? [parts.error && !parts.text ? failure(String(parts.error)) : output(parts.text, { first: 25, keepsEnd: true })] : [waiting]))];
  }
  if (verb === READ && event.text) return [frame(parts ? resultNode(parts, result, { first: 15 }) : waiting)];
  if (verb === START) {
    const task = given.prompt ?? given.goal ?? "", rest = Array.isArray(given.tasks) ? given.tasks.map((one) => `• ${one.goal ?? JSON.stringify(one)}`).join("\n") : given.context ?? "";
    return [rich([task, rest].filter((text) => typeof text === "string" && text).join("\n\n")), ...(parts ? [el("h3", {}, "Answer"), resultNode(parts, result)] : [waiting])];
  }
  if (verb === SEARCH) return [...values(given).slice(Object.keys(given).length > 1 ? 0 : 1), frame(parts ? resultNode(parts, result, { first: 20 }) : waiting)];
  return [...values(given), ...(parts ? [el("h3", { className: result.ok ? "" : "bad" }, result.ok ? "Result" : "Failed"), resultNode(parts, result, { first: 20 })] : [waiting])];
}

function resultNode(parts, event, options) {
  if (!event.ok) return failure(String(parts.error || parts.text || event.text || "Failed"));
  if (parts.text || !parts.data) return output(parts.text, options);
  return el("div", { className: "plain" }, ...values(parts.data));
}

/** Fill `box` with what `make` promises, or with the reason why that is not there. */
async function fillWith(box, make, isStill) {
  let nodes;
  try { nodes = await make(); } catch (error) { nodes = [note(error.message)]; }
  if (isStill()) box.replaceChildren(...nodes);
}

/** A row that opens. `make` gives what it holds. */
function opening(button, make, onOpen = () => {}) {
  const box = el("div", { className: "whole" }), node = el("li", {}, button);
  let turn = 0;
  button.ariaExpanded = "false";
  node.setOpen = (isOpen) => {
    button.ariaExpanded = String(isOpen);
    if (!isOpen) { box.remove(); return; }
    const mine = ++turn;
    node.append(box);
    fillWith(box, make, () => mine === turn);
  };
  node.isOpen = () => button.ariaExpanded === "true";
  button.addEventListener("click", () => { node.setOpen(!node.isOpen()); if (node.isOpen()) onOpen(node); });
  return node;
}

const nodes = new WeakMap(); // the event that began the step -> its node

/** The node of a step. It stays the same one, so an open step stays open while the agent goes on. */
export function stepNode(step, folder, time, onOpen) {
  const { event, result } = step;
  let node = nodes.get(event);
  if (!node) {
    const about = hasPath(event) ? shortPath(event.text, folder) : bare(event.text);
    const tail = el("span", { className: "tail" });
    const button = el("button", { type: "button", title: hasPath(event) ? event.text : "" }, el("time", {}, time(event.time)), el("b", {}, verbOf(event)), el("span", { className: "about", dir: "auto" }, about), tail);
    node = opening(button, () => stepBody(node.step), onOpen);
    node.tail = tail;
    node.classList.add(event.type);
    nodes.set(event, node);
  }
  const isNew = node.step?.result !== result;
  node.step = step;
  if (isNew) {
    const isBad = !event.ok || result?.ok === false;
    node.tail.replaceChildren(...(isBad ? [el("span", { className: "bad" }, "failed")] : counts(result?.added, result?.removed)));
    if (node.isOpen()) node.setOpen(true);
  }
  return node;
}

const files = new WeakMap(); // the first change of a file -> its node

export function fileNode(file, folder, time) {
  const key = file.steps[0].event;
  let node = files.get(key);
  if (!node) {
    const tail = el("span", { className: "tail" }), many = el("small");
    const button = el("button", { type: "button", title: file.path }, el("span", { className: "about", dir: "auto" }, shortPath(file.path, folder)), many, tail);
    node = opening(button, async () => (await Promise.all(node.file.steps.map(async (step) =>
      [...(node.file.steps.length > 1 ? [el("h3", {}, time(step.event.time))] : []), await changeNode(step)]))).flat());
    Object.assign(node, { tail, many });
    files.set(key, node);
  }
  if (node.file?.steps.length !== file.steps.length) {
    node.file = file;
    node.many.textContent = file.steps.length > 1 ? `${file.steps.length} edits` : "";
    node.tail.replaceChildren(...counts(file.added, file.removed));
    if (node.isOpen()) node.setOpen(true);
  }
  return node;
}
