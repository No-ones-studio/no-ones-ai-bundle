// The page of `notostack observe`: which view is open, and the live view with its panels and timeline.
// Text from the agents is only ever set as text, never as markup.

import { $, el } from "./dom.js";
import { createScene } from "./scene.js";
import { follow, signIn } from "./server.js";
import { openSettings } from "./settings.js";
import { counts } from "./diff.js";
import { bare, changesOf, fileNode, stepNode, stepsOf } from "./steps.js";

const PROGRAMS = { "claude-code": "Claude", hermes: "Hermes" };
const STATES = { working: "Working", waiting: "Waiting for a helper", idle: "Done, your turn", done: "Done", failed: "Failed", stopped: "Stopped", quiet: "No sign for a long time" };
const TAGS = { working: "Working", waiting: "Waiting", idle: "✓ Done", done: "✓ Done", failed: "✕ Failed", stopped: "■ Stopped", quiet: "? No sign" };
const OVER = ["done", "failed", "stopped"];
const PAYERS = { claude: "Claude plan", free: "Free models", local: "Local model", mixed: "Free or local", other: "Other" };
const WELLS = { claude: ["claude"], free: ["free"], local: ["local"], mixed: ["free", "local"], other: ["other"] };
const QUIET = 900; // seconds without a sign after which an agent does not count as working
const STAY = { idle: 30, quiet: 0, failed: 30, stopped: 15, done: 8 }; // seconds that an agent stays in view after its work
const SILENT = 60; // seconds without a step after which the page says how long it has been
const REPLAY_SECONDS = 60; // how long the replay of any window takes
const MAX_KIDS = 8, MAX_LANES = 22, MAX_EVENTS = 20_000;

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const color = (kind) => css(`--${kind}`);
const amount = (n) => n < 1000 ? String(Math.round(n)) : n < 999_950 ? `${(n / 1000).toFixed(1)}k` : `${(n / 1e6).toFixed(1)}M`;
const cut = (text, length) => text.length <= length ? text : `${text.slice(0, length - 1).trimEnd()}…`;
const sum = (numbers) => numbers.reduce((a, b) => a + b, 0);
const lastPart = (path) => path.split(/[\\/]/).filter(Boolean).pop() ?? "";
const titleOf = (agent) => bare(agent.title) || (agent.folder ? `In ${lastPart(agent.folder)}` : "No title");
const seconds = () => Date.now() / 1000;

// ---- what is known ----

class Book {
  agents = new Map();
  steps = new Map(); // agent id -> its events, oldest first
  handoffs = [];
  count = 0;

  add(agents, events) {
    this.agents = agents;
    for (const event of events) {
      if (event.to) this.handoffs.push(event);
      if (event.type === "handoff") continue; // it says something about the other agent
      const list = this.steps.get(event.agent) ?? [];
      if (!list.length) this.steps.set(event.agent, list);
      let i = list.length;
      while (i && list[i - 1].time > event.time) i--;
      list.splice(i, 0, event);
      this.count++;
    }
    for (const id of this.steps.keys()) if (!agents.has(id)) { this.count -= this.steps.get(id).length; this.steps.delete(id); }
    if (this.count > MAX_EVENTS) for (const [id, list] of this.steps) { this.steps.set(id, list.slice(-Math.ceil(list.length / 2))); }
    if (this.count > MAX_EVENTS) this.count = sum([...this.steps.values()].map((list) => list.length));
    this.handoffs = this.handoffs.sort((a, b) => a.time - b.time).slice(-1000);
  }

  /** The place of the last event at or before `at`; -1 for none. */
  last(id, at) {
    const list = this.steps.get(id) ?? [];
    let low = 0, high = list.length;
    while (low < high) { const mid = (low + high) >> 1; if (list[mid].time <= at) low = mid + 1; else high = mid; }
    return low - 1;
  }

