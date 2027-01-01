# What we would like to do

This is the list of wishes for notostack. Nothing here is a promise, and there are no dates. What works today is in [STATUS.md](STATUS.md).

**First comes [hardening](HARDENING.md)** (decided 2026-12-30): what exists becomes reliable and uses less of the Claude plan. The wishes below come after it, unless the table says that they are a part of it.

The long-term goal: agents and models of different makers work together as one system that does whole jobs on its own, for programming and for other work, with you in control of cost, privacy and the final result.

**How to read it.** *Decided* means that the owner wants it, not that the details are settled. *Wanted* means that it was asked for and still needs a design. *Suggestion* means that it was proposed and nobody has decided. To work on something, open an issue first, so that two people do not build the same thing. The [rules for contributions](../CONTRIBUTING.md#rules) apply.

| Area | State |
|---|---|
| [Local model servers](#local-model-servers) | wanted |
| [Any model address, and Hugging Face](#any-model-address-and-hugging-face) | wanted |
| [System One: the small model first](#system-one-the-small-model-first) | wanted; a trial is part 5 of [hardening](HARDENING.md) |
| [Fewer tokens for MCP and tools](#fewer-tokens-for-mcp-and-tools) | wanted |
| [Chat apps, Odysseus first](#chat-apps-odysseus-first) | wanted |
| [Web search and your documents](#web-search-and-your-documents) | wanted |
| [A shared knowledge base in Obsidian](#a-shared-knowledge-base-in-obsidian) | decided |
| [Every agent uses notostack](#every-agent-uses-notostack) | decided |
| [More agents and specialist models](#more-agents-and-specialist-models) | decided: through contributors |
| [Work other than programming](#work-other-than-programming) | wanted |
| [Better results from free models](#better-results-from-free-models) | wanted; mostly parts 2 and 4 of [hardening](HARDENING.md) |
| [Proof and installation](#proof-and-installation) | suggestions; the report is part 3 of [hardening](HARDENING.md) |

## Local model servers

Ollama, LM Studio, llama.cpp and vLLM should work as well as llama-swap does.

- [ ] Find each server by itself, and use several at the same time.
- [ ] Read the real context window from the server. Today it is a setting, and Ollama can use a smaller window than the agents are told.
- [ ] Test the models of every server with `notostack models --check`. Today it tests those of llama-swap or a server set up in its place, and skips Ollama.
- [ ] Use all models of an Ollama without writing `models.json`.
- [ ] Try a handover to Hermes with an Ollama model.

## Any model address, and Hugging Face

- [ ] Describe a model by its address, its format, its key and its cost, also when the address does not speak OpenAI's format. LiteLLM does the translation.
- [ ] Models from Hugging Face, run on your own computer or hosted by Hugging Face.
- [ ] *Suggestion:* a group for paid providers, off by default and only with a limit that the user sets.

## System One: the small model first

A small, fast model does the routine calls, and a strong model does the hard ones.

- [ ] One rule for all agents that says when a task moves up: after a failed check, a repeated step or too much time.
- [ ] Use it for work other than programming too.
- [ ] Record what the sorting costs and what it saves.
- [ ] Try Laya, a small open model that only picks among given answers, beside the present way and without any effect at first ([why with care](HARDENING.md#5-a-small-decision-model-as-an-observer-first)).

## Fewer tokens for MCP and tools

Claude Code already loads MCP tools on demand, so this is about the rest.

- [ ] Give each project only the MCP servers that it needs.
- [ ] Let a helper do the work with large MCP results and return a short answer.
- [ ] [CLI-Anything](https://github.com/HKUDS/CLI-Anything) for programs without a command line of their own. *Suggestion:* as an optional add-on, measured before it is recommended.

## Chat apps, Odysseus first

Any chat app should be able to use the gateway, its models and its limits. [Odysseus](https://github.com/odysseus-dev/odysseus) is the first one to support, because it already has chat, documents, email, a calendar and research, which notostack then does not have to build.

- [ ] A safe way for an app in Docker to reach the gateway, which listens on `127.0.0.1` only.
- [ ] A key and limits for each chat app.
- [ ] A rule for free models in a chat. Today the question is asked per project folder, and a chat has none.
- [ ] Nothing in the core that works with Odysseus only.

## Web search and your documents

- [ ] Agents use the web search of Odysseus, which runs on SearXNG.
- [ ] Agents search your documents (RAG) through Odysseus. For this, Odysseus needs a read-only search address for other agents.
- [ ] Open question: does notostack need a small RAG system of its own? *Suggestion:* only as an add-on for people without Odysseus.

## A shared knowledge base in Obsidian

With several agents, each one learns things that the others do not know. They get one shared [Obsidian](https://obsidian.md) vault. It is a folder of Markdown files, so the agents need no running app. It is decided for all agents, and comes after hardening; the date is open.

- [ ] The installer sets up the vault for every agent. Since 2027-01-01 it does for Claude Code, with short notes from each session in `<home>/vault`.
- [ ] An index that is short enough to read each time. An agent opens only the notes that it needs.
- [ ] Each note says who wrote it, when, and whether the user confirmed it.
- [ ] One change at a time, with a history that can be undone.
- [ ] Private notes never go to models outside the computer. Keys and passwords are never written.

## Every agent uses notostack

Nobody should have to remind an agent to use notostack.

- [ ] The installer sets up a check that can refuse an action, for every agent that has such hooks: Claude Code, Hermes and Codex CLI. Today only Claude Code has one.
- [ ] Notice work that becomes large only after the first message.
- [ ] Say so when no model could sort a message and the agent went on alone.
- [ ] Only the user can switch the rule off, and its state is always visible.
- [ ] Small jobs stay with the agent, because handing them over [cost more in our trial](../README.md#what-our-tests-showed).

## More agents and specialist models

There are more agents and specialist models than we can test. Contributors add the ones they use.

- [ ] A way to add an agent that takes part in handovers without a change in the core. Today an [add-on](ADDONS.md) can give a new agent rules and tools, but not handovers.
- [ ] An add-on says what its agent or model is good at, so that notostack can choose it.
- [ ] One short automatic test for every added agent, and a list that says who tested it, with which version and when.
- [ ] *Suggestion:* OpenCode, Goose, Gemini CLI and Qwen Code as the next agents. One with a plan of its own adds a limit of its own, so it comes before one that only shares the gateway.

## Work other than programming

All our trials so far were programming tasks.

- [ ] A set of everyday tasks with results that can be checked, for example research with sources, a summary of a long document, cleaning a table, planning a week, or a text with fixed requirements.
- [ ] Sort work by more than files and modules.
- [ ] Whole jobs that run on their own, with a stop for the user before anything that cannot be undone.

## Better results from free models

Free and local models should do a larger share of the work.

- [ ] *Suggestion:* check the work of free models automatically before anyone relies on it.
- [ ] *Suggestion:* record what each model is good at, and choose by that.
- [ ] *Suggestion:* test a local model again when its settings change.
- [ ] *Suggestion:* let several agents build separate parts of a job at the same time.

## Proof and installation

- [ ] *Suggestion:* a report of what notostack saved, next to what it cost. No saving on a whole bill has been measured yet.
- [ ] *Suggestion:* test the installation on clean machines with Linux, macOS and Windows, with the real agents.
