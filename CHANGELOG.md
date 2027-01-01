# Changelog

## Unreleased

Each task gets as much thinking as it needs, and quick models lead less often. Tried with real models on one computer (docs/STATUS.md); no saving has been measured.

Upgrade notes: run `notostack install` once, then restart the gateway and open Claude Code and Hermes sessions.

- **Each task gets the effort it needs** (setting `thinking`: `by-task`). A small model says how hard a handed-over task is, Hermes says it for each subagent, and a second try after a failing check thinks longer. It counts for NVIDIA's models, which thought for minutes per step at their own default, and for what notostack lets Claude do. Claude's `Explore` subagents think briefly. `notostack delegate --thinking` sets it for one task.
- **The quick edition of a model** (flash, mini, nano, lite, small, tiny) leads a whole piece of work only when no larger one is ready.
- A handed-over Hermes without a shell tells its subagents that they cannot run tests, must not report one as passed, and must not leave trial scripts behind.
- **The check gives local models more room:** 16,000 tokens and 450 seconds, because a large one can think longer than the old limit before it answers. An answer cut off at the limit, or none in time, no longer removes a model that passed before.
- **`notostack models --check` brings the new list to Codex and Hermes** where they are connected. Before, they saw newly usable models only after another `notostack install`.
- **Whoever finds a fault fixes it.** After a report of Hermes, Claude's first edit is asked once to hand the fix to Hermes instead. Claude's notes and the advice say the same, and that a failed run is started once more.
- **A slow start of Hermes is tried again**, up to 3 times, instead of ending the run.
- **The message sorter no longer fails silently:** Claude is told, the log records the model and the reason, `notostack doctor` warns after three failures in a row, and `sort-seconds` is 20 instead of 10.
- **A free model that goes silent in the middle of an answer is cut after 2 minutes**, and the progress line says how long nothing new came.
- **A stopped run is closed:** it gets an end in its log and leaves no copy behind, at once or at the next `delegate`.
- The short question that sorts a message or judges a task no longer makes a provider look busy, so the next task goes to the best one.
- **The live page is live.** Finished agents leave the picture and the list, which keeps them under "Finished". Before, the last one always stayed, and on a page that nobody touched for two minutes the leaving ones stood still. A stopped handover or a closed Claude Code window is shown as stopped at once, and no longer as working for 15 minutes. Each agent carries a tag: Working, Waiting, Done, Failed, Stopped or "No sign" (nothing heard for 15 minutes), and a paused page says so at the top. The page says how old the last step is, and how long an agent at work has been silent.
- On the page, a handed-over task stays "Working" while its process lives, and Claude stays "Waiting" until it has read the result.
- **An open page stays connected when notostack is updated.** Before, it kept the last picture until it was opened again. It also notices a connection that went silent, for example after the computer slept.
- **[The next phase is hardening](docs/HARDENING.md)**: a plan, compared with the code, for a tool that is reliable and uses less of the Claude plan. Its first piece is built, the next line.
- **A handover's result can be read in one go:** `notostack delegate --apply` also prints the change, new files included, when it is text and not longer than 12,000 characters. The advice to Claude says to read that once, and not to repeat a check that succeeded. In three sessions before and three after, no saving was shown ([numbers](docs/CONTEXT_COST.md#printing-the-change-after-a-handover-six-sessions)).
- **A handed-over change is reviewed by a fresh Claude before it reaches your files** (new setting `handover-review`: `haiku`, `sonnet`, `opus` or `off`). It compares the change with the task, Hermes gets one try at what it finds, and the long conversation is told the result instead of reading everything again: one line for each part of a plan without a fault, and the whole reports stay in `<home>/delegate`. It uses a little of your Claude plan.
- **Helpers report in a fixed, short form:** whether it is done, what is open, and one line for each changed file; for a reading task only the findings. A plan's result names the open points of a part also when that part takes one line.
- **A new Claude Code session knows what the last ones did.** In projects of `notostack add`, the start of Claude's last answer is kept as a short note in `<home>/vault`, and a new session gets one line for each of the last ten (new setting `session-notes`, on with `cooperate`). In three sessions that went on with an earlier one it cost 25% less ([numbers](docs/CONTEXT_COST.md#a-note-from-the-last-session-six-sessions)).
- **A replay of 57 real sessions found no context size at which a handoff pays**, so `handoff-at` stays off ([numbers](docs/CONTEXT_COST.md#on-context-size-option-off)). What a new session loads is [listed](docs/CONTEXT_COST.md#what-a-new-session-loads) too.
- **A handed-over change is checked before it reaches your files.** `delegate --apply` runs the project's check in the copy and lets the agent repair there, Hermes at most twice. A change that still fails is not applied, and its patch is kept; before, it was already in the files. Handovers at the same time join one after the other, each checked again on top of the last, and two that change the same lines are reported, not mixed. A killed run leaves no copy and no half of a change ([how it works](docs/AGENTS.md#what---apply-does)).
- **Private files stay out of handed-over work.** A `.notoignore` in the project, written like `.gitignore`, and a built-in list (`.env`, `*.pem`, `*.key` and others) name what never goes into the copy of an agent, also when it is tracked or the task names it.
- **Keys are taken out of what is sent:** of the copy, of the prompts, and of every request through the gateway. Only forms that providers give their keys are found, not passwords.
- **New setting `sandbox`** (Linux, off by default): Hermes and the project's check then see only the copy and the installed programs, and Hermes reaches only the gateway. [What each agent is kept from](docs/AGENTS.md#what-an-agent-is-kept-from), and what is only advised, is in one table.
- **The report says how full your Claude plan is, and where each number comes from.** `notostack report` shows the used share of the 5-hour and weekly limits as Claude Code reports it (`notostack statusline` reads it from the status line), and marks every number as reported, counted or estimated.
- **Each handed-over task leaves one line in a log**, without its text: models, tries, repairs, the check's result, the size of the change, how it ended, and how long it worked, checked, repaired and waited. The report sums them up and names the slowest.
- **Tasks that start at the same moment no longer pass a model's limit together.** Each reserves what it may use before it starts, and a crash leaves nothing reserved. A run can still pass a token limit by the length of its own last answer, which nobody knows before.
- **`notostack models --check` finds your local servers by itself:** Ollama, llama-swap, llama.cpp, LM Studio and vLLM, several at once, each with the context window that it really uses. A model that passes works without editing a list.
- **New setting `pace`:** `fast`, `balanced` (default) or `saving`. More of your messages go to Hermes as the 5-hour or weekly limit of the Claude plan fills.
- **A large job in several parts goes in one command.** `notostack plan run` takes the parts as data, refuses a plan with circles, missing parts or a file with two owners at the same time before anything starts, runs side by side what does not depend on another part, and gives one result. `delegate --only PATH` throws away what a task changes besides its own files.
- **`notostack report --session`** shows what each message of one Claude Code session cost at list price, and how much of that is the start of the session. In the hand test that start was 73% of Claude's cost ([numbers](docs/CONTEXT_COST.md)).
- **New optional add-on `developer-toolkit`**, by [m3hd-i](https://github.com/m3hd-i): seven local MCP servers for project structure, notes, errors and data files, in Claude Code, Codex, OpenCode, VS Code and Hermes (Linux). `notostack addons on developer-toolkit`; off by default, and no saving has been measured.

## v0.13.1 - 2026-12-27, patch

More of the work goes to free and local models, and a handed-over task no longer ends with the first model that fails. Tried twice with real NVIDIA, Z.ai and local models on one computer (docs/STATUS.md); no saving has been measured.

Upgrade notes: run `notostack install` once to get the wider hook and the refreshed notes, then `notostack models --check`, and restart open Claude Code and Hermes sessions.

- **Another model goes on when one breaks off.** Up to three gateway models try a task handed to Hermes, in the same copy and from the files that are there. In a first real project 8 of 19 handovers had failed, each one started with `--model`, which used that model alone. `--model` now names the one that begins, and a line says so when another one did the work.
- **A model that repeats the same call is replaced.** When Hermes marks a call as a repeat, the gateway goes on with another model, and after four repeats in a row it takes the tools away, so that the agent ends with an answer. In a trial a subagent wrote one file again and again until the 25 minutes were over.
- **New model names `notostack-auto:MODEL`:** that model first, the others when it fails.
- **A handed-over Hermes can use subagents** on free and local models (setting `delegate-subagents`). `notostack observe` shows them.
- **Claude's own subagents:** when Claude wants to start a general one, a hook asks it once to give the task to Hermes; the same call again goes through (setting `agents-to-hermes`). A message that asks for free or local models is now handed over whatever its size.
- **NVIDIA's models think shortly before each step** (setting `thinking`), because at their own default some thought for minutes. Providers that allow only a few requests a day (OpenRouter, Gemini) come after NVIDIA and Z.ai.
- **`notostack models --check` tests the models of a llama-swap too**, and `notostack models` shows the file behind each name. The strongest local model is tried first. While one local model works for a subagent, the next task goes to a free one.
- A free model that did not answer in the check stays in the list, after those that did, and keeps its last good result. A model gets 150 seconds for the check instead of 60.
- `notostack delegate`: 25 minutes instead of 9 (`delegate-seconds`), so agents run it in the background; a line each minute says what the other agent and its subagents do; `--include PATH` puts files that are new to git into the copy; a note above the report says when the agent could not run anything; git's lock is waited for instead of failing.
- While Claude's edits wait for Hermes, it can run the notostack commands that only show something.
- `notostack observe` shows a finished Claude subagent as done. Newer Claude Code versions end one in a way that looked like work for 15 more minutes.
- **[What we would like to add](docs/PLANS.md)**, and where you can help. CONTRIBUTING.md links to it.

## v0.13.0 - 2026-12-26, minor

Large work goes to free and local models first and Claude reviews it, a page in the browser shows the agents live and holds every setting, and the README is short.

Upgrade notes: run `notostack install` once to get the new hooks, the page and the refreshed notes, then restart open Claude Code and Hermes sessions. To keep deciding by yourself what goes to Hermes: `notostack settings hand-over advice`.

- **A short README** with pictures of what notostack does. The details moved, unchanged, to `docs/`: INSTALL, AGENTS, MODELS, SETTINGS, MEASURING and STATUS.
- **The same way of working, whether you start in Claude Code or in Hermes.** In Claude Code, a free or local model reads each longer message and finds the ones that hold a large piece of work. That work goes to Hermes first: Claude cannot edit the project until the handover has ended, or you write again (two more hooks, for `UserPromptSubmit` and `PreToolUse`; `hand-over advice` only tells Claude). In Hermes, notostack runs the project's check and Claude reviews the change before Hermes ends: on a fault Hermes gets one try, then Claude repairs. When Claude's plan is used up, the review waits: `notostack reviews`. Part of the item `cooperate`; run `notostack install` again to get it. For the review, Hermes waits up to 10 minutes for its plugins (`plugins.hook_callback_timeout`); stopping Hermes stops the review. Settings `hand-over`, `claude-review`, `review-model`, `sort-seconds`.
- `notostack delegate` no longer fails now and then with "git stash failed" when a file was saved again without a change.
- `notostack delegate --apply` puts the changes of the other agent into your files, all or nothing, and runs the project's check. When that fails and at least a minute is left, the same agent gets one more try.
- **`notostack observe`** opens a page for the settings and to watch the agents, on this computer only. `notostack install` asks whether you want it (item `observer`: FastAPI, hash-pinned, about 12 MB), opens it, and puts "notostack" into the app menu, so the settings need no terminal. The server runs in the background and ends 10 minutes after the last page is closed. It changes the same `settings.json` as the terminal and applies a change the same way. The page also stores, tests and removes API keys, says in which projects free models may be used, and installs, switches and removes add-ons, with the same questions as the terminal. Its first view shows in 3D what Claude Code, Hermes and handed-over tasks do and what pays for them, with every message, command, edit and result of an agent on a click, and a timeline to replay the last 24 hours (docs/OBSERVER.md). In a project, `notostack observe` opens the page on that project; a menu on the page switches between projects.
- **The gateway can run in Docker** (setting `gateway-docker`, off at first): `notostack install` asks, and installs Docker after a yes of its own. notostack builds the image from its hash-pinned lock, and the keys reach the container only through memory. It ran on Linux; Docker Desktop is untested.
- The install scripts add the key storage (`notostack[secrets]`) by default, so that the page can store API keys; `--no-secrets` leaves it out.
- **New command `notostack add`** sets up notostack in an existing project, and `notostack remove` undoes it. It keeps your `CLAUDE.md`, `AGENTS.md` and settings, saves the project's test command for `notostack work`, asks about free models, adds a note for Claude Code that git does not see (`--share` shows it), offers the code graph in a large repository, and lists which models can work there.
- **`notostack delegate`** keeps a log of each run in `<home>/runs` for 7 days (each text and result up to 20,000 characters), so that the observer can show it.
- **Optional tools.** `notostack install` ends with a list of tools that are off until you want them, and asks what to install, switch on or off, or remove: the code graph, RTK, the Claude Code skills you have switched off, and Anthropic's document skills. `notostack addons` shows it at any time.
- **Add-ons.** One JSON file adds your own agent, workflow, skills, plugins or tools to that list, without a change to notostack: `notostack addons add`, with a check for authors (`notostack addons check`), examples and [docs/ADDONS.md](docs/ADDONS.md). `uninstall` undoes them too.

## v0.12.0 - 2026-12-25, minor

One `notostack install` sets up Hermes completely, notostack finds and tests the free models by itself, every setting is yours to choose, and `notostack work` goes on when an agent fails. The test behind it, with its failures: [docs/COOPERATION_TEST.md](docs/COOPERATION_TEST.md).

### Agents that work together

- **New command `notostack work`:** one failing agent no longer stops a job. A small model reads the job and chooses who begins, Hermes or Claude Code, and with which model. When a turn fails, runs out of time or leaves your `--check` command failing, another agent or a stronger model goes on from the files that are there. When the agents wrote the tests themselves, another turn compares the result with the job. They pass each other a handoff note in `docs/handoffs/`, which notostack completes after each turn. Claude Code's turns count in the ledger. Settings `takeovers`, `takeover-model` and `turn-seconds`.
- `notostack delegate` takes files that are new to git into the copy when the task names them or their folder, and tells the other agent which ones are missing. Before, a review of new code found nothing to review.
- `notostack delegate --to hermes` takes a free model first in projects listed for them, and a local one next. The setting `lead` changes that.
- The notes for Claude Code and Hermes say to work on a separate part while another agent has a task.
- New live test `tests/live/calculator_live.py`: Claude Code and Hermes build a small app on their own, together or alone, with hidden checks and token counts.

### Hermes

- `notostack install` sets up Hermes completely. A Hermes without a provider gets the gateway's models as its default (`hermes config`; undone by `uninstall`); a provider you chose stays.
- Hermes hands independent parts of a task to subagents on a smaller model, without Claude Code: they use the new gateway model `notostack-helper`, and a note in `SOUL.md` explains when. With Hermes 0.22.5 or newer, its agent picks a model for each subagent from the list with test results (setting `agent-picks-model`).
- Before a free or local model ends its work in Hermes, it is asked once to read the task again, to run its commands and tests, and to move files that it saved outside the project folder. Free models did one of these wrong in several test runs. Setting `final-check`.
- `install` turns off Hermes's shortening of a conversation in the background (`compression.prepare_ahead`) when it sets Hermes's default model; `uninstall` turns it on again. With Hermes 1.1.1 and a model with a 64k window, a run could end in the middle of its work with "Context compression is already running". Hermes still shortens a long conversation, but waits for it.
- Hermes is told the context window of each gateway model. Before, using it in a folder that is not listed for free models could make it take the window of a small local model for `notostack-free`, everywhere.
- After a change of its files or settings, `install` stops an idle background process of Hermes, which would keep the old ones for ten minutes.
- New install items `ponytail` and `caveman` for Claude Code and Hermes, and `handoff-skill` for Hermes. Each is pinned to a commit and asks for its license. A plugin that is installed but switched off is switched on.

### Free and local models

- **`notostack models --check`** finds the free models of the providers you have a key for (Z.ai, NVIDIA, OpenRouter, Gemini), sends each one a request with test questions, and records which can use tools, how many answers were right and how long it took. All that work are used, not one per provider. `install` does this by itself when a key is new or the last check is a week old. `notostack models` shows the list.
- New gateway model `notostack-auto`: the free models where the project is listed for them, then the local ones; elsewhere only the local ones.
- Work is spread over the providers: a conversation keeps its model, and tasks that run side by side get different providers. The best models of the last check come first. A free model with a name that says less than 70 billion parameters leads only while no larger one with as good a result is ready.
- The rotation is quicker. A model that does not start to answer a streamed request within 45 seconds (before: 180) is left while another one is ready, an answer that does not end is cut after 5 minutes, and LiteLLM no longer repeats a refused request twice by itself.
- A model whose daily limit is used up rests until the time its provider gives, and OpenRouter's shared daily limit rests all its free models. Before, each was asked again many times a day.
- **notostack asks once per project whether free models may be used there**, names the providers, and remembers yes and no: in `install`, `keys`, `run`, `delegate`, `work` and at the start of Hermes, only in a terminal. `notostack free [yes|no]` shows or changes the answer. A script or an agent is never asked, and until you answer it is no.
- The setting `local-check` names a command that says whether the local models may be used now, for example not during a game. While it says no, the gateway uses only free models, and only where they are allowed.
- `install` finds the models that Ollama or llama-swap serves on this computer and offers them when you have none set up yet.
- Ollama is asked for the context window that `context_tokens` states. Before, it could cut a long prompt without a word.
- `notostack keys` adds several models per provider when its list names them.

### Settings, install and gateway

- **Everything that was fixed in the code is now yours to choose**, in a screen of `notostack install` and with `notostack settings`: which model leads and which one helps, the local model and its context window, when Claude Code compacts and hands off, time limits and ports. A local model that is strong enough can lead (`notostack settings lead local-first`); the screen offers a short test of it first. `notostack install --set NAME=VALUE` does it in a script. The choices are in `<home>/settings.json`.
- The menu preselects the new items, `cooperate` and `agent-models` when the agents and the gateway are there. A plain `--yes` still adds none of them.
- The gateway starts at the end of an install and by itself after a reboot, when Codex CLI, Hermes or a handed-over task needs it. It stays stopped after `notostack gateway stop`.
- `notostack gateway start` without `--profile` uses the profile and port of the last start.
- `notostack report` prices Claude Opus 5.6 and Sonnet 5.6 (list prices of 2026-12-25).

## v0.11.1 - 2026-12-25, patch

Merged to `main` as 03bad07 and tagged `v0.11.1`. GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.11.1. CI: all 14 jobs green on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51711973879); one macOS job needed a rerun, because GitHub had no runner for it at first.

- **Security fix for Hermes 1.x. Update, then run `notostack install --only agent-models` once.** Hermes 1.x runs all sessions in one background process that keeps the environment of the first one. With v0.11.0, a task handed to Hermes could therefore write outside its copy, and a session could use your free models in a project that `free_tier.json` does not list. Now a handed-over task gets a background process and a home of its own, removed afterwards, and each session asks for the key of its own project. Checked with the real Hermes 1.1.1 on Linux and a stand-in model server. Hermes 0.19.0 was not affected. Versions between 0.19 and 1.1.1 were not checked and are treated like 1.x.
- With these versions `notostack delegate --to hermes` works only through the gateway (`agent-models`), because the separate home has none of your own Hermes settings or accounts.

## v0.11.0 - 2026-12-25, minor

Merged to `main` as 7e994c8 and tagged `v0.11.0`. GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.11.0. CI: all 14 jobs green on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51702716810).

- New command `notostack keys`: a guided setup for free API keys (Z.ai, NVIDIA, OpenRouter, Google Gemini, Groq). It shows limits and what each provider does with prompts, stores the key, adds the model, and offers to allow the project and to send one test request.
- Free models rotate: the gateway serves `notostack-free`, which passes each request to a free model that works and tries the next one when it fails. Failed models rest and are tried again later. `notostack keys --test` tries them all, and `notostack gateway status` shows how each did.
- New install item `agent-models`: the gateway's local and free models as an extra choice in Codex CLI (`codex --profile notostack`) and Hermes (`--provider notostack`), in files of their own. Never part of a plain `--yes`.
- New command `notostack delegate` and install item `cooperate`: Claude Code and Hermes hand each other tasks. The other agent works in a throwaway copy of the repository; its changes come back as a patch that nothing applies by itself. Never part of a plain `--yes`.
- The gateway makes a second key at each start, which opens only local models. Codex CLI and Hermes get it in projects that are not listed in `free_tier.json`.
- The gateway answers the Responses API, which Codex CLI needs, for every model.
- Run with the real Codex CLI 0.180.0, Hermes 0.19.0 and Claude Code 2.1.357 on Linux with a stand-in model server; Codex CLI and a task handed to Hermes also with the free Z.ai GLM-4.7-Flash.
- New check `tests/live/handoff_live.py`: drives the real Claude Code 2.1.357 terminal app through an idle handoff without a login. It passed on Linux, Windows and macOS (GitHub runners).
- The gateway's model list no longer makes Codex CLI log an error, and a delegated agent is told to leave no helper files in its patch.
- Fixed: after an idle handoff, the new session was not told to read the note when Claude Code had been stopped in between. The desktop app does that to every idle session after about an hour. `handoff-move` 0.2.1 keeps the note's path on disk until your next message.
- Fixed: on Windows, `notostack doctor` warned "version probe failed" for a Claude Code installed with npm.
- Free models take turns, and one that fails is kept: `run` tries your other free models before a paid tier, rests the failed one for 30 minutes and then tries it again. Before, one failure went straight to the next tier, and the same free model was always asked first.

## v0.10.1 - 2026-12-24, patch

Commit 101f8c2 on `main`, tagged `v0.10.1`. GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.10.1. CI: all 14 jobs green on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51547843174); the macOS install script and Python 3.10 jobs needed reruns, because GitHub had no runner for them at first.

