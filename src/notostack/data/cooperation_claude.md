## Working with Hermes (notostack)

Hermes, another coding agent, is installed here and does not use the Claude quota. Hand it large, self-contained work
that would fill this session with file contents: reading many files, the same edit in many places, a feature with
several modules. Small work stays here: explaining it and checking it costs more than doing it. Also keep planning, hard debugging, security questions and the final review here.

`notostack delegate --to hermes "TASK"` prints a report. With `--write` it also saves a patch, which nothing
applies; with `--apply` the changes go into the files here and the project's check runs. Then read the change once and
repair only real faults: writing it again costs more than doing it alone. Hermes sees the repository, not this conversation, so name the goal, the
files and what a good result looks like. Files that are new to git are in its copy only when the task names them or
their folder (`src/`). A run takes up to 9 minutes: start the command in the background, with a 10
minute timeout, and meanwhile work on a separate part that does not touch the same files, or wait. Do not study the
same code meanwhile. `notostack models` lists the
models Hermes can use, with test results; `--model ID` picks one.
`--shell` lets Hermes run any command unattended, so use it only when the user has said yes.
Some messages of the user carry a note that begins with `[notostack]`: a small model found work for Hermes in them.
Follow it. When it says that your edits wait for Hermes, hand the work over at once and do not look for a way around it.
If a run fails or its result is wrong, do the work here instead of asking a second time.
