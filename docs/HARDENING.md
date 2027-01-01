# Hardening: the next phase

Decided by the owner on 2026-12-30: before notostack grows, what it has becomes reliable. This page proposes what that means, in which order, and how we know that a part is done. It is a plan: nothing on it is built unless it says so. What works today is in [STATUS.md](STATUS.md), and the wishes for later are in [PLANS.md](PLANS.md).

**Where it comes from.** Two improvement plans that the owner had other models write (a first one, and a corrected version 2 of 2026-12-30), and the hand test of the same day. Neither plan was written with the source code at hand. So each claim about notostack was compared with the code of `main` at b47e817, and this page follows the code where they differ. Where the two plans differ, version 2 counts, except for the [decisions of the owner](#what-the-plans-do-not-change) below.

**Why now.** In the hand test four ordinary messages, none of which named notostack, led to four handovers where they were wanted and none where it was not. A free model wrote 91% of the new text and repaired all six planted faults. But Claude still used 82% of all tokens. Handing over works, once, on a small project. Making it save something, every time, is what is left.

**v1.0.0 waits for this phase** (owner, 2026-12-30). Until then releases stay betas. The phase holds what version 2 of the plan puts before v1.0.0: parts 1 to 9 below, and part 10, which the owner added.

## Goals, in this order

1. Use less of the Claude plan, its 5-hour and weekly limits, for the same finished work.
2. Finish sooner: less waiting, fewer repeated steps.
3. Neither at the price of wrong results, lost work or leaked data.

Programming comes first. New work is made and tried on Linux first; what runs on macOS and Windows today keeps running, and their tests stay green.

## What exists, compared with the plans

| Topic | What the code does today | What is missing |
|---|---|---|
| Separate copies for parallel work | `notostack delegate` gives each task its own git worktree, removes it afterwards, and cleans up after runs that were killed (`delegate.py`) | Databases and test data of its own for each copy; a check gets its own port and temporary folder. `notostack work` uses no copy: it works in the project itself, and a lock allows one per project |
| Secrets in the copies | Tracked files and new files that the task names go in, without those on the list of private files, and with a mark in the place of each key | Passwords, and keys of a form that is not known, are not recognized |
| Joining the results | `--apply` puts in a patch whole or not at all, one after the other, each brought up to date and checked first (`joining.py`) | A trial on a real project; one on the small hand test's project went as planned |
| Checking before Claude looks | `--apply` runs the project's check in the copy, and Hermes repairs there, at most twice | Where the check cannot run in the copy, the change is still applied first |
| When a provider fails | Up to three gateway models try a task; a failing one rests; `Retry-After` and rate-limit headers are read | Little: this is the most mature part. The run log does not say why a model was chosen to lead |
| Limits and use | The ledger counts requests and tokens for each model, with a lock, and leaves out used-up models. A run reserves before it starts. Each task leaves a line in a log, and the report marks where each number comes from | The gateway's automatic models choose behind notostack's back, so a handover on them reserves nothing. The 5-hour and weekly shares are known only when Claude Code tells them |
| Planning a large job | `notostack plan run` takes the parts as data, refuses a bad plan before anything starts, and runs the parts in order or side by side (`plan.py`). That Claude splits a job into parts at all is still advice | Claude did so by itself in one of three sessions with the large task (2027-01-01) |
| Quick decisions by a small model | Three exist, and each asks a model that writes text: whether to hand over (`sorting.py`), how hard a task is (`effort.py`), and who does the next turn (`work.py`, which asks Claude Haiku) | A record of whether the decisions were right, and what they cost |
| Finding local models | Ollama, llama-swap, llama.cpp, LM Studio and vLLM, several at once, each with the window it really uses, or "unknown" (`local_servers.py`) | A trial with a real LM Studio, llama.cpp and vLLM, and an answer of a found model through the gateway |
| Privacy | A question per project before free models may be used. A list of private files (`.notoignore`) and a filter for keys, for every provider | The list holds for handed-over work only: `notostack work` and your own sessions read the project itself |
| Keeping an agent in its copy | Claude Code runs restricted to its folder. Hermes writes only there and has no shell. The setting `sandbox` puts Hermes and the check into Bubblewrap | The sandbox is off by default and does not cover `notostack work`. A real Hermes with a shell has run in it on one test project |

## The work, in order

Parts 1 to 6 make what exists reliable. Parts 7 to 9 add what both plans want in v1.0.0, and part 10 is the owner's addition. Each part is its own branch, with tests, and is tried with real agents before the next one starts. The hand test (four messages, a small project with planted faults and hidden checks) is the common measure: it runs before and after each part that should save something.

### 1. Claude reads less

The largest known cost. The hand test says 82% of all tokens, and the logs behind [CONTEXT_COST.md](CONTEXT_COST.md) say that 92% of the cost came from requests with more than 100,000 tokens of context.

- [ ] Write down a fixed set of typical tasks and decision points (done: [the fixed tasks](MEASURING.md#the-fixed-tasks)), and measure for each today (only partly known): model calls, time, waiting, repair and review rounds, and how often you had to step in. Later parts are compared with this.
- [x] **Measure it properly first** (2026-12-31, not released: `notostack report --session`, results in [CONTEXT_COST.md](CONTEXT_COST.md#second-look-2026-12-31-the-start-of-a-session)). At list price 73% of Claude's cost in the hand test was the start of its sessions, and 23% the answers after a handover. In a week of real work the start was 25%, and new content, mostly shell output, 32%. How the plan's limits count cache reads is still open. The 82% counts a token read again from the cache like a new one, although at list price it costs a twentieth (Opus 5.6). Show for each message: new input, cache writes, cache reads, output, number of requests, and the cost at list price. How the plan's limits count cache reads is not known; Claude Code reports the used share of both windows, in whole percents.
- [ ] **Fewer turns around a handover.** Begun 2026-12-31: `delegate --apply` prints the change (up to 12,000 characters) with the report and the check's result, and the advice asks Claude to read that once. Tried in three sessions before and three after: all repairs were right, but a saving is [not shown](CONTEXT_COST.md#printing-the-change-after-a-handover-six-sessions); a session that woke three times cost the most. Measured again on 2027-01-01 with all parts built so far, [18 sessions](CONTEXT_COST.md#before-and-after-the-hardening-so-far-18-sessions): find and fix cost 13% less, the small and the large task the same as before. Claude should start it, sleep, and wake once, for a finished and checked result.
- [x] **A shorter result.** A report may have 12,000 characters today, and Claude then reads the whole change as well. Try a short summary with the check's result, and the change only on demand. Built 2027-01-01, not released: one line for each part of a plan that its review passed, and only the start of the report of a clean single handover. In plans the printed result is [75% shorter](CONTEXT_COST.md#a-split-task-with-short-results-six-sessions).
- [ ] **Review in a fresh session.** When Hermes leads, a separate Claude with nothing but the task and the change already does the review (`reviews.py`). When Claude leads, the long conversation reads the change. Try the first way for both. Built 2027-01-01, not released (setting `handover-review`), and measured in [six sessions](CONTEXT_COST.md#a-review-in-a-fresh-session-six-sessions): no saving on average. A single handover was cheap and nothing was read again; plans of many parts cost more, because each part is reviewed and the printed result grew. With [short results](CONTEXT_COST.md#a-review-with-short-results-six-sessions) the two pairs that finished cost 39% less; the third ran into the time limit. [Split into a plan](CONTEXT_COST.md#a-split-task-with-short-results-six-sessions), three pairs finished: Claude's own session cost 19% less, but the reviews of all the parts cost about as much as that saves. Open: one review for a whole plan instead of one for each part, and a review that says OK and names an older fault outside the change is thrown away today.
- [x] **A smaller start.** The measurement puts this first. [Listed on 2027-01-01](CONTEXT_COST.md#what-a-new-session-loads): notostack's own notes are 1,600 of 27,900 tokens, so there is little of its own to drop. The rest are the user's rules, plugins and connectors, and dropping those is the user's choice.
- [x] Hand off to a new session at a context size: an option that stays off. Replayed on 2027-01-01 with 57 real sessions, [no size pays](CONTEXT_COST.md#on-context-size-option-off) (an estimate).
- [x] **Short notes between sessions.** Claude's last answer is kept as a note, and a new session gets one line for each. Built and [measured](CONTEXT_COST.md#a-note-from-the-last-session-six-sessions) on 2027-01-01, not released: 25% less in a session that goes on with an earlier one (three pairs). Only Claude Code writes and reads them so far.
- [ ] **Short messages between agents** (owner, 2027-01-01). Tasks and prompts are spread over several agents, so the same words are paid for more than once: written by one, read by another, and read again with every later request. Handover messages, the printed change included, were about 8% of Claude's cost at list price in six sessions of the hand test (4% to 12%, tokens estimated from characters). What the other agents read is not in that number.
  - [ ] Count it for all agents first: the task, the rules that every part gets again, the reports, and each later reading of them.
  - [ ] Terse "key: value" lines in both directions. The report has such a form since 2027-01-01 (`delegate.py`, not released), and is [44% to 68% shorter](CONTEXT_COST.md#a-fixed-form-for-reports-twelve-runs-on-a-free-model) with it; the task and the rules around it are still prose. In [a study of December 2026](https://arxiv.org/abs/2612.39676) a form that was tuned over many runs cut the written tokens by 64% at about the same quality, while only asking for brevity gave mixed results. So each form is tried on the free models that read it, and it stays readable for people.
- [ ] **Steps as a graph where the order is fixed** (owner, 2027-01-01). `notostack plan run` already takes the parts with what each one needs. Try the same inside a part: short typed steps with their dependencies in place of prose, and plain text wherever the agent must adapt. In [a study of August 2026](https://arxiv.org/abs/2608.25277) this halved the handover messages and did better on fixed sequences, but it did 14.6 points worse on tasks with conditions and repeats when nothing chose between the two forms. Most coding is likely of the second kind, so text stays the default.

*Done when* the hand test passes all its checks as before, and Claude's cost for it at list price is clearly lower in at least three runs before and after. The target is set after the first measurement.

### 2. Parallel handovers that cannot damage each other

Built 2026-12-31, not released ([how it works](AGENTS.md#what---apply-does)).

**Tried once with the real Hermes**, the same day on Linux: three handovers at once in the hand test's project, on NVIDIA's Nemotron 3.5 Super, each for its own modules and all three adding tests to one file. The first went in after 56 seconds. The second was brought up to date, with both sets of tests in that file, and went in after 115 seconds. The third had also repaired modules of the other two, so it was refused and named the two files; its own repair stayed in its patch. The project's tests passed, and no copy was left. So 5 of the 6 planted faults were repaired in the project, and the sixth waits in a patch: Claude has to take it from there. The five at once, the planted error and the killed runs are shown by tests with a stand-in agent, not yet with real ones.

- [x] Run the check in the copy, and let the free model repair there, at most twice. Stop early when the same error comes back. Only then does the change reach the project, and only then does Claude wake.
- [x] One queue for joining: bring the copy up to date with the project, check again, apply, next.
- [x] A saved state for each task, so that a crash or a restart loses nothing and does nothing twice. A killed run's changes are kept as a patch; the task is not started again by itself.
- [ ] One rule for moving to a stronger model, for all agents: a failed check, the same error again, no progress, a time or token limit, too little context, a used-up limit, or risky work. Each move records why, and whether it helped. So far only: the second repair of a handover goes to another model.
- [ ] Ask you before anything destructive, or outside the copy. Without `--shell` Hermes can do neither; with it, this needs the sandbox of part 6.
- [x] Ports and temporary folders of its own for each copy. Of the files that git ignores, only `node_modules` is there, as a link, while a check runs.
- [x] `notostack work` stays at one job per project, without a copy (owner, 2026-12-31).

*Done when* five tasks at once end without a collision; a planted error is repaired before Claude is asked; a killed run leaves no copy, lock or half-applied change; and two tasks that change the same file are joined one after the other or reported, never mixed.

### 3. Honest numbers about limits

- [x] Record each task's kind, model, tries, check result, size of the change, time and end.
- [x] Record how long each step waits and works, so that a slow one can be seen.
- [x] Use in 5-hour and weekly windows in `notostack report`, as far as Claude Code tells it ([how](MEASURING.md#the-5-hour-and-weekly-limits)).
- [x] Mark each number as reported by the provider, reported by the agent, estimated, or unknown. Never show an estimate as a fact.
- [x] Reserve requests and tokens before a parallel start, and give them back after the end, a stop or a crash. The tests start ten runs at once against a limit of four, and kill one that holds a reservation.

*Done when* ten starts at once against one small limit never pass it and never damage the ledger, and a crash leaves nothing reserved.

### 4. A plan that can be checked

- [x] First collect real cases in which Claude split a large job badly, or not at all. From the session records on one computer, 2026-12-27 to 2026-12-31:
  - *Not split.* "Compare the package with its specification and fix every difference" went to Hermes as one task in six of seven sessions; one split it into three parts by file. "Build the reports", with eight modules and five test files, went as one task as well.
  - *Split, with nothing that holds the parts.* A backend job went out as separate commands, some with `sleep 4` to `sleep 24` in front so that they did not all start at once. "Change only these files" stood in the text only, and no part could say that it needs another one.
  - *One look for each part.* Each command ended by itself, so Claude was woken and read a result once for each part.
- [x] Claude writes the parts as data: goal, files, what it depends on, how to tell that it is done. `notostack plan run -` takes them in one command and gives one result.
- [x] A program checks the plan before anything starts (`plan.py`): no circles, no missing parts, no file with two owners at the same time, no part that names a file which a part it does not wait for has yet to make, no private file, at most 12 parts. A part's change holds its own files only; the rest is thrown away and named. The one try to repair a refused plan, and asking the user after that, are advice to Claude and not enforced.
- [x] No second model that criticises every plan. None is asked at all.

*Done when* bad plans are refused in tests, and a real large job from one message runs in parallel parts and passes hidden checks.

*Result, 2026-12-31:* the job "Build the reports" of the hand test, split into five parts, ran with one command in 6 minutes 56 seconds. Three parts worked side by side; one of them tried to write two files that were not its own, and they were thrown away. All five parts went in, and 9 of 9 hidden checks passed. One of the 33 tests in the project fails: a test that Hermes wrote itself expects one space too few. No check was saved for that copy, so nothing ran the tests and nothing sent the fault back. It is one run. The plan was written from the message by the Claude that built this, not by a session that met the job without knowing about it, so whether Claude splits a job by itself is still to be seen.

### 5. A small decision model, as an observer first

The owner's "System One" wish. The candidate is Laya, an open model that does not write text but picks among given answers.

- [ ] Pin one version. There are several under similar names: the [original in Python](https://github.com/NandhaKishorM/laya) with three checkpoints, and a [Node.js version](https://github.com/receptron/laya) with one of them.
- [ ] Let it answer beside the present way, without any effect, first for: what kind of failure was this, and is another try worth it. Later candidates: the next step, which agent, which context to fetch, whether a change is ready, and whether you need to look.
- [ ] It answers only from choices that notostack gives, may abstain, and every answer is logged with what happened next. Test it with the options in another order.
- [ ] Compare it with fixed rules and with the present small models, for each kind of decision.
- [ ] Only where it passes, let it act on low-risk decisions, with the present way as fallback.

What speaks for care: [a study of October 2026](https://arxiv.org/abs/2610.02267) found that such models were no better than chance at choosing a model without training, that Laya changed about 30% of its answers when the options were listed in reverse, and that a reported saving of 23.9% was really 4.3% once every cost was counted. The English checkpoint reads 512 tokens, less than many messages. Its maker says that its confidence is too high and that limits have to be fitted on one's own data. So it chooses no agent and no model until it has proven itself on ours, and it stays an optional part.

*Done when* the records say for each decision whether it is good enough. "No" is a valid result.

### 6. Nothing private leaves, nothing foreign runs

- [x] A list of paths that never go to a model outside the computer (`.notoignore`), and a filter for secrets, for every provider and not only free ones.
- [x] Say clearly what each agent can and cannot be kept from: enforced, only advised, or impossible.
- [x] An optional sandbox on Linux around the whole agent, not only around its tests: Bubblewrap ([why, and what it holds back](AGENTS.md#what-an-agent-is-kept-from)). Podman and Docker were not tried: both need an image with the same tools for each project.
- [x] Try it with a real Hermes that has a shell (owner's yes, 2027-01-01).

*Result, 2027-01-01,* three handovers on NVIDIA's Nemotron 3.5 Super in the hand test's project. Two ran scripts that try to get out and look around. They could not read a file beside the project, the original project, a private file, the keys of notostack or the git history, could not write outside the copy, and reached neither the internet nor Ollama's port, only the gateway. A process it left behind was gone afterwards. The third was real work: Hermes repaired all 6 planted faults, ran the tests itself, and was done in 78 seconds. The trial also found a gap: variables that Claude Code sets, among them the email address and the id of the account, were visible inside. They are taken away now, as is every variable with EMAIL in its name.

*Done when* planted fake secrets never reach a stand-in provider, and hostile test commands cannot read or write outside the copy in the sandbox.

It stands before parts 7 to 9, because it must be finished before notostack hands work to more agents or to paid providers.

### 7. More agents with a limit of their own

- [ ] A thin driver for each agent: is it there, what can it do, start, state, result, stop, use.
- [ ] Codex CLI and one more, such as Gemini CLI or OpenCode, at work beside Claude Code, each on its own login and not through the gateway. Look at Qwen Code and the OpenHands SDK first among other candidates. On the owner's computer Codex CLI is installed but not signed in, and the others are not there (2026-12-31), so this waits for a login.
- [ ] Say for each agent which controls are enforced, only advised, or missing.
- [ ] **A2A for agents that speak it** (owner, 2027-01-01). [Agent2Agent](https://a2a-protocol.org/latest/specification/) 1.0 is an open standard for handing a task to another agent and getting its state and result back. Look at it as one more driver, so that such an agent needs no code of its own here. It fixes the envelope and not the words inside, so it saves no tokens by itself: the short forms of part 1 travel in it. Claude Code and Hermes keep the present way.

*Done when* these agents work in parallel copies, show on the page and in the report, and send nothing through the gateway on their own logins.

### 8. Local servers and pacing

- [x] Find Ollama, llama.cpp, LM Studio and vLLM by themselves, several at once, with their real context window, or "unknown". `notostack models --check` does it.
- [x] Modes for fast, balanced and saving, which hand over sooner as a 5-hour or weekly limit gets close: the setting `pace` ([table](SETTINGS.md#pace)).

*Done when* a tested local server works without editing a model list, and the mode changes what is handed over as a limit fills.

*Result, 2026-12-31:* a real Ollama and a stand-in for LM Studio were found side by side. The model of the stand-in passed and got its place in the gateway's configuration; no real model answered through the gateway this way yet. All three models of that Ollama have windows too small for an agent (4,096 and 16,384 tokens), which only asking the loaded model shows. That the mode changes what is handed over is shown in tests with set limits, not yet in daily use, and the steps at 60% and 85% are a guess.

### 9. Proof from real use

- [ ] Two to four weeks of use on several real projects, compared with work without notostack and with today's version.
- [ ] Report finished tasks, time, repairs, how often you stepped in, and limit saved after every cost, each number marked as reported or estimated.

*Done when* the numbers are published, also if they show no saving, and the defaults are set from them.

### 10. A browser for the agents: Obscura

Added by the owner (2026-12-30); neither plan has it. [Obscura](https://github.com/h4ckf0r0day/obscura) is a headless browser written in Rust (Apache-2.0), with a command line, an MCP server and a connection that Puppeteer and Playwright can use. Its project says that it needs far less memory than headless Chrome; we have not tried it. It also says that its page rendering can differ from Chromium.

- [ ] Try it first: can an agent read a page, and check a page that it built? Compare with headless Chrome for memory, time and correct results.
- [ ] Set it up as an optional add-on with a pinned version, removed by `uninstall`. It is not a dependency of the core.
- [ ] Keep its stealth mode off, obey `robots.txt` (off by default), and keep its block on private network addresses. A page on this computer is opened only when you allow it.
- [ ] Treat what a page says as data, never as instructions to an agent.

*Done when* an agent checks a page that it built, the add-on installs and leaves cleanly, and a hostile test page cannot make the agent run a command.

It comes after part 6, because a browser lets an agent reach the outside. It is done before part 9 ends, so that real use includes it.

## After v1.0.0

- **v1.1:** knowledge of the code for better plans (Tree-sitter, language servers, files that change together), tests chosen by the change with the full run kept before joining, a critic for risky plans, notostack as a local MCP server with the same limits as the command line, a way to compare agents and models on real tasks, and more decisions for Laya where it has proven itself. The shared knowledge base fits here; its date is open.
- **v1.2 and later:** Windows support and a simpler installer, web search and your documents, Odysseus and other chat apps, work other than programming, a set of 5 to 8 tasks to judge new models, and more providers and agents where someone needs them.

The other wishes are in [PLANS.md](PLANS.md).

## What the plans do not change

- **The shared knowledge base stays decided.** The owner decided on 2026-12-27 that all agents get one, in Obsidian. Version 2 calls it optional; that word is not taken over. Like version 2, this plan puts it after v1.0.0.
- **Every agent uses notostack** stays decided too (2026-12-27). Neither plan mentions it. Only Claude Code has a check that can refuse an action; Hermes and Codex CLI do not yet.
- **No model decides `notostack route` and `notostack run`.** Their rules stay fixed. Small models decide only where they already do, or beside the rules as in part 5.
- **The core gets no new dependencies.** Laya, a sandbox and further agents are optional parts.
- **Subscription logins never go through the gateway.**
- **No saving is claimed** before it is measured with every cost in it: sorting, planning, repairs and reviews.
- Nothing that works is written again without a reason: the page, the add-ons, the installer, the gateway.
- Everything new that is put on the computer is recorded, checked by `notostack doctor` and removed by `uninstall`.

## Open questions

1. What does Claude Code report about the 5-hour and weekly limits, and how do they count cache reads?
2. ~~Does `notostack work` need copies, or is one job per project enough?~~ One job per project is enough (owner, 2026-12-31).
3. Which sandbox fits the installer?
