# Hardening: the next phase

Decided by the owner on 2026-12-30: before notostack grows, what it has becomes reliable. This page proposes what that means, in which order, and how we know that a part is done. It is a plan: nothing on it is built unless it says so. What works today is in [STATUS.md](STATUS.md), and the wishes for later are in [PLANS.md](PLANS.md).

**Where it comes from.** Two improvement plans that the owner had other models write (a first one, and a corrected version 2 of 2026-12-30), and the hand test of the same day. Neither plan was written with the source code at hand. So each claim about notostack was compared with the code of `main` at b47e817, and this page follows the code where they differ. Where the two plans differ, version 2 counts, except for the [decisions of the owner](#what-the-plans-do-not-change) below.

**Why now.** In the hand test four ordinary messages, none of which named notostack, led to four handovers where they were wanted and none where it was not. A free model wrote 91% of the new text and repaired all six planted faults. But Claude still used 82% of all tokens. Handing over works, once, on a small project. Making it save something, every time, is what is left.

## Goals, in this order

1. Use less of the Claude plan, its 5-hour and weekly limits, for the same finished work.
2. Finish sooner: less waiting, fewer repeated steps.
3. Neither at the price of wrong results, lost work or leaked data.

Programming comes first. New work is made and tried on Linux first; what runs on macOS and Windows today keeps running, and their tests stay green.

## What exists, compared with the plans

| Topic | What the code does today | What is missing |
|---|---|---|
| Separate copies for parallel work | `notostack delegate` gives each task its own git worktree, removes it afterwards, and cleans up after runs that were killed (`delegate.py`) | Ports, databases and test data of its own for each copy. `notostack work` uses no copy: it works in the project itself, and a lock allows one per project |
| Secrets in the copies | Tracked files and new files that the task names go in. A new hidden file such as `.env` has to be named itself | A tracked secret file goes in like any other. Nothing looks for secrets in what is sent |
| Joining the results | `--apply` puts in a patch whole or not at all | A queue. Parallel parts are applied, and the check is run, whenever each one ends |
| Checking before Claude looks | After `--apply` the project's check runs, and Hermes gets one more try, only when no other part is at work | The check runs in the project, not in the copy, so a failing change is already in the files. The same error twice is not recognised |
| When a provider fails | Up to three gateway models try a task; a failing one rests; `Retry-After` and rate-limit headers are read | Little: this is the most mature part. The run log does not say why a model was chosen to lead |
| Limits and use | The ledger counts requests and tokens for each model, with a lock, and leaves out used-up models | 5-hour and weekly windows, reservations before a start, task results, and a mark that says whether a number was reported or estimated |
| Planning a large job | Advice in text: Claude is told to split work into parts that touch different files. Hermes gets the same advice for its subagents | A plan that a program can check: there is no task list, no dependencies, no owner of a file. **Both plans treat a planner as existing; in the code it is this advice** |
| Quick decisions by a small model | Three exist, and each asks a model that writes text: whether to hand over (`sorting.py`), how hard a task is (`effort.py`), and who does the next turn (`work.py`, which asks Claude Haiku) | A record of whether the decisions were right, and what they cost |
| Finding local models | Ollama, and llama-swap or one server in its place. The context window is read from llama-swap's servers and from an Ollama model that sets `num_ctx` | Several servers at once, LM Studio and vLLM by themselves, and a real test with Ollama models |
| Privacy | A question per project before free models may be used | A filter for paths and secrets before anything leaves the computer |
| Keeping an agent in its copy | Claude Code runs restricted to its folder. Hermes writes only there and has no shell | With `--shell`, and always in `notostack work`, Hermes can run any command with your rights. No sandbox exists |

## The work, in order

Each part is its own branch, with tests, and is tried with real agents before the next one starts. The hand test (four messages, a small project with planted faults and hidden checks) is the common measure: it runs before and after each part that should save something.

### 1. Claude reads less

The largest known cost. The hand test says 82% of all tokens, and the logs behind [CONTEXT_COST.md](CONTEXT_COST.md) say that 92% of the cost came from requests with more than 100,000 tokens of context.

- [ ] **Measure it properly first.** The 82% counts a token read again from the cache like a new one, although at list price it costs a twentieth (Opus 5.6). Show for each message: new input, cache writes, cache reads, output, number of requests, and the cost at list price. How the plan's limits count cache reads is not known; find out what Claude Code reports.
- [ ] **Fewer turns around a handover.** Claude should start it, sleep, and wake once, for a finished and checked result.
- [ ] **A shorter result.** A report may have 12,000 characters today, and Claude then reads the whole change as well. Try a short summary with the check's result, and the change only on demand.
- [ ] **Review in a fresh session.** When Hermes leads, a separate Claude with nothing but the task and the change already does the review (`reviews.py`). When Claude leads, the long conversation reads the change. Try the first way for both.
- [ ] **A smaller start.** List what is loaded at the start of each session, and drop what is not used.
- [ ] Hand off to a new session at a context size: exists as an option that is off, because nobody has measured at which size it pays. Measure it.

*Done when* the hand test passes all its checks as before, and Claude's cost for it at list price is clearly lower in at least three runs before and after. The target is set after the first measurement.

### 2. Parallel handovers that cannot damage each other

- [ ] Run the check in the copy, and let the free model repair there, at most twice. Stop early when the same error comes back. Only then does the change reach the project, and only then does Claude wake.
- [ ] One queue for joining: bring the copy up to date with the project, check again, apply, next.
- [ ] A saved state for each task (waiting, running, checking, repairing, ready, applied, failed, stopped), so that a crash or a restart loses nothing and does nothing twice.
- [ ] Ports and temporary folders of its own for each copy. Files that git ignores are copied only from a list, and never secret ones.
- [ ] Decide whether `notostack work` moves to a copy as well. Until then it stays at one per project.

*Done when* five tasks at once end without a collision; a planted error is repaired before Claude is asked; a killed run leaves no copy, lock or half-applied change; and two tasks that change the same file are joined one after the other or reported, never mixed.

### 3. Honest numbers about limits

- [ ] Record each task's kind, model, tries, check result, size of the change, time and end.
- [ ] Use in 5-hour and weekly windows in `notostack report`.
- [ ] Mark each number as reported by the provider, reported by the agent, estimated, or unknown. Never show an estimate as a fact.
- [ ] Reserve requests and tokens before a parallel start, and give them back after the end, a stop or a crash.

*Done when* ten starts at once against one small limit never pass it and never damage the ledger, and a crash leaves nothing reserved.

### 4. A plan that can be checked

- [ ] First collect real cases in which Claude split a large job badly, or not at all.
- [ ] Claude writes the parts as data: goal, files, what it depends on, how to tell that it is done.
- [ ] A program checks the plan before anything starts: no circles, no missing parts, no file with two owners at the same time, nothing beyond the limits. One try to repair it, then the user decides.
- [ ] No second model that criticises every plan: only for risky or contradictory ones.

*Done when* bad plans are refused in tests, and a real large job from one message runs in parallel parts and passes hidden checks.

### 5. A small decision model, as an observer first

The owner's "System One" wish. The candidate is Laya, an open model that does not write text but picks among given answers.

- [ ] Pin one version. There are several under similar names: the [original in Python](https://github.com/NandhaKishorM/laya) with three checkpoints, and a [Node.js version](https://github.com/receptron/laya) with one of them.
- [ ] Let it answer beside the present way, without any effect, first for: what kind of failure was this, and is another try worth it.
- [ ] Compare it with fixed rules and with the present small models, for each kind of decision.

What speaks for care: [a study of October 2026](https://arxiv.org/abs/2610.02267) found that such models were no better than chance at choosing a model without training, that Laya changed about 30% of its answers when the options were listed in reverse, and that a reported saving of 23.9% was really 4.3% once every cost was counted. The English checkpoint reads 512 tokens, less than many messages. Its maker says that its confidence is too high and that limits have to be fitted on one's own data. So it chooses no agent and no model until it has proven itself on ours, and it stays an optional part.

*Done when* the records say for each decision whether it is good enough. "No" is a valid result.

### 6. Nothing private leaves, nothing foreign runs

- [ ] A list of paths that never go to a model outside the computer (`.notoignore`), and a filter for secrets, for every provider and not only free ones.
- [ ] Say clearly what each agent can and cannot be kept from: enforced, only advised, or impossible.
- [ ] An optional sandbox on Linux around the whole agent, not only around its tests. Choose between Bubblewrap, Podman and Docker by trying them.

*Done when* planted fake secrets never reach a stand-in provider, and hostile test commands cannot read or write outside the copy in the sandbox.

This part stands last because it depends least on the others. It must be finished before notostack hands work to more agents or to paid providers.

## After this phase

From version 2 of the plan, once the parts above are done: Codex CLI and one more agent with a plan of its own at work at the same time, each on its own login and not through the gateway; modes for fast, balanced and saving; local servers found by themselves; and two to four weeks of real use with published numbers. Then come knowledge of the code for better plans (Tree-sitter, tests chosen by the change), and notostack as a local MCP server. The other wishes are in [PLANS.md](PLANS.md).

## What the plans do not change

- **The shared knowledge base stays decided.** The owner decided on 2026-12-27 that all agents get one, in Obsidian. Version 2 calls it optional and puts it after v1.0.0. That word is not taken over. It is not a part of this phase, and its date is open.
- **Every agent uses notostack** stays decided too (2026-12-27). Neither plan mentions it. Only Claude Code has a check that can refuse an action; Hermes and Codex CLI do not yet.
- **No model decides `notostack route` and `notostack run`.** Their rules stay fixed. Small models decide only where they already do, or beside the rules as in part 5.
- **The core gets no new dependencies.** Laya, a sandbox and further agents are optional parts.
- **Subscription logins never go through the gateway.**
- **No saving is claimed** before it is measured with every cost in it: sorting, planning, repairs and reviews.
- Nothing that works is written again without a reason: the page, the add-ons, the installer, the gateway.

## Open questions

1. Does v1.0.0 wait for this phase? Both plans say so. The [present criteria](../SOT.md#135-criteria-for-v100) do not, and allow it from 2027-01-15.
2. What does Claude Code report about the 5-hour and weekly limits, and how do they count cache reads?
3. Does `notostack work` need copies, or is one job per project enough?
4. Which sandbox fits the installer?
