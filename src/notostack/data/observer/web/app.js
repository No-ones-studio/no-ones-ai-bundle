// The settings page of `notostack observe`. Values from the server are only ever set as text, never as markup.

const $ = (id) => document.getElementById(id);
const draft = new Map(); // setting name -> new value, only where it differs from the saved one
const errors = new Map();
let state, localModels = [], key = "";

// Same as the setting's own default: null tells the server to forget the choice.
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const current = (name) => draft.has(name) ? draft.get(name) : setting(name).value;
const setting = (name) => state.settings.find((s) => s.name === name);
const sentence = (text) => text[0].toUpperCase() + text.slice(1);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

/** Text in which `backticks` mark code. */
const prose = (text) => text.split("`").map((part, i) => i % 2 ? el("code", {}, part) : part);

async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method, headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("The observer is not running any more. Start it again with `notostack observe`.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? sentence(data.detail) : `The observer answered with error ${response.status}.`);
  return data;
}

async function signIn() {
  const given = new URLSearchParams(location.hash.slice(1));
  if (given.has("key") || given.has("once")) history.replaceState(null, "", location.pathname);
  if (given.has("once")) key = (await api("POST", "/api/session", { key: given.get("once") })).key;
  else key = given.get("key") ?? sessionStorage.getItem("key") ?? "";
  if (!key) throw new Error("Open the full address that `notostack observe` prints in the terminal.");
  sessionStorage.setItem("key", key);
}

// Shorter than the labels of the terminal, which do not fit in a menu.
const ORDERS = { "free-first": "Free first, then local", "local-first": "Local first, then free", "free-only": "Only free models", "local-only": "Only local models" };
const choices = (s) => s.type === "order" ? s.choices.map((c) => ({ ...c, label: ORDERS[c.value] ?? c.label })) : s.choices;

// ---- one control per type of setting ----

function select(s, options) {
  const node = el("select");
  const known = options.flatMap((o) => o.items ?? [o]).some((o) => o.value === current(s.name));
  const all = known ? options : [...options, { value: current(s.name), label: `${current(s.name)} (not found)` }];
  const option = (o) => el("option", { value: o.value, selected: o.value === current(s.name) }, sentence(o.label));
  node.append(...all.map((o) => o.items ? el("optgroup", { label: o.label }, ...o.items.map((i) => el("option", { value: i.value, selected: i.value === current(s.name) }, i.label))) : option(o)));
  node.addEventListener("change", () => set(s.name, node.value));
  return node;
}

const controls = {
  choice: (s) => select(s, choices(s)),
  order: (s) => {
    const able = state.models.filter((m) => m.can_lead).map((m) => ({ value: m.id, label: `${m.id} (${m.local ? "local" : "free"})` }));
    return select(s, able.length ? [...choices(s), { label: "One model first", items: able }] : choices(s));
  },
  switch: (s) => {
    const box = el("input", { type: "checkbox", role: "switch", checked: current(s.name) });
    const word = el("span", {}, box.checked ? "On" : "Off");
    box.addEventListener("change", () => { word.textContent = box.checked ? "On" : "Off"; set(s.name, box.checked); });
    return el("label", { className: "switch" }, box, word);
  },
  number: (s) => {
    const node = el("input", { type: "number", min: s.minimum, max: s.maximum, step: 1, value: current(s.name), inputMode: "numeric" });
    node.addEventListener("input", () => {
      const value = node.value === "" ? NaN : Number(node.value);
      const fits = Number.isInteger(value) && value >= s.minimum && value <= s.maximum;
      set(s.name, fits ? value : node.value, fits ? "" : `A whole number from ${s.minimum.toLocaleString("en")} to ${s.maximum.toLocaleString("en")}`);
    });
    return node;
  },
  text: (s) => {
    const node = el("input", { type: "text", value: current(s.name), autocomplete: "off", spellcheck: false, placeholder: "None" });
    node.addEventListener("input", () => set(s.name, node.value.trim()));
    if (s.name !== "local-model" || !localModels.length) return node;
    const pick = (name) => el("button", { type: "button", onclick: () => { node.value = name; set(s.name, name); } }, name);
    return el("div", {}, node, el("div", { className: "found" }, ...localModels.map(pick)));
  },
  names: (s) => {
    const names = [...new Set([...state.models.map((m) => m.id), ...s.value])].sort();
    if (!names.length) return el("p", { className: "help" }, ...prose("There are no models yet. `notostack keys` adds free ones."));
    return el("div", { className: "checks", role: "group" }, ...names.map((name) => {
      const box = el("input", { type: "checkbox", checked: current(s.name).includes(name) });
      box.addEventListener("change", () => {
        const others = current(s.name).filter((n) => n !== name);
        const next = box.checked ? [...others, name] : others;
        set(s.name, same([...next].sort(), [...s.value].sort()) ? s.value : next);
      });
      return el("label", {}, box, name);
    }));
  },
};