  /** How an agent was at a moment; null when it had not started. The present is what the server says. */
  at(agent, at, isNow) {
    if (agent.started > at) return null;
    const total = sum(Object.values(agent.tokens)), list = this.steps.get(agent.id) ?? [], i = this.last(agent.id, at);
    if (isNow) return { state: agent.state, isBusy: agent.state === "working", tokens: total, wrote: agent.tokens.output, seen: agent.updated, i };
    const step = list[i], next = list[i + 1], isOver = agent.ended !== null && at >= agent.ended;
    const isBusy = !isOver && (next ? next.type !== "prompt" && next.time - (step?.time ?? agent.started) < QUIET
      : ["working", "waiting"].includes(agent.state) && at - (step?.time ?? agent.started) < QUIET);
    const isAnswered = next ? next.type === "prompt" : agent.state === "idle";
    return { state: isOver ? agent.state : isBusy ? "working" : isAnswered ? "idle" : "quiet", isBusy, tokens: step?.tokens ?? 0, wrote: step?.output ?? 0, seen: step?.time ?? agent.started, i };
  }

  /** The stretches in which an agent worked, as [from, to]. */
  works(agent, now) {
    const list = this.steps.get(agent.id) ?? [], found = [];
    const add = (from, to) => { if (found.length && found.at(-1)[1] >= from) found.at(-1)[1] = to; else found.push([from, to]); };
    list.forEach((step, i) => {
      const next = list[i + 1];
      if (next ? next.type !== "prompt" && next.time - step.time < QUIET : agent.state === "working") add(step.time, next?.time ?? Math.max(step.time, now));
    });
    return found.length ? found : [[agent.started, agent.updated]];
  }
}

const book = new Book();
let hasNews = false;
let heardAt = 0; // when the server was last heard

// ---- time ----

let at = seconds(), isLive = true, isPlaying = true, span = 3600;
let frame = null; // [from, to] while the past is on the page; null in the present

const range = () => frame ?? [seconds() - span, seconds()];
const speed = () => Math.max(1, span / REPLAY_SECONDS);

function leaveLive() { if (isLive) { frame = [seconds() - span, seconds()]; at = frame[1]; isLive = false; } }
function goLive() { isLive = true; isPlaying = true; frame = null; at = seconds(); }

/** Move the clock. Gives back the handoffs that it passed. */
function tick(passed) {
  if (isLive) { at = seconds(); return []; }
  if (!isPlaying) return [];
  const before = at;
  at += passed * speed();
  const found = book.handoffs.filter((event) => event.time > before && event.time <= at);
  if (at < frame[1]) return found;
  goLive();
  return found;
}

// ---- which agents are on the page ----

let chosen = null, isFollowed = false;

const parentOf = (agent) => book.agents.get(agent.parent);
/** The one that started the work: a helper can work in a copy of the project, so it counts for the project of that one. */
function topOf(agent) {
  for (let above = parentOf(agent); above; above = parentOf(agent)) agent = above;
  return agent;
}
const isLead = (agent) => agent.kind !== "subagent" || !parentOf(agent);

let project = ""; // the folder of the project on the page; "" for all of them
const projectOf = (agent) => topOf(agent).project;
const isShown = (agent) => !project || projectOf(agent) === project;
const liveHash = (path) => path ? `#live/${encodeURIComponent(path)}` : "#live";

/** The smallest window with something in it. */
function fitSpan() {
  const newest = Math.max(0, ...[...book.agents.values()].filter(isShown).map((agent) => agent.updated));
  span = [3600, 21600, 86400].find((length) => seconds() - newest < length) ?? 3600;
  $("span").value = span;
}

let shownProjects = "";
/** The menu: projects with an agent at work first. */
function drawProjects() {
  const found = new Map(project ? [[project, 0]] : []), quiet = new Set(found.keys());
  for (const agent of book.agents.values()) {
    const path = projectOf(agent);
    if (!path) continue;
    found.set(path, (found.get(path) ?? 0) + (["working", "waiting"].includes(agent.state) ? 1 : 0));
    quiet.delete(path);
  }
  const names = [...found.keys()].map(lastPart);
  const nameOf = (path) => names.filter((name) => name === lastPart(path)).length < 2 ? lastPart(path) || path : path.split(/[\\/]/).filter(Boolean).slice(-2).join("/");
  const lines = [...found].map(([path, busy]) => [path, nameOf(path), busy]).sort((a, b) => a[1].localeCompare(b[1]));
  const news = JSON.stringify([project, lines, [...quiet]]);
  if (news === shownProjects) return;
  shownProjects = news;
  const group = (label, some) => some.length ? [el("optgroup", { label }, ...some.map(([path, name, busy]) => el("option", { value: path }, busy ? `${name} (${busy} working)` : name)))] : [];
  $("project").replaceChildren(el("option", { value: "" }, "All projects"), ...group("Working now", lines.filter(([, , busy]) => busy)),
    ...group("Last 24 hours", lines.filter(([path, , busy]) => !busy && !quiet.has(path))), ...group("No agent lately", lines.filter(([path]) => quiet.has(path))));
  $("project").value = project;
  $("empty-title").textContent = project ? `No agent worked in ${nameOf(project)} in the last 24 hours` : "No agent worked in the last 24 hours";
  $("empty-text").textContent = `Start Claude Code or Hermes${project ? " in this project" : ""}, and it shows up here by itself.`;
  $("empty-all").hidden = !project;
  document.title = project ? `${nameOf(project)} · notostack` : "notostack observer";
}

