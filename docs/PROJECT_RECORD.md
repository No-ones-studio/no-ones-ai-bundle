# notostack: project record

What was decided while building notostack, what was built, and what was considered and not done. Written for the owner and for anyone who wants to know why the tool works the way it does. For how to use it, see the [README](../README.md); for every change per version, see [CHANGELOG.md](../CHANGELOG.md).

State on 2026-12-27: v0.13.1 is the latest release, a public beta. The next phase is hardening, decided on 2026-12-30: [HARDENING.md](HARDENING.md). The owner runs the tool on real work meanwhile, and v1.0.0 waits for the criteria in SOT section 13.5. Dates are when a decision was taken. The short ids in brackets (for example `ev`) point into the maintainers' private decision log; "locked" means one of the founding decisions of 2026-12-02.

## What was built

| Version | Date | What it added |
|---|---|---|
| v0.1.0 | 2026-12-03 | The deterministic router (`route`) and the local quota ledger (`ledger show`, `ledger record`), the catalog and rules files, install scripts for Linux, macOS and Windows. First tag. |
| v0.2.0 | internal | `notostack run`: route a task, call the model, record usage, move up one tier on failure. |
| v0.3.0 | internal | Secrets: native keychain or an encrypted file, never plaintext. |
| v0.4.0 | internal | The LiteLLM gateway: hash-pinned install in its own venv, loopback only, `gateway start`, `stop`, `status`. |
| v0.5.0 | internal | The Claude Code `PreToolUse` hook that sets the model of subagent calls. |
| v0.6.0, v0.6.1 | internal | The shared rules block for `~/.claude/CLAUDE.md`, generated from the rules; a stricter provider key-file check. |
| v0.7.0 | internal | Claude tiers in `run`, through the `claude -p` command, with the model that ran and its list-price cost recorded. |
| v0.8.0 | internal | A text pack for claude.ai chat (advice only; nothing can be enforced there). |
| v0.9.0 | internal | `notostack install` and `uninstall`: per-item diffs and questions, a manifest of every change, exact undo. |
| v0.9.1 | internal | The gateway verifies the serving process before it sends credentials. |
| v0.9.2 | 2026-12-15 | Public beta: README, security policy, third-party notices. |
| v0.9.3 | 2026-12-16 | Fixes found by installing from a fresh clone. |
| v0.9.4 | 2026-12-18 | Repository moved to the No-ones-studio organization. |
| v0.9.5 | 2026-12-18 | No Claude Code version pin; `doctor` checks Claude Code, the hook and the gateway; `install --only`; the hook decision log; `notostack report`; owner-only file modes. |
| v0.9.6 | 2026-12-18 | This record, a step-by-step install guide, a corrected installer message. |
| v0.9.7 | 2026-12-23 | The hook no longer lowers `general-purpose` and custom subagents; a guard against prompts that do not fit a local model; free models only in listed projects; first GitHub Release. |
| v0.10.0 | 2026-12-24 | Idle handoff in the recommended setup; `install` for Codex CLI and Hermes; one command from script to setup, also without a clone; optional ccusage in the report. |
| v0.10.1 | 2026-12-24 | Security fix: the hook no longer runs code from the project it is used in. |
| v0.11.0 | 2026-12-25 | Claude Code and Hermes hand each other tasks; Codex CLI and Hermes on the gateway; rotating free models; guided free API keys; the idle handoff fixed in the desktop app. |
| v0.11.1 | 2026-12-25 | Security fix: a task handed to Hermes 1.x stays inside its copy, and each session gets its own project's key. |
| v0.12.0 | 2026-12-25 | `notostack install` sets up Hermes completely; `notostack work` lets another agent go on when one fails; free models are found and tested by notostack; a question per project about free models; a screen for every workflow setting; Ponytail and Caveman. |
| v0.13.0 | 2026-12-26 | Large work goes from Claude Code to Hermes first and Claude reviews it; `notostack observe` shows the agents live and holds the settings; `notostack add` for existing projects; add-ons; the gateway in Docker; a short README. |
| v0.13.1 | 2026-12-27 | Another free or local model goes on when one fails or repeats itself in a handed-over task; Hermes can use subagents there; Claude's general subagents are asked once to go to Hermes; the list of plans for contributors. |