const shell = (words) => words.map((w) => /^[\w@%+=:,./-]+$/.test(w) ? w : `'${w.replaceAll("'", "'\\''")}'`).join(" ");
const readable = (s, value) => s.type === "switch" ? (value ? "on" : "off")
  : s.type === "number" ? value.toLocaleString("en")
  : Array.isArray(value) ? value.join(", ") || "none"
  : value || "none";

function row(s) {
  const id = `s-${s.name}`;
  const label = el("div", {}, el("label", { className: "name", id: `${id}-name`, htmlFor: id }, ...prose(s.label)));
  if (s.help) label.append(el("p", { className: "help", id: `${id}-help` }, ...prose(s.type === "names" ? s.help.replace(", separated by spaces", "") : s.help)));
  const side = el("div");
  const node = el("div", { className: "row", id: `row-${s.name}` }, label, side);
  if (s.runs_a_command) {
    side.append(el("p", { className: "help" }, s.value.length ? el("code", {}, shell(s.value)) : "None"),
      el("div", { className: "under" }, el("span", {}, ...prose(`Holds a command, so it is changed in the terminal: \`notostack settings ${s.name}\``))));
    return node;
  }
  const control = controls[s.type](s);
  const input = control.matches("input, select") ? control : control.querySelector("input:not(.checks input)");
  if (input) input.id = id;
  const target = input ?? control;
  target.setAttribute("aria-labelledby", `${id}-name`);
  target.setAttribute("aria-describedby", `${s.help ? `${id}-help ` : ""}${id}-under`);
  side.append(control, el("div", { className: "under", id: `${id}-under` }));
  return node;
}

/** What stands under a control: what is wrong, the range, and the way back to the default. */
function mark(name) {
  const s = setting(name), node = $(`row-${name}`), under = $(`s-${name}-under`);
  if (!under) return;
  node.classList.toggle("changed", draft.has(name));
  $(`s-${name}`)?.setAttribute("aria-invalid", errors.has(name));
  const parts = [];
  if (errors.has(name)) parts.push(el("span", { className: "error" }, errors.get(name)));
  if (!same(current(name), s.default)) {
    const label = s.choices.length ? choices(s).find((c) => c.value === s.default)?.label ?? s.default : readable(s, s.default);
    parts.push(el("button", { type: "button", className: "link", onclick: () => reset(name) }, `Back to the default: ${label}`));
  }
  under.replaceChildren(...parts);
}

function set(name, value, error = "") {
  if (error) errors.set(name, error); else errors.delete(name);
  if (!error && same(value, setting(name).value)) draft.delete(name); else draft.set(name, value);
  mark(name);
  bar();
  if (name === "lead" || name === "helpers") drawRoute();
}

function reset(name) {
  const s = setting(name);
  set(name, s.default);
  const fresh = row(s);
  $(`row-${name}`).replaceWith(fresh);
  mark(name);
  $(`s-${name}`)?.focus();
}

function bar() {
  $("bar").hidden = !draft.size;
  $("count").textContent = errors.size ? `${plural(errors.size, "value")} to correct first` : `${plural(draft.size, "change")} not saved yet`;
  $("save").disabled = errors.size > 0;
}

