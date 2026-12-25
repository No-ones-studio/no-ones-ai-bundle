# Claude Code and Hermes on one small project

The test behind 0.12.0, run on 2026-12-25 on one Linux computer with the real Claude Code, Hermes 1.1.1, free models and a 4B local model. Repeat it with `python3 tests/live/calculator_live.py DIR --free --run both` (or `claude`, `hermes`), where DIR is a new folder. It uses your plan and your free requests.

**The task:** build a small calculator in Python from a specification (expressions, units, history, command line, README, tests), without a question to anybody. Afterwards 64 hidden checks run, and each agent has to finish by itself and to use at least two subagents.

`notostack work` ran after that, on the same task. Repeat it with `--run work`.

These are single runs. They show what worked once, not how often it works, and no saving is claimed.

## Results

| Run | Hidden checks | Result | Time |
|---|---|---|---|
| Claude Code alone | 64 of 64 | passed | 2 min |
| Claude Code and Hermes together | 64 of 64 | passed | 32 min |
| Hermes alone, 1 | 58 | stopped at the limit | 40 min |
| Hermes alone, 2 | 63 | finished, README missing | 18 min |
| Hermes alone, 3 | 61 | finished | 8 min |
| Hermes alone, 4 | 51 | stopped at the limit | 40 min |
| Hermes alone, 5 | 64 | Hermes stopped itself before the end | 14 min |
| Hermes alone, 6 | 58 | finished, one file in the wrong folder | 17.5 min |
| Hermes alone, 7 | 54 | stopped at the limit, small models led | 40 min |
| Hermes alone, 8 | 63 | finished, one unhandled error (`0 ** -1`) | 18 min |

Each run of Hermes had a newer build of notostack: what went wrong in one was changed before the next. A run with only the 4B local model, as leader and helper, reached 23 of 64. One more run was stopped by hand because a free model never ended its answer.

## When one agent fails: `notostack work`

| Run | Before | After | Turns | Time |
|---|---|---|---|---|
| The whole job | nothing | 64 of 64 | Hermes on a free 120b model, without help | 8 min |
| The failed run 7, first try | 54 | 58, but reported as done | Hermes. It wrote the missing tests itself, and they passed | 4 min |
| The same, Hermes stopped after 2 minutes on purpose | 58 | 64 of 64 | Hermes (stopped), then Claude Sonnet, which read the handoff note first; $0.51 | 4 min |
| The failed run 7 again, with that fixed | 54 | 64 of 64 | Hermes, then Claude Sonnet, which repaired the code and wrong tests; $0.62 | 7.5 min |

The first try is why another turn now compares the result with the job when the agents wrote the tests themselves. By hand, with `notostack delegate --write --model haiku`, Claude Haiku also finished run 7, from 54 to 64 of 64, in 3 minutes for $0.04.

## Tokens

| Run | Agent | New input | Output | From cache | List price |
|---|---|---|---|---|---|
| Claude Code alone | Claude Code, 2 subagents | 174,048 | 29,126 | 758,587 | $1.85 |
| Together | Claude Code, 2 subagents | 167,452 | 31,497 | 1,635,170 | $1.99 |
| Together | Hermes, lead | 732,105 | 54,560 | 743,855 | free |
| Together | Hermes, 2 subagents | 18,174 | 11,801 | 32,903 | free |
| Together | Claude Code, reviews for Hermes | | | | $0.09 |
| Together | Hermes, writes a handoff note | 22,469 | 1,000 | | free |
| Together | Claude Code, goes on from the note | 106,329 | 6,079 | 654,908 | $0.48 |
| Hermes alone, 7 | lead | 4,000,599 | 54,748 | 0 | free |
| Hermes alone, 7 | 2 subagents | 1,440,594 | 23,723 | 63,892 | free |
| Hermes alone, 8 | lead, mostly a 120b model | 138,288 | 15,938 | 502,976 | free |
| `notostack work`, the whole job | Hermes | 122,656 | 31,102 | 598,368 | free |
| Hermes alone, 8 | 2 subagents, one on the local 4B model | 86,978 | 33,486 | 418,451 | free |

"New input" includes what Claude Code writes to its cache.

## What each part did in the run together

- **Subagents:** both agents split their part. Hermes gave its two tasks to `notostack-helper`.
- **Hand-overs:** Claude Code's review found that inches were missing in Hermes's part, and Hermes added them. Hermes's review for Claude Code gave nothing: the new files were not in its copy, and it looked for them for 9 minutes. Changed since then, see below.
- **Handoff:** Hermes left a note about an open task, and a new Claude Code session finished it (2 of 2 checks).
- **Gateway:** 91 answers from 6 models. Ten times it moved on from a model that was busy, too slow or at its limit.
- **Hook:** it saw Claude Code's two subagents and changed nothing, as its rules say for this kind.
- **Shortening:** Hermes shortened its conversation 6 times, which took 11 of its 32 minutes.

## What the runs changed in notostack

- A weak model leads only while the good ones rest. (Run 4 had a weak leader.) Since run 7, models of less than 70 billion parameters count as weak leaders too.
- An answer that never ends is cut.
- Hermes no longer shortens a conversation in the background, which ended run 5 before its time.
- A model rests until its daily limit ends. Before, one run asked OpenRouter 17 times for nothing.
- Hermes checks its work once before it ends, and hears about files outside the project folder. In run 8 that brought the README, after Hermes had already said that it was done.
- `delegate` takes new files that the task names into the copy.
- `notostack work` lets another agent or a stronger model go on when one fails.
