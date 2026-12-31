# Free, local and Claude models

Which model gets a task, how free API keys and local models are set up, and the gateway that serves them.

## Routing and quota ledger

```
notostack route --task-type debug --size 20000 [--json]
notostack ledger show [--json]
notostack ledger record --model ID [--requests N] [--tokens N] [--header "Name: value"]...
```

`route` picks the cheapest tier that can take the task. The first rule matching task type and size gives a minimum tier. The router walks tiers upward from there and takes the first tier with a model that fits the size (its `context_tokens`, if set) and has budget left. Within a tier it prefers the model with the most remaining budget (see Ranking below), and ties go to catalog order, or in the `free` tier to the model used least recently. It never routes below the rule's minimum tier. `route` and `ledger show` never write. `ledger record` and `run` write, both through the same locked `ledger.record` function.

Tiers, in order: `local`, `free`, `haiku`, `sonnet`, `opus`. Task types: `trivial`, `explain`, `edit`, `debug`, `review`, `refactor`, `design`.

Exit codes: `0` success, `1` runtime error (bad catalog or rules file, lock timeout, unreadable file, no matching rule), `2` usage error (argparse: unknown task type, bad or negative size, missing arguments; `ledger record` with a model id not in the catalog, which writes nothing), `3` no route (every tier from the minimum up is exhausted or has no fitting model).

Data files:

