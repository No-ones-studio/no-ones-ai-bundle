# notostack

**Let Claude Code plan and review, and let free and local models do the heavy building.**

notostack is a command-line tool that connects the coding agents on your computer. [Claude Code](https://claude.com/claude-code) hands large pieces of work to [Hermes](https://github.com/NousResearch/hermes-agent), an open-source agent that runs on free API keys and on your own local models. Then Claude reads the result and repairs what is wrong. You keep working in the agent you already use.

![Claude Code and four subagents work while Hermes takes five handed-over tasks on free models](docs/media/real-run.gif)

<sub>A real project in the live view of `notostack observe`, about 32 times faster, with neutral names: at the peak, 10 agents work at once. Violet is paid by your Claude plan, pink is a free model, blue is a local model.</sub>

## How it works

![Claude Code gives large work to Hermes and gets the change back for review. Hermes runs on free and local models through the notostack gateway](docs/media/how-it-works.svg)

1. **You ask Claude Code** as always. A free or local model reads longer messages and spots the large jobs. Small jobs stay with Claude.
2. **Hermes builds** in a copy of your project. When a free model is down or at its limit, the gateway goes on with the next one.
3. **Your tests run, and Claude reviews.** It reads the change once and repairs real faults.

You can start in Hermes too: Claude then reviews before Hermes ends.

## Install

You need Linux, macOS or Windows, `git`, and Claude Code or Hermes. The gateway for free and local models runs on Linux x86_64 and macOS arm64 (elsewhere in Docker, which is untested on Windows and macOS).

```
git clone https://github.com/No-ones-studio/no-ones-ai-bundle.git
cd no-ones-ai-bundle
sh install.sh             # Windows: powershell -ExecutionPolicy Bypass -File install.ps1
notostack install         # choose your agents and parts
```

`notostack install` shows every change before it makes it and asks. For the picture above, choose the gateway, then add your free API keys with `notostack keys`. To undo everything: `notostack uninstall`. All steps and options: [docs/INSTALL.md](docs/INSTALL.md).

**Free models only with your yes.** They run on other companies' servers, so notostack asks once for each project before any code goes there. Without a yes, only Claude and your local models are used.

## Use it

```
cd my-project
notostack add                                      # set up this project
notostack observe                                  # watch the agents live in your browser
notostack work "Build the app in SPEC.md"          # one job; another agent goes on when one fails
notostack delegate --to hermes "find unused code"  # hand over one task yourself
notostack settings                                 # who leads, which models, when to hand over
notostack report                                   # what your agents used, at list prices
```

| Click an agent to see its work | Change every setting on the same page |
|---|---|
| ![An agent's steps with an edit shown as a diff](docs/media/details.png) | ![The settings page](docs/media/settings.png) |

<sub>The agents, code and numbers on the left are made up.</sub>

It also does this:

- **Idle handoff.** Before Claude's one-hour prompt cache ends, it writes a note and starts a fresh session, so coming back after a break costs less.
- **Model choice for subagents.** Claude Code's search and planning helpers get a model that fits the task.
- **Codex CLI** can use the same free and local models.
- **Add-ons.** Optional tools, and your own agents or workflows in one JSON file.

## What our tests showed

The same small app, built once each way. Every version passed all 64 hidden checks.

| Who did the work | Claude use, at list price | Time |
|---|---|---|
| Claude Code alone (Opus) | $1.46 | 4 min |
| Claude Code, handing over to Hermes | $0.88 | 10 min |
| Started in Hermes, reviewed and repaired by Claude (Sonnet) | $0.31 | 12 min |

- These are **single runs of one task**. Handing over takes longer, and in our trial of three small jobs it cost more ($1.63 instead of $1.32). That is why small jobs stay with Claude.
- **The review matters.** On a similar app, Hermes alone with free models did not pass in 8 runs.
- Coming back to a large session after 65 minutes cost **69% less** with the idle handoff (4 pairs of sessions, one task).
- **No saving on a whole bill has been measured, and none is claimed.**

The methods, with the failures: [cooperation test](docs/COOPERATION_TEST.md), [handover trials](docs/AGENTS.md#the-same-way-of-working-from-both-sides), [idle handoff](docs/CONTEXT_COST.md).

## Status

**Status: public beta (0.13.0).** It is used and tested on Linux. macOS and Windows pass the automatic tests, but Claude Code itself has not been tried there. Commands and defaults may still change. The full list of what is proven and what is not: [docs/STATUS.md](docs/STATUS.md).

## Documentation

| Page | What is in it |
|---|---|
| [Install](docs/INSTALL.md) | every step, options, troubleshooting, removing it |
| [Agents](docs/AGENTS.md) | Claude Code, Hermes and Codex CLI together, projects, the idle handoff |
| [Models](docs/MODELS.md) | free keys, local models, routing, the gateway, privacy |
| [Settings](docs/SETTINGS.md) | every setting, and the web page |
| [Add-ons](docs/ADDONS.md) | optional tools, and how to write your own |
| [Measuring](docs/MEASURING.md) | `notostack report` and its limits |
| [Status and limits](docs/STATUS.md) | what was run, where, and known limits |
| [Plans](docs/PLANS.md) | what we would like to add, and where you can help |
| [Architecture](docs/ARCHITECTURE.md), [decisions](docs/PROJECT_RECORD.md), [changelog](CHANGELOG.md) | for contributors |

[Contributing](CONTRIBUTING.md) ([what we would like to do](docs/PLANS.md)) · [Report a vulnerability](SECURITY.md) · MIT [license](LICENSE), made by No One's Studio. The optional parts have [licenses of their own](THIRD_PARTY_NOTICES.md).
