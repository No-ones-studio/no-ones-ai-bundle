# No One's AI bundle: Source of Truth

Snapshot: 2026-12-25, v0.12.0, released: tag `v0.12.0` on `main` (one `notostack install` sets up Hermes completely, `notostack work`, free models found and tested by notostack, every workflow setting is the user's choice; what was and was not tested: 5.4e); after v0.11.1 (03bad07, tag `v0.11.1`, a task handed to Hermes 1.x stays inside its copy), after v0.11.0 (7e994c8) (Claude Code and Hermes hand each other tasks, Codex CLI and Hermes on the gateway, rotating free models, guided free keys, desktop handoff fix); after v0.10.1 (101f8c2, tag `v0.10.1`, security fix: the hook never runs code from the project), after v0.10.0 (2202fc4, tag `v0.10.0`: idle handoff in the default setup, Codex CLI and Hermes, one-command setup, optional ccusage), after v0.9.7 (4b59f52, tag `v0.9.7`, first GitHub Release (the hook keeps the models of `general-purpose` and custom subagents, a guard against prompts that do not fit a local model, free-tier allow list)), after v0.9.6 (54db3c2, tag `v0.9.6`, docs patch: install guide, `docs/PROJECT_RECORD.md`, installer message), after v0.9.5 (1e4ea0c, tag `v0.9.5`: no Claude Code version pin, `doctor` checks, `install --only`, the hook decision log and `notostack report`), after v0.9.4 (826e90c, tag `v0.9.4`, the repository move to No-ones-studio) and v0.9.3 (0fc927f, tag `v0.9.3`), a patch on the v0.9.2 public beta (bf4c532, tag `v0.9.2`; DECISIONS ep, er, es, et). Chapter closed: see section 13. v0.9.1 passed a retest on one real Linux machine (DECISIONS en). No v1.0.0 until the owner decides; no saving on a whole bill has been measured (one part has: the idle handoff, 5.4c). Test count: 1064 on Linux, 9 of them skipped (v0.12.0). Built from ROADMAP, DECISIONS, ARCHITECTURE, CHANGELOG, CONTRIBUTING and the 2026-12-03 audit.

## 0. How to use this file

- This file is the first thing an agent reads. If it conflicts with another doc, this file wins until the doc is fixed. Section 9 lists known conflicts.
- Change a decision here and in DECISIONS.md in the same commit, with a date.
- No agent commits or pushes without an explicit instruction. No build step runs without the owner's go-ahead.
- This file contains no local paths, so it is safe to commit. ROADMAP.md and DECISIONS.md stay gitignored because they contain local paths.

## 1. Identity

| Item | Value |
|---|---|
| Project | No One's AI bundle |
| Package and CLI | `notostack` (renamed from `tstack` on 2026-12-03) |
| Home dir | `$NOTOSTACK_HOME`, default `~/.notostack` |
| Owner / brand | No One's Studio |
| License | MIT, holder "No One's Studio", 2026 |
| Repo | `No-ones-studio/no-ones-ai-bundle` (transferred from `Amir0234-afk/no-ones-ai-bundle` on 2026-12-18; old links redirect), public since 2026-12-03. Private vulnerability reporting is on. |
| Branch | `main` |
| Runtime | Python 3.10+, managed with uv |
| Platforms | Native Windows, Linux, macOS |

Goal: one cross-platform installer aimed at lower AI coding token use across Claude Code, Claude chat (guidance only), Codex and other agents, and free or local model APIs, routing each task to the cheapest model that can handle it and changing only what a manifest declares.

Proven today: a deterministic model router with a local quota ledger, a hook that sets the model tier of subagent calls, a loopback gateway for local and free models (Linux and macOS), and Claude tier calls that log the model that actually ran and its list-price cost. Savings depend on how much of your work goes through `notostack run` and subagents; your main Claude Code session is not routed. **No end-to-end saving has been measured.** The idle handoff has one measured result (5.4c).

## 2. Principles

1. Each Phase 1 item is one feature and one minor version (v0.2.0, v0.3.0, ...). v1.0.0 marks Phase 1 "Done when". Owner decision 2026-12-03.
2. Install and configure third-party tools. Never vendor or modify their code.
3. Deterministic routing in code. No LLM call decides routing.
4. Every change to the user's machine is in the manifest and reversible.
5. Pin every version. Upgrades are explicit.
6. Core logic: no new dependencies, no network. Provider adapters are the edge, not core: stdlib only, localhost URLs only, environment proxies ignored, redirects not followed (owner decision 2026-12-03).
7. Everything works on Windows, macOS and Linux. Named exception (owner, 2026-12-03): the LiteLLM gateway is not supported on Windows (O12, DECISIONS as).
8. Subscription OAuth is never proxied or routed through a gateway (Anthropic terms).

## 3. Status

| Phase | State |
|---|---|
| Phase 0: Foundation | Released as v0.1.0. Green on CI across Linux, Windows, macOS. |
| Phase 1 step 1: router, ledger, `route` and `ledger` CLI | Released as v0.1.0. |
| Phase 1 item 1: automatic ledger recording (`run`, `runner`, `adapters`) | v0.2.0, committed on `phase1` (b0b2490). Verified on Linux. Wheel checked 2026-12-03: `providers.json`, `models.json`, `rules.json`, `tools.json` present. Windows and macOS: unit tests green on CI (see the v0.6.1 row). |
| Phase 1 item 2: keyring secrets (`secretstore`, `secret` CLI, `notostack[secrets]` extra) | v0.3.0, committed on `phase1` (aa170a6), CI changes in f57ea82. Verified on Linux with a fake backend and with the real `keyrings.cryptfile` (Python 3.14). The real encrypted-file test also ran on Ubuntu CI (Python 3.12). Native keychains on Windows, macOS and Linux not exercised. |
| Phase 1 item 3: LiteLLM gateway (`gateway`, `gateway` CLI, hash locks) | v0.4.0, committed on `phase1` (ec5d10e). Wheel checked 2026-12-03: both locks present. Verified on Linux x86_64 on 2026-12-03. A real install into a home path with a space, `gateway start --profile laptop`, then `run` through the gateway to Ollama `qwen2.5:0.5b`: answered, ledger recorded, actual model from the header. Then `stop` (no strays) and `uninstall` (dir and manifest entry gone). macOS arm64 lock resolved and scanned but LiteLLM never ran there; the macOS CI lifecycle test uses a fake proxy. Not supported on Windows, a named exception to principle 7 (O12). |
| Phase 1 item 4: hooks and CLAUDE.md fallback (`hook_handler`, `claude_hooks`, `subagents` table) | v0.5.0, committed on `phase1` (93a23af), CI commit f35a006. O10 verified 2026-12-03 on Claude Code 2.1.335; baseline moved to 2.1.337 on 2026-12-07 (DECISIONS ck). The install and uninstall round trip was verified in a throwaway home: byte-identical, and correct after a real Claude Code rewrite. Proven live once on 2.1.335 (DECISIONS be) and re-run once on 2.1.337, where the model was lowered but the hook firing was not shown directly (ck). Library functions only; CLI in item 10. |
| Phase 1 item 5: shared rules file (`shared_rules`, `data/shared_rules.md`) | v0.6.0, committed on `phase1` (b002658). Wheel checked 2026-12-03, including a render from an installed wheel. One target (Claude Code `CLAUDE.md` block). Renders the same text as v0.5.0 (compared byte for byte); v0.9.5 changes the text to name only tiers with a model in the catalog. Verified on Linux with tests: idempotent, byte-identical round trip. |
| v0.6.1 fix release (not a roadmap item) | Fixes for CI failures on `origin/phase1` (DECISIONS cc to cj), committed as 391c291 and 898b2ed. **CI green, 14 of 14 jobs, on 898b2ed:** https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/47693930427. It took 2 of the 3 allowed fix-and-push cycles. The first run, on 3b427b2 (run 47111909049), had 4 of 14 green. Verified on CI: unit tests (363) on Ubuntu, macOS and Windows with Python 3.10, 3.12 and 3.14; the built wheel and its data files; the install, reinstall and uninstall round trip with `install.sh` (Ubuntu, macOS) and `install.ps1` (Windows PowerShell 5.1 and pwsh); the real cryptfile test (Ubuntu, 3.12). Not verified: native keychains, LiteLLM running for real on macOS, the llama-swap (`pc`) profile, Claude Code on Windows and macOS. |
| Release | 2026-12-03. Repo public. `v0.1.0` is an annotated tag on merge commit 92dc02d. CI on `main` at 92dc02d: 14 of 14 jobs green (test on 3 OS x Python 3.10, 3.12, 3.14; wheel; install on ubuntu, macos, Windows PowerShell 5.1 and pwsh), run https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/46999590875. The tag run is https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/46999776025 (green). Not published to PyPI. |
| Phase 1 item 8: Claude tier routing (`claude_adapter`, ledger `cost_usd` and `last_model`) | v0.7.0, committed on `phase1` (7eb1ed4, with a test-stub fix in 074993d) and pushed. **CI green, 14 of 14 jobs:** https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/47704140054 (1 of 3 fix cycles). Pinned to Claude Code 2.1.337 (DECISIONS ck, cq to da). Verified on Linux with 3 real calls (DECISIONS cy): the real adapter ran `haiku` (`claude-haiku-5-5`, 0.00049 USD list-price estimate) and the ledger recorded the model and cost; a stream-json call showed the hook firing on 2.1.337; a task routed to `qwen2.5:0.5b` through the real gateway answered and was recorded. A model mismatch and a real `is_error` result were proven with the stub only. Schema v2 and the answered-failure counting (DECISIONS db, dc) were added after the live proofs and are tested with stubs. macOS and Windows: stub `claude` tests only, green on CI. |
| Phase 1 item 9: chat pack (`chat/README.md`, `chat/project-instructions.md`) | v0.8.0, committed on `phase1` (6353cbf) and pushed. **CI green, 14 of 14 jobs:** https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/47705018076. Advice for claude.ai, advisory only, no product code (DECISIONS df to dh). States plainly that chat cannot read `CLAUDE.md` or run local tools, hooks or `notostack`. The model-choice table is checked against the router by a test, so it cannot drift from `rules.json`. The files are not package data and are not in the wheel. |
| Phase 1 item 10: wire `install` and `uninstall` (`setup_cli`, installer scripts) | v0.9.0, committed on `phase1` (cb22944, with a Windows test fix in 4ed77f3) and pushed. **CI green, 14 of 14 jobs:** https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/47797960778 (1 of 3 fix cycles; the first run, 47797078228, failed on four Windows tests that did not pin `GATEWAY_SUPPORTED`, DECISIONS dw). Design DECISIONS di to dq, owner answers dr, observation of Claude Code's rewrite ds, layout limit dt, build du. `install` shows a diff per item and asks one at a time (`--yes` applies, never accepts a license; no terminal and no `--yes` exits 1); it edits only `~/.claude/settings.json` (one hook group), `~/.claude/CLAUDE.md` (one block) and, with `--accept-license litellm`, `<home>/gateway`. `install` is idempotent on the files: an identical group or block already present is adopted into the manifest, not added twice (DECISIONS dv). `uninstall` reverses the manifest, keeps secrets unless `--purge-secrets`, asks once. Installer scripts: `--secrets`/`-Secrets`, next-step line, `notostack uninstall --yes` before `uv tool uninstall`. Round trips tested byte for byte in throwaway homes only, including a `settings.json` rewritten the way real Claude Code 2.1.337 does it (observed in a throwaway HOME: 2-space indent, non-ASCII kept, final newline added, keys reordered). Never run against the real `~/.claude`, `~/.notostack` or the real tool install. `install.ps1 -Secrets` and shellcheck were not run locally (CI runs them). |
| Phase 1 close (Step 5) | Self-audit in section 10; the "Done when" run repeated on the final tree (DECISIONS dy); README Known limits consolidated; test count and status updated. Closed by v0.9.2 (next row). |
| Release v0.9.7 (patch) | 2026-12-23. Commit f246f24 on `phase1` (CI: 10 of 10 Linux and Windows jobs green, macOS without a runner: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51316146351), merged to `main` with `--no-ff` as 4b59f52a1218aae1fa5b30cec327738e5268dad3 (CI: 10 of 10 Linux and Windows jobs green, macOS install and Python 3.10 green, macOS Python 3.12 and 3.14 without a runner: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51320673003); annotated tag `v0.9.7`; first GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.9.7. The owner released without full macOS CI, because only documents and one workflow file had changed since efb96f6, whose code passed on macOS with Python 3.10 and 3.12. |
| Release v0.12.0 (minor) | 2026-12-25. `phase1` merged to `main` with `--no-ff`; annotated tag `v0.12.0`; GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.12.0. A review of everything since v0.11.1 came before it and fixed 12 faults, each with a test. |
| Release v0.11.1 (patch) | 2026-12-25. A task handed to Hermes 1.x stays inside its copy. Merge commit 03bad07 on `main`; annotated tag `v0.11.1`; GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.11.1. |
| Release v0.11.0 (minor) | 2026-12-25. `phase1` (eb4ee2d) merged to `main` with `--no-ff` as 7e994c8 (CI: 14 of 14 jobs green: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51702716810); annotated tag `v0.11.0`; GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.11.0. |
| Release v0.10.1 (patch) | 2026-12-24. Security fix only: the hook runs with `-I`. Commits 65c783b and 101f8c297b9572ea88b0229ebf2d25bc4e13e11c directly on `main`, without a merge from `phase1`, which held unreleased features (CI: 14 of 14 jobs green, two macOS jobs after reruns: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51547843174); annotated tag `v0.10.1`; GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.10.1. |
| Release v0.10.0 (minor) | 2026-12-24. Commit c293532 on `phase1`, merged to `main` with `--no-ff` as 2202fc4ff970563de3dd6818ea87bcf1d4b3cfc8 (CI: 10 of 10 Linux and Windows jobs green, the four macOS jobs were still waiting for a runner at the release: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/51502853847); annotated tag `v0.10.0`; GitHub Release: https://github.com/No-ones-studio/no-ones-ai-bundle/releases/tag/v0.10.0. |
| Release v0.9.6 (patch) | 2026-12-18. Commit 5e24bf3 on `phase1` (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50207004856), merged to `main` with `--no-ff` as 54db3c25b298947188b815aaf33dcb455a51e8a6 (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50276841114); annotated tag `v0.9.6`; no GitHub Release. Documents and one installer message only. |
| v0.9.5 | 2026-12-18. Behaviour checks instead of a Claude Code version pin, `doctor` checks for Claude Code, the hook and the gateway, `install --only`, tier-aware CLAUDE.md block, license text in the dry run, the hook decision log and `notostack report` with an explicit `--baseline` only (DECISIONS ex), owner-only hook log and `<home>`, and `uninstall` naming the files it keeps (DECISIONS ez). Commit d1d3d17 on `phase1` (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50204102330), merged to `main` with `--no-ff` as 1e4ea0c2f2d007f8530a698a4c2245298579a393 (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50204670440); annotated tag `v0.9.5`; no GitHub Release. |
| Release v0.9.4 (patch) | 2026-12-18. Commit 51056e6 on `phase1` (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50171707031), merged to `main` with `--no-ff` as 826e90c8e597421ef8e3d693f8e15d227cf6d4a0 (CI green 14 of 14: https://github.com/No-ones-studio/no-ones-ai-bundle/actions/runs/50176583163); annotated tag `v0.9.4`; no GitHub Release. Repository move only. |
| Release v0.9.3 (patch) | 2026-12-16. Fix commit d0ca22b on `phase1` (CI green 14 of 14: https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49625759354), merged to `main` with `--no-ff` as 0fc927f6366cfccd4dcb22b86d0ae4585759c648 (CI green 14 of 14: https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49634688217); annotated tag `v0.9.3`; no GitHub Release. macOS jobs that never got a runner were rerun. |
| Release v0.9.2 (public beta) | 2026-12-15. `phase1` merged to `main` with `--no-ff` merge commit bf4c53298fda7a80882ec90862c9aaf2aede1e09; annotated tag `v0.9.2` on it; no GitHub Release. **CI on `main` green, 14 of 14 jobs:** https://github.com/Amir0234-afk/no-ones-ai-bundle/actions/runs/49611047933 (three macOS jobs never got a runner and were rerun). Earlier versions (0.2.0 to 0.9.1) stay untagged internal milestones. No v1.0.0. |
| Phase 1 remaining | Nothing on the roadmap. The owner decides the v1.0.0 tag. RTK (DECISIONS bw) and code-review-graph (DECISIONS cb, confirmed by the owner 2026-12-06) were evaluated and rejected for V1. Neither produced a version. |
| Phase 1 "Done when" | **Repeated on the final tree (4ed77f3), Linux, 2026-12-07 (DECISIONS dy):** `notostack install --yes --accept-license litellm` into a throwaway home, `gateway start`, `run --task-type trivial` answered by `qwen-gw` (`ollama_chat/qwen2.5:0.5b`, 38 tokens), `run --task-type edit --size 40000` ran as `claude-haiku-5-5` (6 tokens, 0.00049 USD list-price estimate), both in the ledger, `gateway stop` left nothing running, `uninstall --yes` left the throwaway `.claude` byte-identical. First proven earlier (DECISIONS cy): a task routed to the local model returned a result and the ledger recorded it, and a Claude tier call logged the model that actually ran. Not yet proven on macOS or Windows (the gateway is unsupported on Windows). v1.0.0 waits for the owner (criteria in section 13.5). |
| Phase 2 | Does not exist. "Phase 1.x: Expansion" is post-V1. |

The current test count is in the snapshot line at the top. At v0.9.0: 459 locally on Linux (2026-12-07, `OK (skipped=6)`). CI at 4ed77f3 (run 47797960778): 459 tests on every job. Skips from the CI logs, identical across Python 3.10, 3.12 and 3.14: Ubuntu 5, macOS 6, Windows 30. A local Linux run without shellcheck skips 5, because the real `keyrings.cryptfile` test needs the `secrets` extra (it ran and passed in CI on Ubuntu, Python 3.12). The composition of each CI skip count was not itemised. The lock and concurrency tests run on all three OSes.

## 4. Stack and pins

| Area | Choice | Reason |
|---|---|---|
| Core and CLI | Python 3.10+, stdlib `unittest` | One runtime for LiteLLM and our tools. No test dependency. |
| Installers | `install.sh` (POSIX sh), `install.ps1` (PowerShell 5.1 and 7). Each bootstraps uv, then calls the core. | Native shells, no Node. |
| uv | `0.11.23`, versioned Astral installer, SHA-256 verified, shell profiles never edited. Existing uv is reused, never upgraded. | Pinned, one path on all OSes. Hashes in DECISIONS.md. |
| Build backend | `uv_build==0.11.23` | Pin-everything rule. |
| CI | `.github/workflows/ci.yml`: `test` (3 OS x Python 3.10, 3.12, 3.14), `wheel`, `install` (real round trip). Only third-party action is `actions/checkout`, pinned by SHA. | Proves the three-OS round trip and the 3.10 floor. |
| Gateway (V1) | LiteLLM 1.110.1 (MIT) `[proxy]`, own venv at `<home>/gateway/venv` (Python 3.12), installed `--no-deps --require-hashes` from shipped locks (Linux x86_64, macOS arm64; 118 packages). Without `litellm-enterprise` and without the `litellm-gateway` binary. `semver` 3.1.3 security exception. DECISIONS af to as. | Mature, OpenAI-compatible. Others after V1. |
| Local inference (V1) | Ollama (laptop, 11434), llama-swap (PC) | Both machines in use. |
| Secrets | `keyring==25.7.0` (MIT), fallback `keyrings.cryptfile==1.3.9` (MIT) at `<home>/secrets.cfg`. Optional extra `notostack[secrets]`, 19 exact pins. Verified 2026-12-03 (DECISIONS v to x). Extras pins use releases at least 14 days old unless a published security fix requires newer (DECISIONS ae). | Native keychain where it exists. Never a plaintext backend. |
| Claude tier routing | `claude -p --model <tier> --output-format json` with `--restricted --tools ""`, prompt on stdin, a scrubbed environment; behaviour checked, no version pin (DECISIONS ck, cq to da, en, ev). It was sequenced after the graph layer; the graph was rejected for V1 and item 8 goes ahead without it (O13 closed, DECISIONS cm). | Per-call subagent model selection is unreliable. Log actual model and `total_cost_usd`, warn on a model mismatch; name a flag an update removed. |
| Enforcement | One `PreToolUse` hook group in user-scope `~/.claude/settings.json`, managed by exact match (manifest `hooks`), plus a CLAUDE.md marked block generated from `rules.json` (DECISIONS au to bf). | Hooks are stronger. CLAUDE.md covers sessions where hooks are off. The plugin route was rejected (leftovers, no byte-identical round trip). |
| Shared rules | One template `data/shared_rules.md` filled from `rules.json` by `shared_rules.render`, copied as a marked block into each target. One target in V1: the Claude Code `CLAUDE.md` block; since then also Codex `AGENTS.md` and Hermes `SOUL.md`, from their own template `data/agent_rules.md` without tiers (DECISIONS hh). Symlinks after V1. DECISIONS bg to bk. | Simpler first. One generator, so the advice cannot drift. |
| Delegation | CLI first. Sub-agents with own context after V1 (Phase 1.x). | Simplest working path first. |

## 5. Behavior spec: routing, ledger, CLI

### 5.1 Commands

| Command | Behavior |
|---|---|
| `notostack route --task-type T --size N [--json]` | Deterministic router. Never routes below the matching rule's minimum tier. Walks tiers upward from the minimum. Read-only. |
| `notostack ledger show [--json]` | Prints the ledger. Read-only. |
| `notostack ledger record --model ID [--requests N] [--tokens N] [--header "Name: value"]` | Manual ledger write. |
| `notostack secret set NAME`, `secret delete NAME`, `secret list [--json]` | Secrets in the OS keychain or the encrypted file. Values never printed. Needs `notostack[secrets]` for set and delete. Exit 1 on backend, passphrase or missing-extra errors, 2 on a bad name or empty value. |
| `notostack gateway start [--profile laptop\|pc]`, `gateway stop`, `gateway status [--json]` | LiteLLM proxy on `127.0.0.1:4000`. `start` refuses a port in use, binds it itself, writes a new master key and waits for health. The key is sent only after connecting and checking the proxy's pid and start time. `stop` ends the whole process group. `status` exits 0 only when running and healthy. Errors exit 1. POSIX only. |
| `notostack keys [--list] [--test] [--profile laptop\|pc] [--local-port PORT]` | Guided setup for free API keys: stores the key, adds the model to `<home>/models.json`, offers to list the project and to test. |
| `notostack delegate --to claude-code\|hermes [--write] [--shell] [--model M] [--timeout S] [--json] TASK` | Runs the other agent on a throwaway copy of the repository. Changes come back as a patch, never applied. Exit 1 on failure, 2 on usage or when nested. |
| `notostack work [--check CMD] [--first AGENT] [--model M] [--json] TASK` | Runs Hermes and Claude Code in turn in the project until the check succeeds (owner, 2026-12-25: one failing model must not stop the work, a model chooses who does it, a stronger one goes on after a weaker one). |
| `notostack run --task-type T [--size N] [--json] PROMPT` | Routes, calls the model through its provider adapter, records the call in the ledger (through `ledger.record`, the only write path), escalates one tier on failure, at most 3 tiers; tries the other free models first (5.2). `-` reads the prompt from stdin. Prints the model that actually ran and, for a Claude tier, `total_cost_usd` as a list-price estimate. |
| `doctor`, `consent`, `version` | Phase 0. |
| `notostack install [--dry-run] [--yes] [--agent AGENT]... [--only ITEM]... [--accept-license TOOL]...` | In a terminal: a menu of agents, a menu of items, one plan with a diff per item, one question, then each license (DECISIONS hj). Ends with the doctor checks when something was applied. `--agent` limits it to `claude-code`, `codex` or `hermes` (default: ask among those found; with `--yes` Claude Code if found, otherwise all found); `--only` limits it to `hook`, `rules`, `gateway`, `handoff`, `ccusage`, `agent-models`, `cooperate`, `ponytail`, `caveman` or `handoff-skill` (the last five are never part of a plain `--yes`; the menu preselects them where they can work). Hook group in `settings.json`, `routing` block in each agent's instructions file (hook and handoff are Claude Code only), gateway only with `--accept-license litellm` (not on Windows), idle handoff preselected in the menu, installed after its license question or with `--accept-license auto-handoff` (5.4c), ccusage only with `--accept-license ccusage` (hl). Exit 0 done, up to date or dry run; 1 refused, failed or all declined; 2 unknown tool. |
| `notostack uninstall [--dry-run] [--yes] [--purge-secrets]` | Reverse of the manifest: gateway, handoff, block, hook, then secrets only with `--purge-secrets`; deletes an empty manifest and `<home>`; asks once. `--dry-run` shows the diffs. A recorded item that is gone is a warning. |
| `notostack report [--days N] [--baseline TIER] [--json]` | Read-only. Claude Code usage from its transcripts, hook decisions matched to their subagents, and the ledger, at list price. Exit 0; 1 on a broken catalog or a newer ledger. |

### 5.2 Tier ladder

local, then free API, then Haiku, then Sonnet, then Opus. Tier order and `next_tier` exist in the router. `route` takes an optional `min_tier` floor. `run` escalates after a failed attempt by setting the floor to `next_tier` of the failed tier, at most 3 tiers in total. In tier `free` the floor stays until each fitting model was tried once in this run, except when nothing answered (gateway down). A free model that is down (`AdapterError.is_model_down`: timeout, or HTTP error other than 400, 413, 422) gets `blocked_until` = now + 1800 s (`FREE_REST_SECONDS`), unless `retry-after` set a later time than now.

### 5.3 Ranking within a tier

1. Exhausted models are excluded.
2. A model with no limits and no header data ranks first.
3. Then models with a computable remaining fraction, by fraction.
4. Then header-reported tokens (raw).
5. Then header-reported requests (raw).

Ties follow catalog order; in tier `free` the least recently used model (`updated_at`) goes first, then catalog order. Same input always gives the same output. Reason for fractions: they compare models with different limits. Rejected: ranking by raw remaining count.

### 5.4 Ledger

- File: `<home>/ledger.json`, `schema_version: 2`. Per model: `requests`, `tokens`, `window_start`, `remaining_requests`, `remaining_tokens`, `reset_requests_at`, `reset_tokens_at`, `observed_at`, `blocked_until`, `updated_at`, `cost_usd` (list-price estimate, summed in the same window as requests) and `last_model` (the model that actually ran on the latest call). Version 1 is read and migrated in memory and saved as 2 on the next write. A newer version raises `LedgerTooNew`: exit 1, "upgrade notostack", never quarantined, never written (DECISIONS db).
- Windowed counters. The window length comes from the catalog.
- Headers parsed: `x-ratelimit-*` and `retry-after`. Header-reported remaining and reset values replace all earlier header-reported values for that model, with one `observed_at`. `retry-after` only sets `blocked_until`. `retry_after_at` is absolute only when `retry-after` is an HTTP date.
- `record` rejects an unknown model id (`UnknownModel`, exit 2) before touching disk. No ledger write and no lock file.
- Writes: `atomic_write_text` under a cross-process lock on `ledger.json.lock`. The clock is read under that lock. `run` never drops an answer because of the ledger: if recording fails it warns. Budgets are checked before a call and counted after it, so parallel calls can overshoot (known limit, DECISIONS fe). The lock file stays after use. Do not delete it while a record is running: on POSIX that breaks mutual exclusion.
- `os.replace` retry: `PermissionError` only, 1 attempt plus 5 retries, 20 ms sleep. Lock poll 20 ms, timeout 10 s, then `LockTimeout`.
- Corrupt ledger: `ledger record` copies it to `ledger.json.bad-<timestamp>` (with `-N` suffix on collision) and starts fresh. `route` and `ledger show` warn, use an empty in-memory ledger and never modify disk.

### 5.4a Runs and adapters

- An adapter is a callable `(model_id, prompt) -> Completion(text, model, tokens, headers, cost_usd)`. Failure raises `AdapterError`. Its `headers` are set when the provider answered and are `None` when nothing answered.
- `providers.json` maps provider name to an OpenAI-compatible base URL, or to `{base_url, api_key_file}` (path relative to `<home>`, read on each call, sent as a Bearer token). Shipped: `ollama` at `http://127.0.0.1:11434/v1`, `litellm` at `http://127.0.0.1:4000/v1` with `gateway/master.key`. `<home>/providers.json` replaces it whole. Non-loopback URLs are rejected (exit 1).
- The model's `provider` picks the adapter. A provider without an adapter is a failed attempt. The provider `anthropic` is the Claude tier adapter (`claude_adapter.claude_cli`, registered by `build_adapters`, not in `providers.json`). It runs `claude -p --model <id> --output-format json --no-session-persistence --restricted --tools "" --strict-mcp-config --disable-slash-commands` with the prompt on stdin, in `<home>/claude`, with only `PATH`, `HOME`, `TMPDIR` and `LANG=C.UTF-8` (plus a few names on Windows). notostack makes no network call there; `claude` uses the user's own login. No Claude Code version is pinned (DECISIONS ev): when claude rejects one of the flags (`unknown option`), the attempt fails with a message naming the flag, and `doctor` checks `claude --help` for all of them (`REQUIRED_FLAGS`). It warns when a model other than the requested one ran. A failed attempt (non-zero exit, timeout, non-JSON or non-object output, `is_error` true, a missing `result`, or a missing or empty `modelUsage`) escalates. If it still carried usage data (a non-empty `modelUsage`), it is counted like any answered call: `AdapterError.completion` holds the tokens, cost and model and the runner records them (DECISIONS dc). With no usable usage, nothing is recorded. `Completion.model` is the `modelUsage` keys, `tokens` is their input plus output tokens (not cache), and `cost_usd` is `total_cost_usd`, a list-price estimate and not billing.
- A successful call records 1 request, the reported `usage.total_tokens` (0 if missing) and the response headers. A failed call that got a response records 1 request, 0 tokens and its headers, so `retry-after` blocks the model. A failed call without a response records nothing, except a timeout of a free model: 0 requests and its `blocked_until`.
- Without `--size`, size is estimated at 4 characters per token.
- Timeout per model: `timeout_seconds`, default 120 for tier `local`, 300 for the others. A timeout is a failed attempt without a response; only for a free model is it recorded (5.2).
- Context guard, tier `local` with `context_tokens` only. Before the call: `route(prompt_tokens=...)` skips a model whose window is smaller than `estimate_prompt_tokens(prompt)` or the size. After the call: reported tokens over the window, or `finish_reason` `length` (any tier behind an OpenAI-compatible endpoint), is a failed attempt whose usage is recorded. Provider `ollama` (by name, `ollama.checked`): the real window comes from `/api/show` (`num_ctx`, at most the trained length), or after the call from `/api/ps` when the model sets none; cached per process. A `context_tokens` above it, or a window that cannot be confirmed, is a failed attempt. Behind the gateway and for other local servers `context_tokens` is trusted. The `route` command has no prompt, so it can name a local model that `run` then skips.
- `Completion.model` is the `x-litellm-model-name` response header when present, else the body's `model`, else the requested id.

### 5.4b Subagent hook and the shared rules block

- `agents.py` holds the table of agents: directory, instructions file, label. An agent is found when its directory exists; notostack never creates one. Hermes's `SOUL.md` is refused when missing or empty; a file shared by two agents is refused.
- The CLAUDE.md block `routing` is the shared rules file. `shared_rules.install` writes it, `shared_rules.render` generates it (template `shared_rules.md` plus `rules.json`), and the manifest `blocks` list tracks it. `claude_hooks` handles only `settings.json`.

- Installed by `claude_hooks.install(home)`: one group `{"matcher": "Agent|Task", "hooks": [{"type": "command", "command": <python>, "args": ["-I", "-m", "notostack.hook_handler", "--home", <home>], "timeout": 10}]}` in `~/.claude/settings.json` under `hooks.PreToolUse`, and a block `routing` (HTML comment markers) in `~/.claude/CLAUDE.md`.
- The manifest records each group exactly, with `created` (`file`, `hooks_key`, `event` or `none`). Uninstall removes equal groups and deletes the array, key or file only if notostack created it and it is empty. Reinstall replaces the recorded group.
- Rewrite rule (owner): the routed tier is `route(task type, 0, Claude models, rules, ledger, min_tier=haiku)`, so the smallest size band applies and prompt length is not a signal (DECISIONS fb). With no model, it is set. Above the routed tier, it is lowered. Lower, equal or outside the ladder, it is left alone. The output is `updatedInput` plus `additionalContext`, with no `permissionDecision`.
- Only types named in the `subagents` table are routed (shipped: `Explore`, `Plan`, `claude-code-guide`, `statusline-setup`). `general-purpose`, custom agents and any other type keep their model, so an agent definition's `model` is never overridden. `fork` is never routed, even when named. A missing `subagent_type` means `general-purpose`. A `"*"` entry is accepted and ignored. An unrouted call is logged with a null `task_type` and `routed_tier`. The size (characters / 4) is logged only. DECISIONS fb.
- Fails open: exit 0 with no output on any error of its own. No deny or warn mode, no switches.

### 5.4d Other agents on the gateway, and cooperation (2026-12-24, v0.11.0)

- `agent_models.py` writes files only notostack owns (a Codex profile, a Hermes provider plugin). The user's TOML and YAML are never opened by notostack; a Hermes without a provider gets `notostack` as its default through `hermes config`, and `uninstall` restores it (owner, 2026-12-25). No key is in them: both run `gateway_key.py` at each start (Hermes newer than 0.19: for each session, in its directory).
- Two gateway keys: `master.key` opens every model, `local.key` only the local ones. An agent gets the master key only in a project listed in `free_tier.json`. `Guard` in `gateway_launcher.py` enforces it.
- Rotation (owner, 2026-12-24: keep models that fail, and try them again): `notostack-free` is the gateway's own model id. There a failed free model rests 5 min to 6 h; `run` rotates by the ledger (5.2).
- `notostack-auto` (v0.12.0): free models where the project is listed, then local; elsewhere local only. `notostack-helper` (v0.12.0; owner, 2026-12-25: Hermes must hand work to smaller models by itself, because some users have no Claude): local first, for Hermes's own subagents. `gateway_resume.py` (v0.12.0) starts the gateway at the end of an install and when an agent needs it, unless the user stopped it. The setting `local-check` (v0.12.0; owner, 2026-12-25: no local model on the GPU during a game): a command decides per request whether local models may be used; a check that fails to run counts as no.
- `skills.py` (v0.12.0; owner asked for these tools on Hermes, 2026-12-25): Ponytail, Caveman and the handoff skill for Claude Code and Hermes, each pinned to a commit, with its own license question.
- `delegate.py`: the other agent works in a detached worktree; the result is a report and, with `--write`, a patch that is never applied. No nesting (`NOTOSTACK_DELEGATED`). Claude Code runs under the user's own login, never through the gateway. Hermes newer than 0.19 runs in a temporary home of its own, never on the user's background process, and is refused without the gateway.
- `work.py` (v0.12.0): the agents work in the project itself, one after another. A small Claude model proposes who does the next turn; fixed rules bound its choice (never the one that just failed). A lock per project (`<home>/work/`) keeps a second run out, also one that an agent starts.
- Run with the real programs on Linux only: with a stand-in model server, with real models on one-line bugs (README, status), and in the test of 5.4e.

### 5.4e What was tested for v0.12.0 (2026-12-25)

Numbers and failures: `docs/COOPERATION_TEST.md`. One Linux computer, single runs of one task; they show what worked once.

- Passed: Claude Code alone, and Claude Code and Hermes together, each 64 of 64 hidden checks.
- Passed: `notostack work`, once by Hermes without help, and twice on a failed project: Claude Code went on after a forced stop of Hermes, and after a false "done" (64 of 64 each). Before the fix of 6869bcd, that "done" was believed at 58 of 64.
- Not passed: Hermes alone, in 8 runs with free models. The best run that ended by itself had 63 of 64. A 4B local model as leader reached 23.
- Untested: `notostack work` without Claude Code; Hermes and Claude Code together on macOS and Windows; other tasks and larger projects; other local models as leader; how often a result repeats. The gateway, and with it `notostack-auto` and `notostack-helper`, does not run on Windows (O12).
- No saving is claimed.

### 5.4c Idle handoff (owner, 2026-12-23, v0.10.0)

- `handoff.install` copies `data/handoff/` to `<home>/handoff` and installs `auto-handoff@notostack` and `handoff-move@notostack` with `claude plugin`. auto-handoff is third party, pinned to commit b69214c in the catalog, never vendored. `handoff-move` is ours: after the idle note is written it runs `/clear` and attaches the note's path to the next prompt. Its option `context_tokens` (unset by default, minimum 50,000) starts the same handoff when an answered main turn ends with that much context: once per session id (kept in the plugin's store), never with a draft, a running agent or no surface (`claude -p`) (DECISIONS hm).
- `autoCompactWindow` is set to 300000 only when absent, and removed only while it still has that value.
- A plugin the user already runs from another source is not installed again: two copies would run two timers.
- The manifest entry is the tool `auto-handoff`, with the setting in `json_keys`. Uninstall is `claude plugin marketplace remove notostack`, which also removes the plugins; if that fails, a warning gives the command.
- Main path (owner, 2026-12-23): Claude plus free APIs. A paid gateway is only a fallback for when the tokens run out completely.
- Part of the default setup (owner, 2026-12-24, DECISIONS ho): Enter at the menu takes hook, rules and handoff. It is not preselected when `claude` is not on PATH, `--yes` still needs `--accept-license auto-handoff`, and declining the license keeps the rest.
- Measured on 2026-12-24 (DECISIONS hn): 4 pairs, work continued after a 65-minute break 69% cheaper (95% 66 to 72). One task, about 135,000 tokens of context. Not a saving on a whole bill; `autoCompactWindow` was not tested.
- Findings, estimates and limits: `docs/CONTEXT_COST.md`. The code graph is offered per repository through the CLAUDE.md block.

### 5.5 Catalog and rules

- Shipped in `src/notostack/data/`: `models.json`, `rules.json`, `providers.json` and `shared_rules.md`, which a file of the same name in `<home>` replaces whole, and `tools.json`, `prices.json` and the gateway locks, which cannot be replaced.
- Missing override: shipped defaults. A path that exists but is not a readable file (such as a directory) is an error, exit 1.
- User files are read as `utf-8-sig`.
- A per-window request or token limit without `window_seconds` is a catalog error.
- `rules.json` is `{"rules": [...], "subagents": {...}}`. `subagents` may be left out, and a bare list is still accepted; then the shipped `subagents` table applies.
- `<home>/free_tier.json`, `{"allowed_projects": [...]}`: the only projects in which `run` and `route` may pick the `free` tier (DECISIONS fj). The working directory must be a listed directory or below one, symlinks followed. No file, a broken file or an unlisted project: the tier is skipped with the reason "not allowed for this project" and routing goes on upward. Never read from a repository. Since v0.12.0 (owner, 2026-12-25: ask everyone) also `denied_projects`; the nearest listed directory counts, and notostack asks once per project, on a terminal only.
- Optional model field `timeout_seconds` (integer, at least 1): see 5.4a.
- Optional model fields `upstream` (the gateway's upstream model name, default `id`) and `secret` (the secret holding a free API's key). Only the gateway reads them.

### 5.6 Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime error: bad catalog, rules or providers file (including a path that exists but is not a readable file), lock timeout, unreadable file, no matching rule; `run`: every attempt failed, or nothing above the failed tier routes |
| 2 | usage error: argparse errors (unknown task type, bad or negative size, missing arguments, bad secret name), unknown model id in `ledger record`, empty prompt in `run`, empty value in `secret set` |
| 3 | no route: every tier from the minimum up is exhausted or has no fitting model (`run`: at the first attempt) |

The CLI rejects unknown task type and negative size at argument parsing (exit 2). Library callers get `RouteError`.

### 5.7 Modules (`src/notostack/`)

| Module | Role |
|---|---|
| `catalog.py` | Loads and validates models and rules. Tiers, task types, `Model`, `Rule`, `CatalogError`. |
| `fileio.py` | `file_lock`, `atomic_write_text`, `replace_with_retry`, `LockTimeout`. |
| `ledger.py` | Ledger types, `parse_headers`, `apply_record` (pure), `remaining`, `load_ledger` (read-only), `record`, `UnknownModel`. |
| `router.py` | `route`, `next_tier`, `Decision`, `NoRoute`, `RouteError`. Pure, no I/O. |
| `adapters.py` | `Completion`, `AdapterError`, `openai_compatible`, `load_providers`, `build_adapters`, `is_loopback_url`. |
| `claude_adapter.py` | `claude_cli`, `parse_result`, `child_environment`, `REQUIRED_FLAGS`. The Claude tier adapter. |
| `free_tier.py` | The allow list for free models: `is_allowed`, `is_unanswered`, `answer`, `allow_project`, `current_project`, `project_root`. |
| `keys_cli.py`, `delegate.py`, `free_cli.py` | The `keys`, `delegate` and `free` commands. `free_cli.ask_once` is the question about free models. |
| `free_providers.py` | Reads `data/free_providers.json`. |
| `settings.py`, `settings_cli.py` | Every workflow setting, in one list and one file, for `install`, `notostack settings` and later the observer app (owner, 2026-12-25: users choose all of these themselves, for example a strong local model as leader). A new fixed value that a user could want otherwise goes in this list. |
| `free_models.py`, `models_cli.py` | `notostack models`: find and test free models, `<home>/found_models.json` (owner, 2026-12-25: agents choose among all that work, tasks are spread over providers). The only module that contacts a provider directly; test questions only. |
| `agent_models.py`, `gateway_key.py` | Gateway models in Codex CLI and Hermes; the key they ask for. |
| `work.py` | The `work` command: `judge` and `choose` pick the next agent, `work` runs the turns and the check. |
| `gateway_resume.py` | Starting the gateway without being asked. |
| `skills.py` | Ponytail, Caveman and the handoff skill. |
| `ollama.py` | `checked`, `configured_window`, `loaded_models`, `fetch_json`, `OllamaError`. |
| `runner.py` | `run_task`, `RunResult`, `Attempt`, `TaskFailed`, `estimate_tokens`. |
| `secretstore.py` | `open_store`, `select_backend`, `open_file_backend`, `set_secret`, `get_secret`, `delete_secret`, `list_secrets`, `default_passphrase`, `SecretsError`. |
| `secrets_cli.py` | `secret` commands. |
| `gateway.py` | `install`, `uninstall`, `install_gateway`, `render_config`, `start`, `stop`, `status`, `scrubbed_env`, `lock_name`, `key_for`, `process_start`, `is_installed`, `GatewayError`. |
| `gateway_cli.py` | `gateway` commands. |
| `gateway_launcher.py` | Serves LiteLLM's app on the socket notostack bound. |
| `hook_handler.py` | `respond`, `route_subagent`, `run_hook`, `main`, `HANDLERS`, `matcher`. |
| `claude_hooks.py` | `install`, `uninstall`, `hook_group`, `add_group`, `remove_group`, `HooksError`. |
| `handoff.py` | `plan`, `install`, `uninstall`, `HandoffError`. |
| `shared_rules.py` | `render`, `TARGETS`, `Target`, `install`, `uninstall`, `SharedRulesError`. |
| `routing_cli.py` | `route`, `ledger` and `run` commands and their exit handling. |
| `setup_cli.py` | `add_parsers`, `run_install`, `run_uninstall`, `GATEWAY_SUPPORTED`. |
| `cli.py` | Entry point. `Context` carries everything that touches the machine, so tests can replace it: terminal check and prompt, tool registry, environment check, clocks, `<home>` and `~/.claude`, the adapter and secret-store factories, the secret reader and the gateway installer's command runner. |
| `hook_log.py` | The hook's decision log: append, rotate under a lock, read. |
| `transcripts.py`, `prices.py` | Claude Code transcripts as token counts; list prices. |
| `report.py`, `report_render.py`, `report_cli.py` | `notostack report`: data, text and JSON output, command. |
| Phase 0 | `doctor`, `consent`, `manifest`, `markers`, `jsonkey`, `registry`, `paths`, `textfile`. |

### 5.8 Files under `$NOTOSTACK_HOME`

`models.json` (optional), `rules.json` (optional), `providers.json` (optional), `free_tier.json` (optional), `found_models.json`, `settings.json` (optional) and its lock, `ledger.json`, `ledger.json.lock`, `ledger.json.bad-<timestamp>`, `manifest.json`, `manifest.json.lock`, `hook_log.jsonl` and `hook_log.jsonl.1` (the hook's decisions), `hook_log.jsonl.lock`, `secrets.cfg` (only without a native keychain), `gateway/` (`venv/`, `lock.txt`, `config.yaml`, `proxy.log`; `proxy.pid` and `master.key` while running), `claude/` (the empty working directory of the Claude adapter), `handoff/` (the plugin catalog; Claude Code loads `handoff-move` from it), `work/` (one empty lock file per project of `notostack work`).

## 6. Phase 0 machinery (locked)

| Area | Decision |
|---|---|
| Config ownership | Marked blocks plus a manifest of every change. User content stays intact. |
| JSON config | One owned top-level key `_notostack` (confirmed in `jsonkey.py`). `ensure_ascii=False`, trailing newline and indent preserved. |
| Text files | CLAUDE.md and env files use marker blocks. |
| Manifest | `<home>/manifest.json`, `schema_version: 1`, one entry per tool and version (pinned version, licence, consent, files touched, marked blocks, JSON keys). Optional top-level `secrets` list (`name`, `backend`), written only when non-empty (v0.3.0). |
| Consent | Explicit `yes` or `y` only, default no. A decline records nothing and exits 1. Non-TTY without the flag declines. No blanket `--yes`. Library takes an accepted-set. |
| Tool registry | `src/notostack/data/tools.json`, empty in Phase 0. Tools added in Phase 1 with verified pins and licence review. |
| Doctor | Read-only. uv missing or PATH misses are WARN. Python below 3.10 is FAIL. Node checked only if a registered tool needs it. |
| Installers | `--secrets` installs the pinned extra; the scripts never edit an agent's files; in a terminal, without `--yes`, they offer to run `notostack install` (hj), otherwise they print the next step; outside a clone they install the pinned release tag (hk); uninstall runs `notostack uninstall --yes` first. Plan printed and confirmed (y/N) first. `--yes` skips only that. Non-interactive without it declines and exits non-zero. `uv tool install --force`, then `doctor`. Uninstall never removes uv and exits 0 when absent. Installed state comes from `uv tool list` output, ignoring its exit code. |
| Known limit | With a uv other than 0.11.23, `uv tool install` fetches `uv_build==0.11.23` from PyPI (pinned by version, not hash); uv 0.11.23 uses its built-in backend and fetches nothing. uv may download a managed Python. |

## 7. Roadmap

### Phase 1: Core token stack (v1.0)

Done: `notostack route`, the escalation ladder, the quota ledger, automatic ledger recording (`notostack run`, v0.2.0), keyring secrets (v0.3.0), LiteLLM gateway (v0.4.0, Linux x86_64 and macOS arm64), subagent hook and CLAUDE.md advice (v0.5.0), shared rules file (v0.6.0), the v0.6.1 CI fix release, Claude tier routing (v0.7.0), chat pack (v0.8.0), `install` and `uninstall` (v0.9.0).

Nothing is left of this phase except the criteria for v1.0.0 (section 13.5). Item numbers are kept; items 6, RTK, and 7, code-review-graph, were evaluated and rejected for V1 on 2026-12-03, DECISIONS bw and cb, and produced no version; items 8, 9 and 10 (`install` and `uninstall`, added by the owner 2026-12-03) are built as v0.7.0, v0.8.0 and v0.9.0.

Done when: a task routed to a local model returns a result, the ledger records it, and a Claude tier call logs the model that actually ran.

### Phase 1.x: after V1

Codex CLI integration beyond the rules block, CLI-Anything skill, sub-agents with own context, symlinked shared rules, more gateways and local servers, more code-navigation and memory tools. (ccusage: built after v0.9.7, DECISIONS hl. Output-prose layer, Caveman and Ponytail: in v0.12.0.)

## 8. Open items

Closed items (O1 to O4, O6, O7, O10, O11, O13) are recorded in DECISIONS.md and section 10.

| ID | Item | Owner | Trigger |
|---|---|---|---|
| PyPI | Not published. Optional. Check that https://pypi.org/pypi/notostack/json returns 404 first (it did on 2026-12-03). Build with `uv build`, publish with `uv publish`. | Owner | Owner decides to publish. |
| O7 note | Settled 2026-12-23: the name stays `notostack` (DECISIONS gm). npm `notistack` (about 2.6 million downloads a week) remains a name-confusion risk. | Owner | Before publishing to PyPI. |
| O5 | Accepted. Deleting a held lock file on Windows has no test. Documented in README Known limits. | Owner | Revisit if a Windows lock bug is reported. |
| O8 | Accepted, not extracted. `registry.py` and `manifest.py` raise different exception classes and use different messages. Reason in DECISIONS.md. | Owner | Revisit if a third validator appears. |
| O9 | context-mode ELv2 licence review. The RTK part is closed: RTK was reviewed (DECISIONS bm to bt) and then rejected for V1 (bw). | Owner | Before context-mode joins any phase. |
| O12 | Gateway on Windows. Decided 2026-12-03: unsupported for now, a named exception to principle 7. LiteLLM needs `pywin32` 312 there (through `mcp`), which installs `pywin32.pth` (`import pywin32_bootstrap`), and the no-`.pth` rule refuses it. Does not block other items. | Owner | Revisit after item 10, and only if a Windows lock can be built and tested on `windows-latest` CI. If revisited, the only allowed `.pth` is `pywin32.pth`, matched by exact content hash against the pinned wheel. No blanket `.pth` allowance. |

## 9. Known conflicts in the source docs

None known. Rechecked 2026-12-18 against the code at v0.9.6, and the drift found was corrected in v0.9.7. Earlier check, 2026-12-07, against README, ROADMAP, DECISIONS, ARCHITECTURE, CHANGELOG and CONTRIBUTING after the stale-status fixes (the v0.3.0 status lines, the "not pushed" notes, the open O13 and "pending owner confirmation" for code-review-graph). Decision (p) said the gateway would need no code change. That was wrong (it needs a key header). Decision an records the correction. The stale "not yet tagged" note in the CHANGELOG v0.1.0 entry was replaced earlier.

## 10. Audit status (2026-12-03)

| ID | Finding | Status |
|---|---|---|
| F1 | `fileio` lock-poll path untested | Fixed (test added) |
| F2 | Windows `msvcrt` lock on empty file | Closed. Verified on `windows-latest`, Python 3.10, 3.12, 3.14, in run 46999590875 (all 14 jobs green). No code change needed. |
| F3 | Catalog directory silently fell back to defaults | Fixed (decision i) |
| F4 | Unknown model id grew the ledger | Fixed (decision a) |
| F5 | Lock file deletion breaks exclusion | Fixed in README (documented) |
| F6 | Ranking order undocumented | Fixed in README and decision b |
| F7 | Naive `retry-after` date untested | Fixed (test added) |
| F8 | Python 3.10 unverified | Closed. Verified on ubuntu, windows and macos in run 46999590875. |

Corrupt-ledger recovery after the F4 change was run by hand on 2026-12-03: exit 0, warning, `.bad-<timestamp>` copy holds the original, fresh ledger holds the new entry.

Public scrub (O6), 2026-12-03:
- No local paths, usernames, hostnames, emails or secrets in tracked files.
- No secrets and none of the listed confidential names in any revision.
- ROADMAP.md, DECISIONS.md and AUDIT_REPORT.md were never tracked.
- History was rewritten before going public. It now carries one commit identity, a GitHub noreply address, set per repo in the working clone. Old commit SHAs and old CI runs no longer exist.

### Phase 1 close audit (2026-12-07, v0.9.0 at 4ed77f3)

Coverage (`coverage run --source=src/notostack -m unittest discover -s tests`, 459 tests, total 98%). 100%: `adapters`, `claude_adapter`, `consent`, `gateway_cli`, `jsonkey`, `ledger`, `markers`, `paths`, `registry`, `router`, `routing_cli`, `runner`, `secrets_cli`, `secretstore`, `setup_cli`, `shared_rules`, `textfile`. Below: `catalog` 99% (2 lines), `claude_hooks` 99% (`claude_dir`, the real-home default), `cli` 99% (`default_context`), `manifest` 98% (3), `hook_handler` 97% (2), `gateway` 96% (10, process-group and Windows branches), `doctor` 92% (6, probe branches), `fileio` 84% (the `msvcrt` and POSIX-lock branches that the other OS runs). Every file is over 80%.

Exit codes, checked live in a throwaway home: `version`, `doctor`, `route`, `ledger show`, `secret list`, `uninstall` (nothing installed), `install --dry-run` 0; `route` with an unknown task type, `run` with an empty prompt, `ledger record` of an unknown model, `install --accept-license` of an unknown tool, an unknown command 2; `install` without a terminal and without `--yes`, `gateway status` when not running, `consent` of any tool without a terminal 1. `run` also returns 1 and 3 (README, tests).

Scope: 80 tracked files; no runtime dependencies (`dependencies = []`); the `secrets` extra is exact-pinned; every roadmap item is built except those the owner rejected (RTK, code-review-graph); nothing in the code reaches a network except the gateway installer (`uv`, PyPI), the gateway process (its providers) and the `claude` child process. `.github/` is unchanged since v0.6.1.

Scan of all tracked files and of every commit message: no local paths, usernames, hostnames, emails other than the GitHub noreply address, secrets or confidential names.

Unverified (stated, not guessed): native keychains (macOS Keychain, Windows Credential Locker, Secret Service) are tested with a fake backend only; the real encrypted-file backend ran in CI on Ubuntu; the gateway ran against a real Ollama on Linux only, on macOS with a stub proxy, never on the `pc` profile (llama-swap) (both ran for real once on 2026-12-18, see 13.2), and is unsupported on Windows; Claude Code 2.1.337 was used on Linux only, so the Claude adapter, the hook and `install` against a real Claude Code on Windows and macOS are untested (CI uses a stub `claude` and throwaway directories); a model mismatch and a real `is_error` result were proven with stubs only; how Claude Code rewrites `settings.json` was observed on Linux and one version; `install.ps1 -Secrets` and the PowerShell plan ran on CI only; the real `~/.claude` of the owner has never been touched by `install` (a first real run is the owner's).

## 11. Rules for agents

- Use `uv run` for everything. Bare `python3` cannot import the package.
- Test command: `uv run python -m unittest discover -s tests`.
- Coverage is ephemeral: `uv run --with coverage coverage run --source=src/notostack -m unittest discover -s tests`, then `uv run --with coverage coverage report -m`. Target 80% overall and per new file. Last measured 2026-12-07 on Linux at v0.7.0: 98% overall, `claude_adapter.py` 100%, `ledger.py` 100%, and at v0.6.0: `shared_rules.py` 100%, `claude_hooks.py` 99%, `hook_handler.py` 97%, `gateway.py` 96%, `gateway_cli.py`, `adapters.py`, `runner.py`, `secretstore.py`, `secrets_cli.py` 100%, lowest `fileio.py` at 84%.
- Do not add dependencies. Pin exact versions. Extras pins: releases at least 14 days old unless a published security fix requires newer (owner, 2026-12-03). Exception: `keyring` and `keyrings.cryptfile` as a pinned optional extra (item 2), never imported by the core at import time.
- Phase 1 sequencing (owner, 2026-12-03): work on local branch `phase1`. Finish one item (tests, docs, version bump), report, and wait for the owner's "commit" before starting the next.
- Do not touch `.github/`, ROADMAP.md or DECISIONS.md unless asked.
- Pushes (owner, 2026-12-06): push only the branch `phase1`, after scanning the new commits for local paths, usernames, hostnames, emails, secrets and confidential names. Never push `main` or tags, never merge, never force-push, never re-run or trigger workflows. Reading CI with `gh run list` and `gh run view` is allowed. At most 3 fix-and-push cycles per item, then stop and report.
- No Claude Code version is pinned (DECISIONS ev). Do not add a version check: `doctor` checks that every flag notostack uses exists.
- Never put local paths, secrets or confidential project names in committed files.
- Do not invent roadmap items. A new phase needs the owner's decision recorded in DECISIONS.md.

Release procedure notes (learned 2026-12-03):
- Fresh clones have no local `release-prep` branch. Merge `origin/release-prep`.
- gh 2.46.0 has no `--accept-visibility-change-consequences` flag. Change visibility with `gh api -X PATCH repos/<owner>/<repo> -f visibility=public`.
- Private vulnerability reporting can only be enabled after the repo is public. `gh api -X PUT repos/<owner>/<repo>/private-vulnerability-reporting` returns 404 while the repo is private.
- After changing history, re-clone. Do not reuse the old clone.
- Check identity with `git config --local user.name` and `user.email` before any commit or tag. Never set them globally for this repo.

## 12. Next work

From 2026-12-18 the project is in its measurement phase (section 14): the owner runs the installed release on real work and records a weekly report. A readable record of the decisions, what was built and what was not is in `docs/PROJECT_RECORD.md`.

Phase 1 is complete on the roadmap and released as the public beta v0.9.2, with the patch v0.9.3. The v1.0.0 tag is the owner's decision (criteria in section 13). Items 6 (RTK) and 7 (code-review-graph) were dropped after measurement (DECISIONS bw, cb). O13 is closed (DECISIONS cm). The backlog in priority order is in section 13.4.

## 13. Chapter close handover (2026-12-16, v0.9.3)

### 13.1 Released and installed

- Released: tag `v0.9.2` (public beta, merge commit bf4c532) and `v0.9.3` (patch, merge commit 0fc927f). Versions 0.2.0 to 0.9.1 are internal milestones and have no tag. No GitHub Release. Not on PyPI. Later releases (section 3): `v0.9.4` (826e90c), `v0.9.5` (1e4ea0c) and `v0.9.6` (54db3c2), all 2026-12-18; `v0.9.7` (4b59f52), 2026-12-23, the first with a GitHub Release; `v0.10.0` (2202fc4) and `v0.10.1` (101f8c2), both 2026-12-24; `v0.11.0` (7e994c8), `v0.11.1` (03bad07) and `v0.12.0`, all 2026-12-25.
- Installed on the owner's machine (updated 2026-12-25): notostack 0.12.0 with `agent-models`, `cooperate`, `ponytail`, `caveman` and `handoff-skill` for Claude Code and Hermes 1.1.1, the `secrets` extra, the `PreToolUse` hook group, the `routing` block in `~/.claude/CLAUDE.md`, and the gateway (`pc` profile; it starts by itself when an agent needs it). Free-tier keys are stored with `notostack secret`, and `free_tier.json` lists the folders allowed to use them (DECISIONS gp).
- Undo: `notostack uninstall --yes && uv tool uninstall notostack && rm -rf ~/.notostack`. From a clone: `sh install.sh --uninstall`.

### 13.2 What is proven

| Level | What |
|---|---|
| Proven by hand (one Linux x86_64 machine, Claude Code 2.1.339, 2026-12-09 and 2026-12-15) | install script and tool install; `install` and `uninstall` against a real `~/.claude` (byte-identical round trip); `route` and ledger; the subagent hook in a live call (lowers `sonnet` to `haiku`); one Claude tier call through `run`; the gateway with LiteLLM 1.110.1 and a local Ollama model (`laptop`); refusal of another program on port 4000 (three attack replays, zero bytes received); secrets in Linux Secret Service and in the encrypted file; escalation from a failed local model to a free-tier slot; failure paths (corrupt and newer ledger, missing key file, busy port, bad hook home); README install and undo commands from a fresh clone in a throwaway home |
| CI only | test suite on Linux, Windows and macOS (Python 3.10, 3.12, 3.14); install scripts on Linux, macOS, Windows PowerShell 5.1 and pwsh; gateway lifecycle and port checks on macOS with a stand-in proxy |
| Stub only | escalation into the Claude tiers; a model mismatch and a real `is_error` result; native keychain backends other than Linux Secret Service |
| Run once for real, 2026-12-18 (0.9.7 before its release) | the gateway with LiteLLM 1.110.1 on macOS arm64 with a stub model server (commit 3e87d3f, DECISIONS fy); the `pc` profile with llama-swap and a local model on Linux x86_64 (DECISIONS gb) |
| Run once for real, 2026-12-23 (v0.9.7, installed, `pc` profile) | `notostack run` answered by a local model and by a free-tier model (Z.ai), both in the ledger; single calls through the gateway answered by NVIDIA, OpenRouter and Groq. Gemini failed twice (503, then a timeout). SambaNova asked for a payment method (402) |
| Run for real, 2026-12-25 (builds of v0.12.0, Linux x86_64) | Claude Code and Hermes 1.1.1 with free models on one small app (5.4e) |
| Unverified | Claude Code on Windows and macOS; Hermes on macOS and Windows; a real model behind the gateway on macOS; macOS Keychain and Windows Credential Manager; the chat pack inside claude.ai; the idle handoff with the real Claude on macOS and Windows (the sequence passes there with a stand-in API); a saving on a whole bill |
| Seen live, 2026-12-18 (Claude Code 2.1.352, v0.9.5) | the hook lowers a `sonnet` subagent to `haiku` and logs each decision; in auto mode a changed call is refused once ("a hook changed this call's input") and runs when sent again with the changed input |

### 13.3 Known limits

The full list is README "Known limits". The ones that matter most:

- The hook only touches subagent calls. The main Claude Code session is never routed, and usage outside `notostack run` and subagents is not seen by the ledger.
- The default catalog has only the Claude tiers; `local` and `free` models exist only if the user adds them to `<home>/models.json`. The routing thresholds are untuned defaults.
- The gateway runs on Linux x86_64 and macOS arm64 only (O12). Its protections stop a program that grabs port 4000, not another program running as the same user.
- No Claude Code version is pinned. The adapter depends on flags and JSON fields (an update that breaks them fails the attempt, never runs it unsafely; `doctor` checks the flags); the hook fails open, so an update that changed the hook format would silently stop routing. Proven by hand on 2.1.339; `doctor` passes on 2.1.352.
- With uv 0.11.23 (what the scripts install) uv builds with its built-in backend and fetches no `uv_build` (checked 2026-12-18: fresh cache, a wrong-hash build constraint, no download). With another uv, `uv_build` is fetched by version, not by hash: `uv tool install` has `--build-constraints` but no `--require-hashes`, and whether it enforces a hash there is untested (PyPI timed out during the test; DECISIONS ev). The `secrets` extra is pinned by exact version only. The gateway tree is hash-locked.
- A rewrite of `settings.json` by Claude Code between install and uninstall leaves the bytes different from the original (the data is the same).

### 13.4 Open backlog, in priority order

Owner decisions of 2026-12-18 (DECISIONS ev): v1.0.0 only after real tests with recorded results and measurements; no PyPI upload for now, the GitHub repository is the distribution, and a rename (O7) waits until it is needed; the checks before v1.0.0 (repository settings, real macOS and `pc` runs) happen around 0.9.9; Claude Code updates must not need a notostack release.

1. Done on `phase1` for v0.9.5 (DECISIONS eo, eu, ev): `install --only`; the CLAUDE.md block lists only tiers with a model; README notes on a hook with a missing `--home`, the `*.lock` files and uv's installer messages; `doctor` checks for Claude Code, the hook and the gateway; no Claude Code version pin; measurement tooling (`hook_log.jsonl`, `notostack report`). Deferred with a reason: hash-pinning `uv_build` for a uv other than 0.11.23 (see 13.3).
2. Value measurement: decide how to measure a saving on real work (see 13.5, condition 2). This is the largest open question. The idle handoff was measured in one situation on 2026-12-24 (5.4c); its effect on normal use is open.
3. Claude Code on macOS or Windows (13.5, condition 5). The real macOS gateway run and the `pc` run (conditions 3 and 4) were done on 2026-12-18.
4. O7: settled on 2026-12-23, the name stays `notostack` (DECISIONS gm). The npm `notistack` confusion risk remains.
5. O12: the Windows gateway, only if a Windows lock can be built and tested on `windows-latest`.
6. O9: context-mode ELv2 licence review, before context-mode joins any phase.
7. PyPI publication (check that https://pypi.org/pypi/notostack/json returns 404 first).
8. GitHub Releases: v0.9.7 has the first one (2026-12-23), v0.10.0 the second, v0.10.1 the third, v0.11.0 the fourth, v0.11.1 the fifth, v0.12.0 the sixth. Earlier versions have tags only.
9. Phase 1.x: Codex CLI integration, CLI-Anything skill, output-prose layer, sub-agents with own context, symlinked shared rules, more gateways and local servers. Released in v0.10.0: a rules block for Codex CLI and Hermes, ccusage in the report.
10. Done on `phase1` for v0.9.6: `install.sh` and `install.ps1` printed that uv fetches `uv_build` from PyPI during the install. With the pinned uv 0.11.23 that is not true (its built-in backend is used, nothing is fetched); with another uv, `uv_build==0.11.23` is fetched from PyPI, pinned by version, not hash. Both messages now say so.
11. Before v1.0.0: evaluate a hash-locked requirements file for the `secrets` extra, like the gateway's lock. Today its packages are pinned by version only (DECISIONS fv). Evaluated on 2026-12-23 (DECISIONS gq); building it needs the owner's decision.
12. Known limit: local models behind the gateway and llama-swap still trust the declared `context_tokens`, so a silently cut prompt is possible there. The check for the provider `ollama` needs Ollama 0.10.0 or newer; on an older one a model without its own `num_ctx` fails every call and `run` takes the next tier (DECISIONS gh; README, Local models).

### 13.5 Criteria for v1.0.0

All of these, each checkable:

1. Real use: installed on the owner's real Claude Code setup for at least 4 weeks, with no open data-loss or security bug. The clock runs from 2026-12-18 and was not restarted by the 2026-12-23 additions, so the earliest date is 2027-01-15 (DECISIONS gn).
2. Value: either (a) one measured saving, a before and after comparison on the same set of tasks with token and cost numbers recorded in DECISIONS, or (b) an explicit owner decision in DECISIONS that stable plumbing is the product, with the README headline saying so. The owner chose (b) on 2026-12-23: the plumbing is the product, and no measured saving is claimed (DECISIONS gs, replaces go). The README headline says so since 2026-12-23 (DECISIONS hb).
3. macOS gateway run for real: LiteLLM 1.110.1 on macOS arm64 passes the live handoff check of DECISIONS ek. Met on 2026-12-18 for commit 3e87d3f, with a stub model server (DECISIONS fy).
4. The `pc` profile (llama-swap) run once for real, with one `run` answered through it. Met on 2026-12-18, Linux x86_64 (DECISIONS gb), and again on 2026-12-23 with the installed 0.9.7 (DECISIONS gp).
5. Claude Code on macOS or Windows run once with the hook, or the README says plainly that the hook is verified on Linux only.
6. `notostack doctor` passes its `claude` check with the Claude Code in use at the time of the tag, and the hook and adapter were rechecked on it (there is no version constant to match: DECISIONS ev).
7. CI is green on every job on the tag commit, and the fresh-visitor check (clone, README commands, undo) is repeated on it.
8. O7 is settled (keep or rename; settled: keep, DECISIONS gm) and the backlog items in 13.4 numbered 1 are closed or consciously deferred.

**Before any merge to `main` (every release, not only v1.0.0):** `.github/workflows/gateway-handoff-macos.yml` must have no `push` trigger (the temporary one was removed on 2026-12-22). Check: `grep -nE '^  (push|pull_request)' .github/workflows/gateway-handoff-macos.yml` prints nothing (DECISIONS fo).

**macOS, run for real on 2026-12-18 (commit 3e87d3f):** the macOS gateway workflow passed on a GitHub `macos-latest` arm64 runner with LiteLLM 1.110.1 and a stub model server, which meets criterion 3 for that commit. It took several re-runs to get a runner. All 14 CI jobs passed, macOS on Python 3.10, 3.12 and 3.14 included. Not covered: a real model or provider behind the gateway on macOS, and Claude Code on macOS.

### 13.6 Health checks

- `notostack doctor`: environment and PATH
- `notostack ledger show`: what the ledger recorded
- `notostack gateway status`: `not running` (exit 1) is the normal state when no gateway is installed or started
- `notostack uninstall --dry-run`: what notostack currently owns in `~/.claude`

### 13.7 Checkpoint (2026-12-25): continue from here

For an agent that starts with no conversation history. Read this section, then section 11, then DECISIONS rows fb to ho. In the owner's working copy, `HANDOFF.md` (not in git) has the Phase E pilot steps but is older than these rows. `DECISIONS.md`, `ROADMAP.md` and `local/` exist only in the owner's working copy (not in git). Before acting, check `git log`, `git status` and CI, because this section ages.

**Where it stands.** Phases: A audit, B fixes, C real install, D platforms, E measurement, F other agents. A, B and C are done. E has two kits built: the Phase E kit (pilot not run) and a test of four third-party tools (pilot run, stage 1 finished, 64 of 64 sessions, all passed, no tool saved cost; DECISIONS gr, gt, ha, hc). v0.12.0 is released (2026-12-25), with Hermes set up completely, `notostack work` and all settings open to the user, after v0.11.1 and v0.11.0 the same day, with work handed between Claude Code and Hermes and rotating free models, after v0.10.1 (2026-12-24), a security fix for the hook, after v0.10.0 the same day: the idle handoff in the default setup, agents besides Claude Code, one-command setup, ccusage (CHANGELOG). v1.0.0 is not ready: criteria 1, 6 and 7 in 13.5 are open.

**Done in C:** 0.9.7 installed with the `secrets` extra, hook, CLAUDE.md block, gateway and free-tier keys (13.1, DECISIONS gp); `pc` profile run for real (gb, gp); macOS gateway workflow passed (fy); guard against prompts that do not fit a local model (ge, gg). Local-tier work is stopped. Its known limits are in 13.4 item 12.

**Criterion 2 is decided: (b)** (gs); the README headline says so (DECISIONS hb). The tool test continues to judge the four tools, not to meet criterion 2 (gt). The Phase E kit is not needed for v1.0.0. Billing is the subscription. The owner starts every run, except stage 1 of the tool test, which a timer may start (DECISIONS gv).

**Decided:** hook routes only named subagent types (fb); overshoot documented only (fe); gateway unsupported on Windows for v1.0.0 (ff); no `run` adapter for Hermes, and Codex and Hermes findings unverified until a live test (fg); free-tier allow list (fj, fn); the CLAUDE.md block is on the real machine since 2026-12-23 although it is not measured (gp, after fp and gi).

**Needs the owner's yes, each separately:**

- Any push, merge or tag, and any commit to `phase1` that the owner has not asked for.
- The gateway on the real machine, every entry in `free_tier.json`, and any other change to `~/.claude` or `~/.notostack` (backup and diff first).
- Any paid or quota call. **Phase E: no call, not even the pilot, before draft 3 and its hash are approved, and the pilot needs its own yes after that.**
- Any change under `.github/`.
- Any new dependency; building the two-secrets field for Cloudflare (fr) or the hash lock (fv).
- Deleting anything of the owner's: branches, worktrees, backups.

**Rules from the owner's brief:** tests run in throwaway homes only. Never ask for, print or log a key. Standard library only in the core, exact pins. Every decision gets a dated DECISIONS row. Scan commits for private details before a push. At most 3 CI fix-and-push cycles per item. Say what is verified, what ran only in CI, what is stub-only and what is unverified. Sub-sessions only for tasks large enough to justify their fixed overhead (fq), with `haiku` or `sonnet` requested explicitly; review their diffs and rerun their tests.

**After E.** D: a Windows checklist and PowerShell check script for the owner to run; the README says plainly what ran for real. F: design an agent integration interface as a DECISIONS row and stop for the owner; Codex first.

**Review files** (in `local/review-2026-12-18/`): `plan-for-review.md` (Phase A report and plan), `doc-drift.md`, `B1.diff` to `B3.diff`, the seven patches `0001` to `0007`, `local-guard/`, `research/` (Codex, Hermes, free providers, Windows and macOS) and `repros/` (concurrency repros and findings).

## 14. Measurement phase (from 2026-12-18)

Goal when it started: data for v1.0.0 criterion 2 (section 13.5). Since 2026-12-23 the criterion is met by option (b) instead (DECISIONS gs); the weekly record is optional. Nothing in the code changes during this phase unless a run finds a bug.

Weekly routine (same day each week, about five minutes):

1. `notostack doctor`: every line OK. A `WARN claude` after a Claude Code update means a flag notostack uses is gone; record it and stop measuring until fixed.
2. `notostack report --days 7`: read the hook decisions (how many, how many changed, how many named no model) and the usage per model.
3. Keep the raw numbers: `notostack report --days 7 --json > report-YYYY-MM-DD.json`, stored outside the repository.
4. Optional, labelled as an assumption: `notostack report --days 7 --baseline sonnet` (or the tier you believe Claude Code would have used). Never record a baseline figure as a measured saving (DECISIONS ex).
5. Add one row below.

| Week ending | Claude Code version | Hook decisions (changed / unchanged / no model named) | Subagent USD (observed) | Main session USD (observed) | Notes |
|---|---|---|---|---|---|
| 2026-12-18 | 2.1.352 | 3 records on the first day: 1 changed (`sonnet` to `haiku`), 2 unchanged, 0 with no model named | 0.97 (7 days, mostly before the hook log) | 31.35 (7 days) | Starting point; the log starts 2026-12-18. One unchanged record is the auto-mode re-send of the changed call. |

Counting caveat: in auto mode a call the hook changes is logged twice, once as changed and once as unchanged when Claude Code sends it again. Subtract one unchanged record per changed record when the session ran in auto mode.

What would count as a result: a stable number of hook decisions per week, the share that were changed, and their observed costs next to the requested-model counterfactual. A before-and-after comparison on the same set of tasks (13.5 condition 2a) remains the only way to state a saving for calls that named no model.
