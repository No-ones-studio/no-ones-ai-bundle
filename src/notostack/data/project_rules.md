## notostack in this project

This project is set up with notostack, so work can go to models that do not use the Claude quota. Before you start a
task, look for the large parts that need no knowledge of this conversation, and hand them over instead of doing them here or
in a Claude subagent:

- finding usages, reading many files, or summarising a module:
  `notostack delegate --to hermes "TASK"`
- the same edit in many files, or a large part with a clear goal: the same with `--apply`, which runs the
  check in a copy and puts the changes into the files when it passes; read them once and repair only real faults
- a whole job of its own that can run while you do something else: `notostack work "JOB"`, which edits the files here,
  so only when the user asked for the job and nobody else is changing the same files

Keep small work (one module, a few files), planning, hard faults, security and the last review here. When a command says that no model can be
used, do the work yourself and tell the user the reason it gave, once.
$check
