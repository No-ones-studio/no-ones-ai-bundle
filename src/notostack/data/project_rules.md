## notostack in this project

This project is set up with notostack, so work can go to models that do not use the Claude quota. Before you start a
task, look for the parts that need no knowledge of this conversation, and hand them over instead of doing them here or
in a Claude subagent:

- finding usages, reading many files, or summarising a module:
  `notostack delegate --to hermes "TASK"`
- repetitive edits, or first drafts of tests and documents: the same with `--write`, which saves a patch for you to read
- a whole job of its own that can run while you do something else: `notostack work "JOB"`, which edits the files here,
  so only when the user asked for the job and nobody else is changing the same files

Keep small edits, planning, hard faults, security and the last review here. When a command says that no model can be
used, do the work yourself and tell the user the reason it gave, once.
$check
