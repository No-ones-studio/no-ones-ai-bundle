
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import zlib

from mcp.server.mcpserver import MCPServer


# ============================================================
# MCP SERVER
# ============================================================

mcp = MCPServer(
    name="Error Diagnostics MCP",
    instructions=(
        "Centralized error recording, classification, history, "
        "deduplication and storage management. "
        "Before analyzing a reported error, search this project's VERIFIED "
        "error knowledge first. Use verified matches only as established fixes; "
        "treat pending or failed knowledge as unverified context. "
        "Never mark knowledge verified unless the proposed fix was actually "
        "executed and a successful result was observed. "
        "This server never executes shell commands or modifies project files."
    ),
)


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "errors.db"

MAX_STORAGE_MB = 500
CLEANUP_TRIGGER_MB = 450
CLEANUP_TARGET_MB = 250

MAX_RAW_ERROR_BYTES = 1 * 1024 * 1024
MAX_SUMMARY_CHARS = 500
MAX_SEARCH_RESULTS = 50
MAX_INPUT_CHARS = 2_000_000

DATA_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# DATABASE
# ============================================================

def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database():
    with get_connection() as conn:
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA journal_mode = DELETE")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS errors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL,
                source TEXT NOT NULL,
                category TEXT NOT NULL,
                severity TEXT NOT NULL,
                fingerprint TEXT NOT NULL UNIQUE,
                summary TEXT NOT NULL,
                raw_blob BLOB,
                occurrences INTEGER NOT NULL DEFAULT 1,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                suggested_action TEXT
            )
        """)

        # Automatic schema migration: error knowledge fields.
        existing_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(errors)"
            ).fetchall()
        }

        migrations = {
            "root_cause": "ALTER TABLE errors ADD COLUMN root_cause TEXT",
            "resolution": "ALTER TABLE errors ADD COLUMN resolution TEXT",
            "verification": "ALTER TABLE errors ADD COLUMN verification TEXT",
            "knowledge_updated_at": (
                "ALTER TABLE errors ADD COLUMN knowledge_updated_at TEXT"
            ),
            "knowledge_status": (
                "ALTER TABLE errors ADD COLUMN knowledge_status "
                "TEXT NOT NULL DEFAULT 'pending'"
            ),
        }

        for column, sql in migrations.items():
            if column not in existing_columns:
                conn.execute(sql)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_errors_project
            ON errors(project_id)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_errors_category
            ON errors(category)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_errors_last_seen
            ON errors(last_seen)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_errors_knowledge_updated
            ON errors(knowledge_updated_at)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_errors_knowledge_status_updated
            ON errors(knowledge_status, knowledge_updated_at)
        """)


initialize_database()


# ============================================================
# SECURITY AND INPUT NORMALIZATION
# ============================================================

SECRET_PATTERNS = [
    (
        re.compile(
            r'(?i)([\w-]{0,40}(?:api[_-]?key|access[_-]?key|token|secret|passwd|password)[\w-]{0,40})'
            r'["\']?\s*[:=]\s*["\']?(?!\[REDACTED)([^\s,"\']+)'
        ),
        r'\1=[REDACTED]'
    ),
    (
        re.compile(r'(?i)(authorization["\']?\s*[:=]\s*["\']?)(basic|bearer|token)\s+[^\s,"\']+'),
        r'\1\2 [REDACTED]'
    ),
    (
        re.compile(r'(?i)\b([a-z][a-z0-9+.-]{0,20}://[^\s:/@]{0,200}):[^\s/@]{1,200}@'),
        r'\1:[REDACTED]@'
    ),
    (
        re.compile(r'\b(?:gh[pousr]_|github_pat_|sk-|xox[abprs]-|AKIA)[A-Za-z0-9_-]{8,}'),
        '[REDACTED]'
    ),
    (
        re.compile(r'(?i)Bearer\s+[A-Za-z0-9._~+/=-]+'),
        'Bearer [REDACTED]'
    ),
    (
        re.compile(
            r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?'
            r'-----END [A-Z ]*PRIVATE KEY-----',
            re.DOTALL
        ),
        '[PRIVATE KEY REDACTED]'
    ),
]


def sanitize_text(value: str) -> str:
    text = value[:MAX_INPUT_CHARS]

    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)

    return text