In one paragraph: notostack routes a task to the cheapest model tier that can take it (`local`, `free`, `haiku`, `sonnet`, `opus`), keeps a local ledger of quota use per model, sets the model of Claude Code subagent calls through a hook, writes routing advice into `CLAUDE.md`, can run a loopback LiteLLM gateway for local and free models, stores API keys safely, lets Claude Code and Hermes hand each other work, and measures Claude Code usage and the hook's decisions. Everything it changes on a machine is recorded in a manifest and undone by `notostack uninstall`.

What is proven by hand, what ran in CI only and what is not verified is listed in [STATUS.md](STATUS.md).

## Key decisions

### Scope and principles

1. **Each Phase 1 item is one feature and one minor version. v1.0.0 closes Phase 1.** Small items keep each change easy to review. (2026-12-03, j)
2. **Third-party tools are installed, pinned and configured. Their code is never vendored or modified.** Licences and upstream fixes stay with the upstream project. Every change to the user's machine goes in a manifest and can be reversed. (2026-12-02, locked principles)
3. **Routing is deterministic code. No LLM call decides the route.** The same input always gives the same route, and routing costs nothing. (2026-12-02, locked "Router")
4. **The core has no network calls and no new dependencies. Provider adapters reach loopback addresses only.** Environment proxies are ignored and redirects are not followed. Subscription login is never proxied or routed through a gateway. (2026-12-03, l; 2026-12-02, locked "Subscription OAuth")
5. **The core and CLI are Python 3.10+, not Node. Targets are Windows, Linux and macOS.** One runtime serves the gateway and our tools. (2026-11-27, Changelog; 2026-12-02, locked "Core runtime" and "Platforms")

### Install and undo

6. **Two installers, `install.sh` and `install.ps1`, print the plan and ask for confirmation first.** Each installs uv from a pinned, SHA-256-checked Astral installer. Shell profiles are never edited. An existing uv is reused, never upgraded. Native shells mean no Node. (2026-12-02, locked "Installers" and "uv bootstrap")
7. **The scripts never edit an agent's files. `install` is a separate command with its own plan and question.** Since 2026-12-24 (hj) the scripts offer to run it in a terminal; with `--yes` they do not. The uninstall script runs `notostack uninstall` before it removes the tool, because the hook points into the tool's Python. (2026-12-07, dn, dl, dr)
8. **Consent is explicit yes, per tool, default no. There is no blanket `--yes` for licences.** A decline records nothing. (2026-12-02, locked "Consent rules"; 2026-12-03, locked "Licensing consent")
9. **`install` shows a diff for each item and asks one question per item.** `--yes` applies without asking but never accepts a licence. With no terminal and no `--yes`, nothing changes and the command exits 1. A dry run writes nothing. (2026-12-07, di, du)
10. **The routing hook is a group in user `settings.json`, not a Claude Code plugin.** The plugin route left files behind and rewrote the user's settings. (2026-12-03, av, aw)
11. **`uninstall` reverses the manifest and removes the hook group by its content.** The group is found wherever Claude Code has moved it. A byte-identical restore holds only when nothing rewrote the file. Claude Code re-lays out `settings.json` on rewrite. (2026-12-07, ds)
12. **`uninstall` keeps stored secrets, the ledger and the hook log by default.** `--purge-secrets` lists the secrets and asks once. Uninstall prints the paths it kept. (2026-12-07, dm, dr; 2026-12-18, ez)

### Routing and ledger

13. **The router never goes below a rule's minimum tier. Within a tier, exhausted models are excluded and the rest rank by remaining fraction.** Fractions compare models with different limits. Raw counts only break ties when no limit is known. (2026-12-03, b)
14. **After a failure, `run` moves up one tier and retries, at most 3 attempts. It never retries the same model.** (2026-12-03, r)
15. **A call the provider answered counts, even when the call failed. A call with no answer records nothing.** The provider used quota, and a `retry-after` header must still block the model. (2026-12-03, s; 2026-12-07, dc)
16. **`ledger record` is the only writer. It refuses unknown model ids before any write, and it never deletes its lock file.** Deleting the lock file races with waiting processes. (2026-12-03, a, e)
17. **A corrupt ledger is copied aside and a fresh one starts. Only `record` does this.** A ledger written by a newer notostack is refused and never moved or overwritten. (2026-12-03, d; 2026-12-07, db)

### Claude Code hook and CLAUDE.md block