/** Everyone who did something in the window, with how they are now, each under the agent that started it. */
function look() {
  const [from, to] = range(), here = new Map();
  for (const agent of book.agents.values()) {
    if (agent.updated < from || agent.started > to || !isShown(agent)) continue;
    const now = book.at(agent, at, isLive), before = book.at(agent, from, false);
    const within = (kind) => Math.max(0, (now?.[kind] ?? 0) - (agent.started < from ? before?.[kind] ?? 0 : 0));
    here.set(agent.id, { agent, now, used: within("tokens"), wrote: within("wrote") });
  }
  if (!isLive) for (const { agent, now } of here.values()) {
    const parent = now?.isBusy && here.get(agent.parent);
    if (!parent?.now || OVER.includes(parent.now.state)) continue;
    const step = book.steps.get(parent.agent.id)?.[parent.now.i];
    if (!parent.now.isBusy || step?.type === "tool") Object.assign(parent.now, { state: "waiting", isBusy: false });
  }
  const kids = new Map(), roots = [];
  for (const entry of here.values()) {
    if (here.has(entry.agent.parent)) kids.set(entry.agent.parent, [...(kids.get(entry.agent.parent) ?? []), entry]);
    else roots.push(entry);
  }
  const newest = (entry) => Math.max(entry.agent.updated, ...(kids.get(entry.agent.id) ?? []).map(newest));
  const byStart = (a, b) => a.agent.started - b.agent.started;
  const ordered = [], walk = (entry, depth) => { ordered.push({ ...entry, depth }); (kids.get(entry.agent.id) ?? []).sort(byStart).forEach((kid) => walk(kid, depth + 1)); };
  roots.sort((a, b) => newest(b) - newest(a)).forEach((root) => walk(root, 0));
  return ordered;
}

/** The ids of those that stay in view: at work, just finished, chosen, and everyone above them. */
function present(entries) {
  const found = new Set(), stay = (state) => isLive ? STAY[state] : 2 * speed();
  for (const { agent, now } of entries) {
    if (agent.id !== chosen?.id && (!now || !now.isBusy && now.state !== "waiting" && at - now.seen > stay(now.state))) continue;
    for (let one = agent; one && !found.has(one.id); one = parentOf(one)) found.add(one.id);
  }
  return found;
}

/** How long an agent at work has been silent, in words; "" when it was heard just now. */
function silence(now) {
  const quiet = isLive && now?.isBusy ? at - now.seen : 0;
  return quiet < SILENT ? "" : `silent for ${Math.floor(quiet / 60)} min`;
}

/** Who stands in the 3D view, of those that stay in view. */
function cast(entries, here) {
  const leads = entries.filter(({ agent, now }) => now && isLead(agent) && here.has(agent.id));
  const kept = new Set();
  for (let agent = book.agents.get(chosen?.id); agent && !kept.has(agent.id); agent = parentOf(agent)) kept.add(agent.id);
  const weight = ({ agent, now }) => (kept.has(agent.id) ? 3e12 : now.isBusy ? 2e12 : now.state === "waiting" ? 1e12 : 0) + now.seen;
  const most = stage?.isTall ? 3 : 6;
  const picked = leads.sort((a, b) => weight(b) - weight(a)).slice(0, most).sort((a, b) => a.agent.started - b.agent.started);
  const there = new Map(picked.map((entry) => [entry.agent.id, entry])), count = new Map();
  for (const entry of entries) { // parents come before their helpers
    const { agent, now } = entry;
    if (!now || isLead(agent) || !there.has(agent.parent) || !here.has(agent.id)) continue;
    const n = count.get(agent.parent) ?? 0;
    if (n < MAX_KIDS || kept.has(agent.id)) { count.set(agent.parent, n + 1); there.set(agent.id, entry); }
  }
  return [...there.values()].map(({ agent, now }) => {
    const lead = isLead(agent), title = titleOf(agent), word = silence(now);
    return {
      id: agent.id, parent: agent.parent ?? "", tool: agent.tool, isLead: lead, sources: WELLS[agent.source.kind] ?? WELLS.other,
      state: now.state, tag: TAGS[now.state], isBusy: now.isBusy, name: lead ? PROGRAMS[agent.tool] ?? agent.tool : cut(title, 24),
      small: lead ? [word, cut(title, 30)].filter(Boolean).join(" · ") : word,
    };
  });
}

