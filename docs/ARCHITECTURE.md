# Architecture

## Layers

Modules import from their own layer or one above it in this list. There are no import cycles, which a test checks. Where a lower number needs a higher one, the import is inside a function; the one exception is `addons_cli`, which uses the prompts of `settings_cli`.

1. Files and formats: `paths`, `fileio`, `textfile`, `markers`, `jsonkey`, `manifest`, `consent`, `registry`.
2. Data and rules: `catalog`, `settings`, `ledger`, `router`, `free_tier`, `prices`, `transcripts`.
3. Work: the gateway (`gateway*`), models (`adapters`, `runner`, `free_models`), agents (`agent_models`, `delegate`, `joining`, `work`, `reviews`), add-ons (`addons`, `addons_cli`), one project (`project`, and `free_cli`, which asks about free models), and what Claude Code runs by itself (`hook_handler`, `sorting`, `handover`, with `effort` beside it).
4. Commands: the other `*_cli`, `observer*`, `page_actions`, then `setup_cli` and `cli`, which know all the others.

The page and the terminal call the same functions, so a change works the same way in both.

## Modules (`src/notostack/`)

| Module | Role |
|---|---|
| `catalog.py` | Loads and validates `models.json` and `rules.json` (shipped or override), including the `subagents` table (`load_subagents`). Defines tiers, `CLAUDE_TIERS`, task types, `Model`, `Rule`, `CatalogError`. |
| `fileio.py` | `file_lock` (OS lock on a sidecar file), `atomic_write_text`, `replace_with_retry`, `LockTimeout`. `textfile.write_user_file` uses it for the user's `settings.json` and `CLAUDE.md`, keeping mode, owner, group and symlink. |
| `ledger.py` | Ledger types (schema 2: `cost_usd`, `last_model`; `LedgerTooNew` for a newer file), `parse_headers`, `apply_record` (pure), `remaining`, `load_ledger` (read-only), `record` (lock, read, update, write), `UnknownModel`. |
| `reservations.py` | What runs at work may still use of a model's limit: `hold` chooses a model and reserves in one moment under the ledger's lock, `load` is the ledger with that taken off. One file for each run in `<home>/reserved`, with a lock that ends with its process. |
| `router.py` | `route`, `pick` (the model within a tier), `next_tier`, `Decision`, `NoRoute`, `RouteError`. Pure: no I/O. |
| `adapters.py` | Provider adapters. An adapter is a callable `(model_id, prompt) -> Completion`. It raises `AdapterError`, which carries the response headers when the provider answered and `None` when nothing answered. `openai_compatible(base_url, api_key_file=None)` serves Ollama and the LiteLLM gateway. It sends a Bearer key read from the file on each call. For `gateway/master.key` the key comes from `gateway.key_for` and the connection is checked after `connect()` and before the first byte (`_CheckedConnection`). It reports the actual model from `x-litellm-model-name`. `load_providers` reads `providers.json` and accepts localhost URLs only, and a key file only as a plain relative path inside the home (no root, drive or `..`, in POSIX or Windows spelling, on every OS). `local_opener` ignores environment proxies and redirects. |
| `claude_adapter.py` | The Claude tier adapter, `claude_cli(home)`, registered by `build_adapters` for the provider `anthropic`. Runs `claude -p` with the prompt on stdin, no tools and a scrubbed environment in `<home>/claude`. `parse_result` turns the JSON into a `Completion` (models from `modelUsage`, cost from `total_cost_usd`) or raises `AdapterError`. Warns on a model mismatch. No version pin: `REQUIRED_FLAGS` lists the flags the call uses (checked by `doctor`), and a Claude Code that rejects one fails the attempt with a message naming it. A failure that still carried usage is raised with `AdapterError.completion`, so the runner counts it. |
| `free_tier.py` | The answers in `<home>/free_tier.json`: whether a directory is in a project that may use free models. Anything unclear means no. |
| `free_cli.py` | Asks that question once per project, and `notostack free`. Hermes's provider plugin runs it at the start of an interactive session. |
| `free_providers.py` | Reads `data/free_providers.json`. |
| `settings.py` | The list of all settings (name, type, default, limits, help) and `<home>/settings.json`: `describe`, `check`, `read`, `save`. Asks and prints nothing, so other programs can use it. |
| `settings_cli.py` | `notostack settings`, the screen that `install` shows too, and `change(ctx, changes)`: saves, then updates the agents' files, the handoff plugins and the gateway. |
| `free_models.py`, `models_cli.py` | `notostack models`: finds the free models of each provider, tests them and saves `<home>/found_models.json`, which `catalog.load_models` adds to `models.json`. |
| `runner.py` | `run_task`: route, call the adapter, record in the ledger (requests, tokens, cost and the model that ran), on failure try the other free models, then escalate with `next_tier`, at most `DEFAULT_MAX_ATTEMPTS` (3) tiers. A free model that is down rests for `FREE_REST_SECONDS`. Keeps a prompt from a local model whose window it does not fit (`estimate_prompt_tokens`) and refuses an answer that used more than the window (`adapters.check_window`). `TaskFailed`, `RunResult`, `Attempt`. |
| `ollama.py` | What Ollama says about a model (`/api/show`, `/api/ps`; loads nothing) and `checked`, the wrapper that fails an attempt when `context_tokens` is more than the real window or the prompt was cut. Used by `build_adapters` and `doctor`. |
| `routing_cli.py` | The `route`, `ledger` and `run` argparse commands and their exit-code handling. |
| `secretstore.py` | Secrets. `select_backend` picks the highest-priority native `keyring.backends.*` backend (never fail, null, chainer or plaintext), else `open_file_backend` (`keyrings.cryptfile` at `<home>/secrets.cfg`). `set_secret`, `get_secret`, `delete_secret`, `list_secrets`. Imports `keyring` only inside functions. |
| `secrets_cli.py` | The `secret set`, `secret delete` and `secret list` commands. |
| `gateway_docker.py`, `docker_setup.py` | The gateway in Docker (setting `gateway-docker`): image, container, and the keys through a pipe; the question and the installation of Docker in `install`. |
| `page_actions.py` | What the settings page does besides the settings: API keys, projects, add-ons. |
| `gateway.py` | LiteLLM gateway. `install`/`uninstall` (consent, `<home>/gateway/venv` from a shipped hash lock, `.pth` refusal, binary removal, manifest entry), `render_config` (catalog plus manifest secrets, per profile), `start`/`stop`/`status` (binds 127.0.0.1 itself, scrubbed env, fresh master key, own process group), `key_for` (the key plus the check that the recorded process is still alive). |
| `gateway_launcher.py` | Run by the gateway venv's python: serves LiteLLM's app with uvicorn on the inherited socket and keeps a duplicate so the port stays taken until the process ends. Pins `LITELLM_VERSION` and the app it imports. `Guard` wraps the app: it lists the models with their context windows, holds the local key to local models on the chat and responses endpoints, and passes a request for `notostack-free` to the first free model that answers. `LocalCheck` runs the command of the setting `local-check` and keeps requests away from the local models while it fails. `Rotation` remembers which ones failed and until when they rest, in `gateway/rotation.json`; `delegate` and `gateway status` read it through `gateway.model_health`. `run` does not use it: it keeps `blocked_until` in the ledger. |
| `gateway_resume.py` | Starts the gateway without being asked: `resume` (an agent wants a key, or a task is handed to Hermes) and `bring_up` (end of an install; restarts a gateway whose `fingerprint`, a hash of launcher, config and models in `proxy.pid`, is not the current one). Profile and port come from the last `config.yaml`, else from the program that answers. `<home>/gateway/stopped` marks a gateway the user stopped. One start at a time (`resume.lock`). |
| `gateway_key.py` | Prints the gateway key for an agent (`python -I -m notostack.gateway_key --home <home>`): the master key in a project listed for free models, else the local key. Starts the gateway first when it does not run (`gateway_resume.resume`). |
| `skills.py` | The items `ponytail`, `caveman` and `handoff-skill`: per item a repository pinned to a commit, the files copied into Hermes, and the Claude Code plugin. State in `<home>/skills/installed.json`; the catalog for Claude Code is copied to `<home>/skills/catalog`. |
| `addons.py`, `addons_cli.py` | Add-ons (docs/ADDONS.md). `addons.py` checks definitions (`data/addons/*.json` and `<home>/addons/NAME/addon.json`, never the project), and has one class per kind of part in `KINDS` with `state`, `plan_on`, `turn_on`, `plan_off`, `turn_off`. What was done is in `<home>/addons/state.json`. It asks and prints nothing. `addons_cli.py` is `notostack addons` and the last screen of `install`. |
| `agent_models.py` | The `agent-models` item: a Codex profile and a Hermes provider plugin, whole files of ours recorded as `gateway-models` blocks in the manifest. Codex and Hermes 0.19 run `gateway_key` at each start; newer Hermes versions serve all projects from one process, so there the plugin runs it for each session, in the session's directory. `set_default` makes them Hermes's default through `hermes config`, only when it has no provider; `restore_default` undoes it. |
| `keys_cli.py` | `notostack keys`: the guided setup from `data/free_providers.json`. |
| `delegate.py` | `notostack delegate`: a snapshot (`git stash create`) in a detached worktree under `<home>/delegate`, the other agent run in it, its changes saved as a patch, the copy removed. A Hermes newer than 0.19 runs in a temporary `HERMES_HOME`, because its background process would otherwise keep an earlier environment and ignore `HERMES_WRITE_SAFE_ROOT`. Refuses to run git in a copy whose git files the agent touched. `_Worker` asks the agent, for the task and for repairs. |
| `plan.py` | `notostack plan check` and `plan run`: the parts of a large job as JSON. `problems` refuses a bad plan before anything starts; `Runner` starts one `delegate --apply --only FILES` for each part, up to 5 at once, each when the parts it needs have ended well. |
| `joining.py` | How the change of `delegate --apply` gets into the project. `Copy` runs the check in the copy and brings the change up to date (`git apply --3way`); `Joiner` decides: repair, wait for other parts, join, or refuse. `Journal` writes what a run is doing to `<home>/delegate/<name>.pid`, and `recover` uses that to clear up after a killed one. One lock, `<home>/delegate.lock`, held while a snapshot is taken or a patch goes in. |
| `private.py` | What never goes to a model: `take_out` removes the files of `.notoignore` and of its own list from a snapshot and replaces keys in the others; `redact` does the same for a text. The gateway's `Guard` gets the same pattern. |
| `sandbox.py` | Bubblewrap around an agent or a check (setting `sandbox`): `wrap` builds the command, `Gateway` passes the gateway's port through a socket file, `require` stops when it does not work. |
| `work.py` | `notostack work`: `judge` asks a small Claude model who does the next turn, `choose` applies the rules (never the one that just failed, a stronger Claude model after a weaker one, Hermes when the plan is used up), `work` runs the turns in the project and trusts the check command, not the agent. `Note` is the handoff note between them. |
| `sorting.py` | Claude Code `UserPromptSubmit` hook, run like `hook_handler`. `pick_model` finds a gateway model that may read messages in this project, `sort` asks it for HAND or KEEP, `respond` adds the advice and names reviews that wait. Never starts the gateway, fails open, rests 5 minutes after a failure (`<home>/sorting.rest`). Skips sessions that notostack started (`NOTOSTACK_STARTED`). |
| `effort.py` | How long a model thinks about a handed-over task (setting `thinking`): `judge` asks the model of `sorting.pick_model` for ROUTINE, NORMAL or HARD. `delegate` passes the level on: to Claude as `--effort`, to Hermes in its own config; the gateway (`Guard._with_effort`) gives it only to models that know the field. |
| `handover.py` | Claude Code `PreToolUse` hook on edits and shell commands. `sorting.respond` calls `begin` for a large job (`hand-over` is `force`), and from then on `respond` denies edits in the project and commands that do more than read. `delegate.run` calls `started` and `end`; the user's next message also calls `end`. One small file per session in `<home>/handovers`. |
| `vault.py` | Claude Code `SessionStart` and `Stop` hooks, run like `hook_handler`; `install` adds both with the item `cooperate`, one group for each event. `write` keeps the start of Claude's last answer as the session's note (one Markdown file in `<home>/vault/<project>`, without a model and without keys), and a new session gets one line for each of the last ten notes. Only in projects of `notostack add`, not in sessions that notostack started, and not with the setting `session-notes` off. Fails open. |
| `reviews.py` | Claude's review before Hermes ends. The Hermes plugin (`agent_models.hermes_choice`, hook `pre_verify`) runs it as `python -I -m notostack.reviews` with JSON on stdin; `review` runs the check, asks Claude (`delegate.ask_claude`), and lets it repair at the second step. Hermes waits `plugins.hook_callback_timeout` for it (600 s, set by `agent_models.set_default`); every step is bounded by the time left, and the program ends with Hermes. Reviews without an answer wait in `<home>/reviews.json` for `notostack reviews --run`. |
| `project.py` | `notostack add` and `remove`: one existing project's test command (default `--check` of `work`), the free-model question, and a note in `.claude/rules/notostack.md`. Not `CLAUDE.local.md`, because Claude Code then stops reading an `AGENTS.md`. `find_check` only reads files. What was done is in `<home>/projects.json`, and `undo_all` serves `uninstall`. |
| `gateway_cli.py` | The `gateway start`, `gateway stop` and `gateway status` commands. |
| `handoff.py` | The idle handoff, part of the default setup. `plan` (what is missing, and what the user already has from another source), `install`/`uninstall` (consent, a catalog copied to `<home>/handoff`, `claude plugin` commands, the `autoCompactWindow` key, manifest entry). The catalog and the `handoff-move` plugin are in `data/handoff/`; auto-handoff itself is pinned there by commit, not shipped. |
| `hook_handler.py` | Claude Code `PreToolUse` hook, run as `python -I -m notostack.hook_handler --home <home>` (`-I`: never import from the project). `HANDLERS` maps tool name to handler, and the installed matcher is built from its keys. `route_subagent` sets or lowers an `Agent` call's model to the routed Claude tier, only for the subagent types the `subagents` table names, never for a fork. Fails open. |
| `claude_hooks.py` | `install`/`uninstall` of the hook groups (one for each event) in `~/.claude/settings.json` (exact-match removal, containers removed only if created). |
| `shared_rules.py` | The shared rules file. `render` fills an agent's template from `rules.json`: `data/shared_rules.md` for Claude Code, `data/agent_rules.md` for the others (or the same name in `<home>`). `plan` gives a file's text before and after and refuses a missing agent, an empty Hermes `SOUL.md` and a file two agents share. A second block, `cooperation`, tells Claude Code and Hermes how to hand work over. `install`/`uninstall` write and remove the copies as marked blocks, tracked in the manifest `blocks`. |
| `hook_log.py` | The hook's decision log `<home>/hook_log.jsonl`: `append_record` (one JSON line, created 0600 and tightened if broader, never creates `<home>`, rotates to `.1` past 5 MB) and `read_records`. |
| `task_log.py` | The task log `<home>/tasks.jsonl`: one line for each `delegate`, `run` and `work`, without its text, and `summary` for the report. |
| `limits.py` | The used share of the Claude plan's 5-hour and weekly windows, as Claude Code tells it: `notostack statusline`, and the events of `claude -p`. |
| `local_servers.py` | Which programs on this computer serve local models (`find`), and the context window that a model really has there (`window`; None is unknown). `free_models.check_local` tests what it finds, and `Model.server` keeps the address for the gateway. |
| `doctor.py` | `notostack doctor`: environment checks (platform, Python, uv, PATH, Claude Code version and flags from `claude --help`, the recorded hook, the gateway when installed, local Ollama models: GPU use and context window). Asks only Ollama, on localhost, and loads no model. |
| `observer.py`, `observer_server.py` | `notostack observe`: installs FastAPI into `<home>/observer/lib`, and serves the page, the settings and the live data on 127.0.0.1. |
| `observer_app.py` | The page without a terminal: its server in the background (`open_page`, `stop`; a server of another `build` is replaced) and its entry in the app menu. |
| `activity.py` | What the agents do, for `notostack observe`: follows Claude Code transcripts, Hermes's `state.db` and the logs of `delegate` in `<home>/runs`, as one format (docs/OBSERVER.md). Writes only those logs. |
| `transcripts.py` | Reads Claude Code transcripts under `~/.claude/projects` (main sessions and subagents with their meta files); counts each response once by message and request id. Read-only. |
| `prices.py` | Loads `data/prices.json` (list prices, USD per million tokens) and prices one response's token counts; unknown models have no price. |
| `session_report.py` | `notostack report --session`: what each message of one Claude Code session cost at list price, and how much of it is the start of the session. Read-only. |
| `report.py`, `report_render.py`, `report_cli.py` | `notostack report`: usage per model, hook decisions joined to their subagents with a counterfactual on the requested model (or an explicit `--baseline`, labelled as assumed), and the ledger; text and JSON output. Read-only. |
| `agents.py` | The table of agents (Claude Code, Codex CLI, Hermes): directory, instructions file, label; which are found on this machine. |
| `ccusage.py` | Optional third-party usage reader for Codex CLI and Hermes: download with a pinned SHA-512, `install`/`uninstall`, and `agent_usage`, which runs it offline with its telemetry off and parses its JSON for the report. |
| `data/helpers_hermes.md` | The `helpers` block for Hermes's `SOUL.md`: when to use its subagents, which run on `notostack-helper`. |
| `data/caveman_hermes.md` | The `caveman` block for Hermes's `SOUL.md`. |
| `menu.py` | `choose`: a numbered menu on the terminal. |
| `setup_cli.py` | `install` and `uninstall`. Plans each change as a diff (`claude_hooks.plan_hook`, the rendered CLAUDE.md block), asks with two menus (`DEFAULT_ITEMS` is what Enter takes: hook, rules, handoff) and one question, or applies with `--yes`, calls the pieces' own `install`, and on uninstall calls them in reverse order (`gateway`, `shared_rules`, `claude_hooks`), then deletes an empty manifest and `<home>`. `install` ends with the `doctor` checks. `GATEWAY_SUPPORTED` is false on Windows. |
| `cli.py` | Entry point. Builds the parser, dispatches. `Context` carries everything that touches the machine (terminal, clocks, directories, adapters, secrets, gateway commands) so tests can replace it. |