18. **Enforcement has two parts: a `PreToolUse` hook on subagent calls, and a `routing` block in `CLAUDE.md`.** The block covers sessions where hooks are off. Both are generated from `rules.json` by one function, so the advice cannot drift from the rules. The block is the only shared-rules target, and it is a copy, not a symlink. (2026-12-02, locked "Enforcement"; 2026-12-03, bd, bg, bh, bi)
19. **The hook runs as an exec-form Python module and fails open. Any error exits 0 with no output.** It is not a CLI subcommand, because a usage error there would exit 2 and block the tool call. (2026-12-03, ax, ba)
20. **The hook routes only among the Claude tiers, with `haiku` as the floor, because a subagent cannot run a local or free model. A call that names no model gets the routed tier; a call that asks for a higher tier is lowered; a lower or equal tier is left alone. It never sets a permission decision.** Permission prompts stay as they were. A side effect, documented in the README: the routed tier can be higher than the session's own model, which a subagent with no model would otherwise inherit. Since v0.9.7 this applies only to the subagent types the table names; general-purpose, custom agents and forks keep their model, and prompt length is not used. (2026-12-03, ay; amended 2026-12-18, fb)
21. **Turning enforcement off means uninstalling. There are no switches.** (2026-12-03, bb)
22. **The task type of a subagent comes from a table in `rules.json`. A missing `subagent_type` means `general-purpose`.** The defaults are untuned. A type the table does not name is not routed. (2026-12-03, az; amended 2026-12-18, fb)
23. **The hook logs each decision to `hook_log.jsonl`, never the prompt text, and the file is owner-only.** The log exists for measurement. (2026-12-18, ew, ez)

### Idle handoff

- **An idle session writes a note and moves to a new session before its prompt cache expires.** auto-handoff is installed unmodified and pinned by commit; the move is a separate plugin of ours, so the upstream one stays replaceable. Both are Claude Code plugins, unlike the routing hook (decision 10), because these hooks exist only as plugins; the leftovers after uninstall are documented. The compaction window is 300,000 tokens. It is part of the recommended setup: preselected in the menu of `notostack install`, with its license still asked. It was kept after a test in which work continued after a 65-minute break cost 69% less. Why, and the test: [CONTEXT_COST.md](CONTEXT_COST.md). (2026-12-23, hd, he; 2026-12-24, hn, ho)

### Agents that work together

- **Either agent can hand a task to the other, in a throwaway copy. The result is a report or a patch and is never applied by notostack.** (2026-12-24)
- **A failing model must not stop a job.** `notostack work` lets another agent or a stronger model go on, in the project itself. A small Claude model proposes who does the next turn, within fixed rules. That is not the routing of decision 3: `route` and `run` stay deterministic. (2026-12-25)
- **Hermes hands work to smaller models by itself, without Claude Code**, because some users have no Claude plan. (2026-12-25)
- **notostack asks every user, once per project, whether free models may be used there.** Until the answer is yes, it is no. Agents and scripts are never asked. (2026-12-25)
- **All free models that pass a test are used, spread over their providers**, and one that fails rests and is tried again. (2026-12-24, 2026-12-25)
- **Every workflow setting is the user's choice**, because a computer with a strong local model needs other defaults than one without. (2026-12-25)

### Hardening

- **Hardening comes before new features.** The hand test of 2026-12-30 showed that handing over works, and that Claude still used 82% of all tokens. So the proposed first part is that Claude reads less, then reliable parallel work, honest numbers, a plan that can be checked, a trial of a small decision model, and privacy. The order and the tests: [HARDENING.md](HARDENING.md). v1.0.0 waits for this phase. (2026-12-30, ht, hu, hx)
- **The two plans behind it were compared with the code, and the code counts.** Both assume a planner that exists only as advice in text. Version 2 calls the shared knowledge base optional; the decision of 2026-12-27 that all agents get one stands. (2026-12-30, hv, hw)

- **Obscura, a headless browser, is part of hardening**, as an optional add-on after a trial. The owner added it; neither plan has it. (2026-12-30)

### Claude tiers (`claude -p`)

24. **A Claude tier is one more provider adapter. It runs `claude -p` with fixed flags, no tools and no MCP servers.** The flags keep the user's hooks, plugins and project files out of an automated call. (2026-12-07, cq)
25. **The prompt goes on stdin, never on the command line. The child process gets only `PATH`, `HOME`, `LANG` and `TMPDIR`.** API key variables are not passed, so a call cannot quietly switch from subscription login to API billing. A user who sets an API key gets a failed attempt. (2026-12-07, cu, cv)
26. **Usage comes from `modelUsage`, cost from `total_cost_usd`, tokens are input plus output without cache.** Cost is a list-price estimate, not a bill. If the model that ran differs from the one requested, the adapter warns and records the model that ran. A forced mismatch was never run live, because it would pay for a dearer model. (2026-12-07, cr, cs, cx)
27. **No Claude Code version is pinned (replaced the earlier pin).** The pin was first 2.1.337 (2026-12-07, ck), then 2.1.339 (2026-12-09, ep). Both were dropped on 2026-12-18 because Claude Code updates often. The adapter now depends on its flags and JSON fields, and `doctor` checks that Claude Code still lists each flag. (2026-12-18, ev)