// ---- the panels ----

const rows = new Map();

let isPastOpen = false; // the list shows the finished agents too

function drawRows(entries, here) {
  const nodeOf = ({ agent, now, used, wrote, depth }) => {
    let node = rows.get(agent.id);
    if (!node) {
      node = el("button", { type: "button", className: "row" }, el("i"), el("b", { dir: "auto" }), el("em", { className: "tag" }), el("span"));
      node.addEventListener("click", () => pick(agent.id));
      rows.set(agent.id, node);
    }
    const [dot, name, tag, tokens] = node.children, title = titleOf(agent);
    dot.dataset.source = agent.source.kind;
    if (name.textContent !== title) name.textContent = title;
    const word = now ? amount(counted({ used, wrote })) : "";
    if (tokens.textContent !== word) tokens.textContent = word;
    const state = TAGS[now?.state] ?? "";
    if (tag.textContent !== state) tag.textContent = state;
    node.dataset.depth = Math.min(depth, 3);
    node.dataset.state = now?.state ?? "none";
    node.title = `${PROGRAMS[agent.tool] ?? agent.tool}: ${title}\n${now ? `${STATES[now.state]}, ` : ""}${amount(wrote)} tokens written, ${amount(used)} in all`;
    node.setAttribute("aria-current", agent.id === chosen?.id);
    return node;
  };
  const gone = entries.filter(({ agent }) => !here.has(agent.id));
  $("finished").hidden = !gone.length;
  $("finished").setAttribute("aria-expanded", isPastOpen);
  if ($("finished-count").textContent !== String(gone.length)) $("finished-count").textContent = gone.length;
  $("nobody").hidden = entries.length > gone.length;
  fill($("rows"), [$("nobody"), ...entries.filter(({ agent }) => here.has(agent.id)).map(nodeOf), $("finished"), ...(isPastOpen ? gone.map(nodeOf) : [])]);
  for (const id of rows.keys()) if (!book.agents.has(id)) rows.delete(id);
}

const bars = new Map(), MAX_FOLDERS = 4;
let shownFolders = "";
let isWritten = false; // which tokens the panel counts: those that the agents wrote, or all of them
try { isWritten = localStorage.getItem("count") === "written"; } catch { /* the browser keeps nothing */ }
const counted = ({ used, wrote }) => isWritten ? wrote : used;

