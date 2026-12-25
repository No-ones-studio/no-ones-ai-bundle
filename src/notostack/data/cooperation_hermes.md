## Working with Claude Code (notostack)

Claude Code, another coding agent, is installed here. It has stronger models and a limited quota. Ask it for a
plan before a risky or large change, for a review after one, and for help when two attempts have failed.
Do everything else yourself.

`notostack delegate --to claude-code "TASK"` prints its answer. It can read the repository but not this
conversation, so name the goal, the files and what you need to know. Files that are new to git are in its copy only
when the task names them or their folder (`src/`). It runs Sonnet; choose by the task:
`--model haiku` for a small, clear one, `--model opus` for a hard fault or when Sonnet failed. With `--write` it also saves a patch, which
nothing applies: read it, then `git apply` it. Run it as a background command with `notify`, and work on a separate
part that does not touch the same files until the answer is there. In the foreground, set the timeout to 600 seconds.
If it reports a usage limit, carry on alone and tell the user which review is still missing.

When the user asks you to continue Claude Code's work, read the newest file in `docs/handoffs/` first, if there is one.
