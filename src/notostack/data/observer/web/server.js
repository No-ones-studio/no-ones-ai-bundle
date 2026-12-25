// The connection to `notostack observe`: the key, the calls, and the live stream of what the agents do.

let key = "";

export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method, headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("The observer is not running any more. Open notostack again from the app menu, or with `notostack observe`.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail[0].toUpperCase() + data.detail.slice(1) : `The observer answered with error ${response.status}.`);
  return data;
}

export async function signIn() {
  const given = new URLSearchParams(location.hash.slice(1));
  if (given.has("key") || given.has("once")) history.replaceState(null, "", location.pathname + (given.has("view") ? `#${given.get("view")}` : ""));
  if (given.has("once")) key = (await api("POST", "/api/session", { key: given.get("once") })).key;
  else key = given.get("key") ?? sessionStorage.getItem("key") ?? "";
  if (!key) throw new Error("Open notostack from the app menu, or with `notostack observe`.");
  sessionStorage.setItem("key", key);
}

/**
 * Calls `tell({ agents, events })` at every change, until the page closes: `agents` is a Map of all agents by id, `events`
 * holds only what is new. `trouble(text)` gets the reason while there is no connection, then "". See docs/OBSERVER.md.
 */
export async function follow(tell, trouble = () => {}) {
  const agents = new Map();
  let number = 0;
  while (true) {
    try {
      const response = await fetch(`/api/live?since=${number}`, { headers: { Authorization: `Bearer ${key}` } });
      if (response.status === 401) return trouble("This page is from an earlier start. Open notostack again from the app menu, or with `notostack observe`.");
      if (!response.ok) throw new Error();
      trouble("");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      for (let rest = "", part = await reader.read(); !part.done; part = await reader.read()) {
        const lines = (rest + part.value).split("\n");
        rest = lines.pop();
        for (const line of lines) {
          const news = JSON.parse(line);
          number = news.number;
          for (const id of news.gone) agents.delete(id);
          for (const agent of news.agents) agents.set(agent.id, agent);
          tell({ agents, events: news.events });
        }
      }
    } catch { /* the observer stopped: try again below */ }
    trouble("The observer is not running any more. Open notostack again from the app menu, or with `notostack observe`.");
    await new Promise((done) => setTimeout(done, 3000));
  }
}
