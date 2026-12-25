// What the settings view does besides the settings: API keys, projects that may use free models, and add-ons. Each of these
// takes effect at once; what the terminal asks about is asked in a dialog first.

import { $, el, prose } from "./dom.js";
import { api } from "./server.js";

export const SECTIONS = [["keys", "API keys"], ["projects", "Projects"], ["addons", "Add-ons"]];

let setup, extras, afterwards = async () => {};
const said = new Map(); // row -> what its last action did: { text, isBad }

const list = (lines) => el("ul", {}, ...lines.map((line) => el("li", {}, ...prose(line))));
const button = (label, onclick, className = "act") => el("button", { type: "button", className, onclick }, label);
const upper = (text) => text ? text[0].toUpperCase() + text.slice(1) : text;

/** Asks in a dialog. True after the button that says yes. */
function ask(title, content, yes) {
  $("ask-title").textContent = title;
  $("ask-text").replaceChildren(...content);
  $("ask-yes").textContent = yes;
  $("ask").showModal();
  $("ask-no").focus();
  return new Promise((done) => {
    const end = (answer) => { $("ask-yes").onclick = $("ask-no").onclick = $("ask").oncancel = null; $("ask").close(); done(answer); };
    $("ask-yes").onclick = () => end(true);
    $("ask-no").onclick = () => end(false);
    $("ask").oncancel = (event) => { event.preventDefault(); end(false); };
  });
}

function say(id, text, isBad = false) {
  said.set(id, { text, isBad });
  const node = $(id)?.querySelector(".said");
  if (node) { node.replaceChildren(...prose(text)); node.classList.toggle("error", isBad); }
}

/** Runs one action of a row, and shows how things are afterwards. Nothing else can be pressed meanwhile. */
async function act(id, waiting, call) {
  say(id, waiting);
  $("access").inert = $("extras").inert = true;
  try {
    await call();
  } catch (error) {
    say(id, error.message, true);
  } finally {
    $("access").inert = $("extras").inert = false;
  }
}

const outcome = (id, answer, text) => say(id, answer.problem ? upper(answer.problem) : text, Boolean(answer.problem));

function row(id, title, help, side) {
  const last = said.get(id);
  return el("div", { className: "row", id },
    el("div", {}, el("p", { className: "name" }, title), ...help.map((part) => typeof part === "string" ? el("p", { className: "help" }, ...prose(part)) : part)),
    el("div", {}, ...side, el("p", { className: `said${last?.isBad ? " error" : ""}`, role: "status" }, ...prose(last?.text ?? ""))));
}

const section = ([id, name], intro, ...rows) => el("section", { id }, el("h2", {}, name), el("p", { className: "help" }, ...prose(intro)), ...rows);

// ---- API keys ----

function keyRow(p) {
  const id = `key-${p.name}`;
  const input = el("input", { type: "password", autocomplete: "off", spellcheck: false, placeholder: p.is_stored ? "Paste a new key to replace it" : "Paste the key", "aria-label": `API key for ${p.label}` });
  const store = () => {
    if (!input.value.trim()) return input.focus();
    act(id, "Storing the key. A restart of the gateway can take two minutes.", async () => {
      const answer = await api("PUT", `/api/keys/${p.name}`, { value: input.value });
      setup = answer;
      outcome(id, answer, "Stored. Test it to see if it works.");
      drawAccess();
      await afterwards();
    });
  };
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") store(); });
  const buttons = [button(p.is_stored ? "Replace" : "Store", store)];
  if (p.is_stored) {
    buttons.push(button("Test", () => act(id, "Asking each model for one word.", async () => {
      const answer = await api("POST", `/api/keys/${p.name}/test`);
      const failed = answer.done.filter((one) => one.problem);
      outcome(id, answer, failed.length ? failed.map((one) => `${one.model}: ${one.problem}`).join("; ") : "It works.");
      if (failed.length) $(id).querySelector(".said").classList.add("error");
    })), button("Remove", async () => {
      if (!await ask(`Remove the key for ${p.label}?`, [el("p", {}, `The gateway stops using ${p.models.join(", ")}. The key stays valid at ${p.label} until you delete it there.`)], "Remove the key")) return;
      act(id, "Removing the key.", async () => {
        const answer = await api("DELETE", `/api/keys/${p.name}`);
        setup = answer;
        outcome(id, answer, "Removed.");
        drawAccess();
        await afterwards();
      });
    }));
  }
  const link = el("p", { className: "help" }, el("a", { className: "link", href: p.url, target: "_blank", rel: "noopener noreferrer" }, "Get a key"));
  return row(id, p.is_stored ? `${p.label}: key stored` : p.label, [`Limits: ${p.limits}`, `Your data: ${p.data}`, link], [input, el("div", { className: "acts" }, ...buttons)]);
}