def normalize_fingerprint(text: str) -> str:
    normalized = re.sub(r'\s+', ' ', text.strip().lower())
    return normalized


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def storage_size_bytes() -> int:
    total = 0

    for path in DATA_DIR.iterdir():
        if path.is_file():
            total += path.stat().st_size

    return total


def storage_size_mb() -> float:
    return round(storage_size_bytes() / (1024 * 1024), 2)


# ============================================================
# ERROR CLASSIFICATION
# ============================================================

ERROR_RULES = [
    (
        "network",
        ["connection refused", "connection reset", "timed out",
         "timeout", "dns", "name resolution", "network unreachable"]
    ),
    (
        "filesystem",
        ["filenotfounderror", "file not found", "access is denied",
         "permission denied", "directory not found", "no such file"]
    ),
    (
        "dependency",
        ["modulenotfounderror", "no module named",
         "module not found", "cannot find module",
         "package not found", "dependency conflict"]
    ),
    (
        "configuration",
        ["jsondecodeerror", "invalid json", "invalid configuration",
         "configuration error", "syntaxerror"]
    ),
    (
        "build",
        ["compilation failed", "compiler error", "hardhaterror",
         "solidity error", "build failed"]
    ),
    (
        "database",
        ["sqlite", "database is locked", "integrityerror",
         "operationalerror"]
    ),
    (
        "memory",
        ["outofmemoryerror", "memoryerror", "out of memory"]
    ),
    (
        "runtime",
        ["typeerror", "referenceerror", "attributeerror",
         "valueerror", "runtimeerror", "exception"]
    ),
    (
        "mcp",
        ["mcp error", "tool execution failed",
         "server disconnected", "connection closed"]
    ),
    (
        "shell",
        ["powershell", "command not found", "is not recognized",
         "exit code", "command failed", "cmdlet"]
    ),
]


def classify_error(text: str, source: str) -> str:
    lowered = text.lower()

    for category, keywords in ERROR_RULES:
        if any(keyword in lowered for keyword in keywords):
            return category

    source_lower = source.lower()

    if source_lower in {"powershell", "cmd", "shell"}:
        return "shell"

    if source_lower in {"python", "node", "javascript"}:
        return "runtime"

    return "unknown"


def detect_severity(text: str) -> str:
    lowered = text.lower()

    critical_keywords = [
        "data corruption",
        "database corrupted",
        "security breach",
        "private key exposed",
        "critical failure",
    ]

    high_keywords = [
        "fatal error",
        "out of memory",
        "permission denied",
        "connection refused",
    ]

    if any(item in lowered for item in critical_keywords):
        return "critical"

    if any(item in lowered for item in high_keywords):
        return "high"

    return "medium"


def suggest_action(category: str) -> str:
    suggestions = {
        "network": "Check connectivity, DNS, endpoint availability and timeout settings.",
        "filesystem": "Verify the file path, permissions and directory existence.",
        "dependency": "Check package installation, versions and dependency compatibility.",
        "configuration": "Validate configuration syntax, schema and required values.",
        "build": "Inspect the first compiler error and related source location.",
        "database": "Check database integrity, locking and transaction state.",
        "memory": "Inspect memory consumption and dataset or process size.",
        "runtime": "Inspect the exception type, traceback and failing operation.",
        "mcp": "Check MCP server status, tool registration and communication.",
        "shell": "Check command syntax, execution policy, working directory and exit code.",
        "unknown": "Inspect the original error output and collect additional context.",
    }

    return suggestions.get(category, suggestions["unknown"])


# ============================================================
# STORAGE CLEANUP
# ============================================================


