# Add-ons: your own agents, workflows, skills and plugins

notostack cannot test every combination of agents, skills, plugins and settings, and does not try. An add-on is one JSON file that says what to set up and how to undo it. You can keep it for yourself, share it, or offer it for the list that comes with notostack.

```
notostack addons check my-addon.json        # is it valid, and what would it do here?
notostack addons add my-addon.json          # copy it to <home>/addons; nothing of it runs
notostack addons on NAME                    # shows each step, asks, asks for the license
notostack addons off NAME
notostack addons remove NAME                # undo everything and forget it
notostack addons add OWNER/REPO@COMMIT:FOLDER   # someone else's, from GitHub, by its full commit
```

An add-on can run commands as you, so read the steps before you say yes. notostack never takes an add-on from the project you work in, only from its own package and from what you added.

Start from an example in [`examples/addons`](../examples/addons): an agent that notostack does not know (`gemini-cli.json`), a workflow for a strong local model (`local-lead.json`), and a skill of your own with a rule that uses it (`review-notes/`).

## The file

| Field | Meaning |
| --- | --- |
| `format` | `1` |
| `name` | small letters, digits and `-` |
| `title`, `about` | what it is, and when it helps and what it costs |
| `parts` | what it sets up, in order; undone in reverse |
| `scope` | `user` (default), or `project` for a tool that is set up in each repository |
| `version`, `license`, `license_url` | needed as soon as it installs software from elsewhere; the user is asked once per version |
| `agents` | agents that notostack does not know: `name`, `label`, `command`, `root` (starts with `~/`), `rules_file` |
| `platforms` | some of `linux`, `darwin`, `win32`; without it, all |
| `suggest_from_files` | for `project`: the number of files from which it is worth it |

A name that is not in these tables is an error, so a typing mistake does not pass in silence.

## Parts

A part with `agent` is skipped when that agent is not on the computer. It is `claude-code`, `codex`, `hermes`, or one from `agents`.

| `kind` | Fields | What it does |
| --- | --- | --- |
| `program` | `command`, and either `downloads` (platform, then `url`, `sha256`, `member`) or `install` and `remove` (lists of commands) | Puts a command on PATH. Skipped when it is there. `off` keeps it, `remove` removes it |
| `command` | `agent`, `on`, `off`, `check` (`file`, and maybe `contains`), maybe `remove` | Runs a tool's own set-up. `check` says whether it is on |
| `claude-plugin` | `plugin`, `repo`, `commit` | A Claude Code plugin. A copy you have from elsewhere is only switched on and off |
| `files` | `agent`, `copy` (from, to), maybe `repo` and `commit` | Copies skills or other files into the agent's folder: from GitHub, or from beside the JSON file. A file that is already there is never replaced |
| `rules` | `agent`, and one of `text`, `file`, `template` | Text in the agent's instructions file, in a marked block. `"template": "routing"` is notostack's own advice |
| `settings` | `values` | Sets settings of `notostack settings`, and later puts the earlier ones back |
| `mcp` | `servers`, `clients` | Installs MCP servers of the Developer Toolkit and connects the clients that are on this computer. Only for the add-on that comes with notostack |
| `claude-skills` | none | Switches on the Claude Code skills that are switched off now |

A command is a list of words, and no shell reads it. It gets no input, so use the tool's flag that skips questions. In commands and in `check.file`, `{root}` is the agent's folder, `{user}` your home folder, and `{project}` the repository (only with `"scope": "project"`).

Platforms in `downloads` are for example `linux-x64`, `linux-arm64`, `darwin-arm64` and `win32-x64`. `member` is the file's path in a `.tar.gz` or `.zip`.

## Offering one for notostack

Open a pull request with the file in `src/notostack/data/addons/NAME.json`. The tests check every file there. It has to:

- pin everything: a commit, a version, or a SHA-256;
- undo everything it does, checked by hand with `on`, `off`, `remove` in a throwaway home;
- say in `about` what it costs and what was measured, if anything;
- have a license that lets others use it for free.

What fits no kind of part needs a new class in `addons.py` (`KINDS`): how to check the fields, see the state, plan, switch on and undo.

## What notostack remembers

`<home>/addons/state.json` holds what was done, together with the part as it was then, so `uninstall` can undo it even when the add-on has changed. `uninstall` undoes only what notostack did: a tool you installed yourself stays. Files of the tools themselves can stay behind, for example RTK's history in `~/.local/share/rtk` and the `settings.json.bak` files that both tools make.

`notostack addons --json` gives the list to other programs. In Python, `addons.load`, `status`, `plan_on`, `turn_on`, `plan_off` and `turn_off` neither ask nor print.

## Optional tools that come with notostack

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
| `developer-toolkit` | Seven local MCP servers with 40 tools, for Claude Code, Codex, OpenCode, VS Code and Hermes: imports between files, project notes, errors and their fixes, and a look into data files. By [m3hd-i](https://github.com/m3hd-i). Linux | To try it on a project. Takes about 320 MB; no saving has been measured. The dataset server reads CSV, Excel, JSON and Parquet files in Desktop, Documents and Downloads. What the servers saved stays after `remove` |
| `document-skills` | Anthropic's skills for Word, Excel, PowerPoint and PDF, in Claude Code | Without a claude.ai account that brings them |

**Add your own.** An add-on is one JSON file: another agent, a workflow, skills, plugins or tools. `notostack addons add my-addon.json` adds it to the list. [docs/ADDONS.md](ADDONS.md) has the format, and `examples/addons` has examples. An add-on can run commands as you: read the steps that `on` shows before you say yes.

- Nothing here is part of `--yes`. In a script, name it: `notostack addons on rtk --yes --accept-license rtk`.
- `notostack uninstall` undoes the add-ons that notostack switched on, and keeps the files you added.