function render() {
  const open = new Set([...document.querySelectorAll("details[open]")].map((d) => d.id));
  const groups = [...new Set(state.settings.map((s) => s.group))];
  const anchor = (group) => `group-${groups.indexOf(group)}`;
  $("groups").replaceChildren(...groups.map((g) => el("a", { href: `#${anchor(g)}` }, sentence(g))));
  $("settings").replaceChildren(...groups.map((group) => {
    const all = state.settings.filter((s) => s.group === group);
    const [usual, more] = [all.filter((s) => !s.advanced), all.filter((s) => s.advanced)];
    const node = el("section", { id: anchor(group) }, el("h2", {}, sentence(group)), ...usual.map(row));
    if (!more.length) return node;
    if (!usual.length) node.append(...more.map(row));
    else node.append(el("details", { id: `more-${anchor(group)}`, open: open.has(`more-${anchor(group)}`) || more.some((s) => draft.has(s.name)) },
      el("summary", {}, `${plural(more.length, "more setting")}`), ...more.map(row)));
    return node;
  }));
  state.settings.forEach((s) => mark(s.name));
  $("version").textContent = state.version;
  $("file").textContent = `Your choices are kept in ${state.file}`;
  notice(state.warnings);
  bar();
  drawRoute();
}

function notice(lines) {
  $("notice").hidden = !lines.length;
  $("notice").replaceChildren(...lines.map((line) => el("p", {}, ...prose(line))));
}

function report(answer) {
  const list = (lines) => el("ul", {}, ...lines.map((line) => el("li", {}, ...prose(line))));
  const saved = answer.changed.length > 0;
  $("result").replaceChildren(el("h2", {}, answer.problem ? (saved ? "Saved, but not everything took effect" : "Not saved") : saved ? "Saved and applied" : "Nothing changed"));
  if (answer.problem) $("result").append(el("p", { className: "error" }, ...prose(answer.problem)));
  if (saved || answer.done.length) $("result").append(list([...answer.changed, ...answer.done]));
  $("result").hidden = false;
  $("result").focus();
}

async function save(event) {
  event.preventDefault();
  if (!draft.size || errors.size) return;
  const changes = Object.fromEntries([...draft].map(([name, value]) => [name, same(value, setting(name).default) ? null : value]));
  $("settings").inert = true;
  $("save").disabled = $("discard").disabled = true;
  $("count").textContent = "Applying. A restart of the gateway can take two minutes.";
  try {
    const answer = await api("PATCH", "/api/settings", changes);
    state = answer;
    if (!answer.problem || answer.changed.length) draft.clear();
    render();
    report(answer);
  } catch (error) {
    notice([error.message]);
    bar();
    $("notice").scrollIntoView({ block: "center" });
  } finally {
    $("settings").inert = false;
    $("discard").disabled = false;
    $("save").disabled = errors.size > 0;
  }
}

// ---- the picture: where the work goes with the values on the page ----

