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

## Requirements

- Python 3.10+ (tested with Python 3.14.5)
- `mcp==2.3.0`
- `tiktoken==0.14.0` for `context-optimizer-mcp` and `benchmark-mcp`
- `pandas`, `openpyxl`, `pyarrow`, `xlrd` for `dataset-mcp`

Each server has its own `requirements.txt`. The root `requirements.txt` combines all unique dependencies.

## Install

From this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On Linux/macOS use `.venv/bin/python`.

Every server's `child_python()` helper looks for, in order:

1. the `MCP_PYTHON` environment variable,
2. `../<server-folder>/.venv/Scripts/python.exe` or `../<server-folder>/.venv/bin/python`,
3. the current interpreter (`sys.executable`).

Using one shared root `.venv` works because the servers fall back to `sys.executable` when no per-server `.venv` exists.

## Connect an MCP client

All seven servers are standard **stdio MCP servers** (`server.py`). They have no dependency on any specific client and work with any client that supports stdio MCP, such as Claude Desktop, Claude Code, Cursor, Cline, Windsurf, or VS Code.

Each client has its own config file location, but most accept the standard `mcpServers` shape below. Replace `C:\path\to\mcp-suite` with the absolute path where this folder is placed and use the Python executable from the environment where `requirements.txt` was installed.

```json
{
  "mcpServers": {
    "project-graph": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\project-graph-mcp\\server.py"]
    },
    "project-knowledge": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\project-knowledge-mcp\\server.py"]
    },
    "project-context": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\project-context-mcp\\server.py"]
    },
    "context-optimizer": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\context-optimizer-mcp\\server.py"]
    },
    "benchmark": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\benchmark-mcp\\server.py"]
    },
    "error-diagnostics": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\error-diagnostics-mcp\\server.py"]
    },
    "dataset": {
      "command": "C:\\path\\to\\mcp-suite\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\mcp-suite\\dataset-mcp\\server.py"]
    }
  }
}
```

- On Linux/macOS use `C:/path/to/mcp-suite/.venv/bin/python`.
- **VS Code** uses `.vscode/mcp.json` with a `"servers"` object; add `"type": "stdio"` to each entry.
- If the client needs an environment variable, set `MCP_PYTHON` to an absolute Python executable; the servers use it for their sibling subprocesses.
- The servers only need to be copied into the target project (or anywhere on disk); register the entries above in whichever MCP client you use.

## Using with another project

1. Start the project-graph, project-knowledge, project-context, context-optimizer, and benchmark servers.
2. Call `project-context.sync_project` with a new `project_id`, `name`, and absolute `root_path`. This scans the project and registers it in Project Knowledge.
3. Call `context-optimizer.compare_context(project_id, file_path)` or `benchmark.run_benchmark(project_id, file_path)`.

`sync_project` handles both new and existing projects. No project-specific ID or path is hardcoded in the servers.

## Tests

Run each server's tests with its folder as the working directory:

```powershell
E:\Project\mcp\.venv\Scripts\python.exe project-graph-mcp\test_contract_references.py
E:\Project\mcp\.venv\Scripts\python.exe project-graph-mcp\test_manifest.py
E:\Project\mcp\.venv\Scripts\python.exe context-optimizer-mcp\test_source_comparison.py
E:\Project\mcp\.venv\Scripts\python.exe benchmark-mcp\test_source_benchmark.py
E:\Project\mcp\.venv\Scripts\python.exe benchmark-mcp\test_server.py
E:\Project\mcp\.venv\Scripts\python.exe context-optimizer-mcp\test_server.py
E:\Project\mcp\.venv\Scripts\python.exe project-context-mcp\test_client.py
```

The graph, optimizer, and benchmark tests contain optional live checks for the original `gas-test-v2` fixture. Those checks print `SKIP ... (fixture unavailable)` when the fixture's graph database or source folder is absent; all other tests use temporary fixtures and run anywhere.

## Scope and limitations

- **project-graph** is language-aware rather than universal. It supports Python, JavaScript/TypeScript, Solidity, Rust, and C/C++ files. Python uses AST parsing; JS/TS and some other languages use pattern heuristics, so unusual syntax may not produce an edge. Solidity/Hardhat `contract_reference` relations are supported.
- **project-knowledge** is generic project metadata storage; knowledge entries are only as useful as what is recorded.
- **project-context** is an orchestrator for the sibling graph and knowledge servers, not a standalone database.
- **context-optimizer** is built for this MCP chain. `build_context` stays metadata-only. `compare_context` is source-based: the baseline includes source of every manifest file, the optimized context includes the target plus graph-related files, and completeness, path, hash, and decoding checks must pass before it reports success.
- **benchmark** measures the context-optimizer's source-based comparison. It is not a generic benchmark for arbitrary tasks or MCP servers. Validation failures are not stored, records are separated by `comparison_scope`, and legacy rows are never averaged with source-based rows.
- **dataset** only reads files under `ALLOWED_ROOTS` (by default Desktop, Documents, and Downloads). Edit `ALLOWED_ROOTS` in `dataset-mcp/server.py` to allow other folders.
- **error-diagnostics** records and queries errors; it does not execute projects or modify project files.