`chat/` at the repository root is text only (README and Project instructions for claude.ai). It is not part of the package, and `tests/test_chat_pack.py` checks its model table against the router.

Other modules (`consent`, `manifest`, `markers`, `jsonkey`, `registry`, `paths`, `textfile`) belong to Phase 0. `manifest` also has `read_manifest` and `update_manifest` (lock on `manifest.json.lock`, atomic write) and the optional `secrets` list.

## Data flow

`route`:

1. `cli.main` parses arguments (usage errors exit 2).
2. `routing_cli` loads the catalog and rules from `<home>` or the shipped data (`catalog`), and the ledger with `load_ledger`. A corrupt ledger gives a warning and an empty in-memory ledger. Nothing is written.
3. `router.route` finds the first matching rule, walks tiers upward from its minimum tier, and picks the model with the best remaining budget (`ledger.remaining`).
4. The result is printed. `NoRoute` exits 3, other errors exit 1.

`run`:

1. `cli.main` parses arguments. The prompt comes from the argument or stdin (`-`).
2. `runner.run_task` loads the catalog and rules, then for each attempt: loads the ledger, calls `router.route` with the current tier floor, and looks up the adapter for the model's provider (`Context.adapters`, by default `adapters.build_adapters`).
3. On success it calls `ledger.record` with 1 request, the reported tokens, the response headers, the cost (Claude tiers) and the model that actually ran, and returns.
4. On `AdapterError` it records 1 request and the headers only if the provider answered, then sets the floor to `next_tier(tier)` and routes again. It stops after 3 attempts, after a failure at the top tier, or when nothing above the floor routes (`TaskFailed`, exit 1). `NoRoute` on the first attempt exits 3.