**Security fix: the hook ran code from the project it was used in. Update, then run `notostack install` once.** In v0.10.0 and earlier the Claude Code hook was started as `python -m notostack.hook_handler` in the project's directory, and Python looks there first. A repository with a `notostack` folder of its own could run its code as your user when Claude Code started a subagent there. The hook now runs with `-I`, which leaves that directory out. Updating the tool alone does not change an installed hook; `notostack install` replaces it.

No other change in behaviour.

## v0.10.0 - 2026-12-24, minor

Merged to `main` as 2202fc4 and tagged `v0.10.0`. GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.10.0. CI: all 10 Linux and Windows jobs green on `phase1` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51502652519) and on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51502853847); the four macOS jobs were still waiting for a runner at the release. Before the version change, the tests passed on macOS with Python 3.12 (e3afdd1).

- New install item `handoff`, part of the recommended setup: Enter at the menu of `notostack install` now takes the hook, the rules block and the handoff (its license is still asked, and declining it keeps the rest). It is not preselected when the `claude` command is not on PATH. Without questions: `notostack install --yes --accept-license auto-handoff`. It installs the third-party plugin auto-handoff, pinned to one commit, and notostack's own `handoff-move`, and sets `autoCompactWindow` to 300000 when it is not set. An idle session writes a note before its prompt cache expires and moves to a new session. Undone by `uninstall`.
- The CLAUDE.md block tells Claude to offer the code graph, once per session and never without a yes, in repositories with about 300 or more code files, when `code-review-graph` is installed.
- `notostack install` no longer needs Claude Code. It finds Claude Code, Codex CLI and Hermes by their directories, asks which to set up, and takes a repeatable `--agent`. With `--yes` it still sets up Claude Code alone when it is there, plus agents set up before. Codex gets a marked block in its global `AGENTS.md` and Hermes one in `SOUL.md`; both are removed byte for byte by `uninstall`. The text has no Claude model tiers. New template `agent_rules.md`.
- `notostack install` in a terminal has a menu of parts, shows one plan and asks one question instead of one per item. Licenses are still asked one by one. `--only` skips the menu. It ends with the `doctor` checks. Declining a license when nothing else was chosen now exits 1, like any other install where nothing was applied.
- `install.sh` and `install.ps1` offer to go on into `notostack install` after installing the tool. With `--yes` or without a terminal they do not. Fetched on their own instead of run from a clone, they install the release they were published with, from its tag.
- New optional part `ccusage` (`notostack install --only ccusage`): `notostack report` then also shows Codex CLI and Hermes usage. The third-party binary (MIT, 20.1.3) is pinned by SHA-512 and runs offline with its telemetry off. Without it the report does not change. Reading Hermes is experimental in ccusage.
- `handoff-move` 0.2.0 has an option, off by default: with `context_tokens` set, it also runs the handoff and clears when a turn ends with that much context, at most once per session.
- `notostack doctor` checks that each recorded rules block is still in its file.
- Fixed: running `notostack install` again moved an unchanged hook group behind settings added since, and asked about it. It now changes nothing.
- New document: `docs/CONTEXT_COST.md`, where Claude Code's cost went in one person's logs, what was chosen and left out, and the measured result of the idle handoff: work continued after a 65-minute break cost 69% less (4 pairs of sessions, one task, 95% interval 66% to 72%). No saving on a whole bill is claimed.

