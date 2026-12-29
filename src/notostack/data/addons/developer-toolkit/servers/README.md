# Project MCP Suite

Portable copy of seven local MCP servers for project analysis, context building, and context-reduction benchmarking.

All servers resolve sibling servers and data stores relative to their own location, so the whole folder can be moved or cloned to another path. No existing databases, backups, logs, or virtual environments are included.

## Folder layout

| Folder | Tools | Runtime storage | Role |
|---|---:|---|---|
| `project-graph-mcp` | 9 | `data/project_graph.db` (created on first use) | Scans project files, builds dependency/relation graph, serves manifests |
| `project-knowledge-mcp` | 11 | `data/project_knowledge.db` | Stores project metadata, file knowledge, relations, and decisions |
| `project-context-mcp` | 2 | none (uses sibling graph + knowledge) | `sync_project` and compact metadata-only `get_project_context` |
| `context-optimizer-mcp` | 4 | none | Builds targeted context and measures source-based token reduction |
| `benchmark-mcp` | 4 | `data/benchmarks.db` | Validates, stores, compares, and reports benchmark runs |
| `error-diagnostics-mcp` | 9 | `data/errors.db` | Records, classifies, searches project errors |
| `dataset-mcp` | 1 | none | Read-only inspection of local CSV/Excel/JSON/JSONL/Parquet files |

Runtime chain:

```text
project-graph ─────┐
                   ├─> project-context -> context-optimizer -> benchmark
project-knowledge ─┘
```

`error-diagnostics-mcp` and `dataset-mcp` are independent.

## Install

```
notostack addons on developer-toolkit
```

It puts the servers and one Python environment for all of them in `~/.notostack/developer-toolkit` and connects the MCP clients that are on this computer. `notostack addons off developer-toolkit` disconnects them, `remove` also deletes the servers and their packages. What the servers saved in their `data` folders stays.

`requirements.txt` has the direct dependencies, `lock.txt` every package with its hash. After a change:

```
uv pip compile --universal --python-version 3.10 --generate-hashes --no-header requirements.txt -o lock.txt
```

The first token count of `context-optimizer-mcp` downloads the word list of `cl100k_base` from openaipublic.blob.core.windows.net.

## Using with another project

1. Start the project-graph, project-knowledge, project-context, context-optimizer, and benchmark servers.
2. Call `project-context.sync_project` with a new `project_id`, `name`, and absolute `root_path`. This scans the project and registers it in Project Knowledge.
3. Call `context-optimizer.compare_context(project_id, file_path)` or `benchmark.run_benchmark(project_id, file_path)`.

`sync_project` handles both new and existing projects. No project-specific ID or path is hardcoded in the servers.

## Tests

`tests/test_developer_toolkit.py` in the notostack repository:

```
uv run --with-requirements src/notostack/data/addons/developer-toolkit/servers/lock.txt python -m unittest discover -s tests -p test_developer_toolkit.py
```

## Scope and limitations

- **project-graph** is language-aware rather than universal. It supports Python, JavaScript/TypeScript, Solidity, Rust, and C/C++ files. Python uses AST parsing; JS/TS and some other languages use pattern heuristics, so unusual syntax may not produce an edge. Solidity/Hardhat `contract_reference` relations are supported.
- **project-knowledge** is generic project metadata storage; knowledge entries are only as useful as what is recorded.
- **project-context** is an orchestrator for the sibling graph and knowledge servers, not a standalone database.
- **context-optimizer** is built for this MCP chain. `build_context` stays metadata-only. `compare_context` is source-based: the baseline includes source of every manifest file, the optimized context includes the target plus graph-related files, and completeness, path, hash, and decoding checks must pass before it reports success.
- **benchmark** measures the context-optimizer's source-based comparison. It is not a generic benchmark for arbitrary tasks or MCP servers. Validation failures are not stored, records are separated by `comparison_scope`, and legacy rows are never averaged with source-based rows.
- **dataset** only reads files under `ALLOWED_ROOTS` (by default Desktop, Documents, and Downloads). Edit `ALLOWED_ROOTS` in `dataset-mcp/server.py` to allow other folders.
- **error-diagnostics** records and queries errors; it does not execute projects or modify project files.