def cleanup_storage(force: bool = False) -> dict:
    """
    Reduce database storage toward CLEANUP_TARGET_MB.

    Priority:
    1. Remove oldest raw logs in small batches.
    2. Remove oldest low-priority records only if necessary.
    3. Preserve high and critical records as long as possible.
    """

    current_size = storage_size_bytes()
    trigger_bytes = CLEANUP_TRIGGER_MB * 1024 * 1024
    target_bytes = CLEANUP_TARGET_MB * 1024 * 1024

    if not force and current_size < trigger_bytes:
        return {
            "cleanup_performed": False,
            "reason": "Cleanup threshold not reached.",
            "storage_mb": round(current_size / (1024 * 1024), 2),
        }

    raw_logs_removed = 0
    records_removed = 0

    with get_connection() as conn:

        # Phase 1: Remove oldest raw logs in batches.
        while storage_size_bytes() > target_bytes:

            rows = conn.execute("""
                SELECT id
                FROM errors
                WHERE raw_blob IS NOT NULL
                ORDER BY last_seen ASC
                LIMIT 25
            """).fetchall()

            if not rows:
                break

            for row in rows:
                conn.execute(
                    "UPDATE errors SET raw_blob = NULL WHERE id = ?",
                    (row["id"],)
                )

            raw_logs_removed += len(rows)
            conn.commit()

            # Reclaim unused SQLite pages.
            conn.execute("VACUUM")

        # Phase 2: Remove old records only if still necessary.
        while storage_size_bytes() > target_bytes:

            rows = conn.execute("""
                SELECT id
                FROM errors
                ORDER BY
                    CASE
                        WHEN knowledge_status = 'verified' THEN 3
                        WHEN knowledge_status = 'pending'
                             AND root_cause IS NOT NULL
                             AND resolution IS NOT NULL THEN 2
                        WHEN knowledge_status = 'failed' THEN 1
                        ELSE 0
                    END ASC,
                    CASE severity
                        WHEN 'low' THEN 0
                        WHEN 'medium' THEN 1
                        WHEN 'high' THEN 2
                        WHEN 'critical' THEN 3
                        ELSE 4
                    END ASC,
                    CASE status
                        WHEN 'resolved' THEN 0
                        WHEN 'ignored' THEN 1
                        WHEN 'open' THEN 2
                        WHEN 'investigating' THEN 3
                        ELSE 4
                    END ASC,
                    last_seen ASC
                LIMIT 100
            """).fetchall()

            if not rows:
                break

            for row in rows:
                conn.execute(
                    "DELETE FROM errors WHERE id = ?",
                    (row["id"],)
                )

            records_removed += len(rows)
            conn.commit()

            conn.execute("VACUUM")

    final_size = storage_size_bytes()

    return {
        "cleanup_performed": True,
        "storage_before_mb": round(current_size / (1024 * 1024), 2),
        "storage_after_mb": round(final_size / (1024 * 1024), 2),
        "target_mb": CLEANUP_TARGET_MB,
        "target_reached": final_size <= target_bytes,
        "raw_logs_removed": raw_logs_removed,
        "records_removed": records_removed,
    }



# ============================================================
# TOOL 1: RECORD ERROR
# ============================================================


