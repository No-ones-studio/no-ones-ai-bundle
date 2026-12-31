# Measuring

What `notostack report` shows, and what it cannot know.

## Measuring: `notostack report`

```
notostack report [--days 7] [--baseline haiku|sonnet|opus] [--json] [--claude-dir ~/.claude]
```

Changes nothing, and makes no network call. For the last `--days` days it prints:

- Claude Code usage from its transcripts in `~/.claude/projects`, per model, split into main session and subagents: input, output, cache writes (5 minute and 1 hour), cache reads, and a cost at list prices. A response Claude Code wrote on several lines is counted once.
- The hook's decisions from `hook_log.jsonl`, per requested and routed model. A changed decision is matched to its subagent's transcript, and the same tokens are priced on the requested model. That difference is an estimate: the requested model might have used a different number of tokens. A subagent call that named no model has no observed counterfactual, because the model Claude Code would have picked is not recorded. Without `--baseline` the report shows those decisions' counts and observed costs, and says plainly that no saving can be stated for them. With `--baseline <tier>` it prices them on that tier, and every such figure is labelled `assumed baseline: <tier> (not observed)`. There is no default baseline: which tier Claude Code would have used is your assumption, not a measurement. Calls the hook did not route are counted in rows marked `not routed`, with no price.
- notostack's own ledger, per tier.

### One session, message by message

```
notostack report --session latest          # or the first characters of a session's id; also with --json
```

One row for each message: requests, new input, cache writes, cache reads, output, and the cost at list prices. Answers that Claude gave because a background task ended, such as a handover, have a row of their own, and so do the session's subagents. Below the table stands what the start of the session cost: the whole prompt of the first request, written once and read again with every later request. After a compaction the part read again is an upper limit, because the start is then no longer the same.

The first words of your messages are shown on your screen, and nothing is sent anywhere.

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