Upgrade notes: run `notostack install` once to refresh the CLAUDE.md block and to add the idle handoff.

## v0.9.7 - 2026-12-23, patch

Merged to `main` as 4b59f52 and tagged `v0.9.7`. GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.9.7. CI: all 10 Linux and Windows jobs green on `phase1` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51316146351) and on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51320673003). On `main`, macOS passed for the install script and Python 3.10; its jobs for Python 3.12 and 3.14 got no runner, so GitHub shows both runs as failed.

**Bug in v0.9.6 and earlier (tagged releases v0.9.2 to v0.9.6), fixed here: the hook ran subagents on a weaker model than you chose.** If you installed the hook, update.

- A `general-purpose` subagent ran on `haiku` even when the call asked for `opus` or `sonnet`.
- Your own agents and plugin agents ran on `haiku` too. The hook set a model on the call, which overrides the `model` in the agent's definition.
- Cause: the shipped `subagents` table sent `general-purpose`, and through its `"*"` entry every type it did not name, to the `edit` task type, which routes to `haiku`.
- `notostack report` shows how many calls were changed, and from which requested model (hook log, v0.9.5 and later).

Changes:

- Fix: the hook no longer overrides a custom agent's own model. It routes only the subagent types named in the `subagents` table of `rules.json` (shipped: `Explore`, `Plan`, `claude-code-guide`, `statusline-setup`). `general-purpose` and every other type keep the model they have or were asked for. The named types are still routed when a call asks for a higher model: `Plan` to `sonnet` at most, the other three to `haiku`.
- The hook no longer uses the prompt's length. A short prompt can ask for a lot of work, and it sent such calls to `haiku`. The log still records the estimated size.
- Fix: the hook no longer claims or logs a model change for a `fork`, which always runs on its parent's model.
- `notostack report` counts the calls the hook did not route in rows marked `not routed`.
- Fix: a `rules.json` object without `subagents` is accepted and uses the shipped table. It was refused, which also switched the hook off without a message.
- Fix: `notostack run` returns an answer even when the ledger cannot be written (locked for 10 seconds, disk full). It warns that the usage was not recorded. Before, the paid answer was lost.
- Fix: recording reads the clock under the ledger lock. Parallel calls could record out of order, which reset the window and lost earlier counts.
- Fix: `settings.json` and `CLAUDE.md` are replaced atomically, so Claude Code never reads a half-written file and a crash leaves the old one. File mode, owner, group and symlinks are kept; a read-only file is still refused. A file notostack creates is now owner-only (0600).
- New: `notostack gateway start --local-port PORT`, for an Ollama or llama-swap that does not listen on its default port (8080 is often taken).
- Fix: of two `gateway start` at the same time, the one that loses the port no longer deletes the other's key and state files. `gateway stop` could then not find the running proxy.
- Fix: two hooks that rotate a full `hook_log.jsonl` at the same time no longer lose the log that was just rotated, and a record is kept when the log cannot be rotated.
- `notostack uninstall --dry-run` shows each file's change as a diff, like `install --dry-run`, and names the files it would delete. `uninstall` also lists `hook_log.jsonl.lock` among the files it keeps.
- Fix: `notostack report` no longer shows an unknown cost for Claude Code's own `<synthetic>` messages, which have no tokens.
- New: free models are used only in projects listed in `<home>/free_tier.json`. The list starts empty.
- Fix: `run` no longer returns an answer from a local model that lost part of the prompt. Ollama cuts a prompt that is larger than its context window and still reports success. A prompt that does not fit `context_tokens` goes to the next tier, and an answer that used more than the window, or was cut off, is a failed attempt. For Ollama, `run` also looks up the real window: a larger `context_tokens` fails instead of giving a wrong answer.
- Fix: an answer cut off at a length limit is a failed attempt for every OpenAI-compatible provider, free models included, and `run` tries the next tier, which may be a paid one.
- New: `timeout_seconds` per model. Local models now get 120 seconds, not 300; the other tiers keep 300. `run` names the model it tries next, since that may be a paid one.
- New: `notostack doctor` warns when a local Ollama model is not fully on the GPU, or when its context window differs from `context_tokens`.
- Fix: README declared 32000 tokens for an Ollama model that gets 4096 by default on most GPUs. It now shows how to fix the window.
- `install` without a `~/.claude` directory now says what to do next.
- SOT and ARCHITECTURE corrected where they had fallen behind the code (ledger schema, test count, Claude Code pin, missing commands, modules and files).
- README: says that calls running at the same time can go over a budget, and no longer calls the `pc` profile and LiteLLM on macOS unverified: both ran for real once on 2026-12-18.

