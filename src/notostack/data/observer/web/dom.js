// Small helpers for the page.

export const $ = (id) => document.getElementById(id);

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

/** Text in which `backticks` mark code. */
export const prose = (text) => text.split("`").map((part, i) => i % 2 ? el("code", {}, part) : part);