@mcp.tool()
def record_error(
    project_id: str,
    source: str,
    error_text: str,
) -> dict:
    """
    Record and classify an error from any tool or runtime.

    Enforces the configured storage limit.
    Does not execute commands or modify project files.
    """

    project_id = project_id.strip()[:256]
    source = source.strip().lower()[:64]

    if not project_id or not source or not error_text.strip():
        return {
            "success": False,
            "error_code": "INVALID_PARAMETER",
            "message": "Project, source and error text are required.",
        }

    safe_text = sanitize_text(error_text)

    if not safe_text.strip():
        return {
            "success": False,
            "error_code": "INVALID_ERROR_TEXT",
            "message": "No usable error information was provided.",
        }

    if len(safe_text.encode("utf-8")) > MAX_RAW_ERROR_BYTES:
        safe_text = safe_text.encode("utf-8")[:MAX_RAW_ERROR_BYTES].decode(
            "utf-8", errors="ignore"
        )

    category = classify_error(safe_text, source)
    severity = detect_severity(safe_text)

    first_line = next(
        (line.strip() for line in safe_text.splitlines() if line.strip()),
        "Unknown error"
    )

    summary = first_line[:MAX_SUMMARY_CHARS]
    suggested_action = suggest_action(category)

    fingerprint_source = (
        project_id + "|" + source + "|" + normalize_fingerprint(safe_text)
    )

    fingerprint = hashlib.sha256(
        fingerprint_source.encode("utf-8")
    ).hexdigest()

    now = utc_now()
    compressed = zlib.compress(safe_text.encode("utf-8"), level=6)

    max_bytes = MAX_STORAGE_MB * 1024 * 1024
    safety_margin = 2 * 1024 * 1024

    # Check for duplicate before reserving storage.
    with get_connection() as conn:

        existing = conn.execute(
            "SELECT id FROM errors WHERE fingerprint = ?",
            (fingerprint,)
        ).fetchone()

        if existing:
            conn.execute("""
                UPDATE errors
                SET occurrences = occurrences + 1,
                    last_seen = ?,
                    status = 'open'
                WHERE id = ?
            """, (now, existing["id"]))

            error_id = existing["id"]
            duplicate = True

        else:
            duplicate = False
            error_id = None

    # New records require storage reservation.
    if not duplicate:

        projected_size = (
            storage_size_bytes() + len(compressed) + safety_margin
        )

        if (
            storage_size_bytes() >= CLEANUP_TRIGGER_MB * 1024 * 1024
            or projected_size > max_bytes
        ):
            cleanup_storage(force=True)

        current_size = storage_size_bytes()
        projected_size = current_size + len(compressed) + safety_margin

        if projected_size > max_bytes:
            return {
                "success": False,
                "error_code": "STORAGE_LIMIT_REACHED",
                "message": (
                    "Cannot record this error because the storage limit "
                    "would be exceeded. Cleanup could not free enough space."
                ),
                "storage_mb": round(current_size / (1024 * 1024), 2),
                "maximum_mb": MAX_STORAGE_MB,
            }

        with get_connection() as conn:

            # Recheck duplicate before inserting.
            existing = conn.execute(
                "SELECT id FROM errors WHERE fingerprint = ?",
                (fingerprint,)
            ).fetchone()

            if existing:
                conn.execute("""
                    UPDATE errors
                    SET occurrences = occurrences + 1,
                        last_seen = ?,
                        status = 'open'
                    WHERE id = ?
                """, (now, existing["id"]))

                error_id = existing["id"]
                duplicate = True

            else:
                cursor = conn.execute("""
                    INSERT INTO errors (
                        project_id,
                        source,
                        category,
                        severity,
                        fingerprint,
                        summary,
                        raw_blob,
                        first_seen,
                        last_seen,
                        suggested_action
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    project_id,
                    source,
                    category,
                    severity,
                    fingerprint,
                    summary,
                    compressed,
                    now,
                    now,
                    suggested_action,
                ))

                error_id = cursor.lastrowid

    cleanup_result = None

    if storage_size_bytes() >= CLEANUP_TRIGGER_MB * 1024 * 1024:
        cleanup_result = cleanup_storage()

    return {
        "success": True,
        "error_id": error_id,
        "duplicate": duplicate,
        "project_id": project_id,
        "source": source,
        "category": category,
        "severity": severity,
        "summary": summary,
        "suggested_action": suggested_action,
        "cleanup": cleanup_result,
    }



# ============================================================
# TOOL 2: SEARCH ERROR HISTORY
# ============================================================

@mcp.tool()
def search_errors(
    project_id: str = "",
    category: str = "",
    keyword: str = "",
    limit: int = 20,
) -> dict:
    """
    Search historical errors using project, category or summary keyword.
    """

    limit = max(1, min(limit, MAX_SEARCH_RESULTS))

    query = "SELECT * FROM errors WHERE 1=1"
    params = []

    if project_id.strip():
        query += " AND project_id = ?"
        params.append(project_id.strip()[:256])

    if category.strip():
        query += " AND category = ?"
        params.append(category.strip().lower())

    if keyword.strip():
        query += " AND summary LIKE ?"
        params.append(f"%{keyword.strip()[:200]}%")

    query += " ORDER BY last_seen DESC LIMIT ?"
    params.append(limit)

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()

    results = []

    for row in rows:
        results.append({
            "error_id": row["id"],
            "project_id": row["project_id"],
            "source": row["source"],
            "category": row["category"],
            "severity": row["severity"],
            "summary": row["summary"],
            "occurrences": row["occurrences"],
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "status": row["status"],
            "suggested_action": row["suggested_action"],
            "knowledge_status": row["knowledge_status"],
        })

    return {
        "count": len(results),
        "results": results,
    }


# ============================================================
# TOOL 3: GET ERROR DETAILS
# ============================================================

@mcp.tool()
def get_error(error_id: int) -> dict:
    """
    Retrieve a historical error and its original sanitized output.
    """

    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM errors WHERE id = ?",
            (error_id,)
        ).fetchone()

    if not row:
        return {
            "success": False,
            "error_code": "ERROR_NOT_FOUND",
            "message": "No matching error record was found.",
        }

    raw_text = None

    if row["raw_blob"]:
        raw_text = zlib.decompress(row["raw_blob"]).decode(
            "utf-8", errors="replace"
        )

    return {
        "success": True,
        "error_id": row["id"],
        "project_id": row["project_id"],
        "source": row["source"],
        "category": row["category"],
        "severity": row["severity"],
        "summary": row["summary"],
        "occurrences": row["occurrences"],
        "first_seen": row["first_seen"],
        "last_seen": row["last_seen"],
        "status": row["status"],
        "suggested_action": row["suggested_action"],
        "raw_error": raw_text,
        "raw_error_available": raw_text is not None,
        "root_cause": row["root_cause"],
        "resolution": row["resolution"],
        "verification": row["verification"],
        "knowledge_updated_at": row["knowledge_updated_at"],
        "knowledge_status": row["knowledge_status"],
    }


# ============================================================
# TOOL 4: UPDATE ERROR STATUS
# ============================================================

@mcp.tool()
def update_error_status(error_id: int, status: str) -> dict:
    """Update the lifecycle status of a recorded error."""

    allowed_statuses = {"open", "investigating", "resolved", "ignored"}
    status = status.strip().lower() if isinstance(status, str) else ""

    if status not in allowed_statuses:
        return {
            "success": False,
            "error_code": "INVALID_STATUS",
            "message": "Status must be one of: open, investigating, resolved, ignored.",
            "allowed_statuses": sorted(allowed_statuses),
        }

    with get_connection() as conn:
        cursor = conn.execute(
            "UPDATE errors SET status = ? WHERE id = ?",
            (status, error_id),
        )

    if cursor.rowcount == 0:
        return {
            "success": False,
            "error_code": "ERROR_NOT_FOUND",
            "message": "No matching error record was found.",
        }

    return {
        "success": True,
        "error_id": error_id,
        "status": status,
        "message": "Error status updated successfully.",
    }



# ============================================================
# TOOL 5: UPDATE ERROR KNOWLEDGE
# ============================================================

@mcp.tool()
def update_error_knowledge(
    error_id: int,
    root_cause: str,
    resolution: str,
    verification: str = "",
) -> dict:
    """
    Save a proposed root cause and resolution as PENDING knowledge.
    Saving a description never marks it verified. Use verify_error_knowledge
    only after actually running the fix and observing a successful result.
    """

    root_cause = sanitize_text(root_cause).strip()[:5000]
    resolution = sanitize_text(resolution).strip()[:10000]
    verification = sanitize_text(verification).strip()[:5000]

    if not root_cause or not resolution:
        return {
            "success": False,
            "error_code": "INVALID_KNOWLEDGE",
            "message": "Root cause and resolution are required.",
        }

    now = utc_now()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE errors
            SET root_cause = ?,
                resolution = ?,
                verification = ?,
                knowledge_status = 'pending',
                knowledge_updated_at = ?
            WHERE id = ?
        """, (
            root_cause,
            resolution,
            verification or None,
            now,
            error_id,
        ))

    if cursor.rowcount == 0:
        return {
            "success": False,
            "error_code": "ERROR_NOT_FOUND",
            "message": "No matching error record was found.",
        }

    return {
        "success": True,
        "error_id": error_id,
        "knowledge_status": "pending",
        "knowledge_updated_at": now,
        "message": "Knowledge saved as pending; it is not yet a verified fix.",
    }


