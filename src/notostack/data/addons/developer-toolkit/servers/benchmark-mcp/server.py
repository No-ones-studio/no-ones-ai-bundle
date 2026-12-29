
import asyncio
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver import MCPServer


BASE_DIR = Path(__file__).resolve().parent
MCP_ROOT = BASE_DIR.parent


def child_python(server_dir: str) -> Path:
    override = os.environ.get("MCP_PYTHON")
    if override:
        return Path(override)
    for relative in ("Scripts/python.exe", "bin/python"):
        candidate = MCP_ROOT / server_dir / ".venv" / relative
        if candidate.exists():
            return candidate
    return Path(sys.executable)


OPTIMIZER_PYTHON = child_python("context-optimizer-mcp")
OPTIMIZER_SERVER = MCP_ROOT / "context-optimizer-mcp" / "server.py"

DB_PATH = BASE_DIR / "data" / "benchmarks.db"

SOURCE_BASED_SCOPE = "source_based"
LEGACY_SCOPE_KEY = "legacy_metadata"
TOKENIZER_NAME = "cl100k_base"
TOKENIZER_METHOD = "tiktoken"
PERCENT_TOLERANCE = 0.011

NEW_BENCHMARK_COLUMNS = (
    ("baseline_characters", "INTEGER"),
    ("optimized_characters", "INTEGER"),
    ("total_project_file_count", "INTEGER"),
    ("token_reduction_percent", "REAL"),
    ("character_reduction_percent", "REAL"),
    ("tokenizer", "TEXT"),
    ("tokenizer_method", "TEXT"),
    ("benchmark_duration_ms", "REAL"),
    ("source_loading_duration_ms", "REAL"),
    ("tokenization_duration_ms", "REAL"),
    ("scan_hash", "TEXT"),
    ("comparison_scope", "TEXT"),
)

server = MCPServer(name="benchmark", version="1.0.0")


def migrate_schema(conn):
    existing_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(benchmark_runs)")
    }

    for column_name, column_type in NEW_BENCHMARK_COLUMNS:
        if column_name not in existing_columns:
            conn.execute(
                f"ALTER TABLE benchmark_runs "
                f"ADD COLUMN {column_name} {column_type}"
            )

    conn.execute("""
        UPDATE benchmark_runs
        SET optimized_characters = context_characters
        WHERE optimized_characters IS NULL
    """)
    conn.execute("""
        UPDATE benchmark_runs
        SET token_reduction_percent = reduction_percent
        WHERE token_reduction_percent IS NULL
    """)
    conn.execute("""
        UPDATE benchmark_runs
        SET benchmark_duration_ms = duration_ms
        WHERE benchmark_duration_ms IS NULL
    """)