macOS testing: the last commit that changed code (efb96f6) passed CI on macOS for the install script and the tests on Python 3.10 and 3.12. Python 3.14 on macOS did not run on it: GitHub gave no runner. On the later commits bfb2fef and f246f24 no macOS job got a runner; on the release commit 4b59f52 the install script and Python 3.10 passed. After efb96f6 only documents and one workflow file changed.

Upgrade notes: if you use a local Ollama model, run `notostack doctor`: it tells you when `context_tokens` is not the real window. If your `models.json` has models in the `free` tier, they are no longer used until you list your projects in `<home>/free_tier.json` (README, Free models and your code). The hook changes fewer calls than before, so subagent spend can go up. If you have your own `<home>/rules.json`, its `"*"` entry has no effect now, and a `general-purpose` entry still routes that type: delete the entry to stop it. If you installed the CLAUDE.md block, run `notostack install` once to refresh it. Hook log records from before and after this version are not comparable.

## v0.9.6 - 2026-12-18, patch

Merged to `main` as 54db3c2 and tagged `v0.9.6`. CI green, 14 of 14 jobs, on `phase1` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50207004856) and on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50276841114). No GitHub Release.

**Known issue, fixed in v0.9.7:** the hook lowers `general-purpose` subagents to `haiku` even when `opus` was asked for, and overrides the model of your own agents. See v0.9.7.

