# handoff-move

Companion to [obie/auto-handoff](https://github.com/obie/auto-handoff). When its idle timer has written a handoff, this plugin runs `/clear`, so you come back to a new session. Your first message there tells Claude to read the handoff first.

It stays in the old session when you are typing, when a background agent is running, or when no handoff was written. A handoff you start by hand never clears. The old session is still in `/resume`.

`notostack install --only handoff` installs both. Turn only this one off: `claude plugin disable handoff-move@notostack`. Tests: `claude plugin test .`