### Gateway (LiteLLM)

28. **LiteLLM is the gateway, pinned at 1.110.1. The pin is the newest release at least 14 days old.** One owner-approved security exception covers `semver` 3.1.3. Any upgrade must rerun the live handoff check and record the result before the pin changes. (2026-12-02, locked "Gateway"; 2026-12-03, af, ae, ah; 2026-12-08, ek)
29. **The gateway installs from hash-checked lock files with `--no-deps`. The enterprise package and the prebuilt Rust binary are left out. Any new `.pth` file refuses the install.** This keeps the install MIT-only and stops install-time code. (2026-12-03, ag, ai, al)
30. **The proxy runs on loopback with a scrubbed environment. Each start writes a new master key with mode 0600, and `stop` deletes it.** `stop` and `status` act only on a process that leads its own group and runs from our venv. (2026-12-03, am, an, ao)
31. **The provider key file must be a relative path inside the home. The same check runs on every OS.** (2026-12-06, ce)
32. **The gateway verifies the serving process before it sends credentials.** notostack binds the port itself and hands the socket to the proxy. The client sends the key only after it checks the process. (2026-12-08, ed, ej; shipped in v0.9.1, 2026-12-09, em)
33. **The gateway is not supported on Windows.** The Windows `pywin32` package adds a `.pth` file that the no-`.pth` rule refuses. This is a named exception to the three-OS principle. Since 2026-12-25 the setting `gateway-docker` runs it in Docker there, untested on Windows. (2026-12-03, as, O12)
34. **Licence exceptions: LGPL, MPL and ZPL packages in the gateway tree are accepted.** notostack installs them unmodified into the user's venv and redistributes none of them. Revisit if the gateway is ever bundled or hosted. (2026-12-03, bt)

### Secrets

35. **Native keychain first. Where none exists, an encrypted file at `<home>/secrets.cfg` is used through `keyrings.cryptfile`.** Notostack chooses the backend itself and never uses a plaintext one. Its passphrase comes from an environment variable or a prompt, never from a file. (2026-12-03, v, w, y, z)
36. **No command prints a secret value. Errors carry only the exception type.** (2026-12-03, ab, ac)
37. **The secrets extra has exact pins for the whole tree. The core never imports `keyring` at import time.** Extras pins must be at least 14 days old unless a published security fix needs a newer release. (2026-12-03, o, x, ae)

### Measurement

38. **No saving on a whole bill has been measured, and no public claim says one exists.** The headline savings claim was removed. The one measured result, the idle handoff after a long break, is stated with its limits. (2026-12-08, em; 2026-12-24, hn; SOT section 1)
39. **`notostack report` prices decisions on a baseline tier only when `--baseline` is given. There is no default baseline.** Any figure that uses the baseline is labelled as an assumption. (2026-12-18, ex)

### Release and publishing

40. **v0.9.2 is a public beta. Not v1.0.0.** (2026-12-09, ep; 2026-12-15, es)
41. **Releases are annotated tags. v0.9.7 is the first that also gets a GitHub Release. There is no PyPI upload for now. The GitHub repository is the distribution.** (2026-12-15, es; 2026-12-18, ev; GitHub Release: 2026-12-23)
42. **v1.0.0 waits for real tests with recorded results and measured value. The criteria are in SOT section 13.5.** (2026-12-18, ev)
43. **A release follows a fixed path: a secret, identity and path scan before merge, a `--no-ff` merge to `main`, and a tag only after CI is green on `main`.** (2026-12-07, eb; used 2026-12-15, er)
44. **Fixes to a released version bump the patch. Roadmap items bump the minor.** (2026-12-06, cd)

### Working rules

45. **The owner approves each commit, push and release. The agent does not commit or push without an instruction.** Each item is committed only after the owner says so. (2026-12-02, locked "Git"; 2026-12-03, k)
46. **Nothing the owner has is deleted without asking. This covers branches, worktrees and backup folders.** (2026-12-18, ey)
47. **Automated tests run in throwaway homes only, with stdlib `unittest` and no extra test dependency.** No test touches the real `~/.claude` or `~/.notostack`. Manual runs against the owner's real setup happen only with the owner's explicit permission, after a backup. (2026-12-07, do; 2026-12-02, locked "Test tooling")
48. **Private project records stay out of the public repository. The public source of truth is tracked.** (2026-12-02, locked "Git"; 2026-12-03, closed "Project docs in the public repo")