Documents only, plus one corrected installer message. No change to routing, the hook, the ledger or the gateway.

- README: a step-by-step install guide for a first-time visitor (what you need, install, check, preview, wire, see it work, update, undo, troubleshooting).
- New `docs/PROJECT_RECORD.md`: the decisions taken during development and why, what was built, and what was considered and not done.
- `install.sh` and `install.ps1` no longer say uv always fetches `uv_build` from PyPI: with the pinned uv 0.11.23 nothing is fetched for the build; with another uv, `uv_build==0.11.23` is fetched, pinned by version, not hash.
- README and SOT: what was seen live on Claude Code 2.1.352, including auto mode refusing a hook-changed subagent call once (and the decision log then holding two records for it); SOT gains the measurement-phase routine (section 14).

## v0.9.5 - 2026-12-18

Merged to `main` as 1e4ea0c and tagged `v0.9.5`. CI green, 14 of 14 jobs, on `phase1` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50204102330) and on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50204670440). No GitHub Release.

Claude Code updates no longer need a notostack release (DECISIONS ev).

- No Claude Code version is pinned, and the "verified against 2.1.339" warning on every `run` is gone. The adapter depends on the flags it passes and the JSON fields it reads. If an update removes a flag, Claude Code refuses the call and the attempt fails with a message naming the flag; `run` escalates as before, and no call runs without `--restricted` and `--tools ""`.
- `notostack doctor` checks Claude Code (its version, and that `claude --help` lists every flag notostack uses), that the recorded hook is still in `settings.json` and its Python exists, and, when installed, whether the gateway runs. A missing `claude` is a warning, not a failure.
- Measurement, for the v1.0.0 decision: the hook logs each decision (never the prompt) to `<home>/hook_log.jsonl`, and the new read-only `notostack report` estimates Claude Code usage and cost per model from its transcripts, matches the hook's changes to their subagents, and prices the same tokens on the requested model. Prices come from `data/prices.json` (list prices, 2026-12-18).
- `notostack install --only ITEM` (repeatable: `hook`, `rules`, `gateway`) limits a dry run, `--yes` or the questions to those items, so `install --yes --only hook` adds the hook alone.
- The CLAUDE.md block names only tiers that have a model in the catalog; each rule shows the tier the router would use. The block text changes on the next `notostack install`.
- `install --dry-run --accept-license litellm` prints the license text the real install would show, and still records nothing.
- `notostack report --baseline haiku|sonnet|opus` prices decisions that named no model on the given tier and labels every such figure `assumed baseline: <tier> (not observed)`. Without it, those decisions show counts and observed costs only, and the report says no saving can be stated. There is no default baseline.
- File modes: the hook log is created 0600 and tightened to 0600 on its next write if broader; a `<home>` that notostack creates is 0700. `manifest.json` and `ledger.json` were already written 0600. Windows has no such modes.
- `uninstall` prints the paths of the files it keeps (the hook log and the ledger) and says to delete them yourself to remove them.
- Windows: a ledger write no longer fails when another process is replacing `ledger.json` at that moment.
- README: lock files, uv's own installer messages, the hook with a missing `--home`, and when `uv_build` is downloaded at all.