- `models.json` entries: `{id, tier, provider, context_tokens?, timeout_seconds?, effort?, limits?: {requests_per_window?, tokens_per_window?, window_seconds?}}`. `timeout_seconds` is how long `run` waits for an answer (default 120 for `local`, 300 for the other tiers). `effort` (`none`, `low`, `medium` or `high`) tells a model behind the gateway how long to think, for providers that know `reasoning_effort`. The shipped file has only the `haiku`, `sonnet` and `opus` aliases. Put `local` and `free` models in `<home>/models.json`.
- `rules.json` is `{"rules": [...], "subagents": {...}}`. Rule entries: `{id, task_type, max_size_tokens?, min_tier}`. Order matters and the first match wins. A size equal to `max_size_tokens` matches. `subagents` maps a Claude Code subagent type to a task type; a type it does not name is not routed (see [Claude Code hook](AGENTS.md#claude-code-hook-and-claudemd-advice)). A `"*"` entry, required before v0.9.7, is accepted and has no effect. Without `subagents`, or as a bare list of rules (the format before v0.5.0), the file uses the shipped `subagents` table.
- A file at `<home>/models.json` or `<home>/rules.json` replaces the shipped file whole, with no merging. An override of `models.json` therefore needs the Claude aliases too if you want them. `<home>` is `$NOTOSTACK_HOME` or `~/.notostack`.

Ranking within a tier: models with no budget left are excluded. Among the rest, a model with no limits and no header data ranks first. Next come models with a computable remaining fraction (remaining divided by the catalog limit, the lower of requests and tokens), ranked by that fraction. Then models with only header-reported tokens, ranked by raw tokens, and last models with only header-reported requests, ranked by raw requests.

The shipped thresholds are untuned defaults:

| Task | Rule |
|---|---|
| trivial | any size: local |
| explain | up to 8000 tokens: local, else free |
| edit | up to 4000: local, up to 32000: free, else haiku |
| debug | up to 8000: free, up to 64000: haiku, else sonnet |
| review | up to 32000: free, else haiku |
| refactor | up to 16000: haiku, else sonnet |
| design | up to 64000: sonnet, else opus |

The ledger is `<home>/ledger.json` (`schema_version` 2; a version 1 ledger is read and upgraded on the next write). Per model it keeps request, token and cost counters in a fixed window (the model's `window_seconds`), plus values reported by response headers. `x-ratelimit-remaining-requests`, `x-ratelimit-remaining-tokens`, `x-ratelimit-reset-requests`, `x-ratelimit-reset-tokens` and `retry-after` are read, case-insensitively. Reset values may be `1s`, `6m0s`, `250ms` or plain seconds, and `retry-after` may be seconds or an HTTP date. Malformed values are ignored. `anthropic-ratelimit-*` headers are not read.

## Free models and your code

Free models are remote. notostack sends nothing to one unless you said yes for the project. It asks once per project, names the providers and what they do with your data, and remembers both yes and no:

- **When it asks:** in a terminal, during `install` and `keys`, at the first `run`, `delegate` or `work`, and when you start Hermes. Only if the gateway and a free model with a key are there. Enter means "not now", and it asks again next time.
- **What the answer covers:** the git repository you are in and all folders below it, or the folder itself when it is not in a repository. For your home folder it never asks, and the answer there is no.
- **Agents are not asked.** Without a terminal, as for an agent or a script, the answer is no until you give one, and the message says how. The Hermes desktop app and Codex CLI do not show the question either.
- **To give or change the answer:** `notostack free yes` or `notostack free no` in the project, in a terminal. `notostack free` shows it. This is a guard against mistakes, not against a program that sets out to get around it.

The answers are in `<home>/free_tier.json` (`~/.notostack/free_tier.json` by default), which you can also edit. The nearest folder above counts:

```
{"allowed_projects": ["~/code/my-public-project"], "denied_projects": ["~/code/my-public-project/private"]}
```

- The list starts empty. A project counts as listed when you run `notostack run` in that directory or below it, after following symlinks. Anywhere else the free tier is skipped: `run` uses a local model where the task's rule allows one, or the next paid tier, and says so on stderr. It is not an error. `route` gives the same answer.
- **Never list a broad parent, such as your home folder or the folder that holds all your projects.** Everything below a listed directory is allowed, so that would include every private project in it. notostack does not stop you. List each project by itself. A second worktree of a project elsewhere needs its own entry.
- The list is never read from a project, so a repository you clone cannot allow itself. A file that cannot be read or has a mistake in it turns the free tier off, with a warning.
- notostack checks the directory, and in the text only what has the form of a key ([what is kept back](AGENTS.md#what-an-agent-is-kept-from)). Private code pasted into a prompt in a listed project is sent. A model you put in the `local` tier is trusted to be local; Ollama's cloud models are not.

Free providers may log prompts, even those that do not train on them. From their own pages on 2026-12-18 (terms change, check them yourself):

- **Groq:** does not train on API data. It can keep requests up to 30 days for reliability or abuse cases, unless you switch on Zero Data Retention in your account's Data Controls. notostack cannot check that setting.
- **Cloudflare Workers AI:** does not train on your content. AI Gateway logging, if you use it, stores whole prompts.
- **OpenRouter `:free` models:** the provider behind a model may train on prompts. Do not use them for private code.

### Free models take turns

A free model that fails stays in `models.json`; there is no need to remove it.

- `run` takes free models with equal budgets in turn, the least recently used first. Catalog order decides between unused ones.
- When one fails, `run` sends the same prompt to the next free model. It goes on to a paid tier only when every free model that fits was tried once. So a prompt can reach several of your free providers.
- A model that is down (a timeout, or an HTTP error other than 400, 413 and 422) rests for 30 minutes, or as long as its provider says in `Retry-After`. After that it takes its turn again, with a real task: there are no test requests. `notostack ledger show` prints `blocked_until` for each model.
- When nothing answers at all, for example because the gateway is stopped, `run` goes to the next tier at once and no model rests.
- A free model that hangs costs its whole `timeout_seconds` (default 300) before the next one is tried. Set a lower value for models that often hang.
- Codex CLI, Hermes and `notostack delegate` rotate inside the gateway instead: see [Rotation](#rotation).

## Running a task

```
notostack run --task-type trivial "rename this variable"
echo "explain this stack trace" | notostack run --task-type explain --json -
```

`run` routes the task like `route`, sends the prompt to the chosen model and prints the answer. It then records one request, the tokens the provider reported and any rate-limit headers with `ledger record`. If the call fails, it warns, raises the tier floor one step and routes again, for at most 3 tiers. In the `free` tier it first tries your other free models, each once (see [Free models take turns](#free-models-take-turns)). `--size` defaults to an estimate of 4 characters per token.

A model's `provider` picks the adapter. Providers are listed in `providers.json` as `{"name": "base URL"}` or `{"name": {"base_url": ..., "api_key_file": "path relative to <home>"}}`. The shipped file has `ollama` at `http://127.0.0.1:11434/v1` and `litellm` (the gateway) at `http://127.0.0.1:4000/v1` with key file `gateway/master.key`. A file at `<home>/providers.json` replaces it whole. Every provider speaks the OpenAI-compatible `/chat/completions` API. Base URLs must be on localhost (`localhost` or a loopback IP). notostack ignores `http_proxy` and does not follow redirects, so requests never leave the machine. Remote free APIs are reached only through a local gateway.

Exit codes for `run`: `0` success, `1` every attempt failed or nothing above the failed tier could take the task (also bad data files, lock timeout), `2` usage error or empty prompt, `3` no route at the first attempt.

## Local models

Ollama does not give a model the context window it was trained for. Below 24 GB of GPU memory it uses 4096 tokens unless the model says otherwise, and it **cuts a longer prompt without an error**. So make a variant with a fixed window, and declare the same number in `models.json`. For a 12 GB GPU:

```
ollama pull qwen2.5-coder:7b
printf 'FROM qwen2.5-coder:7b\nPARAMETER num_ctx 16384\n' > Modelfile
ollama create qwen2.5-coder:7b-16k -f Modelfile
```

`<home>/models.json` (it replaces the shipped file, so keep the Claude aliases you want):

```
[
  {"id": "qwen2.5-coder:7b-16k", "tier": "local", "provider": "ollama", "context_tokens": 16384},
  {"id": "haiku", "tier": "haiku", "provider": "anthropic"},
  {"id": "sonnet", "tier": "sonnet", "provider": "anthropic"},
  {"id": "opus", "tier": "opus", "provider": "anthropic"}
]
```

How `run` protects you, for a local model with `context_tokens`:

- **A wrong declaration fails.** `run` asks Ollama for the model's real window (once per process, without loading the model). If `context_tokens` is larger, the prompt is not sent. A model without `num_ctx` has no window until it is loaded, so there the check comes right after the first call, and a bad answer is thrown away.
- **A prompt that is estimated not to fit is not sent.** `--size` does not switch this off.
- **A lossy answer is thrown away.** If prompt and answer took more tokens than the window, part of the prompt was lost. The same goes for an answer the server says was cut off. The call is counted.

In each case `run` says why and takes the next tier, **which may be a paid Claude tier**, or fails when there is none.

The estimate counts four letters as one token, each digit, symbol and line end as one, two bytes of other scripts as one, and each character of a long encoded run (base64, hex) as one. It leans high on purpose: on 16 kinds of text and three tokenizers it gave 0.94 to 3 times the real count (English about 1.35, code 1.3 to 1.7, Persian 1.2 to 1.4, Russian 2.5 to 3), with one exception of 0.5 for indented blank lines. So a prompt that only just fits may be passed on.

- **Timeout:** 120 seconds, then the next tier. Raise `timeout_seconds` on a slow machine: too low a value turns a free answer into a paid one.

**Where a silent cut is still possible:** the check against the real window covers the provider `ollama` only. For local models behind the gateway and for llama-swap, `context_tokens` is trusted. If it is larger than the window the server really uses, the server may cut the prompt, and `run` returns the answer as a success. Set it to the real window.

**Ollama version:** the full check needs Ollama 0.10.0 or newer. On an older one, a model with its own `num_ctx` (like the variant above) is still checked. A model without it cannot be: each call ends with "cannot confirm its context window", the answer is thrown away, and `run` takes the next tier, which may be a paid one. Before 0.1.18 no model can be checked, so every local call fails before the prompt is sent. The version numbers come from Ollama's source; only 0.21.2 was run.

`notostack doctor` asks Ollama about each of these models and warns when a loaded model is not fully on the GPU, or when its window differs from `context_tokens`. It never loads a model. It does not check llama-swap or models behind the gateway.

## Claude tiers

`run` reaches the `haiku`, `sonnet` and `opus` tiers through the `claude` command (Claude Code) that is already installed and logged in on your machine. For each call it runs `claude -p --model <id> --output-format json` with the prompt on stdin, no tools, and none of your Claude Code settings, hooks, plugins, skills or MCP servers (`--restricted`), in an empty directory `<home>/claude`. notostack makes no network call itself and never reads your login. It reads the JSON result and records, in the ledger under the catalog model, the request, the input plus output tokens, the model that actually ran (`last_model`) and `total_cost_usd` (`cost_usd`). `run` prints both. If Claude Code ran a model other than the one requested, notostack warns and records the model that ran. If the result is not valid or reports an error, the attempt fails and `run` escalates one tier as usual. If the output still carried usage data (a JSON object whose `modelUsage` lists a model), the failed call is counted anyway, like any call the provider answered: one request, its tokens, cost and model. If nothing usable came back (no output, bad JSON, no `modelUsage`, or a non-zero exit without such JSON), nothing is recorded.

- `total_cost_usd` is Claude Code's **list-price estimate**, not what you were billed. Subscription use is not billed per call.
- The child process gets only `PATH`, `HOME`, `TMPDIR` and `LANG=C.UTF-8` (and a few Windows names). Variables such as `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` are not passed, so log in with `claude auth login`.
- notostack does not pin a Claude Code version; Claude Code updates itself often. It depends on behaviour instead: the flags above and the JSON fields named here. `notostack doctor` checks that `claude --help` still lists every flag. If an update removes one, Claude Code refuses the call, and the attempt fails with a message naming the flag; if the JSON changes, the attempt fails too. Either way `run` escalates as usual, and no call ever runs without `--restricted` and `--tools ""`.

## Chat (claude.ai)

The folder [`chat/`](../chat/) has advice for claude.ai chat: a model-choice table and text to paste into a Project's instructions. It is advisory only. Chat cannot read `CLAUDE.md`, cannot run local tools, hooks or `notostack`, and cannot see your ledger, so nothing is routed or enforced there. The files are not part of the installed package.

## Secrets

```
notostack secret set openrouter        # prompts without echo; or: printf %s "$KEY" | notostack secret set openrouter
notostack secret list [--json]         # names and backends, never values
notostack secret delete openrouter
```

Secrets need the extra `secrets`, which the install scripts add unless you pass `--no-secrets`. By hand: `uv tool install --force 'notostack[secrets] @ <path to clone>'`. Without it, `secret set` and `secret delete` exit 1 with that hint. Everything else works without it.

notostack stores each secret under service `notostack` in the native OS keychain: Windows Credential Manager, macOS Keychain, or Secret Service or KWallet on Linux. If none is available, for example on headless Linux or over SSH without a D-Bus session, it uses an encrypted file `<home>/secrets.cfg` (`keyrings.cryptfile`: AES-GCM with an Argon2-derived key, file mode 0600 on POSIX). The file's passphrase comes from `NOTOSTACK_SECRETS_PASSPHRASE`, or from a prompt in a terminal (asked twice for a new file). Without either, the command exits 1. notostack never uses a plaintext backend.

Names are 1 to 64 characters of `a-z`, `0-9`, `.` and `-`. `manifest.json` records each name and the backend holding it, never the value. `secret delete` refuses when the secret lives in a backend that is not available in this session. Deleting the last file-backed secret removes `secrets.cfg`.

## Free API keys: `notostack keys`

```
notostack keys --list       # the providers, their limits, what they do with your prompts, and where to get a key
notostack keys              # the guided setup
notostack keys --test       # try every free model now, one short request each
```

For each provider you pick (Z.ai, NVIDIA, OpenRouter, Google Gemini, Groq) it shows the page that makes a key, takes the key at a hidden prompt, stores it (see [Secrets](#secrets)) and adds the provider's models that suit an agent to `<home>/models.json`; entries you have stay. Then it asks two things, each with No as the default: whether free models may be used in the present project, and whether to start the gateway and send each new model one short test request. It needs `notostack[secrets]`; the test needs the gateway.

The list is from the providers' own pages on 2026-12-24. Free offers change, so check the page. `<home>/free_providers.json` replaces the list.

### Finding and testing models: `notostack models`

```
notostack models            # the models your agents can use, with the results of the last test
notostack models --check    # look for free models again, and test them
```

The check reads the model list of each provider you have a key for, keeps what is free there and takes tools, and sends each model one request: five questions of rising difficulty, to be answered through a tool. It takes a few minutes (a model gets up to 150 seconds) and uses one request per model of your free limits, two when its server is overloaded. No text of yours is sent, and each key goes only to its own provider. The result is `<home>/found_models.json`; your `models.json` is not changed, and an entry of yours for the same model wins.

- **What is free:** OpenRouter's list has prices, so every `:free` model at price 0 counts. NVIDIA's whole catalog is free to try within its limits. For Z.ai and Gemini the free models are named in notostack, from their price pages on 2026-12-25. Gemini is free only while your Google project has no billing. Groq is not checked: its limit is too small for agents.
- **Local models** get the same questions, one after the other, but only when you run `--check` yourself. notostack asks at ports 11434, 8080, 1234 and 8000, and at the one of the setting `local-port`, which program answers there: Ollama, llama-swap, llama.cpp, LM Studio, vLLM or another server with the same interface. Several at once are fine. You do not need to edit a list: a model that passes goes into the gateway with its own server and port.
  - The context window is the one that the program really uses, not the one the model was trained for. Ollama and LM Studio tell it only while a model is loaded, so there it is read after the test. A window that a program does not tell is shown as unknown. Such a model is still used, except with Ollama, which would cut a long prompt without a word. Below 64,000 tokens a model is listed but not used, because an agent does not fit.
  - Of llama-swap's models the list shows the file that is loaded, `resident = gemma-4-E4B-it-Q4`, instead of the name alone.
  - The check loads each model, so it asks the command of the setting `local-check` before each one. Between two programs, Ollama and llama-swap are asked to let go of their models. The others may keep theirs, which can make the next one slow.
  - A program that notostack does not recognize is named but not used, because it may pass requests on to another computer. If its models do run here, name its port with `notostack settings local-port PORT`. Ollama's cloud models are left out.
  - A model that was found keeps its address. After you moved a program to another port, run the check again.
  - Checked with a real Ollama and with a stand-in for LM Studio. llama.cpp and vLLM follow their documentation and were not tried.
- **A model that did not answer this time stays**, after all that did, and keeps its last good result. One that the provider does not have (HTTP 404) goes.
- **When it runs:** when you ask, and during `install` when a key is new or the last check is more than a week old. The gateway restarts to load the result.
- **Who uses it:** the gateway sends new conversations to the best models first. Hermes 0.22.5 and newer shows its agent the list, and the agent picks a model for each subagent. `notostack delegate --to hermes --model ID` names the one that begins a task you hand over.
- The test is short. It sorts out models that cannot do the job; it does not measure how good they are at your work.

### Rotation

Free models come and go, so a model that fails is passed over, not removed:

- **Codex CLI, Hermes and handed-over tasks** use the gateway's own model `notostack-free`. A conversation keeps its model. A new one gets a model with the best result of the last check, and among equally good ones it goes to the provider with the fewest conversations at that moment, so tasks that run side by side share the limits of several providers. OpenRouter and Gemini allow only a few requests a day, so they come after the others: NVIDIA and Z.ai take the first conversations. To lead a whole piece of work, models of 70 billion parameters or more come first (as far as the name says), and the quick editions of a model (flash, mini, nano, lite, small, tiny) later: in our tests, smaller ones lost the thread. A conversation that had to start on a weaker model moves on when a clearly better one is available again. If that one refuses, or has not begun to answer after 45 seconds (3 minutes for the last one left, and for a request that is not streamed), the next one is tried within the same request, so the session goes on.
- **`notostack run`** has rules of its own: see [Free models take turns](#free-models-take-turns).
- **A failed model rests** for 5 minutes, then 30 minutes, 2 hours and at most 6 hours while it keeps failing (after "too many requests": until the time the provider gives, at most a day, else 1 minute at first; OpenRouter's daily limit rests all its free models). Then it may be tried again. When all of them rest, they are tried anyway. A request that a model calls invalid tries the next model but rests none.
- An answer that is still coming after 5 minutes is cut, and the model rests: some free models never stop writing.
- `notostack gateway status` lists what each model did since the gateway started; a restart forgets it. A model with a window under 64,000 tokens is left out of `notostack-free`.
- A project that uses `notostack-free` may send its text to any of your free providers, not to one only.

## Gateway (LiteLLM)

```
notostack gateway start [--profile laptop|pc] [--local-port PORT]
notostack gateway status [--json]          # exit 0 when running and healthy
notostack gateway stop
```

The gateway is LiteLLM 1.110.1 in its own venv at `<home>/gateway/venv`. The library function `notostack.gateway.install` installs it after license consent. `notostack install --accept-license litellm` calls it. The install uses a hash-pinned lock that ships with notostack (Linux x86_64 and macOS arm64), and is refused if it adds a `.pth` file. `notostack.gateway.uninstall` stops the proxy and removes `<home>/gateway` and its manifest entry.

`start` writes `<home>/gateway/config.yaml` with every catalog model whose `provider` is `litellm`:

```
[
  {"id": "qwen-gw", "tier": "local", "provider": "litellm", "upstream": "qwen2.5-coder:7b"},
  {"id": "groq-8b", "tier": "free", "provider": "litellm", "upstream": "groq/llama-3.1-8b-instant", "secret": "groq"}
]
```

- Local models go to Ollama at `127.0.0.1:11434` (`laptop`) or to llama-swap at `127.0.0.1:8080` (`pc`). If yours listens elsewhere on this machine, pass its port once: `notostack gateway start --profile pc --local-port 9292`. Without `--profile`, `start` uses the profile and port of the last start; the first time, the one whose program answers, else `laptop`. `upstream` is the model name there; it defaults to `id`.
- Free models are used only in projects you name (see [Free models and your code](#free-models-and-your-code)).
- Free-API models use `upstream` as LiteLLM's model name. Their key is the secret named in `secret` (`notostack secret set groq`). A model whose secret is not stored is skipped with a warning. The config holds only an environment-variable reference, never the key.
- Claude tiers are refused: subscription OAuth never goes through the gateway.

The proxy listens on `127.0.0.1:4000` only (the port is the setting `gateway-port`). It runs with a scrubbed environment: `PATH`, `LANG`, `HOME` set to `<home>/gateway`, `CONFIG_FILE_PATH`, a master key and the secrets the config needs. Each start writes a new random master key to `<home>/gateway/master.key` (mode 0600), which `run` sends to the gateway, and a second key to `local.key`, with which the gateway answers only for local models (see [Codex CLI and Hermes on gateway models](AGENTS.md#codex-cli-and-hermes-on-gateway-models)). `stop` ends the whole process group and deletes both keys.

**The gateway in Docker.** `notostack install` asks whether the gateway goes into Docker, and `notostack settings gateway-docker on` or the settings page moves it there later (`off` moves it back). It then has no access to your files. If Docker is missing, `install` shows the commands that install it (apt, dnf, pacman, Homebrew or winget) and runs them only after a yes. notostack builds the image itself from [the files here](../src/notostack/data/gateway/docker) with the same hash-pinned packages (about 1 GB) and starts it with Docker Compose: read-only, without privileges, as your own user, and reachable from this computer only. Your keys go into the running container through a pipe in memory, so they are not in the image, in `docker inspect` or in a file. That is also why `docker compose up` by hand is not enough: use `notostack gateway start`. The setting `local-check` does not work with it, because a container cannot run a command of your computer. It was run on Linux; Docker Desktop on macOS and Windows is untested.

How the port and the key are protected:

- `start` refuses, with exit 1, if anything already answers on its port (`127.0.0.1` or `::1`). It never moves to another port.
- notostack binds the port itself before a key exists and hands the open socket to the proxy, which holds it until it ends. LiteLLM's app is served by a small notostack launcher, not by LiteLLM's command line.
- Before sending the key, `run` connects and then checks that the same process (pid and start time) is still running. The key is never sent to another address, even if `providers.json` says so.
- The key and state files of a proxy that died are removed by the next `run`, `gateway status`, `gateway start` or `gateway stop`.

What this does not protect against:

- Any program running as your user (or as root) can read the key file and the proxy's environment, which holds the master key and your API keys.
- Another user of the same machine can take port 4000 so the gateway will not start, and can reach the running gateway, which rejects model calls without the key.
- A client of your own that you point at port 4000 gets none of these checks.
- Traffic on loopback is not encrypted.

LiteLLM telemetry is off by default, and `LITELLM_LOCAL_MODEL_COST_MAP=True` stops its cost-map download. The proprietary `litellm-enterprise` package and the prebuilt `litellm-gateway` binary are not installed.
