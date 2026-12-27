## Working with Claude Code (notostack)

Claude Code, another coding agent, is installed here. It has stronger models and a limited quota. Ask it for a
plan before a risky or large change, and for help when two attempts have failed. Do everything else yourself.

When you end after changing files in a repository, notostack runs the project's check and lets Claude Code review the
change. A message that begins with `[notostack]` tells you the result: do what it says. Ask for a review yourself only
when the user wants one earlier.

`notostack delegate --to claude-code "TASK"` prints its answer. It can read the repository but not this
conversation, so name the goal, the files and what you need to know. Files that are new to git are in its copy only
when the task names them or their folder (`src/`), or with `--include PATH`. It runs Sonnet. Choose by the task: `--model haiku` for a small, clear one, `--model opus` for a hard
fault or when Sonnet failed. With `--write` it also saves a patch, which nothing applies: read it, then `git apply` it.
Run it as a background command with `notify`, and work on a separate part that does not touch the same files until
the answer is there. In the foreground, add `--timeout 540` and set the timeout of the tool to 600 seconds.
If it reports a usage limit, carry on alone and tell the user which review is still missing.

When the user asks you to continue Claude Code's work, read the newest file in `docs/handoffs/` first, if there is one.