# ============================================================
# TOOL 6: VERIFY ERROR KNOWLEDGE
# ============================================================

@mcp.tool()
def verify_error_knowledge(
    error_id: int,
    verification: str,
) -> dict:
    """
    Mark knowledge verified only after the fix was actually executed and
    a successful outcome was observed. Describe the test and observed result.
    This tool records evidence; it does not execute the test.
    """

    verification = sanitize_text(verification).strip()[:5000]

    if not verification:
        return {
            "success": False,
            "error_code": "VERIFICATION_REQUIRED",
            "message": "Describe the executed verification and observed successful result.",
        }

    now = utc_now()

    with get_connection() as conn:
        row = conn.execute(
            "SELECT root_cause, resolution FROM errors WHERE id = ?",
            (error_id,),
        ).fetchone()

        if not row:
            return {
                "success": False,
                "error_code": "ERROR_NOT_FOUND",
                "message": "No matching error record was found.",
            }

        if not row["root_cause"] or not row["resolution"]:
            return {
                "success": False,
                "error_code": "KNOWLEDGE_INCOMPLETE",
                "message": "Save root cause and resolution before verification.",
            }

        conn.execute("""
            UPDATE errors
            SET verification = ?,
                knowledge_status = 'verified',
                knowledge_updated_at = ?
            WHERE id = ?
        """, (verification, now, error_id))

    return {
        "success": True,
        "error_id": error_id,
        "knowledge_status": "verified",
        "knowledge_updated_at": now,
        "message": "Knowledge marked verified. The MCP recorded the supplied evidence; it did not run the test.",
    }


