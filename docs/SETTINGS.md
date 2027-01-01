# Settings and the web page

Every setting, in the terminal and in the browser.

## Settings

`notostack install` shows the settings after its first menu, and `notostack settings` shows them at any time. Pick a number to change one, or press Enter to keep them all.

```
notostack settings                      # the screen (without a terminal: the list)
notostack settings lead local-first     # change one
notostack settings lead                 # what it does and what it can be
notostack settings lead --reset         # back to the default; without a name: all of them
notostack install --yes --set lead=local-first --set idle-minutes=40    # in a script
notostack settings --json               # for other programs
```

### In the browser

```
notostack install --only observer       # shows the licenses, asks, and opens the page
notostack observe                       # in a project: opens the page on that project, live
notostack observe ~/code/shop           # the same for another folder; --all shows every project
```

`notostack install` asks whether you want a page for the settings. After that, "notostack" is in the app menu (Linux, macOS and Windows) and opens it without a terminal. The page shows the same settings and applies a change the way the terminal does. Its server runs in the background and ends 10 minutes after the last page is closed. `notostack observe` does the same from a terminal and gives the terminal back at once. `install` puts FastAPI and uvicorn (hash-pinned, about 12 MB) into `<home>/observer` and one entry into the app menu (`~/.local/share/applications/notostack.desktop`, `~/Applications/notostack.app` or `notostack.lnk` in the Start menu; none on a computer without a desktop), and `uninstall` deletes them. The page is served to this computer only (127.0.0.1) and loads nothing from the internet. It needs a key that is new at each start and is part of the address, so do not share the address. While the server runs, the key is also in `<home>/observer/running.json`, readable by you only. `local-check` holds a command, so the page shows it and only the terminal changes it. `--port` picks the port and `--no-browser` only prints the address; with either, a server that has to start stays in the terminal until Ctrl+C.

Three more parts of the settings page take effect at once. **API keys** stores, tests and removes a key for each free provider, in the same keychain as `notostack keys` (the page never shows a stored key). **Projects** says where free models may be used; a yes first names the providers that get the code, as `notostack free` does. **Add-ons** installs, switches and removes optional tools after showing each step and the license.

The first view shows in 3D what Claude Code, Hermes and the tasks between them do right now: each agent is a cloud of particles in the color of what pays for it (violet the Claude plan, pink free models, blue the local model). The menu at the top shows one project or all of them, those with an agent at work first; "Watch live" beside a project in the settings does the same. A click on an agent opens its work: every message, command and result, and each edit as a diff. The timeline below replays up to 24 hours, and the key `H` hides the panels for a recording. The live view is read from the logs they keep on this computer: [docs/OBSERVER.md](OBSERVER.md). For that, `notostack delegate` writes a log of each run to `<home>/runs`, readable by you only and removed after 7 days.

| Setting | Default | What it decides |
|---|---|---|
| `lead` | `free-first` | who leads the work in Hermes and Codex CLI (`notostack-auto`): `free-first`, `local-first`, `free-only`, `local-only`, or the name of one model, which then comes first |
| `helpers` | `local-first` | the same for the tasks Hermes hands to its subagents (`notostack-helper`) |
| `agent-picks-model` | on | Hermes picks a model for each subagent |
| `final-check` | on | before it ends, Hermes reads the task again, runs its commands and tests, and moves files it saved outside the project (one more step; needs `agent-picks-model`) |
| `thinking` | `by-task` | how long models think before each step. `by-task`: a small model reads what is handed over and says how hard it is, Hermes says it for each subagent, and a second try after a failing check thinks longer; for NVIDIA's models and for what notostack lets Claude do. `low`, `high`, or `auto` (the provider's own default, with which some think for minutes): fixed, for NVIDIA's models alone |
| `local-model`, `local-context` | none, 65536 | a local model from Ollama or llama-swap, without writing `models.json`, and its context window |
| `local-check` | none | a command that says whether local models may run now |
| `hand-over`, `sort-seconds` | `force`, 20 | a free or local model reads each longer message to Claude Code; large work goes to Hermes first (`advice`: Claude decides, `off`: no message is read); the longest wait for it |
| `agents-to-hermes` | on | a hook asks Claude once to give the work of a general subagent to Hermes; the same call again goes through |
| `delegate-subagents` | on | a handed-over Hermes may start subagents, on the models of `helpers` |
| `sandbox` | off | Hermes and the project's check run in a sandbox when work is handed over (Linux, [more](AGENTS.md#what-an-agent-is-kept-from)) |
| `claude-review`, `review-model` | on, `sonnet` | Claude reviews what Hermes built before Hermes ends, and with which model |
| `handover-review` | `haiku` | a new, small Claude session compares a handed-over change with its task before it goes into your files, so the long session need not read it (`sonnet`, `opus`, `off`; [more](AGENTS.md#the-same-way-of-working-from-both-sides)) |
| `session-notes` | on | a short note from each Claude Code session for the next ones, in projects of `notostack add` ([more](AGENTS.md#claude-code-hook-and-claudemd-advice)) |
| `compact-at` | 300000 | when Claude Code compacts a session (`autoCompactWindow`) |
| `idle-minutes` | 50 | when an idle session writes its handoff note |
| `handoff-at` | 0 (off) | also hand off at this many tokens |
| `spread`, `skip-models`, `check-days` | on, none, 7 | spreading over the providers, models never to use, how often `install` tests the free ones |
| `pace` | `balanced` | how soon your messages go to Hermes as the Claude plan fills ([details](#pace)) |
| `local-server`, `local-port`, `gateway-port` | `auto`, 0, 4000 | which program serves the local models, and the ports |
| `takeovers`, `takeover-model`, `turn-seconds` | 3, `auto`, 1800 | `notostack work`: how often another agent goes on, which Claude model it gets, and the time for one turn |
| `patience-seconds`, `answer-seconds`, `whole-answer-seconds`, `rest-seconds`, `delegate-seconds`, `run-tiers` | 45, 180, 300, 300, 1500, 3 | time limits and retries |

### Pace

`pace` decides what goes to Hermes, together with `hand-over`. The share used is the fuller one of the 5-hour and the weekly limit.

| | under 60% | from 60% | from 85% |
|---|---|---|---|
| `fast` | nothing | large work | middle-sized work too |
| `balanced` | large work | middle-sized work too | all that Hermes can do |
| `saving` | large and middle-sized work | all that Hermes can do | all that Hermes can do |

Large is something like a feature with several modules, middle-sized a module with its tests. The share comes from Claude Code itself, through [`notostack statusline`](MEASURING.md) or a task that was handed to Claude Code. Without either it is unknown, and unknown counts as under 60%. The limits of 60 and 85 are a first guess, not measured. Small work often costs more to explain than to do, so `saving` can also cost more. While nothing goes to Hermes by itself with `fast`, you can still ask for Hermes in your message.

### Good to know

- **A local model as leader** has to plan, use tools and check results. When you choose one, the screen offers a short test with five questions. A 4B model failed our test project as leader (23 of 64 checks), and did fine as helper. The test gives a hint; the choice stays yours.
- A change takes effect at once: the gateway restarts, and the agents' files and the plugin options follow. Restart open Claude Code and Hermes sessions.
- Your choices are in `<home>/settings.json`, which holds only what differs from the defaults. A later install keeps them, and so does `uninstall`.
- **Set elsewhere:** the agents and parts to install (the menu of `install`), the projects where free models are allowed (`notostack free`), keys (`notostack keys`), and which tier gets which kind of task (`<home>/rules.json`, see [Routing and quota ledger](MODELS.md#routing-and-quota-ledger)).
