# Where Claude Code's cost goes, and the idle handoff

Findings of 2026-12-23 behind the idle handoff that `notostack install` sets up, and the test of 2026-12-24. The findings come from one person's Claude Code logs on a subscription, priced at list prices. The effects in "What the replay estimated" are **estimates**; the idle handoff was then **measured** in one situation ("What the test measured"). notostack claims no saving on a whole bill.

## Second look, 2026-12-31: the start of a session

The hand test of 2026-12-30 (three sessions, 22 requests, Claude Sonnet 5.6) said that Claude used 82% of all tokens. At list price Claude's part was 0.81 USD, and most of it had nothing to do with handing over:

| Part of Claude's cost in the hand test | Share |
|---|---|
| Writing the start of each session to the cache | 56% |
| Reading that start again with each later request | 17% |
| New content (tool results, reports, messages) | 17% |
| Output | 9% |
| Reading later content again | 2% |

Cache reads were 91% of Claude's tokens and 19% of its cost. Each session started with 66,000 to 68,000 tokens. The three answers after a handover ended (reading the report and the change) cost 0.19 USD, 23%, with their share of the start in it.

**In real work the start matters less, but still a lot.** 41 main sessions of the seven days before, on one computer, 154.87 USD at list price, with a start of 87,000 tokens (median) and 15 requests (median):

| Part of the cost | Share |
|---|---|
| New content | 32% |
| The start: written 10%, read again 15% | 25% |
| Output | 17% |
| Reading later content again | 15% |
| Subagents | 6% |
| Cache rewritten after a break of more than an hour | 5% |

Of the new content about 44% was output of shell commands, 26% Claude's own output, and 5% files read with the Read tool (split by characters, so an **estimate**). About a third of the shell output was beyond the first 8,000 characters of a result.

What makes up the start, measured with one-word sessions of `claude -p` on Haiku 5.5, one or two runs each: 40,200 and 42,900 tokens with everything, 33,600 without the Ponytail and Caveman plugins. So these two take about 7,000 to 9,000 tokens; what they save in output was not measured. `claude -p` had not loaded the claude.ai connectors, so their part, about 8,000 tokens in the hand test, is only an estimate from the number of characters.

The same day the owner turned the claude.ai connectors off in Claude Code (`disableClaudeAiConnectors`). One new session in the same folder, with the same model and Claude Code version, started with 42,000 tokens instead of 66,000 to 68,000. **Not all of that comes from the connectors:** their tool names and instructions were about 40,000 characters less, but the recorded system prompt was also 30,000 characters shorter, for a reason we do not know. One run, with a one-line message.

### Printing the change after a handover: six sessions

2026-12-31, on Linux: the same message to a fresh Claude Code session (`claude -p`, Claude Sonnet 5.6, automatic permissions), three times with `main` and three times with the version whose `delegate --apply` prints the change, each from a throwaway install. The message asks Hermes to compare the hand test's project with its description, to repair what differs, and to add a test for each repair. Every session repaired all 6 planted faults, and the tests passed.

| | `main` | Prints the change |
|---|---|---|
| Claude's cost after its first answer, USD | 0.120, 0.075, 0.052 | 0.049, 0.049, 0.063 |
| Requests in the whole session | 13, 6, 5 | 5, 5, 6 |
| Handovers it started | 3, 1, 1 | 1, 1, 1 |

**This does not show a saving.** The dearest session with `main` split the work into three handovers and woke for each one, which has nothing to do with the printed change. Without it, the averages are 0.063 and 0.054, and the ranges overlap. The cost up to the first answer is left out: it was 0.01 to 0.10 and depended on whether a session shortly before had the same start in the cache.

