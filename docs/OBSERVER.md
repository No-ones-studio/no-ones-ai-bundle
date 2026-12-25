# The observer's live data

What a page of `notostack observe` gets, and where it comes from. Code: `activity.py` reads, `observer_server.py` serves, `data/observer/web/server.js` receives.

## In the page

```js
import { signIn, follow } from "./server.js";
await signIn();
follow(({ agents, events }) => { /* agents: a Map of all by id; events: only the new ones, oldest first */ });
```

The first call brings the last 24 hours: every agent, and up to 5,000 events. After that there is one call about every half second in which something happened. `follow` connects again by itself. Sort events by `time` for a replay: something can become known late.

`GET /api/live?since=NUMBER` gives the same as lines of JSON: `{"number", "agents", "gone", "events"}`. `agents` holds those that changed, whole. `gone` holds ids to remove.

`app.js` holds the views, the panels and the timeline, `scene.js` the 3D view, `steps.js` the details of a step, `diff.js` changed files as git shows them, `settings.js` the settings, `setup.js` API keys, projects and add-ons. The page loads nothing from other servers: Three.js and the fonts are beside it.

## Agent

| Field | Meaning |
| --- | --- |
| `id`, `parent` | `parent` is the id of the agent that started it, or null. It can name an agent that is not in the list |
| `tool` | `claude-code` or `hermes` |
| `kind` | `session` (a person talks to it), `subagent`, or `handover` (`notostack delegate`) |
| `title` | the conversation's name, or the start of its task |
| `folder`, `model` | where it works, and on which model |
| `project` | the git repository around `folder` (for a worktree, the repository it belongs to), else `folder` |
| `source` | who pays: `{"kind", "provider", "model"}`, see below |
| `state` | `working`, `waiting` (for an agent it started), `idle` (finished its turn), `done`, `failed` |
| `started`, `updated`, `ended` | seconds since 1970; `ended` is null until `done` or `failed` |
| `now` | the last thing it did, one line |
| `tokens` | `input`, `output`, `cache_read`, `cache_write` so far |

`source.kind`: `claude` (the Claude plan), `free`, `local`, `mixed` (`notostack-auto` and `notostack-helper` pick free or local models by themselves, and no log says which one answered), `other` (an API key, or a provider set up in Hermes).

## Event

`{"id", "time", "agent", "type", "name", "text", "ok", "to", "tokens", "output", "call", "added", "removed"}`. `text` is one line of at most 300 characters. `tokens` is the agent's total at that moment, `output` the part of it that it wrote. `added` and `removed` count the lines that an edit changed, on its `result`. A `tool` and its `result` have the same `call`.

`GET /api/step/ID` gives the whole step: `{"full"}` is a text, for `tool` the arguments of the call, or for a `result` with parts an object: `output`, `diff` (unified, with line numbers) and `created` from Claude Code, and what the tool answered from Hermes. Each text in it is cut at 20,000 characters. The last 5,000 events are kept.

| `type` | Meaning |
| --- | --- |
| `prompt` | the agent got a task or a message |
| `text` | it wrote something |
| `tool` | it calls the tool `name`; `text` says on what |
| `result` | the tool `name` answered; `ok` is false for an error |
| `handoff` | `agent` started the agent `to`; `text` is the task |
| `return` | `agent` ended and reports to the agent `to` |
| `end` | a handed-over task ended |

## Where it comes from

- **Claude Code:** its transcripts in `~/.claude/projects`.
- **Hermes:** its database `state.db`, opened read-only, also those of its profiles.
- **`notostack delegate`:** logs in `<home>/runs`, since neither agent keeps one of these runs. They hold each text, tool call and result up to 20,000 characters, are readable by you only, and are removed by the next `delegate` after 7 days.

## What cannot be seen

- That Claude Code waits for a permission. The agent stays `working`.
- Which model answered behind `mixed`, for a session of Hermes. For a handed-over task it is known at the end.
- For Hermes, the tokens at a past moment: it keeps only the total, so events from before the observer started carry today's total.
- An agent that was killed. It counts as `working` until it was quiet for 15 minutes.
- A handover's parent when a subagent of Claude Code made it: it is shown under the main conversation.
- Codex. It is not read yet.