const NS = "http://www.w3.org/2000/svg";
function svg(tag, attributes, ...children) {
  const node = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

/** The kinds of models in the order they are tried: "free", "local". */
function order(name) {
  const value = current(name);
  const fixed = { "free-first": ["free", "local"], "local-first": ["local", "free"], "free-only": ["free"], "local-only": ["local"] }[value];
  if (fixed) return { kinds: fixed };
  const model = state.models.find((m) => m.id === value);
  if (!model) return { kinds: [], model: value };
  return { kinds: model.local ? ["local", "free"] : ["free", "local"], model: value };
}

function describeRoute(who, { kinds, model }) {
  const names = { free: "free models", local: "the local model" };
  if (model) return `${who} on ${model} first, then on the others.`;
  return `${who} on ${names[kinds[0]]}${kinds[1] ? `, and on ${names[kinds[1]]} if that fails` : " only"}.`;
}

function drawRoute() {
  const box = $("route"), width = box.clientWidth, height = 290;
  if (!state || !width) return;
  const small = width < 560, still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const routes = { lead: order("lead"), helpers: order("helpers") };
  $("route-text").textContent = `${describeRoute("The lead agent works", routes.lead)} ${describeRoute("Its helpers work", routes.helpers)}`;
  const from = { lead: [small ? 34 : 70, 88], helpers: [small ? 34 : 70, 214] };
  const to = { free: [width - (small ? 62 : 130), 84, small ? 50 : 66], local: [width - (small ? 62 : 250), 218, small ? 42 : 50] };
  const color = { free: "var(--free)", local: "var(--local)" };
  const glow = (id, light, base) => svg("radialGradient", { id, cx: ".35", cy: ".3", r: ".8" },
    svg("stop", { offset: "0", "stop-color": light }), svg("stop", { offset: "1", "stop-color": base }));
  const nodes = [svg("defs", {}, glow("g-free", "#ffd0bf", "#ff7350"), glow("g-local", "#e3fffa", "#5cc9b9"), glow("g-agent", "#ffffff", "#b9cfd0"))];
  const count = { free: state.models.filter((m) => !m.local).length, local: state.models.filter((m) => m.local).length };
  for (const [who, { kinds }] of Object.entries(routes)) {
    kinds.forEach((kind, turn) => {
      const [x1, y1] = from[who], [x2, y2, r] = to[kind], bend = (x2 - x1) * .5;
      const d = `M${x1 + 24} ${y1} C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2 - r} ${y2}`;
      nodes.push(svg("path", { d, stroke: color[kind], class: turn ? "later" : "" }));
      if (turn || still) return;
      for (let i = 0; i < 9; i++) {
        const seconds = 3.4 + (i % 3) * .7;
        nodes.push(svg("circle", { r: 1.6 + (i % 3), fill: color[kind], opacity: .9 },
          svg("animateMotion", { path: d, dur: `${seconds}s`, begin: `${-i * .53}s`, repeatCount: "indefinite" })));
      }
    });
  }
  const used = new Set(Object.values(routes).flatMap((r) => r.kinds));
  for (const kind of ["free", "local"]) {
    const [x, y, r] = to[kind];
    nodes.push(svg("g", { opacity: used.has(kind) ? 1 : .35 },
      svg("circle", { cx: x, cy: y, r: r + 12, fill: color[kind], opacity: .13 }),
      svg("circle", { cx: x, cy: y, r, fill: `url(#g-${kind})` }),
      svg("text", { x, y: y - 1, "text-anchor": "middle", class: "on-body" }, kind === "free" ? "Free" : "Local"),
      svg("text", { x, y: y + 17, "text-anchor": "middle", class: "on-body sub" }, plural(count[kind], "model"))));
  }
  for (const [who, name] of [["lead", "Lead"], ["helpers", "Helpers"]]) {
    const [x, y] = from[who];
    const dots = who === "lead" ? [[0, 0, 20]] : [[-9, 7, 11], [10, 8, 11], [0, -9, 11]];
    nodes.push(...dots.map(([dx, dy, r]) => svg("circle", { cx: x + dx, cy: y + dy, r, fill: "url(#g-agent)" })),
      svg("text", { x, y: y + 42, "text-anchor": "middle" }, name));
  }
  box.replaceChildren(...nodes);
}

$("settings").addEventListener("submit", save);
$("discard").addEventListener("click", () => { draft.clear(); errors.clear(); render(); });
addEventListener("beforeunload", (event) => { if (draft.size) event.preventDefault(); });
const resized = new ResizeObserver(() => drawRoute());
resized.observe($("route"));

try {
  await signIn();
  state = await api("GET", "/api/settings");
  render();
  localModels = await api("GET", "/api/local-models").catch(() => []);
  if (localModels.length && !draft.has("local-model")) {
    $("row-local-model").replaceWith(row(setting("local-model")));
    mark("local-model");
  }
} catch (error) {
  notice([error.message]);
}