/** What each source paid for in the window, and how much of it was not Claude, in all and for each folder. */
function drawShare(entries) {
  const paid = { claude: 0, free: 0, local: 0, mixed: 0, other: 0 }, folders = new Map();
  let all = 0, byOthers = 0;
  for (const entry of entries) {
    const { agent } = entry, tokens = counted(entry);
    const others = agent.source.kind === "claude" || agent.source.provider === "anthropic" ? 0 : tokens; // Claude on the plan or on an API key
    const first = topOf(agent);
    const place = folders.get(first.folder) ?? { names: [first.folder], all: 0, byOthers: 0 };
    folders.set(first.folder, place);
    place.all += tokens;
    place.byOthers += others;
    paid[agent.source.kind] = (paid[agent.source.kind] ?? 0) + tokens;
    all += tokens;
    byOthers += others;
  }
  const share = (part, of) => of ? `${Math.floor(part / of * 100)}%` : "–";
  $("share").textContent = share(byOthers, all);
  $("share-of").textContent = isWritten ? "of the tokens that the agents wrote" : "of all tokens, with what the agents read again at each step";
  $("users").textContent = isWritten ? "Who wrote them" : "Who used them";
  $("measure").dataset.shows = isWritten ? "written" : "all";
  $("measure").setAttribute("aria-label", isWritten ? "Shows written tokens. Switch to all tokens" : "Shows all tokens. Switch to written tokens");
  const places = [...folders.values()].filter((place) => place.all).sort((a, b) => b.all - a.all), rest = places.splice(MAX_FOLDERS);
  if (rest.length) places.push({ names: rest.flatMap((place) => place.names), all: sum(rest.map((place) => place.all)), byOthers: sum(rest.map((place) => place.byOthers)) });
  const lines = places.map((place) => [place.names.length > 1 ? `${place.names.length} more folders` : lastPart(place.names[0]) || "No folder", place.names.join("\n"), share(place.byOthers, place.all)]);
  const news = JSON.stringify(lines);
  if (news !== shownFolders) {
    shownFolders = news;
    $("folders").hidden = lines.length < 2;
    fill($("folders"), lines.map(([name, title, part]) => el("div", { title }, el("span", { dir: "auto" }, name), el("em", {}, part))));
  }
  for (const [kind, tokens] of Object.entries(paid)) {
    let bar = bars.get(kind);
    if (!bar) {
      bar = el("div", { className: "bar" }, el("span", {}, PAYERS[kind] ?? kind), el("u", {}, el("b")), el("em"));
      bar.dataset.source = kind;
      bars.set(kind, bar);
      $("bars").append(bar);
    }
    bar.hidden = !tokens && ["mixed", "other"].includes(kind);
    bar.children[1].firstChild.style.width = `${all ? tokens / all * 100 : 0}%`;
    bar.children[2].textContent = amount(tokens);
  }
  return paid;
}

const time = (moment, isExact = true) => new Date(moment * 1000).toLocaleTimeString([], { hourCycle: "h23", hour: "2-digit", minute: "2-digit", ...(isExact && { second: "2-digit" }) });
const clock = (moment) => time(moment, false);
const tell = (step) => step.type === "tool" ? `${step.name} ${step.text}`.trim()
  : step.type === "result" ? `${step.name || "Tool"} ${step.ok ? "answered" : "failed"}: ${step.text}`
  : step.type === "prompt" ? `Task: ${step.text}` : step.text || (step.ok ? "Done" : "Failed");

/** Put `nodes` into `box` without touching those that are in place, so that focus and scrolling stay. */
function fill(box, nodes) {
  const wanted = new Set(nodes);
  for (const node of [...box.children]) if (!wanted.has(node)) node.remove();
  nodes.forEach((node, i) => { if (box.children[i] !== node) box.insertBefore(node, box.children[i] ?? null); });
}

let isOpen = false; // the panel shows all the work of the agent
let most = 0;
let tab = "steps"; // or the files that the agent changed

function openWork(open) {
  isOpen = open;
  most = 0;
  document.body.classList.toggle("with-work", open);
  stage?.follow(chosen && (open || isFollowed) ? chosen.id : null);
  draw();
}

function drawInfo(entries) {
  const entry = entries.find(({ agent }) => agent.id === chosen?.id), box = $("info");
  box.hidden = !entry;
  if (!entry) return;
  const { agent, now } = entry, { source } = agent;
  $("who").textContent = PROGRAMS[agent.tool] ?? agent.tool;
  $("what").textContent = titleOf(agent);
  $("closer").hidden = !stage || isOpen;
  $("closer").textContent = isFollowed ? "Show everyone" : "Move closer";
  $("work").textContent = isOpen ? "Close" : "Details";
  $("work").setAttribute("aria-expanded", isOpen);
  const facts = [["State", now ? [STATES[now.state], silence(now)].filter(Boolean).join(", ") : "Not started"], ["Paid by", PAYERS[source.kind] ?? source.kind], ["Model", source.model || agent.model || "not known yet"],
    ["Tokens", `${amount(now?.wrote ?? 0)} written, ${amount(now?.tokens ?? 0)} in all`], ["Folder", isOpen ? agent.folder : lastPart(agent.folder)]].filter(([, value]) => value);
  const key = JSON.stringify(facts);
  if ($("facts").dataset.key !== key) {
    $("facts").dataset.key = key;
    $("facts").replaceChildren(...facts.map(([name, value]) => {
      const node = el("dd", { title: value }, value);
      node.dataset.name = name;
      if (name === "Paid by") node.dataset.source = source.kind;
      return el("div", {}, el("dt", {}, name), node);
    }));
  }
  const steps = stepsOf(book.steps.get(agent.id) ?? [], now?.i ?? -1), count = isOpen ? 100 + most : 30;
  fill($("steps"), steps.slice(-count).reverse().map((step) => stepNode(step, agent.folder, clock, (node) => {
    if (isOpen) return;
    openWork(true);
    node.scrollIntoView({ block: "nearest" });
  })));
  const files = changesOf(steps), isFiles = isOpen && tab === "files" && files.length > 0;
  $("tabs").hidden = !isOpen || !files.length;
  for (const button of $("tabs").children) button.setAttribute("aria-pressed", button.value === (isFiles ? "files" : "steps"));
  $("files-count").replaceChildren(String(files.length), ...counts(sum(files.map((file) => file.added)), sum(files.map((file) => file.removed))));
  $("steps").hidden = isFiles;
  $("files").hidden = !isFiles;
  if (isFiles) {
    fill($("files"), files.map((file) => fileNode(file, agent.folder, clock)));
    if (files.length < 4 && $("files").dataset.agent !== agent.id) for (const node of $("files").children) node.setOpen(true);
    $("files").dataset.agent = agent.id;
  }
  $("no-steps").hidden = steps.length > 0;
  $("earlier").hidden = !isOpen || isFiles || steps.length <= count;
}

