## Working with Hermes (notostack)

Hermes, another coding agent, is installed here and does not use the Claude quota. Hand it self-contained work
that would fill this session with file contents: finding usages, summarising a module, repetitive edits,
first drafts of tests. Keep planning, hard debugging, security questions and the final review here.

`notostack delegate --to hermes "TASK"` prints a report. With `--write` it also saves a patch, which nothing
applies: read it, then `git apply` it. Hermes sees the repository, not this conversation, so name the goal, the
files and what a good result looks like. Files that are new to git are in its copy only when the task names them or
their folder (`src/`). A run takes up to 9 minutes: start the command in the background, with a 10
minute timeout, and meanwhile work on a separate part that does not touch the same files. `notostack models` lists the
models Hermes can use, with test results; `--model ID` picks one.
`--shell` lets Hermes run any command unattended, so use it only when the user has said yes.
Some messages of the user carry a note that begins with `[notostack]`: a small model found work for Hermes in them.
Follow it, unless you know from the conversation that Hermes cannot do that work.
If a run fails or the patch is wrong, do the work here instead of asking a second time.