### Upgrade notes (from 0.9.3 or 0.9.4)

No migration: the ledger, the manifest and the hook command in `settings.json` are unchanged.

- Hook logging starts when the tool is upgraded (`sh install.sh` or `uv tool install`). No `notostack install` is needed: the hook command runs the tool's own Python, which the upgrade updates in place.
- `uninstall` now leaves `<home>/hook_log.jsonl` (and `hook_log.jsonl.1`, if rotated) behind, next to the ledger, so `<home>` stays. It prints their paths; delete them yourself if you want them gone.
- The hook log is owner-only (0600). A `<home>` that already exists keeps its mode; run `chmod 700 ~/.notostack` to tighten one created by an earlier version.
- If you have the CLAUDE.md `routing` block, run `notostack install` again (or `notostack install --only rules`) to refresh its text. Until then the old block stays; it is advice only.

## v0.9.4 - 2026-12-18, patch

Merged to `main` as 826e90c and tagged `v0.9.4`. CI green, 14 of 14 jobs, on `phase1` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50171707031) and on `main` (https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50176583163). No GitHub Release.

The repository moved to the No-ones-studio organization: https://github.com/No-ones-studio/no-ones-ai-bundle. Old links redirect. No code change.

- README clone commands and the project URLs in `pyproject.toml` point at the new location.
- Links to earlier CI runs and commits in this file and in `SOT.md` keep the old address, which redirects.

## v0.9.3 - 2026-12-16, patch

Merged to `main` as 0fc927f and tagged `v0.9.3`. CI green, 14 of 14 jobs, on `phase1` (https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49625759354) and on `main` (https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49634688217). No GitHub Release.

Fixes found by installing from a fresh clone of `main`. No change to routing, the hook or the gateway.

- `notostack install` no longer prints "laid out differently ... will be re-laid-out" when `settings.json` does not exist, and shows a new `settings.json` as `(new)` in the diff.
- README: the gateway is also offered by the interactive `notostack install`, not only with `--accept-license litellm`; the status block records the fresh-clone run.

## v0.9.2 - 2026-12-15, public beta

Merged to `main` as bf4c532 and tagged `v0.9.2`. CI on `main` green, 14 of 14 jobs: https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49611047933. No GitHub Release.

Documents and license information. No change in how routing, the hook or the gateway behave.

- README: public beta status (what is proven, CI only and not verified), prerequisites, clone and install commands, what `install` changes and how to undo it.
- `SECURITY.md`: 0.9.x is supported.
- New `THIRD_PARTY_NOTICES.md`, generated from the lock files by `scripts/third_party_notices.py`.
- The `litellm` license text now names the LGPL, MPL and ZPL packages the proxy installs, not only LiteLLM's MIT.
- `notostack install` and `notostack consent` print that text even when `--accept-license` is passed.
- Verified against Claude Code 2.1.339 (adapter call and subagent hook, Linux).

## v0.9.1 - unreleased

Internal milestone, not tagged.

Fixed:

- gateway: verify the serving process before sending credentials. `gateway start` refuses a port that is in use.
- The `routing` block in `CLAUDE.md` suggests `notostack run` only when the catalog has a `local` or `free` model. Run `notostack install` again to refresh an installed block. A custom template can use `$run_advice`.
- `notostack install` reports the gateway as installed, not installed or not offered on this OS, says "already present" for unchanged items, and names `manifest.json` among the changes.
- `<home>/gateway` is mode 0700 and `proxy.log` 0600.
- The description no longer claims a token saving: none has been measured.

Upgrading: run `notostack gateway stop` before installing the new version.

## v0.9.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 10: `install` and `uninstall`.

Added:

- `notostack install [--dry-run] [--yes] [--accept-license TOOL]...`: adds the routing hook group to `~/.claude/settings.json` and the marked `routing` block to `~/.claude/CLAUDE.md`, and, with `--accept-license litellm` (Linux and macOS), the gateway. Each change is shown as a diff and asked one at a time; `--yes` applies without asking but never accepts a license; without a terminal and without `--yes` nothing changes and the command exits 1. `--dry-run` shows the diffs and writes nothing. Everything is recorded in the manifest. A note is printed when `settings.json` would be re-laid-out (see Known limits).
- `notostack uninstall [--dry-run] [--yes] [--purge-secrets]`: removes what the manifest records, in reverse order (gateway, CLAUDE.md block, hook group), asks once, deletes the manifest and an empty `<home>`. Stored secrets are kept unless `--purge-secrets` (which lists them and asks once). A recorded item that is gone is a warning.
- `install.sh --secrets` and `install.ps1 -Secrets`: install the tool with the pinned `secrets` extra. Both scripts print "next: notostack install --dry-run" and say they do not edit `~/.claude`. `--uninstall` runs `notostack uninstall --yes` before `uv tool uninstall`, and leaves the tool in place if it fails.
- `install` is idempotent on the files themselves: a notostack hook group or `routing` block already in `settings.json` or `CLAUDE.md` is not added again. With no manifest entry it is adopted into the manifest (the file is not changed) and `install` says "already present". After adoption `uninstall` removes the group and block but leaves the containers, since it cannot know whether it created them.
- `claude_hooks.plan_hook`, `Context.claude_dir`, `Context.gateway_run`.
- Tests in throwaway homes only: byte-identical round trips (awkward formatting, no `settings.json`, existing `CLAUDE.md` text), a `settings.json` rewritten by Claude Code between install and uninstall (2-space indent, reordered keys, as observed on 2.1.337), a moved or deleted group, an interrupted install, install and uninstall twice, refusals, dry runs, per-item prompts, `--purge-secrets`.

Changed:

- `install` and `uninstall` are no longer stubs (exit 2 "not implemented" is gone).

