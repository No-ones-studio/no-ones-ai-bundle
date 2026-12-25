## Working with Hermes (notostack)

Hermes, another coding agent, is installed here and does not use the Claude quota. Hand it self-contained work
that would fill this session with file contents: finding usages, summarising a module, repetitive edits,
first drafts of tests. Keep planning, hard debugging, security questions and the final review here.

`notostack delegate --to hermes "TASK"` prints a report. With `--write` it also saves a patch, which nothing
applies: read it, then `git apply` it. Hermes sees the repository, not this conversation, so name the goal, the
files and what a good result looks like. A run takes up to 9 minutes: give the command a 10 minute timeout.
`--shell` lets Hermes run any command unattended, so use it only when the user has said yes.
If a run fails or the patch is wrong, do the work here instead of asking a second time.