# ============================================================
# TOOL 7: SEARCH ERROR KNOWLEDGE
# ============================================================

@mcp.tool()
def search_error_knowledge(
    project_id: str = "",
    keyword: str = "",
    limit: int = 20,
    knowledge_status: str = "verified",
) -> dict:
    """
    Search documented error knowledge. Defaults to VERIFIED fixes only.
    Set knowledge_status to pending, failed or all to inspect unverified records.
    """

    allowed_knowledge_statuses = {"verified", "pending", "failed", "all"}
    knowledge_status = (
        knowledge_status.strip().lower()
        if isinstance(knowledge_status, str)
        else ""
    )

    if knowledge_status not in allowed_knowledge_statuses:
        return {
            "success": False,
            "error_code": "INVALID_KNOWLEDGE_STATUS",
            "message": "knowledge_status must be verified, pending, failed or all.",
            "allowed_knowledge_statuses": sorted(allowed_knowledge_statuses),
        }

    limit = max(1, min(limit, MAX_SEARCH_RESULTS))

    query = """
        SELECT
            id,
            project_id,
            category,
            severity,
            summary,
            root_cause,
            resolution,
            verification,
            knowledge_updated_at,
            knowledge_status,
            status
        FROM errors
        WHERE root_cause IS NOT NULL
          AND resolution IS NOT NULL
    """

    params = []

    if knowledge_status != "all":
        query += " AND knowledge_status = ?"
        params.append(knowledge_status)

    if project_id.strip():
        query += " AND project_id = ?"
        params.append(project_id.strip()[:256])

    if keyword.strip():
        query += """
            AND (
                summary LIKE ?
                OR root_cause LIKE ?
                OR resolution LIKE ?
                OR verification LIKE ?
            )
        """

        term = f"%{keyword.strip()[:200]}%"
        params.extend([term, term, term, term])

    query += """
        ORDER BY knowledge_updated_at DESC
        LIMIT ?
    """

    params.append(limit)

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()

    results = []

    for row in rows:
        results.append({
            "error_id": row["id"],
            "project_id": row["project_id"],
            "category": row["category"],
            "severity": row["severity"],
            "summary": row["summary"],
            "root_cause": row["root_cause"],
            "resolution": row["resolution"],
            "verification": row["verification"],
            "knowledge_updated_at": row["knowledge_updated_at"],
            "knowledge_status": row["knowledge_status"],
            "status": row["status"],
        })

    return {
        "count": len(results),
        "knowledge_status_filter": knowledge_status,
        "results": results,
    }


# ============================================================
# TOOL 8: STORAGE STATUS
# ============================================================

@mcp.tool()
def storage_status() -> dict:
    """
    Report database size, record count and cleanup thresholds.
    """

    with get_connection() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM errors"
        ).fetchone()[0]

        projects = conn.execute(
            "SELECT COUNT(DISTINCT project_id) FROM errors"
        ).fetchone()[0]

        raw_count = conn.execute("""
            SELECT COUNT(*) FROM errors
            WHERE raw_blob IS NOT NULL
        """).fetchone()[0]

    size = storage_size_mb()

    return {
        "storage_mb": size,
        "maximum_mb": MAX_STORAGE_MB,
        "cleanup_trigger_mb": CLEANUP_TRIGGER_MB,
        "cleanup_target_mb": CLEANUP_TARGET_MB,
        "total_errors": total,
        "total_projects": projects,
        "records_with_raw_logs": raw_count,
        "cleanup_required": size >= CLEANUP_TRIGGER_MB,
    }


# ============================================================
# TOOL 9: MANUAL CLEANUP
# ============================================================

@mcp.tool()
def run_cleanup() -> dict:
    """
    Manually run storage cleanup.
    Only modifies this MCP's own database.
    """

    return cleanup_storage(force=True)


# ============================================================
# START SERVER
# ============================================================

if __name__ == "__main__":
    mcp.run()