// ---- the timeline ----

function drawTime(entries) {
  const canvas = $("lanes"), [from, to] = range(), ratio = Math.min(devicePixelRatio, 2);
  const width = canvas.clientWidth, height = canvas.clientHeight, x = (moment) => (moment - from) / (to - from) * width;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) [canvas.width, canvas.height] = [Math.round(width * ratio), Math.round(height * ratio)];
  const pen = canvas.getContext("2d");
  pen.setTransform(ratio, 0, 0, ratio, 0, 0);
  pen.clearRect(0, 0, width, height);
  const lanes = entries.slice(0, MAX_LANES), pitch = Math.max(3, Math.min(10, height / Math.max(1, lanes.length))), thick = pitch * .6;
  const bar = (left, right, top) => { left = Math.max(0, left); right = Math.min(width, right); if (right > 0 && left < width) { pen.beginPath(); pen.roundRect(left, top, Math.max(thick, right - left), thick, thick / 2); pen.fill(); } };
  lanes.forEach(({ agent }, i) => {
    const fill = color(agent.source.kind);
    pen.fillStyle = agent.source.kind === "mixed" ? stripes ??= makeStripes(pen) : fill;
    pen.globalAlpha = .28;
    bar(x(agent.started), x(agent.ended ?? agent.updated), i * pitch);
    pen.globalAlpha = 1;
    for (const [start, end] of book.works(agent, isLive ? to : agent.updated)) bar(x(start), x(end), i * pitch);
  });
  pen.strokeStyle = color("mut");
  pen.setLineDash([3, 3]);
  for (const event of book.handoffs) {
    const [one, two] = [book.agents.get(event.agent), book.agents.get(event.to)];
    if (!one || !two || !isShown(one) || !isLead(one) || !isLead(two) || event.time < from || event.time > to) continue;
    pen.beginPath(); pen.moveTo(x(event.time), 0); pen.lineTo(x(event.time), height); pen.stroke();
  }
  const share = Math.min(1, Math.max(0, (at - from) / (to - from)));
  $("head").style.left = `${share * 100}%`;
  if (document.activeElement !== $("scrub") || isLive || isPlaying) $("scrub").value = share * 1000;
  $("scrub").setAttribute("aria-valuetext", isLive ? "Now" : time(at));
  $("clock").textContent = !isLive ? time(at) : heardAt && performance.now() - heardAt < 15_000 ? "Live" : "Not connected";
  let newest = null;
  for (const { agent, now } of entries) {
    const step = book.steps.get(agent.id)?.[now?.i ?? -1];
    if (step && step.type !== "return" && (!newest || step.time > newest.step.time)) newest = { agent, step };
  }
  const ago = newest && isLive ? Math.max(0, Math.floor(seconds() - newest.step.time)) : 0;
  $("ago").textContent = !newest || !isLive ? "" : ago < 5 ? "just now" : ago < 60 ? `${ago} s ago` : ago < 3600 ? `${Math.floor(ago / 60)} min ago` : `${Math.floor(ago / 3600)} h ago`;
  $("now").textContent = newest ? `${PROGRAMS[newest.agent.tool] ?? newest.agent.tool}: ${bare(tell(newest.step))}` : "";
}