`secret set NAME`:

1. The value is read without echo from a terminal, or from stdin. An empty value exits 2 before any backend is opened.
2. `Context.secret_store` opens a store: a native keyring backend, or the encrypted file (passphrase from `NOTOSTACK_SECRETS_PASSPHRASE` or a prompt).
3. `set_secret` writes the value to the backend, then adds `{name, backend}` to the manifest under its lock.

`gateway start`:

1. `render_config` lists every catalog model with provider `litellm`. Local models point at Ollama (`laptop`) or llama-swap (`pc`). A free model gets `os.environ/NOTOSTACK_SECRET_<NAME>` if its secret is in the manifest, and is skipped otherwise. Claude tiers are an error.
2. The secret values are read with `get_secret`. The store opens only if a model needs one.
3. `start` refuses if port 4000 answers, else binds and listens on `127.0.0.1:4000`. `config.yaml` (JSON) is written and `<venv>/bin/python -I gateway_launcher.py <fd>` starts in a new session with a scrubbed environment, inheriting the socket. notostack closes its copy. `proxy.pid` (pid, port, process start time) and then `local.key` and `master.key` are written, all 0600.
4. `start` polls `/health/liveliness` until it answers, the process exits (log tail reported, run files removed), or 120 s pass (stopped).

`gateway stop` sends SIGTERM to the process group, then SIGKILL after 10 s, and removes `proxy.pid` and both key files. It signals only a pid that leads its own group, runs from our venv and has the recorded start time.