What the sessions did: in all three with the printed change Claude read the description of the project once more, and in one of them the code as well, although the advice says to read the result once. What is left is mostly this review. **Waking once instead of three times** looks like the larger lever, and a review by a fresh session ([part 1 of the plan](HARDENING.md#1-claude-reads-less)) the next one to try.

**What Claude Code reports about the plan's limits:** in `stream-json` output an event `rate_limit_event` gives the used share of the 5-hour and the weekly window, and when each starts again. How cache reads count in them is still not known: the shares come in whole percents, too coarse for one small session.

`notostack report --session` shows these numbers for any session ([Measuring](MEASURING.md)).

### Before and after the hardening so far: 18 sessions

2027-01-01, on Linux: three of the [fixed tasks](MEASURING.md#the-fixed-tasks) (find and fix are two messages of one session), three times each with `main` (b023213) and with the version that holds parts 1, 2, 3, 4, 6 and 8 of the [hardening plan](HARDENING.md). Unattended sessions (`claude -p`, Claude Sonnet 5.6, automatic permissions), old and new side by side, each in a fresh copy of the hand test's project.

| Claude's cost at list price, USD | `main` | New | Mean, `main` to new |
|---|---|---|---|
| Small, whole session | 0.103, 0.100, 0.101 | 0.102, 0.102, 0.102 | no difference |
| Find and fix, whole session | 0.245, 0.215, 0.204 | 0.201, 0.181, 0.198 | 0.221 to 0.193, 13% less |
| Find and fix, without writing the start | 0.162, 0.132, 0.121 | 0.116, 0.097, 0.113 | 0.138 to 0.109, 21% less |
| Large, whole session | 0.215, 0.178, 0.169 | 0.225, 0.183, 0.171 | 0.187 to 0.193, no saving |
| Large, without writing the start | 0.132, 0.095, 0.086 | 0.140, 0.099, 0.087 | 0.104 to 0.109, no saving |

Every session passed all its hidden checks and the project's tests, and nobody had to step in. No saving in time shows: find and fix took 276 seconds on average with both, the large task 557 with `main` and 542 with the new version, from 294 to 940.

- **Find and fix is a little cheaper.** Every new session cost less than every old one, but three against three is few, and the lead is small. After the fix came in, the new sessions read the printed result and stopped. The old ones read the change as well and tried the new tests on the old code. Nothing was lost by leaving that out: tried afterwards, the tests of all six sessions find all 6 faults in the old code.
- **The large task is not cheaper.** In all six sessions Claude read the description and the new code again after the handover, and in five it changed something itself. One of the three new sessions split the work into parts (`notostack plan run`) without being told to.
- **The start of a session still costs much**: writing it once is about two fifths of the cost of the longer sessions and four fifths of the small one. The new version's is 271 to 454 tokens longer.

So the next things to try stay a smaller start, and a review of large changes that does not read everything in the long conversation.

### A review in a fresh session: six sessions

2027-01-01, on Linux: the large task only, three pairs, run as the 18 sessions above. "Before" is the version called "New" there. "With review" adds a small Claude Haiku 5.5 session that compares each handed-over change with its task, and lets Hermes repair once what it finds ([how it works](AGENTS.md#what---apply-does)). It was the first build of that feature, before the ten corrections from its code review, so these numbers belong to that build.

| Large task, one value per session | Before | With review | Mean |
|---|---|---|---|
| Cost of the long session, USD | 0.226, 0.195, 0.194 | 0.251, 0.184, 0.119 | 0.205 to 0.185 |
| Cost of the reviews, USD | none | 0.040, 0.032, 0.008 | 0.027 |
| **Both together, USD** | 0.226, 0.195, 0.194 | 0.291, 0.216, 0.127 | **0.205 to 0.211, no saving** |
| Time, seconds | 1645, 892, 817 | 2026, 950, 555 | 1118 to 1177 |
| Number of reviews | none | 10, 8, 1 | |

Every session passed its 9 hidden checks and the project's tests. In both groups the first session had a part whose check failed, and Claude finished it by hand.

- **With one handover it did what it should.** The third session gave the task to Hermes in one piece. Claude read the result, believed the review, read no code and no description again, and the whole cost was 0.127 USD. This is one session, and all three sessions before split the task, so the smaller number comes from the single handover as well as from the review.
- **With a plan of seven or nine parts it cost more.** Every part is reviewed on its own, and the printed result grew, from about 13,000 characters to 18,000 and 26,000. Each part repeats the same advice, and a repair adds a report of its own. Claude still looked at the code, in the second session only at one file.
- **The review found real things.** In the first session it saw that the text report put numbers on the left, which the project's check had not noticed. Hermes's one try repaired only half of it, and Claude did the rest.
- **It also contradicted itself once.** The first look asked for the literal rule for negative stock, Hermes followed it, and the second look called the result a fault.
- **Something can be lost.** Two of the three sessions before, and the second with review, told the user about an older fault in `depot/discounts.py`. The third, which did not read the code, did not.

The next thing to try is a short result for plans: one line for each part that was reviewed without a fault, and the report only where something is left.

### A review with short results: six sessions

2027-01-01, on Linux: the large task again, three pairs, run as above. "Before" is the same version as there, without the review. "Short results" has the review with its corrections, prints one line for each part of a plan that its review passed, and cuts the report of a single handover that left nothing open.

| Large task, one value per session | Before | Review and short results |
|---|---|---|
| Cost of the long session, USD | 0.251, 0.241, 0.202 | (0.156), 0.112, 0.137 |
| Cost of the reviews, USD | none | (0.010), 0.007, 0.016 |
| **Both together, USD** | 0.251, 0.241, 0.202 | **(0.166), 0.119, 0.153** |
| Time, seconds | 1398, 1344, 719 | (1553), 746, 1323 |
| Printed results that Claude read, characters | 13,018; 17,156; 12,055 | (cut off); 3,512; 9,207 |
| Hidden checks passed | 9, 9, 9 of 9 | (3), 9, 9 of 9 |

The first session with short results, in brackets, **did not finish**. The free model worked until the limit of 25 minutes and left almost nothing. Claude then split the task into a plan, as it should, and the trial's own limit of 40 minutes ended the session while that plan was at work. Its numbers are no result.

- **The two pairs that finished cost 39% less**, 0.136 against 0.222 USD on average, with the reviews counted. Both are cheaper than every session before. Two pairs are few.
- **Claude read much less.** One session read nothing after the printed result. The other looked at the description and one module, for the one point that the review had left open. All three sessions before read the new code.
- **The split case is still not measured.** Both finished sessions gave the task to Hermes in one piece, and the only plan was the one that was cut off. So the one line for each part has not been seen at work in a whole session. (Measured later the same day: [next section](#a-split-task-with-short-results-six-sessions).)
- **The finished code is as good where it was compared:** in all five finished sessions the text report works without rows, puts numbers on the right, and adds up the tax of each order. Claude had repaired such faults by hand in two of the sessions before.
- **Something is lost, as in the last measurement.** One of the three sessions before told the user about older faults outside the task, in `depot/discounts.py`, `depot/stock.py` and `depot/money.py`. Neither finished session with short results did.

### A split task with short results: six sessions

2027-01-01, on Linux: the case that the last measurement left open. The same large task, three pairs, but the message also asks to hand it over "as one plan of several parts, with notostack plan run". "Before" is the same version as above. "Short results" is the build with the fixed report form as well. All six sessions finished.

| Large task as a plan, one value per session | Before | Review and short results | Mean |
|---|---|---|---|
| Parts in the plan | 9, 7, 7 | 7, 7, 9 | |
| Printed result that Claude read, characters | 15,889; 13,402; 11,523 | 6,310; 2,239; 1,524 | 13,605 to 3,358, 75% less |
| Cost of the long session, USD | 0.236, 0.188, 0.170 | 0.168, 0.158, 0.153 | 0.198 to 0.160, 19% less |
| Cost of the reviews, USD (from their tokens) | none | 0.032, 0.031, 0.037 | 0.033 |
| **Both together, USD** | 0.236, 0.188, 0.170 | 0.200, 0.189, 0.190 | **0.198 to 0.193, no clear saving** |
| Time, seconds | 677, 769, 869 | 858, 567, 591 | 772 to 672 |
| Hidden checks passed | 9, 9, 9 of 9 | 9, 9, 9 of 9 | |

- **The printed result is fixed.** Before the short results, plans with a review printed 18,000 and 26,000 characters. Where the review passed all nine parts, it was 1,524.
- **The reviews cost about what the shorter reading saves.** There were 9, 8 and 11 of them, one for each part and one more after each repair. In one pair of three the sum was lower. The dearest session before also lost a turn, because its plan was refused for a `_` in a part's name, which the new build allows. Without that pair nothing is saved.
- **So the 39% above belongs to a handover in one piece**, as far as two pairs can show. A plan is not cheaper for Claude with the review.
- **One review was thrown away for a good remark.** It said OK and added a note on an older fault outside the change, in `depot/discounts.py`. Because the note names a file and a line, the answer counted as unclear. Claude read that part itself, and nobody told the user about the older fault. One session before found the same fault and repaired it.
- **One difference passed the review and the hidden checks:** in the second session with short results, the report by country takes the tax of each country's sum, and the other five add up the tax of each order. That can differ by a cent. The description does not say which is right.

### A fixed form for reports: twelve runs on a free model

2027-01-01: three tasks of the hand test, twice with the old wording and twice with the fixed form, all on Nemotron 3.5 Super through the gateway. None of it used the Claude plan.

| Length of the report, characters | Old wording | Fixed form | Mean |
|---|---|---|---|
| Find the faults (reading only) | 2096, 1651 | 1225, 890 | 1874 to 1058, 44% less |
| One small function with a test | 778, 730 | 342, 252 | 754 to 297, 61% less |
| A new module with its tests | 1273, 1145 | 375, 389 | 1209 to 382, 68% less |

- **No finding was lost.** All four reading reports name all 6 planted faults, with file and line. One report in the fixed form has a detail wrong: it says that 50 pieces get 0% discount, and the code gives 5%.
- **The model keeps to the form**, without exception in the four writing runs. In the reading runs one report still began with a sentence of its own.
- **One thing drops out:** all four old writing reports said that no test was run, and only one of the four new ones does. `delegate --apply` runs the check itself, so nothing is lost there. With `--write` alone, nobody has run a test, and the report may not say so.
- These are lengths, not costs: a report is a small part of what a session reads.

### A note from the last session: six sessions

2027-01-01, on Linux: three pairs of a session that goes on with an earlier one. Its message says that the last session compared the code with its description and listed the differences, and asks to fix every one and to add tests. The list itself is not in the message. "With note" has the two hooks of `vault.py`, and a note made from the real answer of an earlier session. Everything else is the same.

| One value per session | Without | With note | Mean |
|---|---|---|---|
| Claude's cost at list price, USD | 0.161, 0.215, 0.193 | 0.150, 0.138, 0.139 | **0.190 to 0.142, 25% less** |
| Without writing the start, USD | 0.078, 0.133, 0.110 | 0.067, 0.055, 0.056 | 0.107 to 0.059, 45% less |
| Requests | 4, 6, 7 | 4, 4, 4 | |
| Time, seconds | 29, 58, 64 | 37, 28, 60 | 50 to 42 |

Every session fixed all 6 faults, and the tests passed.

- **What the note saves is the search.** All three sessions without it looked for the list, two of them also in Claude Code's own files, did not find it, and compared everything again. All three with it read the note, and then the description, the tests and only the six modules that the note names.
- **The test suits the note.** The message asks for something that only the earlier session knew, and the earlier conversation was not on the computer. In daily use its file is there, and Claude may find the list in it at some cost. So 25% is the good case.
- **Where no session goes on with an earlier one, it costs a little:** the start was 185 to 248 tokens longer with one note in the list, and grows with up to ten lines.

## What the logs showed

43 transcript files, 11 active days between 2026-11-13 and 2026-12-23.

| Part of the cost | Share |
|---|---|
| Re-reading context already in the cache | 36% |
| Output | 24% |
| New content | 21% |
| Cache rewritten after an idle break (14 times) | 7% |
| Compaction (17 times) | 5% |
| Cache rewritten after a model switch (9 times) | 3% |
| Cache rewritten because earlier messages changed (3 times, cause unknown) | 2% |
| Session starts | 2% |

- 92% of the cost came from requests with more than 100,000 tokens of context. Long sessions are the cost, more than any single tool.
- In the main session the prompt cache lasts one hour, in subagents five minutes. Coming back after more than an hour writes the whole context to the cache again.
- After a compaction the context was still about 70,000 to 150,000 tokens, so compacting near 100,000 would compact over and over.
- Reading code was about 5% of the cost, 11% at most.

## What a new session loads

Measured on 2027-01-01 on one computer: a one-word question to Claude Haiku in a new session, one run for each row, so small differences mean little. Connectors were not loaded. The numbers are the tokens of the first request.

| What was loaded | Tokens | More than Claude Code alone |
|---|---|---|
| Claude Code alone | 17,350 | |
| With notostack's note on models | 17,943 | 593 |
| With its note on working with Hermes | 18,374 | 1,024 |
| With the user's own rules in `~/.claude/rules` | 20,913 | 3,563 |
| With the ponytail plugin | 20,154 | 2,804 |
| With the caveman plugin | 19,288 | 1,938 |
| With the two handoff plugins | 17,416 | 66 |
| Everything together, as installed there | 27,930 | 10,580 |

notostack's own part is about 1,600 tokens, 6% of that start. Cutting it further saves little. The larger parts are the user's own rules and plugins, and in the desktop app the connectors. notostack does not change those.

## What the replay estimated (main sessions only)

| Change | Estimated effect |
|---|---|
| `autoCompactWindow: 300000` (compacts near 270,000 tokens instead of about 367,000) | 4 to 7% cheaper |
| Compacting near 167,000 tokens | from 14% cheaper to 20% dearer, so not chosen |
| A handoff and a fresh session after each long break | 3 to 9% cheaper |
| Handoff and the 300,000 window together | 7 to 12% cheaper |

## What the test measured

Four pairs of interactive sessions with Claude Code 2.1.357 on Linux, one session with the two plugins and one without, started together. Each read the same files up to about 135,000 tokens of context, fixed two bugs, sat idle for 65 real minutes, then fixed a third and wrote regression tests. Counted from the start of the break to the end, handoff included, at list price:

| Pair | Without (USD) | With (USD) | Saving |
|---|---|---|---|
| 1 | 1.146 | 0.382 | 67% |
| 2 | 1.134 | 0.332 | 71% |
| 3 | 1.157 | 0.343 | 70% |
| 4 | 1.139 | 0.354 | 69% |

- Mean saving after the break: **69%** (95% interval 66% to 72%), or 0.79 USD (0.76 to 0.83). All 8 sessions passed the task's checks.
- Without the handoff, the first request after the break wrote about 121,000 tokens to the cache again. With it, the new session started with about 18,600.
- Whole sessions cost 33% less in total (6.61 against 9.84 USD). That is a rough figure: the part before the break varied from 0.98 to 1.49 USD for reasons unrelated to the handoff.
- The handoff itself cost about 0.13 USD, which is lost when nobody comes back. Calculated from these numbers, it pays for itself when about 1 idle break in 7 is continued.
- Not shown: other tasks, context sizes or break lengths, the effect on a normal bill, `autoCompactWindow`, and the handoff on context size.

## What was chosen

1. [auto-handoff](https://github.com/obie/auto-handoff) (MIT, by Obie Fernandez) writes a note to `docs/handoffs/` after 50 idle minutes, just before the cache expires. notostack installs it unmodified, pinned to commit `b69214c`.
2. `handoff-move`, notostack's own small plugin, then runs `/clear`. The person comes back to a new session, and their first message there tells Claude to read the note. No turn runs before that, because it would pay for a cache that expires again before anyone returns.
3. `autoCompactWindow` is set to 300,000.

`handoff-move` stays in the old session when there is a half-typed message, when a prompt arrives while the note is being written, when a background agent is running, or when no note was written. A handoff started by hand never clears. The old session stays in `/resume`.

### On context size (option, off)

`handoff-move` can also hand off at the end of a turn that reaches a set context size (`context_tokens`; [Idle handoff](AGENTS.md#idle-handoff)). It is off, and it stays off: **no size was found at which it pays.** The logs of one person were replayed twice, each time against the setup that `install` makes (idle handoff, and compacting near 270,000 tokens). These are **estimates** at list price, and nothing was tried live. First on 2026-12-24 with 17 sessions; then on 2027-01-01 with the 57 sessions since (2,040 requests, 210.80 USD, a start of 86,000 tokens in the middle, trials left out). The change of the whole cost in the second replay, with a 95% interval over the sessions:

| Handoff at | New session reads nothing again | Reads 10,000 tokens again, in 3 requests | Reads 50,000 tokens again, in 8 requests |
|---|---|---|---|
| 100,000 tokens | +5.6% (+1.9 to +10.8) | +15.7% (+8.9 to +23.0) | +48.2% (+28.9 to +66.0) |
| 125,000 | +1.4% (-1.2 to +4.5) | +7.0% (+3.7 to +10.5) | +39.0% (+21.0 to +56.2) |
| 150,000 | -0.3% (-2.7 to +2.8) | +3.3% (+1.5 to +5.6) | +24.6% (+13.0 to +35.7) |
| 200,000 | -1.2% (-3.0 to +1.0) | +0.8% (-0.9 to +2.4) | +6.7% (+3.3 to +9.5) |
| 250,000 | 0.0% (-0.6 to +0.7) | +0.3% (-0.1 to +0.9) | +2.5% (+0.6 to +4.4) |

The note is one more turn over the full context, every new session writes its start again, and it reads files again. In the first replay, where the starts were smaller, 125,000 tokens looked 3% cheaper with the middle assumption (-7.0 to +0.3) and 21% dearer with the last one. So a small start comes first; without it, more sessions cost more.

### Limits

- Claude Code must stay open. Quitting it, or a computer asleep through the 50 minutes, means no note.
- After quitting, a new session does not know about the note. Ask Claude to read the newest file in `docs/handoffs/`.
- A background shell command on its own does not count as a running agent, so it does not stop the move.
- The notes are not committed. They show up as untracked files in the repository.
- Both plugins use Claude Code's early-access function hooks. An update to Claude Code can break them.
- Proven on Linux with Claude Code 2.1.357 in the terminal: the whole sequence with a shortened timer against a fake local API, and a real install and uninstall in a throwaway home. The context-size option was run the same way on 2026-12-24 (on, off, with a draft open, and with `claude -p`). The measured test above ran the real 50-minute timer four times against the real service. It also ran in the desktop app on Linux, where the note's path was lost when the app stopped the idle session (fixed in `handoff-move` 0.2.1 and passed there afterwards), and on Windows and macOS with the fake API.

## The code graph is an option per repository

[code-review-graph](https://github.com/tirth8205/code-review-graph) is off by default. `notostack addons on code-graph` sets it up in one repository. Its FAQ advises against it for repositories "under a few hundred files", and in this project's 64-session test the sessions with it differed by 4.5% in cost, inside the noise (it was used in 4 of 32). Repositories grow, though, so the `CLAUDE.md` block tells Claude to offer it once per session where a repository has about 300 or more code files, only if the tool is already installed, and never to set it up without a yes.

## What else was looked at (from each project's README, not run here unless stated)

| Tool | Finding |
|---|---|
| [Context Mode](https://github.com/mksglu/context-mode) | Keeps large outputs in a local index. About 54% of tool output was over its size limits, which caps the saving near 10%. Source-available licence (ELv2, open item O9). The candidate to try next, on its own, so its effect can be seen. |
| [RTK](https://github.com/rtk-ai/rtk) | No clear saving in the 64-session test (0.6%, inside the noise). Its newer pipelines were not in that test. |
| [Headroom](https://github.com/headroomlabs-ai/headroom) | A local proxy that compresses only new content, so the cache should survive. Its figures are its own. |
| [Cozempic](https://github.com/Ruya-AI/cozempic) | Trims session history, which probably causes the cache rewrites this work tries to avoid (an inference). Sends anonymous usage counts by default. |
| [Claude Lean](https://github.com/JacobTheJacobs/claude-lean) | Targets background requests and prompt overhead, a small part here. |
| [Cache keep-alive](https://github.com/demouo/claude-code-cache-keepalive) | Avoids the rewrite but keeps the long session, which is the larger cost. |

## Next

After some days of normal use, compare new logs with these. Only then decide on Context Mode.