let stripes = null;
/** Pink and blue in turns: a blend would look like the Claude plan. */
function makeStripes(pen) {
  const tile = document.createElement("canvas");
  [tile.width, tile.height] = [12, 4];
  const brush = tile.getContext("2d");
  for (const [i, kind] of ["free", "local"].entries()) { brush.fillStyle = color(kind); brush.fillRect(i * 6, 0, 6, 4); }
  return pen.createPattern(tile, "repeat");
}

const ICONS = { pause: "M2 1h4v14H2zM10 1h4v14h-4z", play: "M3 1l12 7-12 7z" };
function drawControls() {
  const kind = isPlaying ? "pause" : "play", button = $("play");
  if (button.dataset.kind !== kind) {
    button.dataset.kind = kind;
    button.setAttribute("aria-label", isPlaying ? "Pause" : "Play");
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    icon.setAttribute("viewBox", "0 0 16 16");
    path.setAttribute("d", ICONS[kind]);
    icon.append(path);
    button.replaceChildren(icon);
  }
  $("to-live").hidden = isLive;
  $("past").hidden = isLive;
  const words = isPlaying ? "Replay of the past, not live" : `Paused at ${time(at)}, not live`;
  if (!isLive && $("past-text").textContent !== words) $("past-text").textContent = words;
}

// ---- all of it ----

let stage = null;

function pick(id) {
  if (id !== chosen?.id) for (const node of $("steps").children) node.setOpen(false);
  chosen = id ? { id } : null;
  isFollowed = isFollowed && Boolean(id);
  document.body.classList.remove("with-tree");
  $("open-tree").setAttribute("aria-expanded", "false");
  $("log").scrollTop = 0;
  openWork(Boolean(id));
}

/** The pixels that the panels take from each side of the 3D view. */
function covered() {
  const { clientWidth: width, clientHeight: height } = $("stage");
  if (document.body.classList.contains("clean")) return { top: 0, bottom: 0, left: 0, right: 0 };
  if (width > 1000) return { top: 0, bottom: 60, left: $("tree").offsetWidth, right: isOpen ? $("info").offsetWidth : $("tree").offsetWidth };
  return { top: $("top").offsetHeight, bottom: height - (isOpen || $("info").hidden ? $("time") : $("info")).offsetTop, left: 0, right: 0 };
}

function draw() {
  const entries = look();
  const here = present(entries), items = cast(entries, here);
  drawProjects();
  drawRows(entries, here);
  const paid = drawShare(entries);
  drawInfo(entries);
  drawTime(entries);
  drawControls();
  stage?.cover(covered());
  const kinds = ["claude", "free", "local", ...(items.some((item) => item.sources[0] === "other") ? ["other"] : [])];
  stage?.show(items, kinds.map((kind) => ({ kind, name: PAYERS[kind], small: `${amount(paid[kind] ?? 0)} ${isWritten ? "written" : "tokens"}` })), chosen?.id);
  $("empty").hidden = !hasNews || [...book.agents.values()].some(isShown);
  $("rest").hidden = !hasNews || !$("empty").hidden || items.length > 0;
  return items.some((item) => item.isBusy);
}

const REST = 120_000; // milliseconds without work or a hand on the page after which the picture stands still
let then = performance.now(), touched = then, drawn = 0, shown = 0, isBusy = false;
for (const kind of ["pointermove", "pointerdown", "wheel", "keydown", "resize", "focus", "hashchange"]) addEventListener(kind, () => { touched = performance.now(); }, { passive: true });

function loop(now) {
  requestAnimationFrame(loop);
  if ($("stage").hidden) { then = now; return; }
  const isMoving = isLive ? isBusy : isPlaying;
  if (!isMoving && !stage?.isSettling && now - touched > REST) { // leave the graphics card alone
    if (now - drawn > 1000) { drawn = now; tick(0); isBusy = draw(); }
    then = now;
    return;
  }
  if (now - shown < (isMoving && document.hasFocus() ? 15 : 30)) return; // at most 60 pictures a second, or 30
  const passed = Math.min(.1, (now - then) / 1000);
  then = now;
  const passedBy = tick(passed);
  if (now - drawn > 120 || passedBy.length) { drawn = now; isBusy = draw(); }
  for (const event of passedBy) stage?.send(event.agent, event.to);
  shown = now;
  stage?.draw(passed);
}