A request through the gateway: `key_for` reads `proxy.pid`, checks the process and the address, and reads the key; the adapter connects; the check runs again; only then is the request written. The proxy holds the port for its whole life, so a process alive after the connect is the peer.

Subagent hook (`PreToolUse` on `Agent`):

1. Claude Code runs the hook with the event JSON on stdin. `respond` picks the handler for `tool_name`.
2. `route_subagent` maps `subagent_type` (default `general-purpose`) to a task type. A type the table does not name, or a fork, stops here: logged, not changed. Otherwise it calls `router.route` on the Claude models with floor `haiku` and size 0 (the prompt's length is logged, not used). The ledger is read, never written.
3. If the routed call has no model, or one above the routed tier, the hook prints `updatedInput` (the whole input with the new `model`) and `additionalContext`. Otherwise it prints nothing. Any exception prints nothing and exits 0.

`ledger record`:

1. Arguments are parsed and the catalog is loaded.
2. `ledger.record` rejects an unknown model id (`UnknownModel`, exit 2) before touching disk.
3. It takes the lock on `ledger.json.lock`, reads the ledger (a corrupt one is copied to `.bad-<timestamp>` and a fresh one starts), applies the update with `apply_record`, and writes with `atomic_write_text`.
4. The lock is released and the confirmation is printed.

## Files under `$NOTOSTACK_HOME` (default `~/.notostack`)

| File | Purpose |
|---|---|
| `models.json` | Optional. Replaces the shipped catalog whole. |
| `rules.json` | Optional. Replaces the shipped rules whole. |
| `ledger.json` | Quota ledger. Written by `ledger record` and `run`, both through `ledger.record`. |
| `ledger.json.lock` | Lock file, left in place after use. |
| `ledger.json.bad-<timestamp>` | Copy of a corrupt ledger. |
| `hook_log.jsonl`, `hook_log.jsonl.1` | The hook's decision log and its one rotated copy. Mode 0600. Kept by `uninstall`. |
| `reviews.json`, `reviews.json.lock`, `sorting.rest` | Reviews by Claude that wait, and the time of the last failed sorting. Removed by `uninstall`. |
| `hook_log.jsonl.lock` | Lock file, made when the log is first rotated. Left in place. |
| `tasks.jsonl`, `tasks.jsonl.1`, `tasks.jsonl.lock` | The task log, its one rotated copy and its lock. Mode 0600. Kept by `uninstall`. |
| `claude-limits.json` | The last used shares that Claude Code told, with the time. Kept by `uninstall`. |
| `reserved/` | What runs at work have reserved. Empty when none is. Removed by `uninstall`. |
| `providers.json` | Optional. Replaces the shipped provider list whole. Localhost URLs only. |
| `manifest.json` | Manifest. Written by `secret set`, `secret delete`, `install` and `uninstall` (hook, block and gateway entries). Deleted by `uninstall` when it records nothing. |
| `manifest.json.lock` | Manifest lock file, left in place. |
| `secrets.cfg` | Encrypted secrets file, only when no native keychain is available. Removed with its last secret. |
| `claude/` | Empty working directory of the Claude adapter's `claude -p` child. |
| `addons/` | `state.json` (what add-ons did; removed by `uninstall`), `_catalog` (their plugins for Claude Code) and a folder for each add-on the user added, kept by `uninstall`. |
| `projects.json` | The projects set up with `notostack add`, their test commands, and what to undo there. Removed by `uninstall`. |
| `skills/` | The plugin catalog for Claude Code and `installed.json`, what the skill items did. Removed by `uninstall`. |
| `hermes-default.json` | What Hermes had as provider and model before `agent-models` set them. Removed by `uninstall`. |
| `gateway/` | LiteLLM gateway: `venv/`, `lock.txt` (the lock used), `config.yaml`, `proxy.log`, and while running `proxy.pid` and `master.key` (0600). Removed whole by `gateway.uninstall`. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | runtime error: bad catalog, rules or providers file (including a path that exists but is not a readable file), lock timeout, unreadable file, no matching rule; for `run`, every attempt failed |
| 2 | usage error: argparse errors, unknown model id in `ledger record`, empty prompt in `run` |
| 3 | no route (for `run`: at the first attempt) |
