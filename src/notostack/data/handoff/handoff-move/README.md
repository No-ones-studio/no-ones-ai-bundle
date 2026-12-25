# handoff-move

Companion to [obie/auto-handoff](https://github.com/obie/auto-handoff). When its idle timer has written a handoff, this plugin runs `/clear`, so you come back to a new session. Your first message there tells Claude to read the handoff first, also when Claude Code was closed in between and you resume that session.

It stays in the old session when you are typing, when a background agent is running, or when no handoff was written. A handoff you start by hand never clears. The old session is still in `/resume`.

Option `context_tokens` (unset by default; 0 is the same as unset): also hand off when a turn ends with that many tokens of context, at most once per session. It clears a session you are using, so it is off until you set it: `notostack settings handoff-at 200000`, or `/plugin configure handoff-move`.

`notostack install --only handoff` installs both. Turn only this one off: `claude plugin disable handoff-move@notostack`. Tests: `claude plugin test .`