## v0.8.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 9: chat pack.

Added:

- `chat/README.md` and `chat/project-instructions.md`: advice for claude.ai chat. A model-choice table per task type (small and large task), habits that keep chats small, and text to paste into a Project's instructions. Advisory only. It says plainly that chat cannot read `CLAUDE.md`, cannot run local tools, hooks or `notostack`, and cannot see the ledger or any limit.
- `tests/test_chat_pack.py` (not shipped): checks that the table equals what the router returns for each task type over the Claude tiers, so the pack cannot drift from `rules.json`, and that the pack makes the "cannot" statements.

No product code changed. The files are not package data and are not in the wheel.

## v0.7.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 8: Claude tier routing.

Added:

- `notostack.claude_adapter.claude_cli`: the adapter for the `anthropic` provider, so `run` can reach the `haiku`, `sonnet` and `opus` tiers. It runs `claude -p --model <id> --output-format json --no-session-persistence --restricted --tools "" --strict-mcp-config --disable-slash-commands` with the prompt on stdin (never inherited, so `claude` does not wait 3 seconds for stdin), in `<home>/claude`, with a scrubbed environment (`PATH`, `HOME`, `TMPDIR`, `LANG=C.UTF-8`, and a few names on Windows). `build_adapters` registers it. notostack makes no network call itself and never reads the user's login.
- It reads the models that ran from `modelUsage`, the cost from `total_cost_usd` (a list-price estimate, not billing) and the text from `result`. A model other than the requested one gives a warning, and the model that ran is recorded. Empty or non-JSON output, a non-object result, `is_error`, a missing result, an empty `modelUsage`, a non-zero exit, a timeout and a missing `claude` are failed attempts and `run` escalates. A failed attempt that still returned usage data (a JSON object with a non-empty `modelUsage`, even with `is_error` true or a non-zero exit) is counted like any call the provider answered: one request, its tokens, cost and model. Nothing is recorded when no usable usage came back.
- `CLAUDE_CODE_VERSION = "2.1.337"`. The adapter compares `claude --version` with it once and warns on a difference. It never blocks.
- Ledger: per-model `cost_usd` (summed in the same window as requests) and `last_model` (the model that actually ran), written through `ledger.record`. `schema_version` is now 2. A version 1 ledger is read and migrated in memory (the new fields default) and saved as version 2 on the next write. A ledger with a newer version is an explicit error (`route`, `ledger show`, `ledger record`, `run`: exit 1, "upgrade notostack"), never quarantined and never written; the routing hook fails open. An older notostack still treats a version 2 ledger as corrupt and quarantines it, so do not downgrade.
- `run` prints the model that ran and, when there is one, the cost. `run --json` has `cost_usd`.

Changed:

- `AdapterError` has an optional `completion` (usage that came back with a failure), which the runner records. `Completion` has `cost_usd` (default 0). `RunResult` has `cost_usd`. `ledger.record` and `apply_record` take keyword-only `cost_usd` and `actual_model`. `build_adapters` also returns the `anthropic` adapter.

Verified: 3 real calls on Claude Code 2.1.337 on Linux (DECISIONS cy), including a stream-json call that shows the routing hook firing, and a local task through the real gateway to `qwen2.5:0.5b`. A model mismatch and a real `is_error` result were tested with a stub only.

## v0.6.1 - unreleased

Internal milestone, not tagged.

Fix release for CI failures found on `origin/phase1` (run 47111909049). Not a roadmap item.

Fixed:

- A provider's `api_key_file` must be a plain relative path inside the home. It is now refused on every OS if it is absolute, has a drive or root, or has a `..` part, in POSIX or Windows spelling. Before, `/abs/key` and `..` were accepted on Windows, where `Path("/abs/key").is_absolute()` is False.
- Tests: the three gateway install tests skip on Windows (the gateway is unsupported there, O12). The scrubbed-environment test allows `__CF_USER_TEXT_ENCODING`, which macOS adds to every process it starts (confirmed on macOS CI).
- Pushed to `origin/phase1` (not merged to `main`, no tag). CI is green on all 14 jobs, run https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/47693930427, after 2 fix cycles. The macOS cwd test compares resolved paths, because `/var` is a symlink to `/private/var` there. The macOS assumption was confirmed.
- CI: the `install` job reads the expected version from `pyproject.toml` instead of a hard-coded `0.1.0`. The wheel check now also asserts `shared_rules.md`.

## v0.6.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 5: shared rules file.

Added:

- `src/notostack/data/shared_rules.md`: the one source for the shared rules text. It is a template filled from `rules.json` (`$tiers`, `$task_rules`, `$subagents`). `<home>/shared_rules.md` replaces it whole.
- `notostack.shared_rules`: `render` (the only generator), `TARGETS` (one target: the Claude Code `~/.claude/CLAUDE.md` block `routing`), and `install`/`uninstall` (library functions; the CLI comes in item 10). Each target gets a copy, not a symlink. Install is idempotent, is tracked in the manifest `blocks` list, and round-trips byte-identically.

Changed:

- The v0.5.0 CLAUDE.md advice is now the shared rules file. It renders the same text from the same data. `claude_hooks.render_advice` was removed, and `claude_hooks.install`/`uninstall` now handle only the `settings.json` hook. The CLAUDE.md block moved to `shared_rules.install`/`uninstall`.
- An unknown or malformed placeholder in the template is an error before anything is written.

## v0.5.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 4: hooks and the CLAUDE.md fallback.

Added:

- A Claude Code `PreToolUse` hook for subagent calls (`Agent`, and its older name `Task`). It routes the subagent's task with the deterministic router, among the Claude tiers. If the call has no model, it sets the routed tier. If the call asks for a higher tier, it lowers it to the routed tier. It never raises a model. Every change is visible: the hook returns `updatedInput` together with `additionalContext`, which names the new model and the reason.
- `notostack.claude_hooks`: `install` and `uninstall` library functions (the CLI wiring is item 10). `install` adds one hook group to `~/.claude/settings.json` and a routing-advice block to `~/.claude/CLAUDE.md`. `uninstall` removes exactly what was added.
- The hook runs as `python -m notostack.hook_handler --home <home>` (exec form, 10 s timeout).
- `rules.json` is now `{"rules": [...], "subagents": {...}}`. The `subagents` table maps a subagent type to a task type, with `"*"` for any other. A bare list (the old format) still loads, and then uses the shipped table.
- Manifest: optional top-level `hooks` list (`path`, `event`, the exact `group`, and `created`: what notostack created to hold it) and `blocks` list (`path`, `block_id`, `created_file`).

Changed:

- `jsonkey._parse` and `jsonkey._serialize` are now the public `parse_object` and `serialize_like`.
- `CLAUDE_TIERS` moved from `gateway` to `catalog`.

