// What an agent did, step by step. Each step opens to all of it: the message, or the call with its edit and its result.

import { el } from "./dom.js";
import { api } from "./server.js";

const TITLES = { prompt: "Task", text: "Message", result: "Result", end: "Report" };
const OLD = ["old_string", "old_text", "old_str"], NEW = ["new_string", "new_text", "new_str"];
const CONTEXT = 3; // unchanged lines around an edit

/** The events up to place `last` as steps, oldest first. A call and its result are one step. */
export function stepsOf(events, last) {
  const found = [], calls = new Map();
  for (const event of events.slice(0, last + 1)) {
    if (event.type === "return") continue;
    const step = event.type === "result" && calls.get(event.call);
    if (step && !step.result) { step.result = event; continue; }
    found.push({ event, result: null });
    if (event.type === "tool" && event.call) calls.set(event.call, found.at(-1));
  }
  return found;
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

const code = (text, className = "") => el("pre", { className, tabIndex: 0, dir: "auto" }, text);
const changes = (lines) => el("pre", { className: "diff", tabIndex: 0 }, ...lines.map((line) =>
  el("span", { className: line[0] === "+" ? "plus" : line[0] === "-" ? "minus" : "" }, `${line}\n`)));

function difference(before, after) {
  const [one, two] = [before, after].map((text) => text.split("\n"));
  let start = 0, end = 0;
  while (start < Math.min(one.length, two.length) && one[start] === two[start]) start++;
  while (end < Math.min(one.length, two.length) - start && one.at(-1 - end) === two.at(-1 - end)) end++;
  const same = (lines) => lines.map((line) => `  ${line}`);
  return changes([...same(one.slice(Math.max(0, start - CONTEXT), start)), ...one.slice(start, one.length - end).map((line) => `- ${line}`),
    ...two.slice(start, two.length - end).map((line) => `+ ${line}`), ...same(one.slice(one.length - end).slice(0, CONTEXT))]);
}

/** Names with their values: short ones in a line, long ones in a box, an edit as removed and added lines. */
function values(data) {
  const nodes = [], names = Object.keys(data), before = names.find((name) => OLD.includes(name)), after = names.find((name) => NEW.includes(name));
  const isEdit = typeof data[before] === "string" && typeof data[after] === "string";
  for (const [name, value] of Object.entries(data)) {
    if (value === null || value === "" || (isEdit && name === after)) continue;
    if (isEdit && name === before) nodes.push(difference(data[before], data[after]));
    else if (Array.isArray(value) && value.length && value.every((part) => part && typeof part === "object")) nodes.push(el("h4", {}, name), ...value.flatMap(values));
    else {
      const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
      if (["patch", "diff"].includes(name) && text.includes("\n")) nodes.push(changes(text.split("\n")));
      else if (name === "command" || name === "code" || name === "content") nodes.push(code(text));
      else if (text.length > 80 || text.includes("\n")) nodes.push(el("h4", {}, name), code(text));
      else nodes.push(el("p", { className: "value" }, el("span", {}, name), el("code", { dir: "auto" }, text)));
    }
  }
  return nodes;
}

/** Hermes's tools answer with JSON around the text. */
function answer(text) {
  if (text[0] === "{") try {
    const data = JSON.parse(text);
    return values(Object.fromEntries(Object.entries(data).filter(([, value]) => value !== false)));
  } catch { /* it only looked like JSON, or it was cut */ }
  return [text.trim() ? code(text) : el("p", { className: "none" }, "Nothing was written.")];
}

async function part(title, event, show) {
  const head = title ? [el("h3", { className: event.ok ? "" : "bad" }, title)] : [];
  try {
    return [...head, ...show(await whole(event))];
  } catch (error) {
    return [...head, code(event.text), el("p", { className: "none" }, error.message)];
  }
}

const nodes = new WeakMap(); // the event that began the step -> its node

/** The node of a step. It stays the same one, so an open step stays open while the agent goes on. */
export function stepNode({ event, result }, time, onOpen) {
  let node = nodes.get(event);
  if (!node) {
    const button = el("button", { type: "button", ariaExpanded: "false" }, el("time", {}, time(event.time)),
      el("b", {}, event.type === "tool" ? event.name : event.type === "result" ? event.name || TITLES.result : TITLES[event.type] ?? event.type),
      el("span", { dir: "auto" }, event.text || (event.ok ? "" : "Failed")));
    node = el("li", {}, button);
    node.setOpen = async (isOpen) => {
      button.ariaExpanded = String(isOpen);
      if (!isOpen) { node.querySelector(".whole")?.remove(); return; }
      const { result: now } = node.step;
      const parts = [event.type === "tool" ? await part("", event, (full) => values(typeof full === "object" && full ? full : { content: full }))
        : event.type === "result" ? await part("", event, answer) : await part("", event, (full) => [code(full, "prose")])];
      if (now) parts.push(await part(now.ok ? "Result" : "Failed", now, answer));
      else if (event.type === "tool") parts.push([el("p", { className: "none" }, "No result so far.")]);
      if (button.ariaExpanded !== "true" || node.step.result !== now) return;
      const box = node.querySelector(".whole") ?? el("div", { className: "whole" });
      box.replaceChildren(...parts.flat());
      node.append(box);
    };
    button.addEventListener("click", () => {
      const isOpen = button.ariaExpanded !== "true";
      node.setOpen(isOpen);
      if (isOpen) onOpen(node);
    });
    nodes.set(event, node);
  }
  const isNew = node.step?.result !== result;
  node.step = { event, result };
  node.classList.toggle("bad", !event.ok || result?.ok === false);
  if (isNew && node.firstChild.ariaExpanded === "true") node.setOpen(true);
  return node;
}