/** A stored key without a provider here: a model in models.json can use it. */
function otherKeyRow(name) {
  const id = `key-${name}`;
  const remove = button("Remove", async () => {
    if (!await ask(`Remove the key ${name}?`, [el("p", {}, "A model in your models.json that uses it stops working.")], "Remove the key")) return;
    act(id, "Removing the key.", async () => {
      setup = await api("DELETE", `/api/keys/${encodeURIComponent(name)}`);
      drawAccess();
      if (setup.problem) outcome(id, setup);
      await afterwards();
    });
  });
  return row(id, `${name}: key stored`, ["None of the providers above uses it. It works only with a model that you added to `models.json` yourself."], [el("div", { className: "acts" }, remove)]);
}

// ---- projects ----

const receivers = () => setup.receivers.length ? list(setup.receivers) : el("p", {}, "No free model has a key yet.");

async function answer(id, folder, value) {
  const shown = setup.receivers;
  if (value && !await ask("Allow free models here?", [
    el("p", {}, el("code", {}, folder)),
    el("p", {}, "This covers the folder and everything below it. These providers get your prompts and the code an agent reads there:"),
    receivers(),
    el("p", {}, "Free providers you add later get it too."),
  ], "Allow")) return;
  await act(id, "Saving.", async () => {
    const result = await api("PUT", "/api/projects", { folder, answer: value, shown });
    setup = result;
    outcome(id, result, value === null ? "Forgotten." : "Saved.");
    drawAccess();
    if (!result.problem) await loadExtras();
  });
}

function projectRow(p, number) {
  const id = `project-${number}`;
  const state = p.allowed ? (p.answer === null ? "Free models are allowed by a folder above it." : "Free models are allowed.")
    : p.answer === false ? "Free models are not allowed." : "Not answered yet, so free models are not allowed.";
  const help = [p.exists ? state : "This folder is not there any more.", ...(p.check ? [`Its tests: \`${p.check}\` (changed with \`notostack add\`)`] : [])];
  const buttons = [];
  if (p.exists && !p.allowed) buttons.push(button("Allow", () => answer(id, p.path, true)));
  if (p.exists && p.answer !== false) buttons.push(button("Don't allow", () => answer(id, p.path, false)));
  if (p.answer !== null) buttons.push(button("Forget the answer", () => answer(id, p.path, null)));
  const parts = p.path.split(/[\\/]/).filter(Boolean);
  const last = said.get(id), watch = el("a", { className: "link", href: `#live/${encodeURIComponent(p.path)}` }, "Watch live");
  return el("li", { id }, el("p", { className: "name" }, parts.at(-1) ?? p.path), el("p", { className: "path", title: p.path }, p.path),
    ...help.map((line) => el("p", { className: "help" }, ...prose(line))), ...(p.exists ? [watch] : []), el("div", { className: "acts" }, ...buttons),
    el("p", { className: `said${last?.isBad ? " error" : ""}`, role: "status" }, ...prose(last?.text ?? "")));
}

function newProject() {
  const input = el("input", { type: "text", autocomplete: "off", spellcheck: false, placeholder: "/home/you/project", "aria-label": "Folder of the project" });
  const add = (value) => input.value.trim() ? answer("project-new", input.value.trim(), value) : input.focus();
  return row("project-new", "Another project", ["The whole path of its folder."], [input,
    el("div", { className: "acts" }, button("Allow", () => add(true)), button("Don't allow", () => add(false)))]);
}