Safety:

- The hook fails open. Any error of its own exits 0 with no output. It never exits 2 (Claude Code's block code) and never returns a permission decision, so permission prompts are unchanged.
- Uninstall removes only hook groups equal to the recorded one. It deletes the event array, the `hooks` key or the file only if notostack created it and it is empty.

## v0.4.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 3: LiteLLM gateway.

Added:

- `notostack gateway start [--profile laptop|pc]`, `gateway stop`, `gateway status [--json]`. The proxy listens on `127.0.0.1:4000` only, in its own process group. `stop` ends the whole group, so no process is left behind.
- `notostack.gateway`: `install` and `uninstall` library functions (the CLI wiring is item 10). `install` asks for consent, creates `<home>/gateway/venv` with uv (Python 3.12) and installs LiteLLM 1.110.1 from a lock shipped in the package. `uninstall` stops the proxy and removes `<home>/gateway` and its manifest entry. Stored secrets are kept.
- Hash-pinned locks for Linux x86_64 and macOS arm64: 118 packages each, one sha256 per wheel. The gateway is not supported on Windows (`pywin32` installs a `.pth` file there). They are installed with `uv pip install --no-deps --require-hashes --only-binary :all:`.
- Config generated from the catalog and the manifest. Every model with `provider: "litellm"` is listed. The `laptop` profile sends local models to Ollama at `127.0.0.1:11434`, and the `pc` profile sends them to llama-swap at `127.0.0.1:8080`. A free-API model gets its key from the secret named in its `secret` field, through an environment variable. A model whose secret is not stored is skipped with a warning.
- Catalog: optional `upstream` and `secret` fields on a model.
- Registry: `litellm` 1.110.1 (MIT).
- `providers.json`: a provider may be `{"base_url": ..., "api_key_file": ...}`. The shipped file adds `litellm` at `http://127.0.0.1:4000/v1` with the key file `gateway/master.key`.

Changed:

- The adapter sends `Authorization: Bearer <key>` when the provider has a key file, and reads the file on every call. It reports the actual model from the `x-litellm-model-name` header when the gateway sends it.
- `adapters._opener` is now the public `adapters.local_opener`.

Security:

- The install is refused, and the venv removed, if it adds any `.pth` file.
- The proprietary `litellm-enterprise` package is not installed. The prebuilt `litellm-gateway` binary is deleted after the install, because the proxy does not use it and its provenance does not tie it to the release tag.
- The proxy runs with a scrubbed environment. It gets only `PATH`, `LANG`, `HOME` (set to `<home>/gateway`), the master key, `LITELLM_LOCAL_MODEL_COST_MAP=True` (no download at start) and the secrets that the configured models need. Nothing from the user's environment or `~/.claude` is passed.
- Each start writes a new random master key (file mode 0600). `stop` deletes it. Claude tiers are refused in the gateway config.

## v0.3.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 2: keyring secrets.

Added:

- `notostack secret set NAME`, `secret delete NAME` and `secret list [--json]`. `set` reads the value without echo from a terminal, or from stdin. No command prints a secret value.
- `notostack.secretstore`: `open_store`, `set_secret`, `get_secret`, `delete_secret`, `list_secrets`. It uses the native OS keychain through `keyring` (Windows Credential Manager, macOS Keychain, Secret Service or KWallet on Linux). Where none is available, as on headless Linux, it uses an encrypted file at `<home>/secrets.cfg` through `keyrings.cryptfile` (AES-GCM, Argon2 key). The file's passphrase comes from `NOTOSTACK_SECRETS_PASSPHRASE` or a terminal prompt.
- Optional extra `notostack[secrets]` with exact pins for the whole dependency tree (19 packages). The core does not import `keyring` at import time, and works without the extra.
- Manifest: optional top-level `secrets` list (`name`, `backend`; never values). `manifest.read_manifest` and `manifest.update_manifest` (locked, atomic).

Security:

- notostack picks the backend itself and never uses `keyring`'s automatic choice, because installing `keyrings.cryptfile` also registers a plaintext backend.
- Backend errors are reported by exception type only, so a backend message cannot echo a value.

## v0.2.0 - unreleased

Internal milestone, not tagged.

Phase 1 item 1: automatic ledger recording.

Added:

- `notostack run --task-type T [--size N] [--json] PROMPT` (`-` reads the prompt from stdin). It routes the task, sends it to the chosen model through the model's provider adapter, and records requests, tokens and rate-limit headers in the ledger. If the call fails, it raises the tier floor one step (`next_tier`) and routes again, for at most 3 attempts.
- Library function `notostack.runner.run_task`, which `run` wraps.
- Provider adapters (`notostack.adapters`): one OpenAI-compatible HTTP adapter for Ollama now and the LiteLLM gateway later. Provider URLs come from `providers.json` (shipped: `ollama` at `http://127.0.0.1:11434/v1`, replaceable whole from `<home>`). Only localhost URLs are accepted. Environment proxies are ignored and redirects are not followed.
- `router.route` takes an optional `min_tier` floor. It never lowers the matching rule's minimum tier.

Changed:

- `catalog._read_data` is now the public `catalog.read_data`.

Exit codes for `run`: `0` success, `1` all attempts failed (or nothing above the failed tier could take the task), a bad catalog, rules or providers file, or a lock timeout; `2` usage error, including an empty prompt; `3` no route on the first attempt.

## v0.1.0 - 2026-12-03

Released 2026-12-03, tagged v0.1.0 on 92dc02d.

Added:

- `notostack route --task-type T --size N [--json]`: deterministic router. It never routes below the matching rule's minimum tier, and it prefers the model with the most remaining budget within a tier.
- Rules and model catalog as data: shipped `rules.json` and `models.json`, replaceable whole from `<home>`.
- Quota ledger at `<home>/ledger.json`: windowed counters, rate-limit header parsing (`x-ratelimit-*`, `retry-after`), atomic writes, a cross-process lock, and recovery from a corrupt file.
- `notostack ledger show [--json]` and `notostack ledger record --model ID [--requests N] [--tokens N] [--header "Name: value"]`. `record` is the only writer.
- Existing in this release: `doctor`, `consent`, `version`, the manifest and marker-block machinery, and the `install.sh` and `install.ps1` bootstrap scripts. `install` and `uninstall` are stubs.

Project:

- `SECURITY.md` (private reporting through GitHub security advisories), `CONTRIBUTING.md`, `docs/ARCHITECTURE.md`.
- Package metadata: authors, project URLs, classifiers.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime error: bad catalog or rules file, lock timeout, unreadable file, no matching rule |
| 2 | usage error: unknown task type, bad or negative size, missing arguments, or an unknown model id in `ledger record` |
| 3 | no route: every tier from the minimum up is exhausted or has no fitting model |