## Considered and not done

### Rejected

| Item | Reason | Status | Ref |
|---|---|---|---|
| RTK for Bash output | Measured saving about 17 percent overall, near zero on large outputs. Diff and failing-test filters truncate. Its history store can keep command output. The full edition, its engine and its proxy are permanently out of scope. | Rejected for V1. Revisit needs a new owner decision. | 2026-12-03, bw, bs |
| code-review-graph | Measured token cost above a plain grep-and-read on both repositories it was tried on. Wrong test attributions. | Rejected for V1, confirmed by the owner 2026-12-06. Since 2026-12-23 an option per repository: Claude offers it in large ones. | 2026-12-03, cb, cl; 2026-12-23, hf |
| LLM call for routing | Adds cost to every task. Breaks deterministic routing. | Rejected. | locked |
| Node for the core | Python chosen. Node stays only for tools that need it. | Rejected. | locked |
| Blanket `--yes` for licence consent | Defeats per-tool consent. | Rejected. | locked |
| Recording declined consent | Would record something that never happened. | Rejected. | locked |
| Plugin route for the hook | Left leftover files and rewrote the user's settings. | Rejected. | 2026-12-03, av |
| Hook as a CLI subcommand | A usage error would exit 2, which blocks the tool call. | Rejected. | 2026-12-03, ax |
| Hook deny or warn mode, config switches | The hook must never block or prompt. Fewer states. | Rejected. | 2026-12-03, ay, bb |
| Retrying the same model after a failure | Bounded, deterministic walk up the tiers is the chosen path. | Rejected. | 2026-12-03, r |
| Failing hard on a corrupt ledger | Routing must not crash, and the copy keeps the evidence. | Rejected. | 2026-12-03, d |
| Forcing a model mismatch on Sonnet or Opus | Pays for the dearer model. Stub test covers it. | Rejected. | 2026-12-07, cx |
| Passing the whole user environment to the Claude child process | Leaks variables and can switch billing. | Rejected. | 2026-12-07, cv |
| Deleting stored secrets on uninstall by default | An API key cannot be restored. | Rejected. | 2026-12-07, dm |
| Storing the passphrase next to the secrets file | Defeats the encryption. | Rejected. | 2026-12-03, z |
| Own encrypted file format or hand-rolled crypto | Use a maintained backend instead. | Rejected. | 2026-12-03, m |
| Installing the enterprise LiteLLM package | Proprietary licence. | Rejected. | 2026-12-03, ag |
| Gateway port handling by a random port in a state file | Listening ports are visible to other local users. A race remains. | Rejected. | 2026-12-08, ee |
| Gateway challenge before sending the key | No endpoint proves knowledge of the key without receiving it. | Rejected. | 2026-12-08, ee |
| Gateway on a Unix socket | Stronger against other users, but it changes the documented address and every client. | Not chosen. | 2026-12-08, ee |
| Blanket `.pth` allowance | Untested on Windows. | Rejected. | 2026-12-03, as |
| Auto-running `install` from the installer scripts | Edits `~/.claude` from a shell script. | Still rejected. The scripts only offer it, and `install` asks for itself. | 2026-12-07, dn; 2026-12-24, hj |
| Shell profile edits | Out of scope for installers. | Rejected. | locked |
| Fast-forward release merge, or tag before CI is green on `main` | Loses the merge commit or tags untested code. | Rejected. | 2026-12-07, eb |
| Extracting shared validation helpers | Different exception classes and messages. | Not done. Revisit if a third copy appears. | O8 |
| Ranking by raw remaining count | Mixes units and limits. | Rejected. | 2026-12-03, b |
| Pytest in Phase 0 | Adds a dependency for no gain yet. | Rejected for now. | locked |
| `setup-uv` or `setup-python` CI actions | Extra third-party code. | Rejected. Fallback only. | locked |
| Package-manager or tarball uv bootstrap | Cannot pin, or needs many checksums. | Rejected. | locked |

### Deferred