def connect_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            context_limit INTEGER NOT NULL,
            baseline_tokens INTEGER NOT NULL,
            optimized_tokens INTEGER NOT NULL,
            reduction_percent REAL NOT NULL,
            selected_file_count INTEGER NOT NULL,
            dependency_count INTEGER NOT NULL,
            dependent_count INTEGER NOT NULL,
            context_characters INTEGER NOT NULL,
            duration_ms REAL NOT NULL,
            graph_truncated INTEGER NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_benchmark_project
        ON benchmark_runs(project_id, created_at)
    """)

    try:
        migrate_schema(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise

    return conn


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


def scope_label(scope):
    return LEGACY_SCOPE_KEY if scope is None else scope


def decode_result(result):
    if result.is_error:
        raise RuntimeError("Optimizer MCP returned an error")

    for item in result.content:
        if hasattr(item, "text"):
            try:
                return json.loads(item.text)
            except json.JSONDecodeError:
                raise RuntimeError("Invalid JSON from optimizer")

    raise RuntimeError("Optimizer returned no readable content")


class OptimizerClient:

    async def __aenter__(self):
        self.stack = await self._create_stack()

        params = StdioServerParameters(
            command=str(OPTIMIZER_PYTHON),
            args=[str(OPTIMIZER_SERVER)],
            env=dict(os.environ),
        )

        read_stream, write_stream = await self.stack.enter_async_context(
            stdio_client(params)
        )

        self.session = await self.stack.enter_async_context(
            ClientSession(read_stream, write_stream)
        )

        await self.session.initialize()
        return self

    async def _create_stack(self):
        from contextlib import AsyncExitStack
        stack = AsyncExitStack()
        await stack.__aenter__()
        return stack

    async def __aexit__(self, exc_type, exc, tb):
        return await self.stack.__aexit__(exc_type, exc, tb)

    async def call(self, tool_name, arguments):
        result = await self.session.call_tool(
            tool_name,
            arguments=arguments
        )
        return decode_result(result)


def check_success(data):
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected response format")

    if data.get("success") is not True:
        raise RuntimeError(data.get("error", "Operation failed"))

    return data


PROFILE_FIELDS = (
    "selected_file_count",
    "dependency_count",
    "dependent_count"
)


def require_integer(container, field, name, minimum):
    if not isinstance(container, dict):
        raise ValueError(f"Invalid {name}: expected an object")

    if field not in container:
        raise ValueError(f"Missing required field: {name}")

    value = container[field]

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Invalid {name}: must be an integer")

    if value < minimum:
        requirement = (
            "greater than 0"
            if minimum == 1
            else f"greater than or equal to {minimum}"
        )
        raise ValueError(
            f"Invalid {name}: must be an integer {requirement}"
        )

    return value


def require_boolean(container, field, name):
    if not isinstance(container, dict):
        raise ValueError(f"Invalid {name}: expected an object")

    if field not in container:
        raise ValueError(f"Missing required field: {name}")

    value = container[field]

    if not isinstance(value, bool):
        raise ValueError(f"Invalid {name}: must be a boolean")

    return value


def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("Invalid profile: expected an object")

    return {
        field: require_integer(profile, field, field, 0)
        for field in PROFILE_FIELDS
    }


def require_number(container, field, name, minimum=0):
    if not isinstance(container, dict):
        raise ValueError(f"Invalid {name}: expected an object")

    if field not in container:
        raise ValueError(f"Missing required field: {name}")

    value = container[field]

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Invalid {name}: must be a number")

    if not math.isfinite(value):
        raise ValueError(f"Invalid {name}: must be finite")

    if minimum is not None and value < minimum:
        raise ValueError(
            f"Invalid {name}: must be greater than or equal to {minimum}"
        )

    return value


def validate_comparison(comparison):
    check_success(comparison)

    if comparison.get("comparison_scope") != SOURCE_BASED_SCOPE:
        raise ValueError(
            "Invalid comparison: comparison_scope must be "
            f"'{SOURCE_BASED_SCOPE}'"
        )

    if comparison.get("source_code_included") is not True:
        raise ValueError(
            "Invalid comparison: source_code_included must be true"
        )

    graph_truncated = require_boolean(
        comparison, "graph_truncated", "graph_truncated"
    )
    if graph_truncated is not False:
        raise ValueError("Invalid comparison: graph_truncated must be false")

    scan_hash = comparison.get("scan_hash")
    if not isinstance(scan_hash, str) or not scan_hash.strip():
        raise ValueError(
            "Invalid comparison: scan_hash must be a non-empty string"
        )
    scan_hash = scan_hash.strip()

    if comparison.get("tokenizer") != TOKENIZER_NAME:
        raise ValueError(
            f"Invalid comparison: tokenizer must be '{TOKENIZER_NAME}'"
        )

    if comparison.get("tokenizer_method") != TOKENIZER_METHOD:
        raise ValueError(
            "Invalid comparison: tokenizer_method must be "
            f"'{TOKENIZER_METHOD}'"
        )

    baseline_tokens = require_integer(
        comparison, "baseline_tokens", "baseline_tokens", 1
    )
    optimized_tokens = require_integer(
        comparison, "optimized_tokens", "optimized_tokens", 0
    )
    baseline_characters = require_integer(
        comparison, "baseline_characters", "baseline_characters", 0
    )
    optimized_characters = require_integer(
        comparison, "optimized_characters", "optimized_characters", 0
    )
    total_project_file_count = require_integer(
        comparison,
        "total_project_file_count",
        "total_project_file_count",
        1,
    )
    selected_file_count = require_integer(
        comparison, "selected_file_count", "selected_file_count", 1
    )
    if selected_file_count > total_project_file_count:
        raise ValueError(
            "Invalid comparison: selected_file_count cannot exceed "
            "total_project_file_count"
        )

    dependency_count = require_integer(
        comparison, "dependency_count", "dependency_count", 0
    )
    dependent_count = require_integer(
        comparison, "dependent_count", "dependent_count", 0
    )

    profile = comparison.get("profile")
    if profile is not None:
        profile_values = validate_profile(profile)
        expected_counts = {
            "selected_file_count": selected_file_count,
            "dependency_count": dependency_count,
            "dependent_count": dependent_count,
        }
        for field, expected_value in expected_counts.items():
            if profile_values[field] != expected_value:
                raise ValueError(
                    f"Invalid comparison: profile {field} does not match "
                    f"comparison {field}"
                )

    token_reduction = round(
        (baseline_tokens - optimized_tokens) / baseline_tokens * 100,
        2,
    )
    # A real reduction can be negative when the optimized context is larger.
    reported_token_reduction = require_number(
        comparison,
        "token_reduction_percent",
        "token_reduction_percent",
        minimum=None,
    )
    if abs(reported_token_reduction - token_reduction) > PERCENT_TOLERANCE:
        raise ValueError(
            "Invalid comparison: token_reduction_percent is inconsistent "
            f"with baseline/optimized tokens (expected {token_reduction})"
        )

    if "estimated_token_reduction_percent" in comparison:
        estimated_reduction = require_number(
            comparison,
            "estimated_token_reduction_percent",
            "estimated_token_reduction_percent",
            minimum=None,
        )
        if abs(estimated_reduction - token_reduction) > PERCENT_TOLERANCE:
            raise ValueError(
                "Invalid comparison: estimated_token_reduction_percent "
                "is inconsistent with baseline/optimized tokens "
                f"(expected {token_reduction})"
            )

    if baseline_characters == 0:
        character_reduction = 0.0
    else:
        character_reduction = round(
            (baseline_characters - optimized_characters)
            / baseline_characters
            * 100,
            2,
        )
    reported_character_reduction = require_number(
        comparison,
        "character_reduction_percent",
        "character_reduction_percent",
        minimum=None,
    )
    if (
        abs(reported_character_reduction - character_reduction)
        > PERCENT_TOLERANCE
    ):
        raise ValueError(
            "Invalid comparison: character_reduction_percent is "
            "inconsistent with baseline/optimized characters "
            f"(expected {character_reduction})"
        )

    source_loading_duration_ms = require_number(
        comparison,
        "source_loading_duration_ms",
        "source_loading_duration_ms",
        0,
    )
    tokenization_duration_ms = require_number(
        comparison,
        "tokenization_duration_ms",
        "tokenization_duration_ms",
        0,
    )
    optimizer_duration_ms = require_number(
        comparison,
        "benchmark_duration_ms",
        "benchmark_duration_ms",
        0,
    )

    return {
        "comparison_scope": SOURCE_BASED_SCOPE,
        "source_code_included": True,
        "graph_truncated": graph_truncated,
        "scan_hash": scan_hash,
        "tokenizer": TOKENIZER_NAME,
        "tokenizer_method": TOKENIZER_METHOD,
        "baseline_tokens": baseline_tokens,
        "optimized_tokens": optimized_tokens,
        "baseline_characters": baseline_characters,
        "optimized_characters": optimized_characters,
        "total_project_file_count": total_project_file_count,
        "selected_file_count": selected_file_count,
        "dependency_count": dependency_count,
        "dependent_count": dependent_count,
        "token_reduction_percent": token_reduction,
        "character_reduction_percent": character_reduction,
        "source_loading_duration_ms": source_loading_duration_ms,
        "tokenization_duration_ms": tokenization_duration_ms,
        "optimizer_benchmark_duration_ms": optimizer_duration_ms,
    }


def fetch_run(conn, run_id):
    row = conn.execute(
        "SELECT * FROM benchmark_runs WHERE id = ?",
        (run_id,)
    ).fetchone()

    return dict(row) if row else None


@server.tool()
async def run_benchmark(
    project_id: str,
    file_path: str,
    limit: int = 10,
    notes: str = ""
) -> str:
    """
    Run and persist a source-based benchmark from the context optimizer.
    """

    limit = max(1, min(limit, 30))
    started = time.perf_counter()

    try:
        if not OPTIMIZER_PYTHON.exists():
            raise FileNotFoundError("Context Optimizer Python not found")

        if not OPTIMIZER_SERVER.exists():
            raise FileNotFoundError("Context Optimizer server not found")

        async with OptimizerClient() as client:
            comparison = await client.call(
                "compare_context",
                {
                    "project_id": project_id,
                    "file_path": file_path,
                    "limit": limit
                }
            )

        metrics = validate_comparison(comparison)
        created_at = datetime.now(timezone.utc).isoformat()

        conn = connect_db()
        run_id = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            provisional_duration_ms = round(
                (time.perf_counter() - started) * 1000, 2
            )

            record = {
                "project_id": project_id,
                "file_path": file_path,
                "context_limit": limit,
                "baseline_tokens": metrics["baseline_tokens"],
                "optimized_tokens": metrics["optimized_tokens"],
                "reduction_percent": metrics["token_reduction_percent"],
                "selected_file_count": metrics["selected_file_count"],
                "dependency_count": metrics["dependency_count"],
                "dependent_count": metrics["dependent_count"],
                "context_characters": metrics["optimized_characters"],
                "duration_ms": provisional_duration_ms,
                "graph_truncated": int(metrics["graph_truncated"]),
                "notes": notes,
                "created_at": created_at,
                "baseline_characters": metrics["baseline_characters"],
                "optimized_characters": metrics["optimized_characters"],
                "total_project_file_count": metrics[
                    "total_project_file_count"
                ],
                "token_reduction_percent": metrics[
                    "token_reduction_percent"
                ],
                "character_reduction_percent": metrics[
                    "character_reduction_percent"
                ],
                "tokenizer": metrics["tokenizer"],
                "tokenizer_method": metrics["tokenizer_method"],
                "benchmark_duration_ms": provisional_duration_ms,
                "source_loading_duration_ms": metrics[
                    "source_loading_duration_ms"
                ],
                "tokenization_duration_ms": metrics[
                    "tokenization_duration_ms"
                ],
                "scan_hash": metrics["scan_hash"],
                "comparison_scope": metrics["comparison_scope"],
            }

            cursor = conn.execute("""
                INSERT INTO benchmark_runs (
                    project_id, file_path, context_limit,
                    baseline_tokens, optimized_tokens,
                    reduction_percent, selected_file_count,
                    dependency_count, dependent_count,
                    context_characters, duration_ms,
                    graph_truncated, notes, created_at,
                    baseline_characters, optimized_characters,
                    total_project_file_count, token_reduction_percent,
                    character_reduction_percent, tokenizer,
                    tokenizer_method, benchmark_duration_ms,
                    source_loading_duration_ms,
                    tokenization_duration_ms, scan_hash,
                    comparison_scope
                )
                VALUES (
                    :project_id, :file_path, :context_limit,
                    :baseline_tokens, :optimized_tokens,
                    :reduction_percent, :selected_file_count,
                    :dependency_count, :dependent_count,
                    :context_characters, :duration_ms,
                    :graph_truncated, :notes, :created_at,
                    :baseline_characters, :optimized_characters,
                    :total_project_file_count, :token_reduction_percent,
                    :character_reduction_percent, :tokenizer,
                    :tokenizer_method, :benchmark_duration_ms,
                    :source_loading_duration_ms,
                    :tokenization_duration_ms, :scan_hash,
                    :comparison_scope
                )
            """, record)

            run_id = cursor.lastrowid
            duration_ms = round(
                (time.perf_counter() - started) * 1000, 2
            )
            conn.execute("""
                UPDATE benchmark_runs
                SET duration_ms = ?, benchmark_duration_ms = ?
                WHERE id = ?
            """, (duration_ms, duration_ms, run_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        return encode({
            "success": True,
            "run_id": run_id,
            "project_id": project_id,
            "file_path": file_path,
            "metrics": {
                "baseline_tokens": metrics["baseline_tokens"],
                "optimized_tokens": metrics["optimized_tokens"],
                "reduction_percent": metrics["token_reduction_percent"],
                "selected_file_count": metrics["selected_file_count"],
                "dependency_count": metrics["dependency_count"],
                "dependent_count": metrics["dependent_count"],
                "context_characters": metrics["optimized_characters"],
                "duration_ms": duration_ms,
                "graph_truncated": metrics["graph_truncated"],
                "baseline_characters": metrics["baseline_characters"],
                "optimized_characters": metrics["optimized_characters"],
                "total_project_file_count": metrics[
                    "total_project_file_count"
                ],
                "token_reduction_percent": metrics[
                    "token_reduction_percent"
                ],
                "character_reduction_percent": metrics[
                    "character_reduction_percent"
                ],
                "tokenizer": metrics["tokenizer"],
                "tokenizer_method": metrics["tokenizer_method"],
                "benchmark_duration_ms": duration_ms,
                "source_loading_duration_ms": metrics[
                    "source_loading_duration_ms"
                ],
                "tokenization_duration_ms": metrics[
                    "tokenization_duration_ms"
                ],
                "scan_hash": metrics["scan_hash"],
                "comparison_scope": metrics["comparison_scope"],
            },
            "duration_scope": "end_to_end",
            "profile_source": "compare_context_snapshot",
            "data_consistency_note": (
                "Comparison and profile were derived from the same "
                "compare_context snapshot."
            ),
            "comparison_scope": metrics["comparison_scope"],
            "source_code_included": True,
            "scan_hash": metrics["scan_hash"],
            "created_at": created_at
        })

    except Exception as exc:
        return encode({
            "success": False,
            "error": str(exc)
        })


@server.tool()
async def compare_benchmarks(
    first_run_id: int,
    second_run_id: int
) -> str:
    """Compare two saved benchmark runs."""

    conn = connect_db()
    try:
        first = fetch_run(conn, first_run_id)
        second = fetch_run(conn, second_run_id)
    finally:
        conn.close()

    if not first or not second:
        return encode({
            "success": False,
            "error": "One or both benchmark IDs were not found"
        })

    if first["project_id"] != second["project_id"]:
        return encode({
            "success": False,
            "error": "Runs belong to different projects"
        })

    if first["comparison_scope"] != second["comparison_scope"]:
        return encode({
            "success": False,
            "error": (
                "Runs belong to different comparison scopes: "
                f"{scope_label(first['comparison_scope'])} vs "
                f"{scope_label(second['comparison_scope'])}"
            )
        })

    return encode({
        "success": True,
        "first": first,
        "second": second,
        "changes": {
            "baseline_tokens": (
                second["baseline_tokens"] - first["baseline_tokens"]
            ),
            "optimized_tokens": (
                second["optimized_tokens"] - first["optimized_tokens"]
            ),
            "reduction_percentage_points": round(
                second["reduction_percent"] - first["reduction_percent"],
                2
            ),
            "duration_ms": round(
                second["duration_ms"] - first["duration_ms"], 2
            )
        }
    })


@server.tool()
async def get_benchmark_history(
    project_id: str,
    limit: int = 20
) -> str:
    """Get recent benchmark runs for a project."""

    limit = max(1, min(limit, 100))

    conn = connect_db()
    try:
        rows = conn.execute("""
            SELECT * FROM benchmark_runs
            WHERE project_id = ?
            ORDER BY id DESC
            LIMIT ?
        """, (project_id, limit)).fetchall()
    finally:
        conn.close()

    return encode({
        "success": True,
        "project_id": project_id,
        "count": len(rows),
        "results": [dict(row) for row in rows]
    })


REPORT_AGGREGATE_SQL = """
    SELECT
        comparison_scope,
        COUNT(*) AS run_count,
        AVG(baseline_tokens) AS avg_baseline_tokens,
        AVG(optimized_tokens) AS avg_optimized_tokens,
        AVG(reduction_percent) AS avg_reduction_percent,
        MAX(reduction_percent) AS max_reduction_percent,
        MIN(reduction_percent) AS min_reduction_percent,
        AVG(duration_ms) AS avg_duration_ms,
        MAX(created_at) AS latest_run,
        AVG(baseline_characters) AS avg_baseline_characters,
        AVG(optimized_characters) AS avg_optimized_characters,
        AVG(total_project_file_count) AS avg_total_project_file_count,
        AVG(token_reduction_percent) AS avg_token_reduction_percent,
        MAX(token_reduction_percent) AS max_token_reduction_percent,
        MIN(token_reduction_percent) AS min_token_reduction_percent,
        AVG(character_reduction_percent)
            AS avg_character_reduction_percent,
        MAX(character_reduction_percent)
            AS max_character_reduction_percent,
        MIN(character_reduction_percent)
            AS min_character_reduction_percent,
        AVG(benchmark_duration_ms) AS avg_benchmark_duration_ms,
        AVG(source_loading_duration_ms)
            AS avg_source_loading_duration_ms,
        AVG(tokenization_duration_ms)
            AS avg_tokenization_duration_ms
    FROM benchmark_runs
    WHERE project_id = ?