function drawAccess() {
  $("access").replaceChildren(
    section(SECTIONS[0], "Free models need a key from their provider. Keys are kept in the keychain of this computer, and this page never shows them.", ...(setup.keys_problem ? [el("p", { className: "error" }, ...prose(setup.keys_problem))] : []), ...setup.keys.map(keyRow), ...setup.other_keys.map(otherKeyRow)),
    section(SECTIONS[1], "Free models run at other companies, so notostack uses them only in projects where you allow it. Local models and Claude are not affected.",
      newProject(), el("ul", { className: "boxes" }, ...setup.projects.map(projectRow))));
}

// ---- add-ons ----

const VERBS = { on: "Turn on", off: "Turn off", remove: "Remove" };
const verb = (action, state) => action === "on" ? { "not installed": "Install", "update available": "Update" }[state] ?? VERBS.on : VERBS[action];

async function change(id, addon, place, action) {
  const label = verb(action, place.state), path = `/api/addons/${addon.name}/${action}`;
  await act(id, "Looking at what this would do.", async () => {
    const found = await api("POST", `${path}/plan`, { folder: place.project });
    if (found.problem) return outcome(id, found);
    say(id, "");
    const plan = found.done, terms = plan.license;
    const content = [el("p", {}, "This will:"), list(plan.lines)];
    if (terms) content.push(el("p", {}, `${terms.tool} has the license ${terms.license}. `, el("a", { className: "link", href: terms.url, target: "_blank", rel: "noopener noreferrer" }, "Read it")));
    $("access").inert = $("extras").inert = false;
    if (!await ask(`${label} ${addon.title.split(":")[0]}`, content, terms ? `Accept the license and ${label.toLowerCase()}` : label)) return;
    $("access").inert = $("extras").inert = true;
    say(id, "Working on it. A download can take some minutes.");
    const answer = await api("POST", path, { folder: place.project, shown: plan });
    extras = answer;
    outcome(id, answer, upper(answer.done[0]?.split(": ").slice(1).join(": ")));
    drawExtras();
    await afterwards();
  });
}

function addonRow(addon) {
  const id = `addon-${addon.name}`;
  const places = addon.places.filter((place) => place.state !== "not for this computer" || !addon.per_project);
  const pick = addon.per_project && places.length ? el("select", { "aria-label": `Project for ${addon.title}` }, ...places.map((place, i) => el("option", { value: i }, place.project))) : null;
  const under = el("div");
  const draw = () => {
    const place = places[pick ? Number(pick.value) : 0];
    under.replaceChildren(...(place ? [el("p", { className: "state" }, `${upper(place.state)}${place.note && !addon.per_project ? ` (${place.note})` : ""}`),
      el("div", { className: "acts" }, ...place.actions.map((action) => button(verb(action, place.state), () => change(id, addon, place, action))))]
      : [el("p", { className: "state" }, "Set up per git repository. Add a project above first.")]));
  };
  pick?.addEventListener("change", draw);
  draw();
  return row(id, addon.title, [addon.about], [...(pick ? [pick] : []), under]);
}

function drawExtras() {
  $("extras").replaceChildren(section(SECTIONS[2], "Optional tools, skills and plugins. Your own ones are added with `notostack addons add`.",
    ...extras.warnings.map((line) => el("p", { className: "error" }, line)), ...extras.addons.map(addonRow)));
}

async function loadExtras() {
  extras = await api("GET", "/api/addons");
  drawExtras();
}

/** Fetches and draws it all. `whenChanged` runs after a change that the settings can depend on. */
export async function openSetup(whenChanged) {
  afterwards = whenChanged;
  for (const [box, [id, name], load] of [
    ["access", SECTIONS[0], async () => { setup = await api("GET", "/api/setup"); drawAccess(); }],
    ["extras", SECTIONS[2], loadExtras],
  ]) {
    await load().catch((error) => $(box).replaceChildren(el("section", { id }, el("h2", {}, name), el("p", { className: "error" }, error.message))));
  }
}