| Item | Reason | Status | Ref |
|---|---|---|---|
| Codex CLI integration | Phase 1.x. Smallest free allowance. | Deferred, after V1. | locked; roadmap 1.x |
| CLI-Anything skill | Phase 1.x. | Deferred, after V1. | roadmap 1.x |
| Output-prose layer (Caveman, Ponytail) | Phase 1.x. | Built for v0.12.0, as the install items `ponytail` and `caveman`. | roadmap 1.x; 2026-12-25 |
| Sub-agents with their own context | Phase 1.x. CLI first in V1. | Deferred. | locked |
| Symlinked shared rules | Generated copies are simpler for V1. | Deferred, after V1. | 2026-12-03, bh |
| Codex or AGENTS.md shared-rules target | Only the Claude Code target was in V1. | Built after v0.9.7: `--agent codex` and `--agent hermes`. | 2026-12-03, bh; 2026-12-24, hh |
| Pointing Codex or Hermes at the gateway | Codex needs the Responses API, the gateway key changes at every start, and their config files cannot be restored byte for byte with the standard library. | Built for v0.11.0 without touching those files: a profile and a plugin of their own, and a key read at each start. | 2026-12-24, hi |
| More gateways (OmniRoute, FreeLLMAPI, Bifrost, claude-code-router) and more local servers | Phase 1.x. | Deferred. | roadmap 1.x |
| More code-navigation and memory tools (Graphify, Token Savior, Serena, claude-mem) | Phase 1.x. | Deferred. | roadmap 1.x |
| ccusage integration | Phase 1.x. | Built after v0.9.7 as an optional part, for Codex CLI and Hermes only. | roadmap 1.x; 2026-12-24, hl |
| XDG and per-OS directories for the home | Single `~/.notostack` for now. | Deferred. | locked |
| Hash-pinning `uv_build` for a uv other than 0.11.23 | With uv 0.11.23 nothing is fetched. With another uv the hash check is untested. | Deferred. | 2026-12-18, ev; SOT 13.3 |
| Hash-pinning the secrets extra beyond exact version | Only if uv allows it. | Deferred. | 2026-12-16, eu |
| Routing rule tuning | Thresholds are untuned defaults until measured. | Deferred. | 2026-12-03, az; SOT 13.3 |
| PyPI publication | GitHub is the distribution for now. Check the name first. | Deferred. | 2026-12-18, ev |
| GitHub Release for versions before v0.9.7 | They have tags only. | v0.9.7 has the first one, v0.10.0 the second, v0.10.1 the third, v0.11.0 the fourth, v0.11.1 the fifth, v0.12.0 the sixth, v0.13.0 the seventh, v0.13.1 the eighth. | 2026-12-07, eb; 2026-12-23 |

### Open

| Item | What is open | Owner or trigger | Ref |
|---|---|---|---|
| Value measurement | No saving on a whole bill is measured; only the idle handoff after a long break is (2026-12-24). This is the largest open question. | Owner, before v1.0.0 | SOT 13.4 item 2, 13.5 |
| v1.0.0 tag | Waits for [hardening](HARDENING.md) and the other criteria in SOT 13.5. | Owner | 2026-12-18, ev |
| Hermes alone on free models | It did not finish the test app without a mistake in 8 runs; the best had 63 of 64 checks: [COOPERATION_TEST.md](COOPERATION_TEST.md). | None set | 2026-12-25 |
| Claude Code and Hermes together on macOS or Windows | Run on one Linux computer only. The gateway does not run on Windows. | None set | SOT 5.4e |
| A real model behind the gateway on macOS | LiteLLM 1.110.1 ran for real on macOS arm64 on 2026-12-18, with a stub model server only. | None set | SOT 13.5 |
| Claude Code on macOS or Windows | The hook and adapter were proven on Linux only. | Before v1.0.0, or state it in README | SOT 13.5 item 5 |
| Native keychains on macOS and Windows | Tested with a fake backend only. | Before v1.0.0 | SOT 13.2 |
| O7: name risk | The npm package `notistack` is one letter away. Settle keep or rename before any announcement or PyPI upload. | Owner | 2026-12-03, locked |
| O9: context-mode licence | ELv2 review needed before context-mode joins any phase. The next candidate against long-session cost, after the handoff has been compared on new logs. | Owner | roadmap |
| O12: Windows gateway | Revisit only if a Windows lock can be built and tested on CI. | Owner | 2026-12-03, as |
| Repository settings check | Part of the checks before v1.0.0. | Owner, around 0.9.9 | 2026-12-18, ev |
| Held lock file deletion on Windows | No test. Documented. | Revisit if a bug is reported | O5 |
