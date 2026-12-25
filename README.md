# No One's AI Bundle (`notostack`)

A command-line tool for people who use coding agents, Claude Code first: a deterministic model router with a local quota ledger, a hook that sets the model tier of subagent calls, a loopback gateway for local and free models (Linux and macOS), and Claude tier calls that log the model that actually ran and its list-price cost. It changes only what it declares in a manifest, and `notostack uninstall` removes it.

**notostack is plumbing, not a promised saving:** fixed routing rules, a local quota ledger, a hook that sets subagent model tiers, and an optional gateway to local and free models. **No saving on a whole bill has been measured, and none is claimed.** One part, the idle handoff, has one measured result ([below](#idle-handoff)). Your main Claude Code session is not routed.

**Status: public beta (0.12.0).** The commands work, interfaces and defaults may still change, and there is no v1.0.0 yet. Why it works this way, and what was decided, built and left out: [docs/PROJECT_RECORD.md](docs/PROJECT_RECORD.md).

- **Proven** by hand on one Linux x86_64 machine with Claude Code 2.1.339 (2026-12-09, on 0.9.1; 0.9.2 and 0.9.3 change documents, what is printed and one install message only): the install script, `install` and `uninstall` against a real `~/.claude` (the files came back byte-identical), `route` and the ledger, the subagent hook in a live call, one Claude tier call, the gateway with a local Ollama model (`laptop` profile), its refusal of another program on port 4000, and secrets in Linux Secret Service and in the encrypted file. On 2026-12-15 the install, `notostack install` and undo commands of this README were also run from a fresh clone of `main` in a throwaway home. On 2026-12-18 v0.9.5 was installed over 0.9.3 on that machine with Claude Code 2.1.352: `settings.json` and the manifest were byte-identical before and after, `doctor` passed, and a live subagent call fired the hook, which wrote its first decision to the log.
- **CI only:** the test suite on Linux, Windows and macOS (Python 3.10, 3.12, 3.14); the install scripts on Linux, macOS, Windows PowerShell 5.1 and pwsh; the gateway tests on macOS, with a stand-in proxy instead of LiteLLM.
- **Run once for real on 2026-12-18, on 0.9.7 before its release:** the gateway with LiteLLM 1.110.1 on macOS arm64 (GitHub runner, stub model server, so no real model behind it), and the `pc` gateway profile with llama-swap and a local model on Linux x86_64.
- **Run once for real on 2026-12-23, on 0.9.7:** free-tier providers with real keys through the gateway. Z.ai answered a `notostack run` call; Groq, NVIDIA and OpenRouter each answered one direct gateway call.
- **Run for real on 2026-12-24 on Linux x86_64, with a stand-in model server:** Codex CLI 0.180.0 and Hermes 0.19.0 reading their notes and working through the real gateway, tasks handed to Hermes and to Claude Code 2.1.357 with `notostack delegate`, and the idle handoff in the terminal (also on Windows, on a GitHub runner).
- **Run once for real on 2026-12-24 on Linux x86_64 with the free Z.ai GLM-4.7-Flash:** Codex CLI 0.142.0 fixed a small bug through the gateway (4.5 minutes, 80,000 input tokens), and `notostack delegate --to hermes --write` returned a patch that worked (3.4 minutes, 50,000 tokens). Hermes used directly made the fix but had not ended after 5 minutes. NVIDIA and OpenRouter both answered 404 for Nemotron 3 Ultra.
- **The rotation, run once for real on 2026-12-24 on Linux x86_64:** with NVIDIA, OpenRouter and Gemini failing, Codex CLI fixed a bug through `notostack-free` on Z.ai in 2 minutes, and Hermes got past the same three models within its first request. `notostack delegate --to hermes --write` through it returned a patch with only the fix in 2 of 2 runs (49 and 29 seconds, 12,000 and 16,000 tokens), on a one-line bug.
- **Also on 2026-12-24 on Linux:** `notostack delegate --to claude-code --write` with Claude Sonnet returned a correct patch for a one-line bug in 8 seconds. The idle handoff with the real 50-minute timer and real Claude passed in the terminal (left open, and quit and resumed) and in the desktop app (before and after the app stopped the idle session), once each. The whole sequence also passes on macOS and Windows on GitHub runners, with a stand-in API.
- **Run for real on 2026-12-25 on Linux x86_64:** Claude Code and Hermes 1.1.1 with free models built a small app together, without help, and passed all 64 hidden checks. Hermes alone did not pass in 8 runs; the best that ended by itself had 63 of 64 checks. With `notostack work`, Claude Code finished a project that Hermes had failed, 64 of 64. The numbers and what went wrong: [docs/COOPERATION_TEST.md](docs/COOPERATION_TEST.md).
- **Not verified:** Claude Code on Windows or macOS; a real model behind the gateway on macOS; Gemini and SambaNova with a real key (both were tried and did not answer); `notostack keys` with a real key; escalation into the Claude tiers (tested with stubs); macOS Keychain and Windows Credential Manager; the chat pack inside claude.ai.
- **No saving on a whole bill has been measured, and none is claimed.** The only measured saving is for one situation: coming back to a large session after more than an hour ("Idle handoff"). `notostack report` shows your own usage and hook decisions.

## Install guide (step by step)

This walks you from nothing to a working setup. It takes about five minutes, plus downloads. Every step that changes your machine shows its plan first and asks before doing it, and everything can be undone (step 9).

**What you end up with:** the `notostack` command; optionally a Claude Code hook that picks the model for the subagent types its table names, such as Explore and Plan (and logs each decision); optionally a block of model-choice advice in `~/.claude/CLAUDE.md`, and a shorter block of notes for Codex CLI or Hermes if you use them; an idle handoff that starts a new session before the prompt cache expires (preselected; its license is asked); optionally a local gateway for local and free models. Your main Claude Code session is never re-routed.

### Step 0. Check what you need

| Need | Notes |
|---|---|
| Linux, macOS or Windows | The optional gateway needs Linux x86_64 or macOS arm64, or Docker. |
| `git` | To get the code. |
| Network access | During the install only. |
| `curl` (Linux and macOS) | Only if uv is missing: the script downloads uv's installer with it. |
| [Claude Code](https://claude.com/claude-code), installed and logged in | Needed for the hook and for the Claude tiers. Check with `claude --version`. Without it, notostack still routes and runs local and free models. |
| Python 3.10 or newer, [uv](https://docs.astral.sh/uv/) | You do not need either in advance: the script installs uv 0.11.23 if it is missing, and uv fetches a Python if none is found. |
| Optional: [Ollama](https://ollama.com) | Only for local models. |

### Step 1. Get the code

```
git clone https://github.com/No-ones-studio/no-ones-ai-bundle.git
cd no-ones-ai-bundle
```

`main` holds the latest release. Each release also has a tag (`git tag` lists them; see [CHANGELOG.md](CHANGELOG.md)).

### Step 2. Install the `notostack` command

Linux and macOS:

```
sh install.sh
```

Windows (PowerShell):

```
powershell -ExecutionPolicy Bypass -File install.ps1
```

The script prints a plan (install uv if missing, install notostack with `uv tool install`, run `notostack doctor`) and asks `[y/N]`. Add `--dry-run` (`-DryRun`) to see the plan without doing anything. It does not edit your shell profile.

Then it offers to go straight on: "Set up your coding agents now (notostack install)?" A yes runs `notostack install`, which has its own menus, shows its whole plan and asks before it changes anything (steps 4 and 5). With a no, nothing under `~/.claude` or another agent's directory is touched, and you can do steps 3 to 5 yourself.

If your shell then says `notostack: command not found`, add the PATH line the script printed (on Linux and macOS usually `export PATH="$HOME/.local/bin:$PATH"` in your shell profile) and open a new terminal.

### Step 3. Check your machine

```
notostack doctor
```

Every line is `OK`, `WARN` or `FAIL`. A healthy machine before wiring looks like this:

```
OK   platform: Linux x86_64
OK   python: 3.14.0 (>= 3.10 required)
OK   uv: uv 0.11.23 (x86_64-unknown-linux-gnu)
OK   notostack on PATH: found
OK   claude: 2.1.352 (Claude Code); all 8 flags notostack uses are present
OK   hook: not installed
```

`WARN claude` means Claude Code is missing or lacks a flag notostack uses; install or update Claude Code first if you want the hook and the Claude tiers.

### Step 4. Preview the changes to your agents

```
notostack install --dry-run
```

This prints every change as a diff and writes nothing. These are the only things `notostack install` can change:

| What it changes | Where |
|---|---|
| one hook group that sets the model of some subagent calls | `~/.claude/settings.json` |
| one marked block of routing advice | `~/.claude/CLAUDE.md` |
| for Codex CLI and Hermes, only when you choose them: one marked block of notes | `~/.codex/AGENTS.md`, `~/.hermes/SOUL.md` |
| the gateway, only if you choose it and accept its license, or pass `--accept-license litellm` (not on Windows) | `~/.notostack/gateway` (about 600 to 700 MB) |
| ccusage, only if you choose it and accept its license, or pass `--accept-license ccusage` | `~/.notostack/ccusage` (about 7 MB) |
| the idle handoff, preselected in the menu but only installed once you accept its license, or pass `--accept-license auto-handoff`: two Claude Code plugins and `autoCompactWindow` | `~/.notostack/handoff`, `~/.claude/plugins` and `~/.claude/settings.json` |
| the gateway's models in Codex CLI and Hermes, in files of their own (preselected in the menu when the gateway is set up); a Hermes that has no provider yet gets them as its default | `~/.codex/notostack.config.toml`, `~/.hermes/plugins/model-providers/notostack/`; the default through `hermes config` |
| Ponytail and Caveman (shorter code, shorter answers) and, for Hermes, the handoff skill: preselected in the menu, installed once you accept each license | plugins in Claude Code; `~/.hermes/plugins/ponytail`, `~/.hermes/skills` and a block in `~/.hermes/SOUL.md` |
| preselected in the menu when you set up both: a marked block that tells Claude Code and Hermes how to hand each other work | `~/.claude/CLAUDE.md`, `~/.hermes/SOUL.md` |
| a record of the above | `~/.notostack/manifest.json` |

### Step 5. Set up your agents

Pick one:

```
notostack install                      # recommended: menus, one plan, one question, then the licenses
notostack install --yes --accept-license auto-handoff   # the hook, the rules block and the idle handoff, without questions
notostack install --yes --only hook    # the hook only
```

The first form lists the agents it found (when there is more than one) and the parts it can set up. Answer with numbers, or press Enter for the recommended setup: the hook, the rules block, the idle handoff, Ponytail and Caveman, with Hermes also the handoff skill and the cooperation notes, and with the gateway its models in Codex CLI and Hermes. Parts that need the `claude` or `hermes` command are not preselected when it is not on PATH. It then shows every change in one plan and asks once. The gateway, the idle handoff, Ponytail, Caveman and ccusage contain third-party software, so each also shows its license and asks; if you decline one, the rest is still set up. At the end it prints the `notostack doctor` checks.

Then start a new Claude Code session, so it loads the hook. `notostack doctor` now shows `OK hook: installed in .../settings.json`.

### Step 6. See it work

Use Claude Code as usual. Each time Claude starts a subagent (the `Agent` tool), the hook decides whether to change its model and appends one line to `~/.notostack/hook_log.jsonl` (no prompt text, owner-only file). After a session:

```
notostack report --days 1
```

shows your Claude Code usage per model at list prices and the hook's decisions. See "Measuring" below for what the numbers mean and what they do not.

### Step 7 (optional). Local and free models

- Local: install Ollama, pull a model, give it a known context window, and add it to `~/.notostack/models.json` (see "Local models"). Then `notostack run --task-type explain "..."` routes small tasks to it.
- Free cloud APIs and a single local endpoint: the LiteLLM gateway (Linux and macOS). Install it with `notostack install --only gateway` (it shows the license and asks), then run `notostack keys`, which walks you through the free API keys (needs the `--secrets` install option). See "Free API keys" and "Gateway" below.
- Codex CLI and Hermes on those models: `notostack install --only agent-models`. Claude Code and Hermes handing work to each other: `notostack install --only cooperate`. See "Codex CLI and Hermes on gateway models" and "Claude Code and Hermes together" below.

- Long sessions: the idle handoff is part of the recommended setup. If you left it out, add it with `notostack install --only handoff` (see "Idle handoff" below).

### Step 8. Keep it up to date

```
git pull
sh install.sh            # Windows: powershell -ExecutionPolicy Bypass -File install.ps1
```

The hook picks up the new version without running `notostack install` again. Read the release's "Upgrade notes" in [CHANGELOG.md](CHANGELOG.md); some releases ask you to run `notostack install` once to refresh the CLAUDE.md block.

### Step 9. Undo everything

```
sh install.sh --uninstall          # Windows: powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall
```

That runs `notostack uninstall` (removes the hook, the CLAUDE.md block, the gateway and the idle handoff, exactly as recorded in `~/.notostack/manifest.json`), then removes the tool. uv stays. Your usage data stays too: `uninstall` prints the paths of the hook log and the ledger it kept, and you can delete them, and then `~/.notostack`, yourself. Stored secrets are kept unless you pass `--purge-secrets` to `notostack uninstall`.

### Troubleshooting

| Symptom | What to do |
|---|---|
| `notostack: command not found` | Add the PATH line the install script printed; open a new terminal. |
| `doctor` warns about `claude` | Install or update Claude Code and log in (`claude auth login`). |
| No lines appear in `hook_log.jsonl` | Start a new Claude Code session. Hooks are off under `disableAllHooks`, `--bare` and managed `allowManagedHooksOnly`. Check `notostack doctor`. |
| In auto mode, a subagent call is first refused with "a hook changed this call's input" | Expected: Claude Code's auto-mode check sees the model the hook set and asks for the call to be sent again with it; the second call runs. |
| The gateway is not offered on Windows | It runs there only in Docker (see The gateway in Docker), which nobody has tested yet. |

### Install script options

Both scripts print the plan and ask `[y/N]` before changing anything. In a terminal they then offer to run `notostack install`. They never edit an agent's files themselves. Without a terminal, with `--yes`, or after a no, they end by printing `next: notostack install --dry-run`. Options:

| Option (sh) | Option (PowerShell) | Effect |
|---|---|---|
| `--yes` | `-Yes` | skip the confirmation; installs the tool only and never sets up an agent |
| `--dry-run` | `-DryRun` | print every action, perform none, no network |
| `--no-secrets` | `-NoSecrets` | leave out the pinned `secrets` extra (keyring, keyrings.cryptfile), which stores API keys |
| `--uninstall` | `-Uninstall` | run `notostack uninstall --yes` first (stops if it fails), then remove the tool; uv is left in place |

If uv is missing, the scripts download Astral's installer for uv 0.11.23, check its SHA-256 against a hash pinned in the script, and only then run it. That installer prints its own messages (where it put uv, and a PATH hint); they come from uv, not notostack. They do not edit shell profiles; they print the PATH line to add. Set `NOTOSTACK_SOURCE` to install from a directory other than the clone.

**Without a clone.** From v0.10.0 on, the scripts can be fetched on their own, and then install that same release from its tag on GitHub (v0.9.7 and earlier need the clone, step 1):

```
curl -fsSL https://raw.githubusercontent.com/No-ones-studio/no-ones-ai-bundle/TAG/install.sh | sh
```

Replace `TAG` with the release, the newest one on the releases page. The questions are read from your terminal, not from the pipe; without a terminal, add `-s -- --yes` after `sh`. On Windows, save `install.ps1` from the same address to a file and run it as in step 2; it refuses to run through `Invoke-Expression`. The download is protected by HTTPS and the tag, not by a checksum: GitHub does not promise that a tag's archive keeps the same bytes. To read before you run, use the clone.


## Wiring Claude Code: `notostack install` and `uninstall`

```
notostack install --dry-run                 # show every change as a diff, write nothing
notostack install                           # menus for agents and parts, one plan, one question
notostack install --yes --accept-license auto-handoff   # hook, rules block and idle handoff, no questions; --yes never accepts a license
notostack install --yes --accept-license litellm   # hook, rules block and gateway
notostack install --yes --only hook         # only the hook; --only is repeatable
notostack install --yes --only handoff --accept-license auto-handoff
notostack install --yes --agent hermes --only ponytail --only caveman --only handoff-skill --accept-license ponytail --accept-license caveman --accept-license auto-handoff
notostack install --agent codex             # only this agent; repeatable: claude-code, codex, hermes
notostack uninstall --dry-run
notostack uninstall [--purge-secrets]
```

`install` changes only these, all recorded in `<home>/manifest.json` (which it creates, with a `manifest.json.lock` beside it): one hook group in `~/.claude/settings.json`, one marked `routing` block in `~/.claude/CLAUDE.md`, and with `--accept-license litellm` the gateway under `<home>/gateway` (Linux and macOS; it uses the network and takes about 600 to 700 MB of disk), and with `--accept-license auto-handoff` the idle handoff (below). It never edits shell profiles, `settings.local.json`, project settings or the ledger, and it does not reinstall notostack (use `--secrets` on the install script for the extra). Without a terminal and without `--yes` it changes nothing and exits 1. `--only ITEM` (repeatable: `hook`, `rules`, `gateway`, `handoff`, `ccusage`, `observer`, `agent-models`, `cooperate`, `ponytail`, `caveman`, `handoff-skill`) limits every mode, `--dry-run`, `--yes` and the questions, to those items. A plain `--yes` never adds `agent-models`, `cooperate`, `ponytail`, `caveman` or `handoff-skill`; name them with `--only`. Blocks and files of ours that you chose before are kept up to date. A dry run that would install a third-party part also prints its license text, and records no consent. `uninstall` removes what the manifest records in reverse order, keeps your ledger and other files in `<home>`, keeps stored secrets unless you pass `--purge-secrets`, and removes `manifest.json` and an empty `<home>`. Exit codes: 0 done, up to date or dry run; 1 refused or failed; 2 unknown tool name or `--only` item. Run `uninstall` before removing the tool: the hook command points into the tool's own Python.

### Settings

`notostack install` shows the settings after its first menu, and `notostack settings` shows them at any time. Pick a number to change one, or press Enter to keep them all.

```
notostack settings                      # the screen (without a terminal: the list)
notostack settings lead local-first     # change one
notostack settings lead                 # what it does and what it can be
notostack settings lead --reset         # back to the default; without a name: all of them
notostack install --yes --set lead=local-first --set idle-minutes=40    # in a script
notostack settings --json               # for other programs
```

#### In the browser

```
notostack install --only observer       # shows the licenses, asks, and opens the page
notostack observe                       # in a project: opens the page on that project, live
notostack observe ~/code/shop           # the same for another folder; --all shows every project
```

`notostack install` asks whether you want a page for the settings. After that, "notostack" is in the app menu (Linux, macOS and Windows) and opens it without a terminal. The page shows the same settings and applies a change the way the terminal does. Its server runs in the background and ends 10 minutes after the last page is closed. `notostack observe` does the same from a terminal and gives the terminal back at once. `install` puts FastAPI and uvicorn (hash-pinned, about 12 MB) into `<home>/observer` and one entry into the app menu (`~/.local/share/applications/notostack.desktop`, `~/Applications/notostack.app` or `notostack.lnk` in the Start menu; none on a computer without a desktop), and `uninstall` deletes them. The page is served to this computer only (127.0.0.1) and loads nothing from the internet. It needs a key that is new at each start and is part of the address, so do not share the address. While the server runs, the key is also in `<home>/observer/running.json`, readable by you only. `local-check` holds a command, so the page shows it and only the terminal changes it. `--port` picks the port and `--no-browser` only prints the address; with either, a server that has to start stays in the terminal until Ctrl+C.

Three more parts of the settings page take effect at once. **API keys** stores, tests and removes a key for each free provider, in the same keychain as `notostack keys` (the page never shows a stored key). **Projects** says where free models may be used; a yes first names the providers that get the code, as `notostack free` does. **Add-ons** installs, switches and removes optional tools after showing each step and the license.

The first view shows in 3D what Claude Code, Hermes and the tasks between them do right now: each agent is a cloud of particles in the color of what pays for it (violet the Claude plan, pink free models, blue the local model). The menu at the top shows one project or all of them, those with an agent at work first; "Watch live" beside a project in the settings does the same. A click on an agent opens its work: every message, command and result, and each edit as a diff. The timeline below replays up to 24 hours, and the key `H` hides the panels for a recording. The live view is read from the logs they keep on this computer: [docs/OBSERVER.md](docs/OBSERVER.md). For that, `notostack delegate` writes a log of each run to `<home>/runs`, readable by you only and removed after 7 days.

| Setting | Default | What it decides |
|---|---|---|
| `lead` | `free-first` | who leads the work in Hermes and Codex CLI (`notostack-auto`): `free-first`, `local-first`, `free-only`, `local-only`, or the name of one model, which then comes first |
| `helpers` | `local-first` | the same for the tasks Hermes hands to its subagents (`notostack-helper`) |
| `agent-picks-model` | on | Hermes picks a model for each subagent |
| `final-check` | on | before it ends, Hermes reads the task again, runs its commands and tests, and moves files it saved outside the project (one more step; needs `agent-picks-model`) |
| `local-model`, `local-context` | none, 65536 | a local model from Ollama or llama-swap, without writing `models.json`, and its context window |
| `local-check` | none | a command that says whether local models may run now |
| `hand-over`, `sort-seconds` | `force`, 10 | a free or local model reads each longer message to Claude Code; large work goes to Hermes first (`advice`: Claude decides, `off`: no message is read); the longest wait for it |
| `claude-review`, `review-model` | on, `sonnet` | Claude reviews what Hermes built before Hermes ends, and with which model |
| `compact-at` | 300000 | when Claude Code compacts a session (`autoCompactWindow`) |
| `idle-minutes` | 50 | when an idle session writes its handoff note |
| `handoff-at` | 0 (off) | also hand off at this many tokens |
| `spread`, `skip-models`, `check-days` | on, none, 7 | spreading over the providers, models never to use, how often `install` tests the free ones |
| `local-server`, `local-port`, `gateway-port` | `auto`, 0, 4000 | which program serves the local models, and the ports |
| `takeovers`, `takeover-model`, `turn-seconds` | 3, `auto`, 1800 | `notostack work`: how often another agent goes on, which Claude model it gets, and the time for one turn |
| `patience-seconds`, `answer-seconds`, `whole-answer-seconds`, `rest-seconds`, `delegate-seconds`, `run-tiers` | 45, 180, 300, 300, 540, 3 | time limits and retries |

- **A local model as leader** has to plan, use tools and check results. When you choose one, the screen offers a short test with five questions. A 4B model failed our test project as leader (23 of 64 checks), and did fine as helper. The test gives a hint; the choice stays yours.
- A change takes effect at once: the gateway restarts, and the agents' files and the plugin options follow. Restart open Claude Code and Hermes sessions.
- Your choices are in `<home>/settings.json`, which holds only what differs from the defaults. A later install keeps them, and so does `uninstall`.
- **Set elsewhere:** the agents and parts to install (the menu of `install`), the projects where free models are allowed (`notostack free`), keys (`notostack keys`), and which tier gets which kind of task (`<home>/rules.json`, see "Routing and quota ledger").

### Agents

| Agent | What `install` can add | Its directory |
|---|---|---|
| Claude Code (`claude-code`) | the hook, the `CLAUDE.md` block, the idle handoff, Ponytail, Caveman | `~/.claude` |
| Codex CLI (`codex`) | a marked block in the global `AGENTS.md` | `$CODEX_HOME`, or `~/.codex` |
| Hermes (`hermes`) | marked blocks in `SOUL.md`, the gateway's models, Ponytail, Caveman, the handoff skill | `$HERMES_HOME`, or `~/.hermes` (`%LOCALAPPDATA%\hermes` on Windows) |

An agent counts as found when its directory exists; notostack never creates one, so start a new agent once first. In a terminal, `install` asks which of the agents it found to set up. With `--yes` or `--dry-run` it does not ask: it takes Claude Code when it is there, plus any agent you set up before, and names the others it found. Without Claude Code it takes every agent it found. `--agent NAME` (repeatable) decides it for every mode. The gateway does not depend on an agent. None of this needs Claude Code to be installed.

The block for Codex and Hermes offers the code graph and, only when your catalog has a `local` or `free` model, says which tasks `notostack run` can take. It has no model tiers: notostack does not choose the model of those agents. Your own `<home>/agent_rules.md` changes its wording (`$agent` and `$run_advice`).

- **Codex:** if a non-empty `AGENTS.override.md` exists, Codex reads that file instead and does not see the block. `install` says so.
- **Hermes:** `SOUL.md` is the only instructions file Hermes reads everywhere, and its docs mean it for the agent's identity and tone, not for task notes. The block goes after your text. If that bothers you, leave Hermes out. `install` refuses when `SOUL.md` is missing or empty, because the block would then replace Hermes's identity.
- **One file for two agents** (for example `AGENTS.md` as a symlink to `CLAUDE.md`) can hold the block of one agent only, so `install` refuses the second.

### Codex CLI and Hermes on gateway models

```
notostack install --only agent-models
```

adds the gateway's `local` and `free` models to Codex CLI and Hermes, in files of its own that `uninstall` deletes, and starts the gateway (or restarts one that runs older code or other models). Codex keeps its default, and its `config.toml` is not opened. A Hermes that has no provider yet, as after its own install, gets these models as its default: notostack sets `model.provider` and `model.default` with `hermes config`, and `uninstall` puts back what was there, unless you changed it since. A provider you chose stays.

| Agent | Command |
|---|---|
| Codex CLI | `codex --profile notostack` (another model: add `-m MODEL`, for example `-m notostack-free`) |
| Hermes | `hermes` when these are its default, else `hermes chat --provider notostack -m MODEL` |

- **Which models:** those with provider `litellm` and a `context_tokens` of at least 64,000 or none given. Hermes refuses a smaller window. The default is `notostack-auto` when you have both kinds, else the local or the rotating free one.
- **`notostack-auto` tries them all:** in a project listed for free models the free ones first, then the local ones, and last the free ones that failed a short while ago; everywhere else only the local ones, so Hermes works in any folder.
- **Hermes hands work to a smaller model by itself.** With both kinds of models, its own subagents (`delegate_task`) get `notostack-helper`: a local model that is not at work for another conversation, else a free one where that is allowed. From Hermes 0.22.5 on, its agent can also pick a model for each subagent from the list of `notostack models`. A short note in `SOUL.md` tells Hermes when to use them. This needs no Claude Code. Subagent settings (`delegation.provider`, `delegation.model`) that you made yourself stay. `hermes -z` starts at most two subagents, a Hermes default (`delegation.oneshot_max_children`).
- **Keep the GPU free while you play.** The setting `local-check` takes a command, for example `notostack settings local-check /home/me/bin/gpu-is-free`. The gateway runs it before it uses a local model (the answer counts for 2 seconds). Exit code 0 means the local models may be used. Any other code, or no answer within 5 seconds, means they may not: `notostack-auto` and `notostack-helper` then use only free models, and a local model named directly is refused. In a project that is not listed for free models nothing is left to use, and the agent is told so. A request that has already started is not stopped, and programs that call your local server directly are not affected.
- **You decide who leads and who helps.** The orders above are defaults. With a strong local model, `notostack settings lead local-first` lets it lead (see "Settings").
- **`notostack-free` stands for whichever free model works** (see "Rotation"). Naming one model with `-m` uses that model only.
- Run the command again after you change `models.json`.
- **Free models stay limited to the projects you allowed** (see "Free models and your code"). The agents hold no key. They ask notostack for it at each start, and in a project that is not listed they get a key that opens only the local models. The gateway enforces this. It is a guard against mistakes, not against a program that sets out to read the main key's file as your user.
- **After a reboot** the first Codex CLI or Hermes session, or handed-over task, starts the gateway, with the profile and port of the last start (about 10 seconds). After `notostack gateway stop` it stays stopped, also by `install`, until `notostack gateway start`.
- **After a gateway restart** the keys are new: restart an open Hermes 0.19 session; Hermes 1.x asks again for a new session. Codex asks again by itself when a key is refused, by its docs; that was not tested.
- **Usage** of these sessions is not in the ledger, so the limits in `models.json` do not hold them back. The provider's own limits do.
- An agent sends far more than `notostack run`: about 10,000 tokens with its first message, and a request for every step. Small free tiers run out fast.

### Claude Code and Hermes together

```
notostack install --only cooperate
notostack delegate --to hermes "list every caller of parse_config, with file and line"
notostack delegate --to hermes --write "add type hints to src/util.py"
notostack delegate --to hermes --apply "add type hints to every module in src/"
notostack delegate --to claude-code "review the uncommitted changes for bugs"
```

Start in either one. `cooperate` puts a short note in both agents' instructions: Claude Code hands Hermes bulky, self-contained work and keeps planning, hard bugs and reviews; Hermes asks Claude Code for a plan, a review or help when stuck. You can also run `delegate` yourself.

- **The other agent works in a copy** of your repository, at its present state including uncommitted changes (a file that is new to git comes along when the task names it, its folder or a file in the same folder; hidden files such as `.env` only by their own name). Your files are not touched. With `--write`, its changes are saved as a patch in `<home>/delegate`, and nothing applies it by itself: read it, then `git apply` it. `--apply` does that for you, all of it or nothing, and then runs the check that `notostack add` saved: the new code runs with your rights before anybody has read it. If nothing was changed, it says so (`warning` with `--json`). If the agent fails or runs out of time, the command fails, and names the patch with the changes made so far.
- **What it may do:** read files, and with `--write` edit files in the copy. `--shell` (Hermes only) also lets it run any command, unattended, with your rights; the copy does not contain that.
- **Hermes 1.x** (and anything newer than 0.19) keeps one background process for all its sessions. A handed-over task gets one of its own, in a temporary home without your Hermes settings, memory or accounts, so it works only through the gateway (`agent-models`). It is stopped and removed when the task ends.
- **Quotas:** Hermes takes `notostack-free` in listed projects, else the first local gateway model that has budget left in the ledger. If there is none, or `agent-models` is not set up, it uses the provider you gave it, which may cost money. Claude Code runs `sonnet` unless you pass `--model`, and draws on your plan. Both are recorded in the ledger when the model is in the catalog.
- **Limits:** the task needs a git repository with a commit. A run is stopped after 540 seconds (`--timeout`). A handed-over agent cannot hand work on. When Claude Code's limit is reached, `delegate` fails and says so; the agents do not switch by themselves.
- No saving has been measured for `delegate`. One test with tokens and times: [docs/COOPERATION_TEST.md](docs/COOPERATION_TEST.md).

#### The same way of working from both sides

Free and local models build, the project's own check tests, and Claude reviews. `cooperate` sets this up for both agents (the gateway is needed: on Windows, with Docker):

- **You start in Claude Code.** A model of the gateway reads each message of 40 characters or more, and says whether it holds a large piece of work that Hermes can do. If so, that work goes to Hermes first: a hook refuses Claude's edits in the project, and commands that do more than read, until the handover has ended, well or badly. Claude gets a note beside your message: it hands the work over with `delegate --apply`, which puts the changes into the files and runs the check (Hermes gets one more try when it fails and time is left), then reads the change once and repairs real faults. Small work, planning, unknown faults, security, git and questions stay with Claude. When no free or local model answers, Claude gives the work to a Haiku or Sonnet subagent.
- **You start in Hermes.** When Hermes wants to end after changing files in a git repository, notostack runs the project's check (`notostack add` saves it), then Claude reads the change with tools that only read. On a fault Hermes gets one try. If the result is still wrong, Claude repairs the files itself: it edits files in the project, without a shell. The check runs in your project with your rights, like any test you start.
- **Claude's plan is used up?** Hermes ends without the review and says so. `notostack reviews` lists what waits, `notostack reviews --run` in the project's folder lets Claude review it later (it prints the faults and changes nothing), `--clear` forgets it. The list, with your tasks, is in `<home>/reviews.json`, readable only by you.
- **What it costs:** a few seconds before Claude starts on a longer message (at most 10, then Claude goes on and sorting rests for 5 minutes), one free request for each, and one Claude review for each finished change of Hermes, or three calls when Claude has to repair. Hermes shows nothing while Claude reads. For this, `notostack install` lets Hermes wait up to 10 minutes for its plugins (`plugins.hook_callback_timeout`, 30 seconds before; `uninstall` puts it back). It holds for all your Hermes plugins. When the time ends, Claude stops too, so no file changes after Hermes has finished, and the review waits.
- **Your messages** go to free providers only in projects where you allowed them. Elsewhere a local model reads them, or none. The log has the answer (`hand`, `keep`, `failed`) and the seconds, never the text.
- **Small work is cheaper without a handover.** In a first trial (three small jobs, one run each, 2026-12-25) every result was right, but Claude with a handover cost $1.63 and took 14 minutes, against $1.32 and 2 minutes alone, because it explained the job, studied the code while it waited and rewrote the draft. So only large work is handed over now. The same jobs started in Hermes took 10 minutes and, with the reviews done later, $0.28 of Claude use (repairs not included).
- **Larger work, started in Hermes, used a fifth of the Claude cost.** One run each of a small app with four modules (2026-12-25), 64 of 64 hidden checks passed each time: Claude alone $1.46 (Opus) and 4 minutes, started in Hermes $0.31 (Sonnet, two reviews and a repair) and 12 minutes. Claude's reviews found 9 real faults and one that was none. Started in Claude with advice only (`hand-over advice`), Claude judged the job too small, did not hand it over, and saved nothing ($1.50). With `force`, Hermes built the first version (63 of 64) and Claude repaired it: $0.88 and 10 minutes, 40% less than Claude alone.
- **One review is not a guarantee.** In the first trial Claude found real gaps in two of the three results, and missed a fault in the third that a second review found.
- **You want Claude to do it?** Say so in the message ("do it yourself"), or just write again: your next message lifts the hold. `notostack settings hand-over advice` lets Claude decide each time.
- **Limits:** Large work takes longer this way. The hold is a reminder, not a lock: it knows commands by their names. The sorting model sees only the message, not the conversation. The review needs a Hermes model whose name begins with `notostack-` (the default with two or more models) and the setting `agent-picks-model`. `notostack work` and handed-over tasks are not reviewed this way, because they have a check of their own.
- **Switch it off:** `notostack settings hand-over off`, `notostack settings claude-review off`.

### An existing project

notostack is installed once per computer, and its notes for the agents apply in every folder. `notostack add` sets up what belongs to one project:

```
cd my-project
notostack add             # shows what it found and what it would do, then asks
notostack add --dry-run   # only shows it
notostack remove          # undoes it
```

- **Your files stay as they are.** The only new file is `.claude/rules/notostack.md`, a note that tells Claude Code which work to hand over in this project. It loads beside your `CLAUDE.md` or `AGENTS.md`. A line in `.git/info/exclude` hides it from git, so nobody else gets it. With `--share`, git sees the note and you can commit it: other people need notostack on their own computer for it to work. `--no-note` leaves it out, and without Hermes there is none. Hermes does not read this file; it has the general note in `SOUL.md`.
- **The test command.** It guesses it from the project's files (Makefile, `package.json`, Python tests, Cargo, Go), asks you, and offers to run it once. `notostack work` then uses it as its `--check` when you start it in the project's top folder. `--check COMMAND` sets it, `--check ''` means none.
- **Free models.** It asks whether they may be used here, and names who would get the code. `--yes` never answers that question for you.
- **The code graph** is offered in a repository with 300 or more files.
- **The note is advice,** and no effect on token use has been measured. For a job that should go to a free or local model first, use `notostack work --first hermes`.
- **At the end** it lists which models can work in this project now, and what is missing for the others.

Run it again at any time: it changes only what is different. `remove` also takes back the permission for free models. `notostack uninstall` undoes it in every project. The list of projects is `<home>/projects.json`.

### One job that does not stop when one agent fails

```
notostack work --check "python3 -m unittest" "Build the app in SPEC.md"
notostack work "Rename the config module and repair every import"
```

`notostack work` gives the job to one agent, checks the result, and lets another agent or a stronger model go on until it is right:

1. **Who begins:** a small Claude model (Haiku) reads the job and chooses Hermes with free or local models, or Claude Code with Haiku, Sonnet or Opus. `--first hermes` or `--first claude-code` decides it yourself.
2. **Is it done?** Your `--check` command decides, for example the tests. An agent that only says so is not believed. Without one, given here or saved with `notostack add`, another turn compares the job with the files and repairs what is missing. The same happens when the agents wrote or changed the tests themselves: such a check only shows that they agree with themselves. Tests that you wrote are the best check.
3. **If not:** when the agent failed, ran out of time or left the check failing, the next one starts from the files that are there and is told what went wrong. It is never the one that just failed: Claude Code repairs after Hermes, a stronger Claude model after a weaker one, and Hermes goes on when your Claude plan is used up. When only one agent is installed, it goes on in a new session.

- **The handoff note:** the agents pass each other one note in `docs/handoffs/`, the folder the idle handoff uses too. It holds the job, and the agents keep their progress in it while they work, because an agent that is stopped cannot write it any more. After each turn, notostack adds how it ended, the changed files and the end of a failing check. Read it before you commit it. The notes are plain Markdown: to browse them in Obsidian, open the folder as a vault.
- **Limits:** one `notostack work` at a time in a project, at most 3 takeovers (`takeovers`), 30 minutes for each turn (`turn-seconds`). `takeover-model` fixes the Claude model. The exit code is 0 only when the job is done.
- **Unlike `delegate`, it works in your directory**, unattended. Hermes can run commands with your rights, as in any `hermes -z`. Claude Code may edit files and run your check. Commit your own work first.
- Claude Code's turns and the choices count against your plan.

### Ponytail, Caveman and the handoff skill

```
notostack install --only ponytail --only caveman --only handoff-skill
```

| Item | What it does | Claude Code | Hermes |
|---|---|---|---|
| `ponytail` | [Ponytail](https://github.com/DietrichGebert/ponytail) 5.4.0 (MIT): the smallest change that works | its plugin | its own Hermes plugin |
| `caveman` | [Caveman](https://github.com/JuliusBrussee/caveman) 5.1.0 (Apache-2.0): short answers | its plugin | its skills, and a block in `SOUL.md` that makes it the default voice |
| `handoff-skill` | the `handoff` skill of [auto-handoff](https://github.com/obie/auto-handoff) (MIT): a note for the next session | in the item `handoff` | the skill; it runs when you ask for it |

- Each is pinned to one commit. A plugin you already have is kept; if it is switched off, `install` switches it on, and `uninstall` switches it off again.
- A file of that name that Hermes already has, and that notostack did not put there, is left alone.
- "stop caveman" or "normal mode" ends the short answers for a session. Restart open sessions after the install.
- In a test of 64 Claude Code sessions on one machine (2026-12-23) neither Ponytail nor Caveman changed the cost by more than the noise. They change how the agent writes, not the bill.
- What the review, security-review, simplify and Office skills of Claude do, Hermes ships itself (`requesting-code-review`, `simplify-code`, `pdf`, `microsoft-office`).

A `<home>` that notostack creates is owner-only (mode 0700); an existing one keeps its mode. `manifest.json` and `ledger.json` are written owner-only (0600). `manifest.json.lock` and `ledger.json.lock` in `<home>` are lock files that stop two notostack processes writing the same file at once. They are empty and safe to leave. `uninstall` removes `manifest.json.lock` with the manifest and keeps `ledger.json.lock` with the ledger.

## Optional tools and add-ons

Some tools help only in some projects, so they are off until you want them. In a terminal, `notostack install` ends with a list of them and asks what to install, switch on or off, or remove. Enter changes nothing. Later:

```
notostack addons                        # the same screen (without a terminal: the list)
notostack addons on rtk --dry-run       # each step, and the license
notostack addons on code-graph          # for the repository you are in
notostack addons off rtk                # keep it installed
notostack addons remove rtk
```

| Name | What it is | When |
| --- | --- | --- |
| `code-graph` | [code-review-graph](https://github.com/tirth8205/code-review-graph): Claude looks up callers and dependencies instead of reading files. Linux and macOS | Repositories with hundreds of code files, one at a time. In small ones it cost more than it saved in our tests |
| `rtk` | [RTK](https://github.com/rtk-ai/rtk), Apache-2.0 edition: shortens command output, in Claude Code and Hermes | Projects whose commands print a lot. No clear difference in our test of small sessions (0.6%) |
| `claude-skills` | Your Claude Code skills that are switched off, all at once. Shown only when some are off | When you need them again |
| `document-skills` | Anthropic's skills for Word, Excel, PowerPoint and PDF, in Claude Code | Without a claude.ai account that brings them |

**Add your own.** An add-on is one JSON file: another agent, a workflow, skills, plugins or tools. `notostack addons add my-addon.json` adds it to the list. [docs/ADDONS.md](docs/ADDONS.md) has the format, and `examples/addons` has examples. An add-on can run commands as you: read the steps that `on` shows before you say yes.

- Nothing here is part of `--yes`. In a script, name it: `notostack addons on rtk --yes --accept-license rtk`.
- `notostack uninstall` undoes the add-ons that notostack switched on, and keeps the files you added.

## Routing and quota ledger

```
notostack route --task-type debug --size 20000 [--json]
notostack ledger show [--json]
notostack ledger record --model ID [--requests N] [--tokens N] [--header "Name: value"]...
```

`route` picks the cheapest tier that can take the task. The first rule matching task type and size gives a minimum tier. The router walks tiers upward from there and takes the first tier with a model that fits the size (its `context_tokens`, if set) and has budget left. Within a tier it prefers the model with the most remaining budget (see Ranking below), and ties go to catalog order, or in the `free` tier to the model used least recently. It never routes below the rule's minimum tier. `route` and `ledger show` never write. `ledger record` and `run` write, both through the same locked `ledger.record` function.

Tiers, in order: `local`, `free`, `haiku`, `sonnet`, `opus`. Task types: `trivial`, `explain`, `edit`, `debug`, `review`, `refactor`, `design`.

Exit codes: `0` success, `1` runtime error (bad catalog or rules file, lock timeout, unreadable file, no matching rule), `2` usage error (argparse: unknown task type, bad or negative size, missing arguments; `ledger record` with a model id not in the catalog, which writes nothing), `3` no route (every tier from the minimum up is exhausted or has no fitting model).

Data files:

- `models.json` entries: `{id, tier, provider, context_tokens?, timeout_seconds?, limits?: {requests_per_window?, tokens_per_window?, window_seconds?}}`. `timeout_seconds` is how long `run` waits for an answer (default 120 for `local`, 300 for the other tiers). The shipped file has only the `haiku`, `sonnet` and `opus` aliases. Put `local` and `free` models in `<home>/models.json`.
- `rules.json` is `{"rules": [...], "subagents": {...}}`. Rule entries: `{id, task_type, max_size_tokens?, min_tier}`. Order matters and the first match wins. A size equal to `max_size_tokens` matches. `subagents` maps a Claude Code subagent type to a task type; a type it does not name is not routed (see Claude Code hook). A `"*"` entry, required before v0.9.7, is accepted and has no effect. Without `subagents`, or as a bare list of rules (the format before v0.5.0), the file uses the shipped `subagents` table.
- A file at `<home>/models.json` or `<home>/rules.json` replaces the shipped file whole, with no merging. An override of `models.json` therefore needs the Claude aliases too if you want them. `<home>` is `$NOTOSTACK_HOME` or `~/.notostack`.

Ranking within a tier: models with no budget left are excluded. Among the rest, a model with no limits and no header data ranks first. Next come models with a computable remaining fraction (remaining divided by the catalog limit, the lower of requests and tokens), ranked by that fraction. Then models with only header-reported tokens, ranked by raw tokens, and last models with only header-reported requests, ranked by raw requests.

The shipped thresholds are untuned defaults:

| Task | Rule |
|---|---|
| trivial | any size: local |
| explain | up to 8000 tokens: local, else free |
| edit | up to 4000: local, up to 32000: free, else haiku |
| debug | up to 8000: free, up to 64000: haiku, else sonnet |
| review | up to 32000: free, else haiku |
| refactor | up to 16000: haiku, else sonnet |
| design | up to 64000: sonnet, else opus |

The ledger is `<home>/ledger.json` (`schema_version` 2; a version 1 ledger is read and upgraded on the next write). Per model it keeps request, token and cost counters in a fixed window (the model's `window_seconds`), plus values reported by response headers. `x-ratelimit-remaining-requests`, `x-ratelimit-remaining-tokens`, `x-ratelimit-reset-requests`, `x-ratelimit-reset-tokens` and `retry-after` are read, case-insensitively. Reset values may be `1s`, `6m0s`, `250ms` or plain seconds, and `retry-after` may be seconds or an HTTP date. Malformed values are ignored. `anthropic-ratelimit-*` headers are not read.

## Free models and your code

Free models are remote. notostack sends nothing to one unless you said yes for the project. It asks once per project, names the providers and what they do with your data, and remembers both yes and no:

- **When it asks:** in a terminal, during `install` and `keys`, at the first `run`, `delegate` or `work`, and when you start Hermes. Only if the gateway and a free model with a key are there. Enter means "not now", and it asks again next time.
- **What the answer covers:** the git repository you are in and all folders below it, or the folder itself when it is not in a repository. For your home folder it never asks, and the answer there is no.
- **Agents are not asked.** Without a terminal, as for an agent or a script, the answer is no until you give one, and the message says how. The Hermes desktop app and Codex CLI do not show the question either.
- **To give or change the answer:** `notostack free yes` or `notostack free no` in the project, in a terminal. `notostack free` shows it. This is a guard against mistakes, not against a program that sets out to get around it.

The answers are in `<home>/free_tier.json` (`~/.notostack/free_tier.json` by default), which you can also edit. The nearest folder above counts:

```
{"allowed_projects": ["~/code/my-public-project"], "denied_projects": ["~/code/my-public-project/private"]}
```

- The list starts empty. A project counts as listed when you run `notostack run` in that directory or below it, after following symlinks. Anywhere else the free tier is skipped: `run` uses a local model where the task's rule allows one, or the next paid tier, and says so on stderr. It is not an error. `route` gives the same answer.
- **Never list a broad parent, such as your home folder or the folder that holds all your projects.** Everything below a listed directory is allowed, so that would include every private project in it. notostack does not stop you. List each project by itself. A second worktree of a project elsewhere needs its own entry.
- The list is never read from a project, so a repository you clone cannot allow itself. A file that cannot be read or has a mistake in it turns the free tier off, with a warning.
- notostack checks the directory, not the text. Private code pasted into a prompt in a listed project is sent. A model you put in the `local` tier is trusted to be local; Ollama's cloud models are not.

Free providers may log prompts, even those that do not train on them. From their own pages on 2026-12-18 (terms change, check them yourself):

- **Groq:** does not train on API data. It can keep requests up to 30 days for reliability or abuse cases, unless you switch on Zero Data Retention in your account's Data Controls. notostack cannot check that setting.
- **Cloudflare Workers AI:** does not train on your content. AI Gateway logging, if you use it, stores whole prompts.
- **OpenRouter `:free` models:** the provider behind a model may train on prompts. Do not use them for private code.

### Free models take turns

A free model that fails stays in `models.json`; there is no need to remove it.

- `run` takes free models with equal budgets in turn, the least recently used first. Catalog order decides between unused ones.
- When one fails, `run` sends the same prompt to the next free model. It goes on to a paid tier only when every free model that fits was tried once. So a prompt can reach several of your free providers.
- A model that is down (a timeout, or an HTTP error other than 400, 413 and 422) rests for 30 minutes, or as long as its provider says in `Retry-After`. After that it takes its turn again, with a real task: there are no test requests. `notostack ledger show` prints `blocked_until` for each model.
- When nothing answers at all, for example because the gateway is stopped, `run` goes to the next tier at once and no model rests.
- A free model that hangs costs its whole `timeout_seconds` (default 300) before the next one is tried. Set a lower value for models that often hang.
- Codex CLI, Hermes and `notostack delegate` rotate inside the gateway instead: see "Rotation".

## Running a task

```
notostack run --task-type trivial "rename this variable"
echo "explain this stack trace" | notostack run --task-type explain --json -
```

`run` routes the task like `route`, sends the prompt to the chosen model and prints the answer. It then records one request, the tokens the provider reported and any rate-limit headers with `ledger record`. If the call fails, it warns, raises the tier floor one step and routes again, for at most 3 tiers. In the `free` tier it first tries your other free models, each once (see Free models take turns). `--size` defaults to an estimate of 4 characters per token.

A model's `provider` picks the adapter. Providers are listed in `providers.json` as `{"name": "base URL"}` or `{"name": {"base_url": ..., "api_key_file": "path relative to <home>"}}`. The shipped file has `ollama` at `http://127.0.0.1:11434/v1` and `litellm` (the gateway) at `http://127.0.0.1:4000/v1` with key file `gateway/master.key`. A file at `<home>/providers.json` replaces it whole. Every provider speaks the OpenAI-compatible `/chat/completions` API. Base URLs must be on localhost (`localhost` or a loopback IP). notostack ignores `http_proxy` and does not follow redirects, so requests never leave the machine. Remote free APIs are reached only through a local gateway.

Exit codes for `run`: `0` success, `1` every attempt failed or nothing above the failed tier could take the task (also bad data files, lock timeout), `2` usage error or empty prompt, `3` no route at the first attempt.

## Local models

Ollama does not give a model the context window it was trained for. Below 24 GB of GPU memory it uses 4096 tokens unless the model says otherwise, and it **cuts a longer prompt without an error**. So make a variant with a fixed window, and declare the same number in `models.json`. For a 12 GB GPU:

```
ollama pull qwen2.5-coder:7b
printf 'FROM qwen2.5-coder:7b\nPARAMETER num_ctx 16384\n' > Modelfile
ollama create qwen2.5-coder:7b-16k -f Modelfile
```

`<home>/models.json` (it replaces the shipped file, so keep the Claude aliases you want):

```
[
  {"id": "qwen2.5-coder:7b-16k", "tier": "local", "provider": "ollama", "context_tokens": 16384},
  {"id": "haiku", "tier": "haiku", "provider": "anthropic"},
  {"id": "sonnet", "tier": "sonnet", "provider": "anthropic"},
  {"id": "opus", "tier": "opus", "provider": "anthropic"}
]
```

How `run` protects you, for a local model with `context_tokens`:

- **A wrong declaration fails.** `run` asks Ollama for the model's real window (once per process, without loading the model). If `context_tokens` is larger, the prompt is not sent. A model without `num_ctx` has no window until it is loaded, so there the check comes right after the first call, and a bad answer is thrown away.
- **A prompt that is estimated not to fit is not sent.** `--size` does not switch this off.
- **A lossy answer is thrown away.** If prompt and answer took more tokens than the window, part of the prompt was lost. The same goes for an answer the server says was cut off. The call is counted.

In each case `run` says why and takes the next tier, **which may be a paid Claude tier**, or fails when there is none.

The estimate counts four letters as one token, each digit, symbol and line end as one, two bytes of other scripts as one, and each character of a long encoded run (base64, hex) as one. It leans high on purpose: on 16 kinds of text and three tokenizers it gave 0.94 to 3 times the real count (English about 1.35, code 1.3 to 1.7, Persian 1.2 to 1.4, Russian 2.5 to 3), with one exception of 0.5 for indented blank lines. So a prompt that only just fits may be passed on.

- **Timeout:** 120 seconds, then the next tier. Raise `timeout_seconds` on a slow machine: too low a value turns a free answer into a paid one.

**Where a silent cut is still possible:** the check against the real window covers the provider `ollama` only. For local models behind the gateway and for llama-swap, `context_tokens` is trusted. If it is larger than the window the server really uses, the server may cut the prompt, and `run` returns the answer as a success. Set it to the real window.

**Ollama version:** the full check needs Ollama 0.10.0 or newer. On an older one, a model with its own `num_ctx` (like the variant above) is still checked. A model without it cannot be: each call ends with "cannot confirm its context window", the answer is thrown away, and `run` takes the next tier, which may be a paid one. Before 0.1.18 no model can be checked, so every local call fails before the prompt is sent. The version numbers come from Ollama's source; only 0.21.2 was run.

`notostack doctor` asks Ollama about each of these models and warns when a loaded model is not fully on the GPU, or when its window differs from `context_tokens`. It never loads a model. It does not check llama-swap or models behind the gateway.

## Claude tiers

`run` reaches the `haiku`, `sonnet` and `opus` tiers through the `claude` command (Claude Code) that is already installed and logged in on your machine. For each call it runs `claude -p --model <id> --output-format json` with the prompt on stdin, no tools, and none of your Claude Code settings, hooks, plugins, skills or MCP servers (`--restricted`), in an empty directory `<home>/claude`. notostack makes no network call itself and never reads your login. It reads the JSON result and records, in the ledger under the catalog model, the request, the input plus output tokens, the model that actually ran (`last_model`) and `total_cost_usd` (`cost_usd`). `run` prints both. If Claude Code ran a model other than the one requested, notostack warns and records the model that ran. If the result is not valid or reports an error, the attempt fails and `run` escalates one tier as usual. If the output still carried usage data (a JSON object whose `modelUsage` lists a model), the failed call is counted anyway, like any call the provider answered: one request, its tokens, cost and model. If nothing usable came back (no output, bad JSON, no `modelUsage`, or a non-zero exit without such JSON), nothing is recorded.

- `total_cost_usd` is Claude Code's **list-price estimate**, not what you were billed. Subscription use is not billed per call.
- The child process gets only `PATH`, `HOME`, `TMPDIR` and `LANG=C.UTF-8` (and a few Windows names). Variables such as `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` are not passed, so log in with `claude auth login`.
- notostack does not pin a Claude Code version; Claude Code updates itself often. It depends on behaviour instead: the flags above and the JSON fields named here. `notostack doctor` checks that `claude --help` still lists every flag. If an update removes one, Claude Code refuses the call, and the attempt fails with a message naming the flag; if the JSON changes, the attempt fails too. Either way `run` escalates as usual, and no call ever runs without `--restricted` and `--tools ""`.

## Chat (claude.ai)

The folder [`chat/`](chat/) has advice for claude.ai chat: a model-choice table and text to paste into a Project's instructions. It is advisory only. Chat cannot read `CLAUDE.md`, cannot run local tools, hooks or `notostack`, and cannot see your ledger, so nothing is routed or enforced there. The files are not part of the installed package.

## Secrets

```
notostack secret set openrouter        # prompts without echo; or: printf %s "$KEY" | notostack secret set openrouter
notostack secret list [--json]         # names and backends, never values
notostack secret delete openrouter
```

Secrets need the extra `secrets`, which the install scripts add unless you pass `--no-secrets`. By hand: `uv tool install --force 'notostack[secrets] @ <path to clone>'`. Without it, `secret set` and `secret delete` exit 1 with that hint. Everything else works without it.

notostack stores each secret under service `notostack` in the native OS keychain: Windows Credential Manager, macOS Keychain, or Secret Service or KWallet on Linux. If none is available, for example on headless Linux or over SSH without a D-Bus session, it uses an encrypted file `<home>/secrets.cfg` (`keyrings.cryptfile`: AES-GCM with an Argon2-derived key, file mode 0600 on POSIX). The file's passphrase comes from `NOTOSTACK_SECRETS_PASSPHRASE`, or from a prompt in a terminal (asked twice for a new file). Without either, the command exits 1. notostack never uses a plaintext backend.

Names are 1 to 64 characters of `a-z`, `0-9`, `.` and `-`. `manifest.json` records each name and the backend holding it, never the value. `secret delete` refuses when the secret lives in a backend that is not available in this session. Deleting the last file-backed secret removes `secrets.cfg`.

## Free API keys: `notostack keys`

```
notostack keys --list       # the providers, their limits, what they do with your prompts, and where to get a key
notostack keys              # the guided setup
notostack keys --test       # try every free model now, one short request each
```

For each provider you pick (Z.ai, NVIDIA, OpenRouter, Google Gemini, Groq) it shows the page that makes a key, takes the key at a hidden prompt, stores it (see Secrets) and adds the provider's models that suit an agent to `<home>/models.json`; entries you have stay. Then it asks two things, each with No as the default: whether free models may be used in the present project, and whether to start the gateway and send each new model one short test request. It needs `notostack[secrets]`; the test needs the gateway.

The list is from the providers' own pages on 2026-12-24. Free offers change, so check the page. `<home>/free_providers.json` replaces the list.

### Finding and testing models: `notostack models`

```
notostack models            # the models your agents can use, with the results of the last test
notostack models --check    # look for free models again, and test them
```

The check reads the model list of each provider you have a key for, keeps what is free there and takes tools, and sends each model one request: five questions of rising difficulty, to be answered through a tool. It takes one to three minutes and uses one request per model of your free limits. No text of yours is sent, and each key goes only to its own provider. The result is `<home>/found_models.json`; your `models.json` is not changed, and an entry of yours for the same model wins.

- **What is free:** OpenRouter's list has prices, so every `:free` model at price 0 counts. NVIDIA's whole catalog is free to try within its limits. For Z.ai and Gemini the free models are named in notostack, from their price pages on 2026-12-25. Gemini is free only while your Google project has no billing. Groq is not checked: its limit is too small for agents.
- **When it runs:** when you ask, and during `install` when a key is new or the last check is more than a week old. The gateway restarts to load the result.
- **Who uses it:** the gateway sends new conversations to the best models first. Hermes 0.22.5 and newer shows its agent the list, and the agent picks a model for each subagent. `notostack delegate --to hermes --model ID` picks one for a task you hand over.
- The test is short. It sorts out models that cannot do the job; it does not measure how good they are at your work.

### Rotation

Free models come and go, so a model that fails is passed over, not removed:

- **Codex CLI, Hermes and handed-over tasks** use the gateway's own model `notostack-free`. A conversation keeps its model. A new one gets a model with the best result of the last check, and among equally good ones it goes to the provider with the fewest conversations at that moment, so tasks that run side by side share the limits of several providers. To lead a whole piece of work, models of 70 billion parameters or more come first (as far as the name says): in our test, smaller ones lost the thread. A conversation that had to start on a weaker model moves on when a clearly better one is available again. If that one refuses, or has not begun to answer after 45 seconds (3 minutes for the last one left, and for a request that is not streamed), the next one is tried within the same request, so the session goes on.
- **`notostack run`** has rules of its own: see "Free models take turns".
- **A failed model rests** for 5 minutes, then 30 minutes, 2 hours and at most 6 hours while it keeps failing (after "too many requests": until the time the provider gives, at most a day, else 1 minute at first; OpenRouter's daily limit rests all its free models). Then it may be tried again. When all of them rest, they are tried anyway. A request that a model calls invalid tries the next model but rests none.
- An answer that is still coming after 5 minutes is cut, and the model rests: some free models never stop writing.
- `notostack gateway status` lists what each model did since the gateway started; a restart forgets it. A model with a window under 64,000 tokens is left out of `notostack-free`.
- A project that uses `notostack-free` may send its text to any of your free providers, not to one only.

## Claude Code hook and CLAUDE.md advice

`notostack install` adds the hook and the advice to Claude Code's user settings (`~/.claude`), through `notostack.claude_hooks.install` and `notostack.shared_rules.install`.

- With `cooperate`: one `UserPromptSubmit` hook group (sorts your messages) and one more `PreToolUse` group on `Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `Bash` and `PowerShell` (large jobs go to Hermes first). `uninstall` removes both.
- One `PreToolUse` hook group in `settings.json`, matching the `Agent` tool (and its older name `Task`). The hook routes only the subagent types that the `subagents` table in `rules.json` names. Shipped: `Explore`, `Plan`, `claude-code-guide` and `statusline-setup`. It maps the type to a task type and routes that among the Claude tiers, using the task type's smallest size band: the prompt's length is not used, because a short prompt can ask for a lot of work. If the call names no model, the hook sets the routed tier. If it names a higher tier, the hook lowers it. A lower or equal tier, or a model outside haiku, sonnet and opus, is left alone. Each change comes with a note to Claude naming the new model and the reason. Every other type keeps the model it has: `general-purpose`, your own agents (a `model` in an agent's definition is never overridden) and forks, which always run on their parent's model. To route one of those types too, name it in your own `<home>/rules.json`; a fork is never routed.
- A marked block in `CLAUDE.md` with the shared rules: routing advice rendered from the template `shared_rules.md` and `rules.json`. The block names only tiers that have a model in your catalog: a rule whose minimum tier has none shows the next tier up that has one (the tier the router would use), or `no model`. It suggests `notostack run` only when your catalog has a `local` or `free` model, so run `notostack install` again after changing the catalog. Put your own `<home>/shared_rules.md` there to change the wording. It can use `$tiers`, `$task_rules`, `$subagents` and `$run_advice` (empty without such a model), and any other `$` must be written `$$`. The markers are HTML comments, which Claude Code strips before reading the file. Codex CLI and Hermes get a different, shorter block (see "Agents").

The hook fails open: if notostack itself fails, the call goes ahead unchanged. It never blocks a call and never changes permission prompts. There is no switch to turn it off; uninstalling removes it. `uninstall` removes only the group notostack added, even after Claude Code has reordered `settings.json`, and deletes a key or file only if notostack created it.

Each decision, changed or not, is appended as one JSON line to `<home>/hook_log.jsonl`: time, session and tool-use ids, subagent type, task type, estimated size, requested model, routed tier and whether it changed. For a type the hook does not route, the task type and the routed tier are null. Never the prompt. Past 5 MB the file is renamed to `hook_log.jsonl.1`, replacing the previous one. A failure to write the log never changes the hook's answer. The log is created owner-only (mode 0600; Windows has no such mode), and a file with broader permissions is tightened to 0600 on its next write. The hook never creates `<home>`: with no `<home>` there is no log. `uninstall` keeps the log and the ledger, prints their paths and says to delete them yourself if you want them gone.

If the `--home` directory in the hook command no longer exists, the hook still routes, with the shipped rules and catalog and no ledger, and writes no log (it never creates the directory).

## Idle handoff

In Claude Code's main session the prompt cache lasts one hour. Coming back later writes the whole context to the cache again. `notostack install` sets up two Claude Code plugins against that (preselected in its menu; on its own: `notostack install --only handoff`):

- [auto-handoff](https://github.com/obie/auto-handoff) (MIT, third party, pinned to one commit) writes a note to `docs/handoffs/` after 50 idle minutes.
- `handoff-move` (part of notostack) then runs `/clear`, so you come back to a new session. Your first message there tells Claude to read the note first, also when Claude Code was closed in between and you resume that session. It does not clear while you have a half-typed message or a background agent is running, and never after a handoff you started yourself. The old session stays in `/resume`.

**On context size too (off by default).** `handoff-move` can also hand off while you work: when a turn ends with at least as many tokens of context as you set, it runs the same handoff and then clears. Set it with `/plugin configure handoff-move` in Claude Code, or from a shell (100000 is only an example):

```
echo '{"context_tokens": "100000"}' | claude plugin configure handoff-move@notostack --values-stdin
```

Think before you turn it on: it clears a session you are using. It starts only when a turn has finished and at most once per session, waits for a later turn while you have a half-typed message or a background agent is running, and stays in the session if you send a message while the note is being written. `claude -p` runs are left alone. `notostack settings handoff-at 200000` does the same and takes 50,000 or more; 0 turns it off. Claude Code compacts at about 270,000 with the window below, so a higher value never triggers. We suggest no value, because our cost data does not support one.

It also sets `autoCompactWindow` to 300000 (the setting `compact-at`) in `~/.claude/settings.json`, unless you already have a value. A plugin you already have from another source is not installed a second time. Restart open Claude Code sessions afterwards.

Claude Code has to stay open for the note to be written, and the notes appear as untracked files in your repository. To turn off only the automatic move: `claude plugin disable handoff-move@notostack`. `notostack uninstall` removes both plugins, and the setting if it still has the value notostack set.

**Measured:** In one test on 2026-12-24 (4 pairs of sessions, one task, about 135,000 tokens of context), continuing after a 65-minute break cost 69% less at list price (95% interval 66% to 72%). The handoff itself cost about 0.13 USD, so by our calculation it pays for itself if you continue the work after about 1 idle break in 7. This is not the saving on a normal bill, which depends on how often you come back to a large session after more than an hour. The compaction window was not tested. Method and limits: [docs/CONTEXT_COST.md](docs/CONTEXT_COST.md).

## Measuring: `notostack report`

```
notostack report [--days 7] [--baseline haiku|sonnet|opus] [--json] [--claude-dir ~/.claude]
```

Changes nothing, and makes no network call. For the last `--days` days it prints:

- Claude Code usage from its transcripts in `~/.claude/projects`, per model, split into main session and subagents: input, output, cache writes (5 minute and 1 hour), cache reads, and a cost at list prices. A response Claude Code wrote on several lines is counted once.
- The hook's decisions from `hook_log.jsonl`, per requested and routed model. A changed decision is matched to its subagent's transcript, and the same tokens are priced on the requested model. That difference is an estimate: the requested model might have used a different number of tokens. A subagent call that named no model has no observed counterfactual, because the model Claude Code would have picked is not recorded. Without `--baseline` the report shows those decisions' counts and observed costs, and says plainly that no saving can be stated for them. With `--baseline <tier>` it prices them on that tier, and every such figure is labelled `assumed baseline: <tier> (not observed)`. There is no default baseline: which tier Claude Code would have used is your assumption, not a measurement. Calls the hook did not route are counted in rows marked `not routed`, with no price.
- notostack's own ledger, per tier.

### Codex CLI and Hermes, through ccusage

```
notostack install --only ccusage           # shows the license (MIT) and asks
```

[ccusage](https://github.com/ccusage/ccusage) is optional and third party. Without it, `notostack report` prints exactly what it prints today, for Claude Code only. With it, the report has one more section (and one more JSON key, `agents`): tokens per model and a list-price cost for each of Codex CLI and Hermes that is found on the machine.

- `install` downloads the ccusage 20.1.3 binary for your system from the npm registry (about 4 MB, no Node needed), checks it against a SHA-512 pinned in notostack, and keeps it in `<home>/ccusage`. `uninstall` deletes it.
- ccusage has telemetry that is on by default. notostack turns it off with its documented switch, `CCUSAGE_TELEMETRY_DISABLED=1` (and `DO_NOT_TRACK=1`), and runs it with `--offline`. Checked on Linux with a system-call trace on 2026-12-24: no socket was opened and no file was written. notostack does not change your own ccusage settings and does not use them. If you run ccusage yourself, its telemetry is your choice.
- **Reading Hermes is experimental in ccusage**, and its Codex support is a beta. Treat those numbers as a guide. A model without a price makes the agent's cost `unknown`.
- It counts whole UTC days, so its first day starts up to 24 hours before the report's window.
- ccusage reads Hermes's SQLite database. SQLite can leave its usual empty `state.db-wal` and `state.db-shm` beside it; the database itself is not changed.

Costs in the other sections use `data/prices.json` (Anthropic's list prices, with the date they were copied). They are estimates, not your bill; subscription use is not billed per token. A model missing from the price list shows its tokens with the cost `unknown`.

## Gateway (LiteLLM)

```
notostack gateway start [--profile laptop|pc] [--local-port PORT]
notostack gateway status [--json]          # exit 0 when running and healthy
notostack gateway stop
```

The gateway is LiteLLM 1.110.1 in its own venv at `<home>/gateway/venv`. The library function `notostack.gateway.install` installs it after license consent. `notostack install --accept-license litellm` calls it. The install uses a hash-pinned lock that ships with notostack (Linux x86_64 and macOS arm64), and is refused if it adds a `.pth` file. `notostack.gateway.uninstall` stops the proxy and removes `<home>/gateway` and its manifest entry.

`start` writes `<home>/gateway/config.yaml` with every catalog model whose `provider` is `litellm`:

```
[
  {"id": "qwen-gw", "tier": "local", "provider": "litellm", "upstream": "qwen2.5-coder:7b"},
  {"id": "groq-8b", "tier": "free", "provider": "litellm", "upstream": "groq/llama-3.1-8b-instant", "secret": "groq"}
]
```

- Local models go to Ollama at `127.0.0.1:11434` (`laptop`) or to llama-swap at `127.0.0.1:8080` (`pc`). If yours listens elsewhere on this machine, pass its port once: `notostack gateway start --profile pc --local-port 9292`. Without `--profile`, `start` uses the profile and port of the last start; the first time, the one whose program answers, else `laptop`. `upstream` is the model name there; it defaults to `id`.
- Free models are used only in projects you name (see Free models and your code).
- Free-API models use `upstream` as LiteLLM's model name. Their key is the secret named in `secret` (`notostack secret set groq`). A model whose secret is not stored is skipped with a warning. The config holds only an environment-variable reference, never the key.
- Claude tiers are refused: subscription OAuth never goes through the gateway.

The proxy listens on `127.0.0.1:4000` only (the port is the setting `gateway-port`). It runs with a scrubbed environment: `PATH`, `LANG`, `HOME` set to `<home>/gateway`, `CONFIG_FILE_PATH`, a master key and the secrets the config needs. Each start writes a new random master key to `<home>/gateway/master.key` (mode 0600), which `run` sends to the gateway, and a second key to `local.key`, with which the gateway answers only for local models (see "Codex CLI and Hermes on gateway models"). `stop` ends the whole process group and deletes both keys.

**The gateway in Docker.** `notostack install` asks whether the gateway goes into Docker, and `notostack settings gateway-docker on` or the settings page moves it there later (`off` moves it back). It then has no access to your files. If Docker is missing, `install` shows the commands that install it (apt, dnf, pacman, Homebrew or winget) and runs them only after a yes. notostack builds the image itself from [the files here](src/notostack/data/gateway/docker) with the same hash-pinned packages (about 1 GB) and starts it with Docker Compose: read-only, without privileges, as your own user, and reachable from this computer only. Your keys go into the running container through a pipe in memory, so they are not in the image, in `docker inspect` or in a file. That is also why `docker compose up` by hand is not enough: use `notostack gateway start`. The setting `local-check` does not work with it, because a container cannot run a command of your computer. It was run on Linux; Docker Desktop on macOS and Windows is untested.

How the port and the key are protected:

- `start` refuses, with exit 1, if anything already answers on its port (`127.0.0.1` or `::1`). It never moves to another port.
- notostack binds the port itself before a key exists and hands the open socket to the proxy, which holds it until it ends. LiteLLM's app is served by a small notostack launcher, not by LiteLLM's command line.
- Before sending the key, `run` connects and then checks that the same process (pid and start time) is still running. The key is never sent to another address, even if `providers.json` says so.
- The key and state files of a proxy that died are removed by the next `run`, `gateway status`, `gateway start` or `gateway stop`.

What this does not protect against:

- Any program running as your user (or as root) can read the key file and the proxy's environment, which holds the master key and your API keys.
- Another user of the same machine can take port 4000 so the gateway will not start, and can reach the running gateway, which rejects model calls without the key.
- A client of your own that you point at port 4000 gets none of these checks.
- Traffic on loopback is not encrypted.

LiteLLM telemetry is off by default, and `LITELLM_LOCAL_MODEL_COST_MAP=True` stops its cost-map download. The proprietary `litellm-enterprise` package and the prebuilt `litellm-gateway` binary are not installed.

## Development

```
uv run notostack version
uv run python -m unittest discover -s tests
```

## Known limits

- JSON files (for example `settings.json`) get one notostack-owned top-level key, `_notostack`. Key order and values of other keys are kept. The file is re-serialized with `json.dumps` using the detected indent (spaces or tabs) and the trailing-newline state of the original. Non-canonical formatting (inline arrays, custom spacing, extra blank lines) is normalized on first write. Files already in canonical `json.dumps` form round-trip byte-identically.
- Upgrading from 0.9.0: run `notostack gateway stop` before installing the new version. A gateway left running by 0.9.0 is not sent the key; stop it and start again.
- The gateway's port protections have been run on Linux; on macOS they run in CI with a stand-in proxy, and ran once on a GitHub runner with real LiteLLM (2026-12-18).
- What has not been verified (Phase 1 close, 2026-12-07): native keychains other than Linux Secret Service (a fake backend only; Secret Service and the encrypted file were run on Linux on 2026-12-09); a real model behind the gateway on macOS (LiteLLM ran there once, on 2026-12-18, with a stub model server); Claude Code on Windows and macOS (the Claude adapter, the hook and `install` ran against a stub `claude` there); a model mismatch and a real `is_error` result (stubs only). `install` and `uninstall` were run against a real `~/.claude` on one Linux machine only; start with `notostack install --dry-run`.
- Python 3.10 is the declared floor. The test suite passes on Linux, Windows and macOS CI with Python 3.10, 3.12 and 3.14.
- Installs are not offline. With uv 0.11.23, the version the install scripts install, uv builds notostack with its own built-in copy of the build backend and downloads none (checked 2026-12-18). With another uv version, `uv tool install` fetches the build backend `uv_build==0.11.23` from PyPI, pinned by version, not by hash. The `secrets` extra is pinned by exact version, not by hash.
- Python for notostack is not pinned by the installer. If no Python 3.10 or newer is found, uv may download a managed one.
- The uv installer is pinned by SHA-256: `install.sh` `f2217f2fe451df47895a580143e2707b59c995186b47dfaa2e92b1aedf0dc764`, `install.ps1` `3f0d49a6eb9953866012065b6f119e2431d9e93d51455f7a55543002207d0183`.
- CI runs a real install, reinstall and uninstall round trip with `install.sh` on Linux and macOS and with `install.ps1` on Windows PowerShell 5.1 and pwsh. Other shells and OS versions are not tested.
- The routing hook lives inside Claude Code's own `hooks` key, which the owned `_notostack` key cannot cover. The manifest records the exact group added. Install then uninstall is byte-identical for a file laid out the way a JSON writer lays it out (indent, key order, non-ASCII and final newline are kept) that nothing else rewrote in between. A file with hand-compacted parts is re-laid-out on install (the dry run prints a note and the diff) and uninstall cannot restore that layout. Observed on Claude Code 2.1.337 in a throwaway home: when Claude Code rewrites `settings.json` it uses a 2-space indent, keeps non-ASCII, adds a final newline and reorders keys, and a hook group comes back value-identical. After such a rewrite, uninstall removes exactly notostack's group and leaves the file as Claude Code wrote it, so the bytes differ from the original. This was observed on Linux with one Claude Code version only.
- The hook is turned off by `disableAllHooks`, `--bare` and the managed `allowManagedHooksOnly`. The CLAUDE.md advice still applies then.
- The hook sets a model on calls to the subagent types it routes when they name none. That model can be higher than the session's own model, which the subagent would otherwise inherit.
- The hook returns `updatedInput` without a permission decision. In auto mode (seen on Claude Code 2.1.352, 2026-12-18), a subagent call the hook changed is not run at first: Claude Code reports that a hook changed the input after the auto-mode review and asks for the call to be sent again with the changed input, which then runs. One extra round trip per changed call; nothing is blocked. The hook sees both calls, so the decision log has two records for such a call: one changed, then one unchanged.
- The no-model rule and auto mode are to be revisited when the ledger has real data.
- The `subagents` table is an untuned default. `general-purpose` subagents are not routed, so they run on your session's model unless the call names one.
- The hook sees the subagent's type, not its definition. If you define your own agent under a name the table lists (for example your own `Explore` with a `model`), the hook routes it like the built-in one. Remove the name from the table in your `<home>/rules.json` to stop that.
- The hook command records the absolute path of the Python that ran the install. If notostack moves, install again. A hook that fails to launch never exits 2 (Claude Code's block code): a missing module exits 1, and a missing Python has no exit status at all (tested). Claude Code's docs say such failures do not block unless the hook sets `onFailure: "block"`, which notostack never does. A launch failure inside a live Claude Code session was not tested.
- `uninstall` never deletes the ledger, a catalog override or the `claude/` working directory in `<home>`, so `<home>` stays when they exist. An older notostack than the one that wrote a manifest is not supported. If the manifest is lost, `install` finds notostack's group and block already in the files, adds nothing and adopts them into a new manifest; a later `uninstall` then removes them but cannot know whether it created the `hooks` containers or `CLAUDE.md`, so it leaves an empty `"PreToolUse": []` and an empty `CLAUDE.md` behind.
- For Claude Code only `~/.claude` is used. A Claude Code config directory set elsewhere is not detected.
- The Codex and Hermes parts were run on Linux only (2026-12-24), in throwaway homes: Codex CLI 0.180.0 and 0.142.0 and Hermes 0.19.0 with a stand-in model server, and Codex CLI 0.142.0 and Hermes 0.19.0 with one real free model. Hermes 1.1.1 was run on 2026-12-25 with the stand-in server and, for one question each way with Claude Code, for real. Setting Hermes's default, Ponytail, Caveman and the handoff skill were run with Hermes 1.1.1 and 0.19.0 and Claude Code 2.1.358 in throwaway homes. After `uninstall`, Hermes keeps `ponytail` in its list of disabled plugins, and `hermes config` may have moved a line of its `config.yaml`. `tests/live/calculator_live.py` lets the real agents build a small app without help, checks it and counts the tokens of each. Changing an agent's directory variable after `install` leaves the old block where the manifest says it is; `uninstall` still removes it.
- The hook was seen live on Linux only: lowering a `sonnet` subagent to `haiku` on Claude Code 2.1.339 (stream-json call; earlier proofs on 2.1.337 and 2.1.335), and on 2.1.352 (2026-12-18) setting `haiku` on subagent calls that named no model, lowering a `sonnet` request to `haiku`, and logging its decisions. The Claude tier adapter was last run for real on 2.1.339. notostack checks behaviour, not the version (see "Claude tiers"). If a Claude Code update changed the hook's input or output format, the hook would stop routing (it fails open: Claude Code runs the subagent unchanged); `notostack doctor` cannot see that, so recheck the hook after a large Claude Code update. Claude Code itself was not run on macOS or Windows; the hook and the adapter are tested there with a stub `claude` only.
- Marked text blocks (CLAUDE.md and env files) are for text files only. Their content must not contain its own begin or end marker line.
- Consent: `notostack consent <tool>` shows the license and asks; only `yes` or `y` (any case, surrounding spaces ignored) accepts. `--accept-license` accepts without prompting; the license text is still printed. Without a TTY and without the flag, it declines and exits 1. Consent is recorded per tool and version, and a version change needs a new prompt.
- Consent accepted by `notostack consent` alone is not persisted. The gateway, handoff, ccusage, Ponytail and Caveman installs, through `notostack install`, record consent in their manifest entries.
- `notostack install --accept-license TOOL` is repeatable (`litellm`, `auto-handoff`, `ccusage`, `ponytail`, `caveman`). `notostack consent` still does not persist anything on its own.
- The idle handoff was proven with Claude Code 2.1.357 in the terminal only, on Linux and, with a stand-in API, on Windows. It uses Claude Code's early-access plugin hooks, so an update can break it. After `uninstall`, Claude Code leaves empty `enabledPlugins` and `extraKnownMarketplaces` keys in `settings.json` and its own `plugins` folder.
- The tool registry lists five tools, `litellm` 1.110.1, `auto-handoff` 0.1.0, `ccusage` 20.1.3, `ponytail` 5.4.0 and `caveman` 5.1.0. ccusage was run for real on Linux x86_64 only, on made-up Codex and Hermes logs; its other builds are pinned by checksum and were not run. The CI wheel job checks that `tools.json`, `models.json`, `rules.json` and `providers.json` are in the installed wheel. It also checks `shared_rules.md`, `agent_rules.md` and both gateway lock files.
- `notostack doctor` reads the environment only. Its one kind of request goes to Ollama on localhost, and only when `models.json` has a local model of the provider `ollama` (see Local models). Its probes are `uv --version`, `claude --version`, `claude --help`, and `node --version` only when a registered tool needs Node. It also checks that the recorded hook is still in `settings.json` and that its Python exists, and, when the gateway is installed, whether it runs. The only write: like `gateway status`, it removes the leftover key and state files of a gateway that has died. A missing `claude` is a warning, never a failure.
- The manifest path is `$NOTOSTACK_HOME/manifest.json`, or `~/.notostack/manifest.json` when `NOTOSTACK_HOME` is unset. `secret set` and `secret delete` write the `secrets` list. The gateway install and uninstall functions write the `litellm` tool entry.
- `install.sh` and `install.ps1` install notostack with the `secrets` extra unless you pass `--no-secrets` (`-NoSecrets`). From a source path containing `%`, `#` or `?`, `install.sh` leaves it out. The PowerShell plan were not run on Linux; CI runs them.
- `keyrings.cryptfile` 1.3.9 is the latest release (2022-11-20). It works on Python 3.10 to 3.14 in our tests, but upstream releases are rare.
- `NOTOSTACK_SECRETS_PASSPHRASE` in the environment is visible to other processes of the same user. Prefer the prompt where a terminal exists.
- Secrets in a native keychain are tested automatically with a fake backend only (Linux Secret Service was checked by hand). The real encrypted-file backend has an optional test that runs when the extra is installed.

- The gateway runs on Linux x86_64 and macOS arm64 only. It is not supported on Windows, a deliberate exception to "works on Windows, macOS and Linux": LiteLLM needs `pywin32` there, which installs a `.pth` file, and the install refuses `.pth` files. This will be revisited only if a Windows lock can be built and tested in CI, and then only `pywin32.pth` would be allowed, matched by its exact hash. Linux arm64 and Intel macOS have no lock. `gateway start`, `stop` and `status` are POSIX-only.
- The gateway was run against real local models on Linux only: Ollama (`laptop` profile) and llama-swap (`pc` profile, one run). On macOS, real LiteLLM ran once, with a stub model server. The automatic tests use a stand-in proxy. CI runs the full suite on Ubuntu, macOS and Windows, and the install round trip on all three.
- The gateway uses one port, 4000 unless you change `gateway-port`. The profile and local port are remembered through `config.yaml`, so not when the last start had no local model. It is not checked that the program on that port is Ollama or llama-swap.
- The gateway venv uses Python 3.12, which uv downloads if it is missing. The install needs network access to PyPI. Every wheel is checked against its pinned hash.
- `config.yaml` is JSON, which YAML readers accept. It is regenerated on every start, so edits to it are lost.
- LiteLLM loads a `.env` file from its working directory, `<home>/gateway`. notostack never writes one there.
- A stopped gateway's adapter fails with "no API key" (no response, so nothing is recorded), and `run` escalates.

- Routing thresholds are untuned defaults, not measurements.
- The ledger is local to one machine and one `<home>`. `notostack run` records each call automatically. Usage made outside `notostack run` is not seen unless passed to `ledger record`. A provider that omits `usage.total_tokens` is recorded with 0 tokens.
- The chat pack is text only. Its model-choice table uses rough sizes (2,000 and 100,000 tokens) and the untuned thresholds of `rules.json`, and a test keeps it equal to the router's answer. It says nothing about plan limits, caching or how Projects store files, because those were not verified.
- Claude tier calls: `cost_usd` is a list-price estimate, not billing. A failed Claude attempt is counted only when its output carried usage data (see Claude tiers); a call that returned nothing usable is not counted, even if tokens were spent. A model mismatch and a real `is_error` result were tested with a stub only. The adapter sends one message with no tools and waits up to 300 seconds. Login through `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` in the environment does not work, because the child environment is scrubbed (use `claude auth login`). On Windows the adapter also passes `SYSTEMROOT`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP` and `TMP`; whether that is enough for `claude` there is unverified, as is macOS Keychain access.
- `run` sends one user message and waits up to 120 seconds for a local model and 300 for the others (`timeout_seconds` changes it). There is no streaming and no conversation history.
- Header-reported remaining values are used until their reset time. Without a reset time they expire 60 seconds after they were recorded. `retry-after` blocks the model until it passes.
- Windows are fixed, not sliding. A per-window request or token limit without `window_seconds` is rejected. A model with no limits and no header data is treated as unlimited.
- If the clock goes backwards, the window resets instead of using a negative elapsed time.
- A budget is checked before a call and counted after it. Calls that run at the same time can all pass the check and go over the budget, by up to the number of calls in flight (measured: 20 calls started together on a budget of 5 all ran).
- If the ledger cannot be written after a call, `run` still prints the answer and warns that the usage was not recorded. The ledger then shows less than was used.
- A corrupt ledger makes `route` and `ledger show` warn and use an empty ledger without touching the file. `ledger record` copies it to `ledger.json.bad-<timestamp>`, warns, and starts a fresh ledger.
- Writes are atomic (temp file plus `os.replace`, retried up to 5 times on `PermissionError`, which Windows raises when another process has the file open). Concurrent `ledger record` calls are serialized by an OS lock on `ledger.json.lock` (`flock` on Unix, `msvcrt.locking` on Windows) with a 10 second timeout. Readers take no lock. The lock file is left in place. The lock and concurrency tests pass on Windows, macOS and Linux CI. Deleting a held lock file on Windows is not tested.
- `ledger record` rejects a model id that is not in the catalog (exit 2) and writes nothing.
- A ledger with a `schema_version` newer than this notostack knows (written by a later version) is never treated as corrupt: `route`, `ledger show`, `ledger record` and `run` exit 1 with "upgrade notostack" and change nothing. The routing hook fails open in that case. An older notostack (before v0.7.0) still sees a version 2 ledger as corrupt and moves it aside, so do not run an older version against it.
- Do not delete `ledger.json.lock` while a `ledger record` is running. On POSIX that breaks mutual exclusion: a second writer locks the new file and both run at once.

## Security

Report vulnerabilities privately. See [SECURITY.md](SECURITY.md).

## License

notostack is MIT. See [LICENSE](LICENSE). The optional gateway and secrets parts install third-party packages under other licenses, including LGPL, MPL and ZPL ones: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
