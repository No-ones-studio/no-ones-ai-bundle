# Where Claude Code's cost goes, and the idle handoff

Findings of 2026-12-23 behind `notostack install --only handoff`. They come from one person's Claude Code logs on a subscription, priced at list prices. The savings below are **estimates from replaying those logs, not measured savings**; notostack still claims none.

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

## What the replay estimated (main sessions only)

| Change | Estimated effect |
|---|---|
| `autoCompactWindow: 300000` (compacts near 270,000 tokens instead of about 367,000) | 4 to 7% cheaper |
| Compacting near 167,000 tokens | from 14% cheaper to 20% dearer, so not chosen |
| A handoff and a fresh session after each long break | 3 to 9% cheaper |
| Handoff and the 300,000 window together | 7 to 12% cheaper |

## What was chosen

1. [auto-handoff](https://github.com/obie/auto-handoff) (MIT, by Obie Fernandez) writes a note to `docs/handoffs/` after 50 idle minutes, just before the cache expires. notostack installs it unmodified, pinned to commit `b69214c`.
2. `handoff-move`, notostack's own small plugin, then runs `/clear`. The person comes back to a new session, and their first message there tells Claude to read the note. No turn runs before that, because it would pay for a cache that expires again before anyone returns.
3. `autoCompactWindow` is set to 300,000.

`handoff-move` stays in the old session when there is a half-typed message, when a prompt arrives while the note is being written, when a background agent is running, or when no note was written. A handoff started by hand never clears. The old session stays in `/resume`.

### On context size (option, off)

`handoff-move` can also hand off at the end of a turn that reaches a set context size (`context_tokens`; README, "Idle handoff"). It is off and has no suggested value. The logs say long contexts are the cost, but not at which size a handoff pays for itself: a handoff was only replayed after long breaks, and the nearest estimate, compacting near 167,000 tokens, ran from 14% cheaper to 20% dearer. The note itself is one more turn over the full context, and the new session reads files again.

### Limits

- Claude Code must stay open. Quitting it, or a computer asleep through the 50 minutes, means no note.
- After quitting, a new session does not know about the note. Ask Claude to read the newest file in `docs/handoffs/`.
- A background shell command on its own does not count as a running agent, so it does not stop the move.
- The notes are not committed. They show up as untracked files in the repository.
- Both plugins use Claude Code's early-access function hooks. An update to Claude Code can break them.
- Proven on Linux with Claude Code 2.1.357 in the terminal: the whole sequence with a shortened timer against a fake local API, and a real install and uninstall in a throwaway home. The context-size option was run the same way on 2026-12-24 (on, off, with a draft open, and with `claude -p`). Not tested in the desktop app, on macOS or on Windows.

## The code graph is an option per repository

[code-review-graph](https://github.com/tirth8205/code-review-graph) stays out of the installer. Its FAQ advises against it for repositories "under a few hundred files", and in this project's 64-session test the sessions with it differed by 4.5% in cost, inside the noise (it was used in 4 of 32). Repositories grow, though, so the `CLAUDE.md` block tells Claude to offer it once per session where a repository has about 300 or more code files, only if the tool is already installed, and never to set it up without a yes.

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
