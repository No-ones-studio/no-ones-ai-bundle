# Install, update and remove

Every step, every option of the install scripts, and what `notostack install` changes. The short version is in the [README](../README.md#install).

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

`main` holds the latest release. Each release also has a tag (`git tag` lists them; see [CHANGELOG.md](../CHANGELOG.md)).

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

shows your Claude Code usage per model at list prices and the hook's decisions. See [Measuring](MEASURING.md#measuring-notostack-report) for what the numbers mean and what they do not.

### Step 7 (optional). Local and free models

- Local: install Ollama, pull a model, give it a known context window, and add it to `~/.notostack/models.json` (see [Local models](MODELS.md#local-models)). Then `notostack run --task-type explain "..."` routes small tasks to it.
- Free cloud APIs and a single local endpoint: the LiteLLM gateway (Linux and macOS). Install it with `notostack install --only gateway` (it shows the license and asks), then run `notostack keys`, which walks you through the free API keys (needs the `--secrets` install option). See [Free API keys](MODELS.md#free-api-keys-notostack-keys) and [Gateway](MODELS.md#gateway-litellm).
- Codex CLI and Hermes on those models: `notostack install --only agent-models`. Claude Code and Hermes handing work to each other: `notostack install --only cooperate`. See [Codex CLI and Hermes on gateway models](AGENTS.md#codex-cli-and-hermes-on-gateway-models) and [Claude Code and Hermes together](AGENTS.md#claude-code-and-hermes-together).

- Long sessions: the idle handoff is part of the recommended setup. If you left it out, add it with `notostack install --only handoff` (see [Idle handoff](AGENTS.md#idle-handoff)).

### Step 8. Keep it up to date

```
git pull
sh install.sh            # Windows: powershell -ExecutionPolicy Bypass -File install.ps1
```

The hook picks up the new version without running `notostack install` again. Read the release's "Upgrade notes" in [CHANGELOG.md](../CHANGELOG.md); some releases ask you to run `notostack install` once to refresh the CLAUDE.md block.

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

### Files in `<home>`

A `<home>` that notostack creates is owner-only (mode 0700); an existing one keeps its mode. `manifest.json` and `ledger.json` are written owner-only (0600). `manifest.json.lock` and `ledger.json.lock` in `<home>` are lock files that stop two notostack processes writing the same file at once. They are empty and safe to leave. `uninstall` removes `manifest.json.lock` with the manifest and keeps `ledger.json.lock` with the ledger.
