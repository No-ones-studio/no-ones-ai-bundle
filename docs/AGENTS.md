# Working with Claude Code, Hermes and Codex CLI

How the agents share work, what notostack adds to each, and what happens in Claude Code.

## Agents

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

## Codex CLI and Hermes on gateway models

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
- **You decide who leads and who helps.** The orders above are defaults. With a strong local model, `notostack settings lead local-first` lets it lead (see [Settings](SETTINGS.md#settings)).
- **`notostack-free` stands for whichever free model works** (see [Rotation](MODELS.md#rotation)). Naming one model with `-m` uses that model only. `-m notostack-auto:MODEL` tries that one first and the others when it fails; the conversation then stays with the one that took over.
- Run the command again after you change `models.json`.
- **Free models stay limited to the projects you allowed** (see [Free models and your code](MODELS.md#free-models-and-your-code)). The agents hold no key. They ask notostack for it at each start, and in a project that is not listed they get a key that opens only the local models. The gateway enforces this. It is a guard against mistakes, not against a program that sets out to read the main key's file as your user.
- **After a reboot** the first Codex CLI or Hermes session, or handed-over task, starts the gateway, with the profile and port of the last start (about 10 seconds). After `notostack gateway stop` it stays stopped, also by `install`, until `notostack gateway start`.
- **After a gateway restart** the keys are new: restart an open Hermes 0.19 session; Hermes 1.x asks again for a new session. Codex asks again by itself when a key is refused, by its docs; that was not tested.
- **Usage** of these sessions is not in the ledger, so the limits in `models.json` do not hold them back. The provider's own limits do.
- An agent sends far more than `notostack run`: about 10,000 tokens with its first message, and a request for every step. Small free tiers run out fast.

## Claude Code and Hermes together

```
notostack install --only cooperate
notostack delegate --to hermes "list every caller of parse_config, with file and line"
notostack delegate --to hermes --write "add type hints to src/util.py"
notostack delegate --to hermes --apply "add type hints to every module in src/"
notostack delegate --to claude-code "review the uncommitted changes for bugs"
```

Start in either one. `cooperate` puts a short note in both agents' instructions: Claude Code hands Hermes bulky, self-contained work and keeps planning, hard bugs and reviews; Hermes asks Claude Code for a plan, a review or help when stuck. You can also run `delegate` yourself.

- **The other agent works in a copy** of your repository, at its present state including uncommitted changes (a file that is new to git comes along when the task names it, its folder or a file in the same folder, or with `--include PATH`, more than once if needed; `--include .` takes every new file that is not hidden. Hidden files come only by their own name, and [private files](#what-an-agent-is-kept-from) never). Your files are not touched. With `--write`, its changes are saved as a patch in `<home>/delegate`, and nothing applies it by itself: read it, then `git apply` it. `--apply` does that for you, all of it or nothing, [after the check passed in the copy](#what---apply-does). The check runs the new code with your rights before anybody has read it. If nothing was changed, it says so (`warning` with `--json`). If the agent fails or runs out of time, the command fails, and names the patch with the changes made so far.
- **A large job in several parts** goes in one command: `notostack plan run plan.json`, or `-` for stdin. The plan is `{"parts": [{"name": "stock", "goal": "...", "files": ["src/stock.py"], "needs": [], "done": "..."}]}`. `files` are all files and folders that the part may create or change, `needs` the parts that must be done before it, `done` how to tell that it is done. The plan is refused before anything starts when parts need each other in a circle or need one that is not there, when two parts own the same file and neither waits for the other, when a part names a file that is still to be made by a part it does not wait for, or when it has more than 12 parts. `notostack plan check` only says whether it can start. Up to five parts run side by side, each like `delegate --to hermes --apply`, and what else a part changed than its files is thrown away and named. A part that needs a failed one does not start; the others go on. When the project's check failed before a part and fails the same way with it, the change goes in, the result says so, and the parts behind it start. One result comes at the end, and the whole report and change of each part are in `<home>/delegate`. `delegate --only PATH` holds a single task to its files in the same way.
- **What it may do:** read files, and with `--write` edit files in the copy. `--shell` (Hermes only) also lets it run any command, unattended, with your rights; the copy does not contain that. Without it Hermes cannot run a test, so a line above its report says that its claims are unchecked.
- **When a model breaks off, another one goes on.** Up to three gateway models try a task handed to Hermes, in the same copy and from the files that are there, as long as a minute is left. `--model ID` names the one that begins, not the only one. A free model named in a project that is not listed for free models is refused.
- **Hermes may use subagents of its own** for parts of a handed-over task (setting `delegate-subagents`, Hermes 0.20 or newer): up to three at a time, on the models of the setting `helpers`, in the same copy and with the same tools. `notostack observe` shows them below the task.
- **You can see that it works:** once a minute, a line on stderr names the model, the tokens and the last step (Hermes 0.20 or newer). Nobody can send a running task a message; stop the command and start it again.
- **Hermes 1.x** (and anything newer than 0.19) keeps one background process for all its sessions. A handed-over task gets one of its own, in a temporary home without your Hermes settings, memory or accounts, so it works only through the gateway (`agent-models`). It is stopped and removed when the task ends.
- **Quotas:** Hermes takes `notostack-free` in listed projects, else the first local gateway model that has budget left in the ledger. If there is none, or `agent-models` is not set up, it uses the provider you gave it, which may cost money. Claude Code runs `sonnet` unless you pass `--model`, and draws on your plan. Both are recorded in the ledger when the model is in the catalog.
- **Limits:** the task needs a git repository with a commit. A run is stopped after 25 minutes (setting `delegate-seconds`, or `--timeout`), all its tries together. Claude Code stops a command in the foreground after 10 minutes, so its note tells it to run a handover in the background. A handed-over agent cannot hand work on. When Claude Code's limit is reached, `delegate` fails and says so; the agents do not switch by themselves.
- No saving has been measured for `delegate`. One test with tokens and times: [docs/COOPERATION_TEST.md](COOPERATION_TEST.md).

### What an agent is kept from

**Private files.** `notostack delegate` leaves these out of the copy, for every agent, also when the task names them: what the file `.notoignore` in the top folder of the project lists, and what notostack lists itself, such as `.env`, `*.pem`, `*.key`, `id_ed25519`, `credentials.json` and `*.tfstate` (all of them: `DEFAULTS` in `src/notostack/private.py`). `.notoignore` is written like `.gitignore`. A line with `!` takes a file off the list again, such as `!.env`. No agent can change that file through `delegate`.

**Keys.** Text that has the form of a key (AWS, GitHub, GitLab, Anthropic, OpenAI, OpenRouter, NVIDIA, Google, Groq, Hugging Face, npm, PyPI, Slack, Stripe, and private key blocks) is replaced by `[REMOVED BY NOTOSTACK: looks like a secret]` in the copy, in the prompts of `run`, `work` and `delegate`, and in every request that passes the gateway, together with the keys that you stored in notostack. A change that would write this mark into your project is not applied, and Hermes 1.x is stopped before it writes the mark into a file. Another agent on the gateway, such as Codex, is not: when it writes a whole file again that holds a key, the mark takes the key's place. Files that git encrypts (git-crypt and similar) stay out too. **A password, or a key of another form, is not recognized:** list its file.

| | Claude Code, handed over | Hermes, handed over | Hermes with `--shell` | `notostack work` | your own sessions |
|---|---|---|---|---|---|
| Files outside the copy: write | enforced by Claude Code (`--restricted`) | enforced by Hermes for its file tools | impossible; enforced with `sandbox` | impossible | impossible |
| Files outside the copy: read | enforced by Claude Code | impossible; enforced with `sandbox` | impossible; enforced with `sandbox` | impossible | impossible |
| Listed private files in the project | enforced: not in the copy | not in the copy, but Hermes can read the original; enforced with `sandbox` | the same | impossible | impossible |
| Keys sent to a provider | in the copy and the prompt | also at the gateway | also at the gateway | at the gateway for Hermes; in the prompt only for Claude Code | at the gateway only |
| Running commands | enforced: it has no such tool | enforced: it has no such tool | allowed | allowed | your own settings |
| Network | only its own provider | only its own provider | impossible; enforced with `sandbox` | impossible | impossible |
| Reading only what the task needs | advised | advised | advised | advised | advised |

*Enforced*: a program prevents it. *Advised*: the agent is told. *Impossible*: notostack cannot prevent it there. The project's own check runs what the agent wrote, with your rights, unless `sandbox` is on.

**Git history.** The copy's own commit has no parent when something was taken out of it, so `git show` prints nothing private. The copy still belongs to your repository, so an agent with a shell can read older commits, unless `sandbox` is on.

**The sandbox** (`notostack settings sandbox on`, Linux with [Bubblewrap](https://github.com/containers/bubblewrap), off by default). Hermes and the project's check then see the copy, the system's programs and your installed tools, read-only, and an empty home folder. Keys in environment variables are taken away, and so are the variables of Claude Code, which name your account. The check has no network. Hermes reaches the gateway and nothing else, so `pip install` or `npm install` fails in there, and so does git, because the history stays outside. After a change went in, the check does not run again in the project, since that would run the new code outside. When the check fails in the sandbox without the change too, nothing is applied, because then no check has seen the change. That happens when it needs the network, or files outside the project's repository or your installed tools. If Bubblewrap is missing or does not work, `delegate` stops; it never goes on without the sandbox. `notostack work` and your own sessions are not in it.

It was tested with hostile commands, with a stand-in program for Hermes, and with a real Hermes that has a shell ([result](HARDENING.md#6-nothing-private-leaves-nothing-foreign-runs)). Bubblewrap starts in about 10 ms here and uses the programs that are installed. Docker would need an image with the same tools for each project and a service that runs as root, and Podman an image too, so neither was built.

### What `--apply` does

1. **The check that `notostack add` saved runs in the copy.** When it fails, the agent repairs there: Hermes at most twice, the second time with another model if there is one, Claude once. It stops early when the same error comes back or no time is left. A change that still fails is **not applied**: your files stay as they were, and the command names the patch.
2. **Changes join one after the other.** When the project changed meanwhile, by you or by another handover, the change is brought up to date in the copy and checked again. When both changed the same lines, it is not applied, and the command names the file.
3. **A part waits for the others.** When a check fails while other handovers of the same session are at work, the missing piece may be theirs. So it waits for them, keeps 5 minutes for its own repair, and checks again.
4. **Then the check runs once more in the project**, because files that git ignores, or a package installed from your folder, can make a difference. If it fails there, the change stays and the command says so.

- **When the copy cannot tell:** if the check fails there in the same way without the change (a tool that is missing, or a `.env` it needs), the change is applied and checked in the project, with one repair.
- **What the check gets:** a temporary folder of its own (`TMPDIR`), a free port in `NOTOSTACK_PORT` for a test server, and a link to an existing `node_modules`, unless the check installs packages. Other files that git ignores stay out. What the check writes is not part of the change.
- **After a crash:** each run writes down what it is doing. The next `delegate` removes the copy of a run that was killed, keeps its changes so far as a patch, and takes half an applied change out again. It does not start the task again by itself.
- **On Windows** two of these are missing, because notostack does not ask there whether another process still runs: a part does not wait for the others but repairs at once, and nothing is cleared up after a killed run.
- Without a saved check, the change is applied unchecked, and the command says so. `notostack work` does not use this: it works in the project itself, one job at a time.

### The same way of working from both sides

Free and local models build, the project's own check tests, and Claude reviews. `cooperate` sets this up for both agents (the gateway is needed: on Windows, with Docker):

- **You start in Claude Code.** A model of the gateway reads each message of 40 characters or more, and says whether it holds a large piece of work that Hermes can do. If so, that work goes to Hermes first: a hook refuses Claude's edits in the project, and commands that do more than read, until the handover has ended, well or badly. Claude gets a note beside your message: it hands the work over with `delegate --apply`, which checks and repairs the change in the copy and then puts it into the files. Before that, a new, small Claude session compares the change with the task (next point), so the long one need not read it. Small work, planning, unknown faults, security, git and questions stay with Claude. When no free or local model answers, Claude gives the work to a Haiku or Sonnet subagent.
- **A fresh Claude reviews a handed-over change** (setting `handover-review`, `haiku` at first). It gets the task and the change, with tools that only read, and none of your conversation. On a fault Hermes gets one try, in the copy; when that breaks the project's check, it is taken back. Then the change goes in, and Claude is told that nothing was found, or which faults are left. When nothing was found, only the start of the report is printed (a plan prints one line for each such part), and the whole report with the change is in `<home>/delegate`. When the small session gives no answer, the change is printed for Claude to read, as before. It runs only for `delegate --apply` and `plan run` started in Claude Code, and it uses your Claude plan. A change that had to be brought up to date after the review is checked again, and not reviewed again.
- **Each task gets the effort it needs** (setting `thinking`, `by-task` at first). A small model reads what is handed over and says routine, normal or hard, and the agent thinks briefly, more or long before each step. `notostack delegate --thinking low|medium|high` decides it yourself. A second try after a failing check, and a repair by Claude after a review, think long. Hermes picks short or long for each subagent. The effort reaches Claude, and the free models that know such a field (NVIDIA's); others think as their provider sets it. Claude's `Explore` subagents think briefly unless the call says otherwise. notostack does not change the effort of your own Claude Code session: that is `/effort`.
- **Claude's own subagents.** When Claude wants to start a `general-purpose` or `Explore` subagent, a hook refuses once and tells it to give the task to Hermes. The same call again goes through, for tasks that need the conversation, the web or a command. For 30 minutes after a failed handover it asks nothing. Your own subagent types are left alone. It asks only in a git repository, while the gateway runs with a model that may work there. Switch: `notostack settings agents-to-hermes off`.
- **You start in Hermes.** When Hermes wants to end after changing files in a git repository, notostack runs the project's check (`notostack add` saves it), then Claude reads the change with tools that only read. On a fault Hermes gets one try. If the result is still wrong, Claude repairs the files itself: it edits files in the project, without a shell. The check runs in your project with your rights, like any test you start.
- **Claude's plan is used up?** Hermes ends without the review and says so. `notostack reviews` lists what waits, `notostack reviews --run` in the project's folder lets Claude review it later (it prints the faults and changes nothing), `--clear` forgets it. The list, with your tasks, is in `<home>/reviews.json`, readable only by you.
- **What it costs:** a few seconds before Claude starts on a longer message (at most 20, then Claude goes on and sorting rests for 5 minutes), one free request for each, and one Claude review for each finished change of Hermes, or three calls when Claude has to repair. Hermes shows nothing while Claude reads. For this, `notostack install` lets Hermes wait up to 10 minutes for its plugins (`plugins.hook_callback_timeout`, 30 seconds before; `uninstall` puts it back). It holds for all your Hermes plugins. When the time ends, Claude stops too, so no file changes after Hermes has finished, and the review waits.
- **Your messages** go to free providers only in projects where you allowed them. Elsewhere a local model reads them, or none. The log has the answer (`hand`, `keep`, `failed`) and the seconds, never the text.
- **Small work is cheaper without a handover.** In a first trial (three small jobs, one run each, 2026-12-25) every result was right, but Claude with a handover cost $1.63 and took 14 minutes, against $1.32 and 2 minutes alone, because it explained the job, studied the code while it waited and rewrote the draft. So only large work is handed over now. The same jobs started in Hermes took 10 minutes and, with the reviews done later, $0.28 of Claude use (repairs not included).
- **Larger work, started in Hermes, used a fifth of the Claude cost.** One run each of a small app with four modules (2026-12-25), 64 of 64 hidden checks passed each time: Claude alone $1.46 (Opus) and 4 minutes, started in Hermes $0.31 (Sonnet, two reviews and a repair) and 12 minutes. Claude's reviews found 9 real faults and one that was none. Started in Claude with advice only (`hand-over advice`), Claude judged the job too small, did not hand it over, and saved nothing ($1.50). With `force`, Hermes built the first version (63 of 64) and Claude repaired it: $0.88 and 10 minutes, 40% less than Claude alone.
- **One review is not a guarantee.** In the first trial Claude found real gaps in two of the three results, and missed a fault in the third that a second review found.
- **You want Claude to do it?** Say so in the message ("do it yourself"), or just write again: your next message lifts the hold. `notostack settings hand-over advice` lets Claude decide each time.
- **Limits:** Large work takes longer this way. The hold is a reminder, not a lock: it knows commands by their names. The sorting model sees only the message, not the conversation. The review needs a Hermes model whose name begins with `notostack-` (the default with two or more models) and the setting `agent-picks-model`. `notostack work` is not reviewed this way, because it has a check of its own.
- **Whoever finds a fault fixes it.** A report of Hermes ends with the command that hands the fixes back, and Claude's first edit after it is asked once to do that; the same edit again goes through. When the sorter gives no answer, Claude is told so, and `notostack doctor` warns after three in a row.
- **Stopped and silent runs:** a stopped `notostack delegate` ends its log and removes its copy, or the next one does. The progress line says how long nothing new came, and the gateway cuts an answer of a free model that goes silent for 2 minutes.
- **Switch it off:** `notostack settings hand-over off`, `notostack settings claude-review off`, `notostack settings handover-review off`.

## An existing project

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

## One job that does not stop when one agent fails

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

## Ponytail, Caveman and the handoff skill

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

## Claude Code hook and CLAUDE.md advice

`notostack install` adds the hook and the advice to Claude Code's user settings (`~/.claude`), through `notostack.claude_hooks.install` and `notostack.shared_rules.install`.

- With `cooperate`: one `UserPromptSubmit` hook group (sorts your messages) and one more `PreToolUse` group on `Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `Bash`, `PowerShell`, `Agent` and `Task` (large jobs and the work of general subagents go to Hermes first). `uninstall` removes both.
- Also with `cooperate`: a `Stop` and a `SessionStart` hook group for **short notes between sessions**, in projects of `notostack add`. When Claude ends a turn, the start of its last answer (at most 12 lines, no code blocks) is kept in `<home>/vault/<project>/` as a Markdown file, one for each session. A new session, or one after `/clear`, gets one line for each of the last ten notes and reads the one it needs. No model is asked, and nothing leaves the computer except what Claude then reads. Keys in the forms that providers use are taken out, but other private text in an answer stays in the note. `notostack settings session-notes off` stops both, and `uninstall` keeps the notes. A session that went on with earlier work cost 25% less with a note in a small test ([numbers](CONTEXT_COST.md#a-note-from-the-last-session-six-sessions)).
- One `PreToolUse` hook group in `settings.json`, matching the `Agent` tool (and its older name `Task`). The hook routes only the subagent types that the `subagents` table in `rules.json` names. Shipped: `Explore`, `Plan`, `claude-code-guide` and `statusline-setup`. It maps the type to a task type and routes that among the Claude tiers, using the task type's smallest size band: the prompt's length is not used, because a short prompt can ask for a lot of work. If the call names no model, the hook sets the routed tier. If it names a higher tier, the hook lowers it. A lower or equal tier, or a model outside haiku, sonnet and opus, is left alone. Each change comes with a note to Claude naming the new model and the reason. Every other type keeps the model it has: `general-purpose`, your own agents (a `model` in an agent's definition is never overridden) and forks, which always run on their parent's model. To route one of those types too, name it in your own `<home>/rules.json`; a fork is never routed.
- A marked block in `CLAUDE.md` with the shared rules: routing advice rendered from the template `shared_rules.md` and `rules.json`. The block names only tiers that have a model in your catalog: a rule whose minimum tier has none shows the next tier up that has one (the tier the router would use), or `no model`. It suggests `notostack run` only when your catalog has a `local` or `free` model, so run `notostack install` again after changing the catalog. Put your own `<home>/shared_rules.md` there to change the wording. It can use `$tiers`, `$task_rules`, `$subagents` and `$run_advice` (empty without such a model), and any other `$` must be written `$$`. The markers are HTML comments, which Claude Code strips before reading the file. Codex CLI and Hermes get a different, shorter block (see [Agents](#agents)).

The hook fails open: if notostack itself fails, the call goes ahead unchanged. This one never blocks a call and never changes permission prompts (the hook of `cooperate` above does refuse calls). There is no switch to turn it off; uninstalling removes it. `uninstall` removes only the group notostack added, even after Claude Code has reordered `settings.json`, and deletes a key or file only if notostack created it.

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

Think before you turn it on: it clears a session you are using. It starts only when a turn has finished and at most once per session, waits for a later turn while you have a half-typed message or a background agent is running, and stays in the session if you send a message while the note is being written. `claude -p` runs are left alone. `notostack settings handoff-at 200000` does the same and takes 50,000 or more; 0 turns it off. Claude Code compacts at about 270,000 with the window below, so a higher value never triggers. We suggest no value: in a replay of 57 real sessions [no size paid](CONTEXT_COST.md#on-context-size-option-off).

It also sets `autoCompactWindow` to 300000 (the setting `compact-at`) in `~/.claude/settings.json`, unless you already have a value. A plugin you already have from another source is not installed a second time. Restart open Claude Code sessions afterwards.

Claude Code has to stay open for the note to be written, and the notes appear as untracked files in your repository. To turn off only the automatic move: `claude plugin disable handoff-move@notostack`. `notostack uninstall` removes both plugins, and the setting if it still has the value notostack set.

**Measured:** In one test on 2026-12-24 (4 pairs of sessions, one task, about 135,000 tokens of context), continuing after a 65-minute break cost 69% less at list price (95% interval 66% to 72%). The handoff itself cost about 0.13 USD, so by our calculation it pays for itself if you continue the work after about 1 idle break in 7. This is not the saving on a normal bill, which depends on how often you come back to a large session after more than an hour. The compaction window was not tested. Method and limits: [docs/CONTEXT_COST.md](CONTEXT_COST.md).