function show(part) {
  let path = "";
  try { path = decodeURIComponent(part); } catch { /* not an address of ours */ }
  if (path === project) return;
  project = path;
  $("to-view").hash = liveHash(project);
  const agent = book.agents.get(chosen?.id);
  if (agent && !isShown(agent)) pick(null);
  goLive();
  fitSpan();
}

function open() {
  const name = location.hash.slice(1), isSettings = name === "settings";
  if (!isSettings) show(name.startsWith("live/") ? name.slice(5) : "");
  $("stage").hidden = isSettings;
  $("settings-view").hidden = !isSettings;
  document.body.classList.toggle("on-settings", isSettings);
  document.body.classList.remove("clean", "with-tree");
  for (const link of document.querySelectorAll("nav a")) {
    if ((link.hash === "#settings") === isSettings) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  if (isSettings) { openSettings().catch((error) => { $("notice").hidden = false; $("notice").textContent = error.message; }); return; }
  draw();
}

$("play").addEventListener("click", () => {
  if (isLive) { leaveLive(); isPlaying = false; } else {
    isPlaying = !isPlaying;
    if (isPlaying && at >= frame[1] - 1) at = frame[0];
  }
  draw();
});
$("scrub").addEventListener("input", () => {
  leaveLive();
  isPlaying = false;
  at = frame[0] + $("scrub").value / 1000 * (frame[1] - frame[0]);
  draw();
});
$("project").addEventListener("change", () => { location.hash = liveHash($("project").value); });
$("measure").addEventListener("click", () => {
  isWritten = !isWritten;
  try { localStorage.setItem("count", isWritten ? "written" : "all"); } catch { /* it lasts until the page closes */ }
  draw();
});
$("finished").addEventListener("click", () => { isPastOpen = !isPastOpen; draw(); });
for (const id of ["to-live", "past-live"]) $(id).addEventListener("click", () => { goLive(); draw(); });
$("span").addEventListener("change", () => { span = Number($("span").value); goLive(); draw(); });
$("closer").addEventListener("click", () => { isFollowed = !isFollowed; stage?.follow(isFollowed ? chosen.id : null); draw(); });
$("work").addEventListener("click", () => openWork(!isOpen));
for (const button of $("tabs").children) button.addEventListener("click", () => { tab = button.value; $("log").scrollTop = 0; draw(); });
$("earlier").addEventListener("click", () => { most += 100; draw(); });
$("open-tree").addEventListener("click", () => {
  $("open-tree").setAttribute("aria-expanded", document.body.classList.toggle("with-tree"));
});
const clean = (isClean) => document.body.classList.toggle("clean", isClean);
$("clean").addEventListener("click", () => clean(true));
addEventListener("keydown", (event) => {
  if (event.target.closest?.("input:not([type=range]), select") || event.ctrlKey || event.metaKey || event.altKey || $("stage").hidden) return;
  if (event.key === "h") clean(!document.body.classList.contains("clean"));
  if (event.key === "Escape") {
    if (document.body.classList.contains("clean")) clean(false);
    else if (isOpen) { openWork(false); $("work").focus(); }
  }
});
$("scene").addEventListener("pointerup", () => { if (document.body.classList.contains("clean")) clean(false); });
addEventListener("hashchange", open);

const trouble = (text) => { $("problem").textContent = text; if (text) heardAt = 0; };
try {
  stage = createScene($("scene"), $("labels"), pick);
} catch {
  $("flat").hidden = false;
}

try {
  await signIn();
  follow(({ agents, events }) => {
    const isFirst = !hasNews;
    hasNews = true;
    book.add(agents, events);
    if (events.length) touched = performance.now();
    if (isFirst) { // the smallest window with something in it
      fitSpan();
    } else if (isLive && !$("stage").hidden) {
      draw();
      for (const event of events) if (event.to && seconds() - event.time < 30) stage?.send(event.agent, event.to);
    }
  }, trouble, () => { heardAt = performance.now(); }, function renew() {
    if ($("bar").hidden) location.reload(); else setTimeout(renew, 1000); // settings that are not saved yet stay
  });
} catch (error) {
  trouble(error.message);
}
open();
requestAnimationFrame(loop);