"""

REPORT_ROUNDED_FIELDS = (
    "avg_baseline_tokens",
    "avg_optimized_tokens",
    "avg_reduction_percent",
    "avg_duration_ms",
    "avg_baseline_characters",
    "avg_optimized_characters",
    "avg_total_project_file_count",
    "avg_token_reduction_percent",
    "avg_character_reduction_percent",
    "avg_benchmark_duration_ms",
    "avg_source_loading_duration_ms",
    "avg_tokenization_duration_ms",
)


def build_report(conn, project_id, row):
    report = dict(row)

    if report["comparison_scope"] is None:
        latest = conn.execute("""
            SELECT tokenizer, tokenizer_method, scan_hash
            FROM benchmark_runs
            WHERE project_id = ? AND comparison_scope IS NULL
            ORDER BY id DESC
            LIMIT 1
        """, (project_id,)).fetchone()
    else:
        latest = conn.execute("""
            SELECT tokenizer, tokenizer_method, scan_hash
            FROM benchmark_runs
            WHERE project_id = ? AND comparison_scope = ?
            ORDER BY id DESC
            LIMIT 1
        """, (project_id, report["comparison_scope"])).fetchone()

    report["tokenizer"] = latest["tokenizer"] if latest else None
    report["tokenizer_method"] = (
        latest["tokenizer_method"] if latest else None
    )
    report["scan_hash"] = latest["scan_hash"] if latest else None

    for key in REPORT_ROUNDED_FIELDS:
        if report[key] is not None:
            report[key] = round(report[key], 2)

    return report


@server.tool()
async def get_benchmark_report(
    project_id: str,
    comparison_scope: str | None = None
) -> str:
    """
    Return aggregate benchmark statistics grouped by comparison scope.
    If no scope is supplied and multiple scopes exist, reports are
    returned separately so legacy and source-based runs are never mixed.
    """

    scope_filter = None
    if comparison_scope is not None:
        if (
            not isinstance(comparison_scope, str)
            or not comparison_scope.strip()
        ):
            return encode({
                "success": False,
                "error": (
                    "comparison_scope must be a non-empty string or null"
                )
            })
        scope_filter = comparison_scope.strip()

    conn = connect_db()
    try:
        if scope_filter is not None:
            if scope_filter in (LEGACY_SCOPE_KEY, "legacy"):
                rows = conn.execute(
                    REPORT_AGGREGATE_SQL
                    + " AND comparison_scope IS NULL"
                    + " GROUP BY comparison_scope",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    REPORT_AGGREGATE_SQL
                    + " AND comparison_scope = ?"
                    + " GROUP BY comparison_scope",
                    (project_id, scope_filter),
                ).fetchall()
        else:
            rows = conn.execute(
                REPORT_AGGREGATE_SQL
                + " GROUP BY comparison_scope"
                + " ORDER BY comparison_scope IS NOT NULL,"
                + " comparison_scope",
                (project_id,),
            ).fetchall()

        reports = [
            build_report(conn, project_id, row)
            for row in rows
        ]
    finally:
        conn.close()

    if not reports:
        return encode({
            "success": True,
            "project_id": project_id,
            "message": "No benchmark runs found",
            "run_count": 0
        })

    if scope_filter is not None or len(reports) == 1:
        return encode({
            "success": True,
            "project_id": project_id,
            "report": reports[0]
        })

    return encode({
        "success": True,
        "project_id": project_id,
        "message": (
            "Multiple comparison scopes found; reports are separated "
            "by scope and are not combined."
        ),
        "report": None,
        "reports_by_scope": {
            scope_label(report["comparison_scope"]): report
            for report in reports
        }
    })


if __name__ == "__main__":
    asyncio.run(server.run_stdio_async())
