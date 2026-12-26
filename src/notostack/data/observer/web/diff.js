// Changed files as git shows them: a header with the path and the counts, then numbered lines, added ones green, removed ones red.

import { el } from "./dom.js";

const FIRST = 40; // lines shown before "Show all"
const CONTEXT = 3; // unchanged lines around a change
const MAX_CELLS = 250_000; // above it, comparing two texts line by line takes too long

/** The lines of a unified diff as { sign, text, old, now }. The sign "@" is a place in the file, "f" the name of a file. */
export function parseDiff(diff) {
  const found = [], lines = diff.replace(/\n$/, "").split("\n");
  let old = 0, now = 0;
  lines.forEach((line, i) => {
    const place = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (place) { [old, now] = [Number(place[1]), Number(place[2])]; found.push({ sign: "@", text: line }); }
    else if (line.startsWith("--- ") && lines[i + 1]?.startsWith("+++ ")) found.push({ sign: "f", text: (lines[i + 1] === "+++ /dev/null" ? line : lines[i + 1]).slice(4).replace(/^[ab]\//, "") });
    else if (line.startsWith("+++ ") && lines[i - 1]?.startsWith("--- ")) return;
    else if (line[0] === "+") found.push({ sign: "+", text: line.slice(1), now: now++ });
    else if (line[0] === "-") found.push({ sign: "-", text: line.slice(1), old: old++ });
    else if (line[0] === "\\") return; // "No newline at end of file"
    else found.push({ sign: " ", text: line.slice(1), old: old++, now: now++ });
  });
  return found.filter((line) => line.sign === "f").length > 1 ? found : found.filter((line) => line.sign !== "f");
}

/** What changed between two texts. Without a log of the place, the lines have no numbers. */
export function compare(before, after) {
  const [one, two] = [before, after].map((text) => text ? text.replace(/\n$/, "").split("\n") : []);
  let start = 0, end = 0;
  while (start < Math.min(one.length, two.length) && one[start] === two[start]) start++;
  while (end < Math.min(one.length, two.length) - start && one.at(-1 - end) === two.at(-1 - end)) end++;
  const a = one.slice(start, one.length - end), b = two.slice(start, two.length - end), found = [];
  const line = (sign) => (text) => ({ sign, text });
  if (a.length * b.length > MAX_CELLS) found.push(...a.map(line("-")), ...b.map(line("+")));
  else {
    const best = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1)); // the longest common rest
    for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) best[i][j] = a[i] === b[j] ? best[i + 1][j + 1] + 1 : Math.max(best[i + 1][j], best[i][j + 1]);
    let i = 0, j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) { found.push(line(" ")(a[i++])); j++; }
      else if (i < a.length && (j === b.length || best[i + 1][j] >= best[i][j + 1])) found.push(line("-")(a[i++]));
      else found.push(line("+")(b[j++]));
    }
  }
  return [...one.slice(Math.max(0, start - CONTEXT), start).map(line(" ")), ...found, ...one.slice(one.length - end).slice(0, CONTEXT).map(line(" "))];
}

export const allNew = (text) => text.replace(/\n$/, "").split("\n").map((line, i) => ({ sign: "+", text: line, now: i + 1 }));

/** Plain text as lines. Numbers that a tool wrote before each line go to the margin. */
export function plainLines(text) {
  const lines = text.replace(/\n+$/, "").split("\n"), numbered = lines.map((line) => /^\s*(\d+)[\t|→](.*)$/.exec(line));
  const isNumbered = numbered[0] && numbered.filter(Boolean).length > lines.length * .8;
  return lines.map((line, i) => isNumbered && numbered[i] ? { sign: "", text: numbered[i][2], now: numbered[i][1] } : { sign: "", text: line });
}

const CLASSES = { "+": "plus", "-": "minus", "@": "place", f: "name" };

/** Lines in one block. A long block is folded; of a command's output, the end is what counts. */
export function linesNode(lines, { first = FIRST, keepsEnd = false } = {}) {
  const box = el("div", { className: "lines", dir: "ltr" });
  const hasOld = lines.some((line) => line.old), hasNow = lines.some((line) => line.now), hasSign = lines.some((line) => line.sign === "+" || line.sign === "-");
  const node = ({ sign, text, old, now }) => {
    if (sign === "@" || sign === "f") return el("div", { className: CLASSES[sign] }, text);
    const row = el("div", { className: CLASSES[sign] ?? "" });
    for (const [has, number] of [[hasOld, old], [hasNow, now]]) if (has) row.append(el("i", { ariaHidden: "true" }, String(number ?? "")));
    if (hasSign) row.append(el("i", { className: "sign" }, sign));
    row.append(el("span", {}, text || " "));
    return row;
  };
  if (lines.length <= first + 5) { box.append(...lines.map(node)); return box; }
  const button = el("button", { type: "button", className: "more", onclick: () => box.replaceChildren(...lines.map(node)) }, `Show all ${lines.length} lines`);
  box.append(...(keepsEnd ? [button, ...lines.slice(-first).map(node)] : [...lines.slice(0, first).map(node), button]));
  return box;
}

export const counts = (added, removed) => [
  ...(added ? [el("span", { className: "count plus" }, `+${added}`)] : []), ...(removed ? [el("span", { className: "count minus" }, `−${removed}`)] : [])];
