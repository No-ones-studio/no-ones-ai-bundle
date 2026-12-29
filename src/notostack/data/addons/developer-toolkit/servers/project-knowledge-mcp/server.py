
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

from mcp.server.mcpserver import MCPServer


# ============================================================
# Configuration
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "project_knowledge.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)

mcp = MCPServer(
    name="project-knowledge",
    version="1.0.0",
    instructions=(
        "Persistent project knowledge management. "
        "Store and retrieve project architecture, file knowledge, "
        "dependencies and architectural decisions. "
        "This server does not read or modify project files."
    ),
)

# ============================================================
# Database
# ============================================================

def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def initialize_database():
    with get_connection() as conn:
        conn.execute("PRAGMA journal_mode = WAL")

        conn.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            root_path TEXT DEFAULT '',
            description TEXT DEFAULT '',
            technologies TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(project_id, category, title),
            FOREIGN KEY(project_id)
                REFERENCES projects(project_id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS file_knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            file_path TEXT NOT NULL,
            summary TEXT NOT NULL,
            purpose TEXT DEFAULT '',
            technologies TEXT DEFAULT '',
            last_reviewed TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(project_id, file_path),
            FOREIGN KEY(project_id)
                REFERENCES projects(project_id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS file_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            source_file TEXT NOT NULL,
            target_file TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            description TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(
                project_id,
                source_file,
                target_file,
                relation_type
            ),
            FOREIGN KEY(project_id)
                REFERENCES projects(project_id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS architecture_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            title TEXT NOT NULL,
            context TEXT NOT NULL,
            decision TEXT NOT NULL,
            consequences TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'accepted',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(project_id)
                REFERENCES projects(project_id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_knowledge_project
        ON knowledge(project_id);

        CREATE INDEX IF NOT EXISTS idx_file_knowledge_project
        ON file_knowledge(project_id);

        CREATE INDEX IF NOT EXISTS idx_relations_source
        ON file_relations(project_id, source_file);

        CREATE INDEX IF NOT EXISTS idx_decisions_project
        ON architecture_decisions(project_id);
        """)


# ============================================================
# Helpers
# ============================================================

def require_project(conn, project_id: str):
    row = conn.execute(
        "SELECT project_id FROM projects WHERE project_id = ?",
        (project_id,)
    ).fetchone()

    if not row:
        raise ValueError(f"Project not found: {project_id}")


def clean_text(value: str, field: str, max_length: int = 50000):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} cannot be empty")

    value = value.strip()

    if len(value) > max_length:
        raise ValueError(f"{field} exceeds {max_length} characters")

    return value


def normalize_file_path(value: str):
    value = clean_text(value, "file_path", 2000)
    value = value.replace("\\", "/")

    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError("file_path must be relative to project root")

    parts = value.split("/")

    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("Invalid relative file path")

    return "/".join(parts)


def rows_to_dict(rows):
    return [dict(row) for row in rows]


# ============================================================
# 1. Register Project
# ============================================================

@mcp.tool()
def register_project(
    project_id: str,
    name: str,
    root_path: str = "",
    description: str = "",
    technologies: str = "",
) -> dict:
    """Register a project in the knowledge database."""

    project_id = clean_text(project_id, "project_id", 200)
    name = clean_text(name, "name", 300)

    timestamp = now()

    with get_connection() as conn:
        existing = conn.execute(
            "SELECT id FROM projects WHERE project_id = ?",
            (project_id,)
        ).fetchone()

        if existing:
            return {
                "success": False,
                "duplicate": True,
                "project_id": project_id,
                "message": "Project already exists. Use update_project."
            }

        conn.execute("""
            INSERT INTO projects (
                project_id, name, root_path, description,
                technologies, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            project_id, name, root_path.strip(),
            description.strip(), technologies.strip(),
            timestamp, timestamp
        ))

    return {
        "success": True,
        "project_id": project_id,
        "message": "Project registered."
    }


# ============================================================
# 2. Update Project
# ============================================================

@mcp.tool()
def update_project(
    project_id: str,
    name: str = "",
    root_path: str = "",
    description: str = "",
    technologies: str = "",
) -> dict:
    """Update project metadata. Empty fields remain unchanged."""

    with get_connection() as conn:
        require_project(conn, project_id)

        conn.execute("""
            UPDATE projects
            SET
                name = CASE WHEN ? != '' THEN ? ELSE name END,
                root_path = CASE WHEN ? != '' THEN ? ELSE root_path END,
                description = CASE WHEN ? != '' THEN ? ELSE description END,
                technologies = CASE WHEN ? != '' THEN ? ELSE technologies END,
                updated_at = ?
            WHERE project_id = ?
        """, (
            name, name,
            root_path, root_path,
            description, description,
            technologies, technologies,
            now(), project_id
        ))

    return {"success": True, "project_id": project_id}


# ============================================================
# 3. Project Overview
# ============================================================

@mcp.tool()
def get_project_overview(project_id: str) -> dict:
    """Get project metadata and a compact knowledge overview."""

    with get_connection() as conn:
        require_project(conn, project_id)

        project = conn.execute(
            "SELECT * FROM projects WHERE project_id = ?",
            (project_id,)
        ).fetchone()

        counts = {}

        for table in (
            "knowledge",
            "file_knowledge",
            "file_relations",
            "architecture_decisions",
        ):
            counts[table] = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id = ?",
                (project_id,)
            ).fetchone()[0]

        return {
            "success": True,
            "project": dict(project),
            "statistics": counts
        }


# ============================================================
# 4. Save Project Knowledge
# ============================================================

@mcp.tool()
def save_project_knowledge(
    project_id: str,
    category: str,
    title: str,
    content: str,
    tags: str = "",
) -> dict:
    """Save or update general project knowledge."""

    category = clean_text(category, "category", 100)
    title = clean_text(title, "title", 300)
    content = clean_text(content, "content")

    timestamp = now()

    with get_connection() as conn:
        require_project(conn, project_id)

        conn.execute("""
            INSERT INTO knowledge (
                project_id, category, title, content,
                tags, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, category, title)
            DO UPDATE SET
                content = excluded.content,
                tags = excluded.tags,
                updated_at = excluded.updated_at
        """, (
            project_id, category, title, content,
            tags.strip(), timestamp, timestamp
        ))

        row = conn.execute("""
            SELECT id FROM knowledge
            WHERE project_id = ? AND category = ? AND title = ?
        """, (project_id, category, title)).fetchone()

    return {
        "success": True,
        "knowledge_id": row["id"],
        "message": "Knowledge saved."
    }


# ============================================================
# 5. Search Project Knowledge
# ============================================================

@mcp.tool()
def search_project_knowledge(
    project_id: str,
    keyword: str,
    category: str = "",
    limit: int = 10,
) -> dict:
    """Search project knowledge by keyword and optional category."""

    keyword = clean_text(keyword, "keyword", 500)
    limit = max(1, min(int(limit), 50))

    pattern = f"%{keyword}%"

    with get_connection() as conn:
        require_project(conn, project_id)

        rows = conn.execute("""
            SELECT id, category, title, content, tags, updated_at
            FROM knowledge
            WHERE project_id = ?
              AND (
                title LIKE ?
                OR content LIKE ?
                OR tags LIKE ?
              )
              AND (? = '' OR category = ?)
            ORDER BY updated_at DESC
            LIMIT ?
        """, (
            project_id, pattern, pattern, pattern,
            category, category, limit
        )).fetchall()

    return {
        "count": len(rows),
        "results": rows_to_dict(rows)
    }


# ============================================================
# 6. Save File Knowledge
# ============================================================

@mcp.tool()
def update_file_knowledge(
    project_id: str,
    file_path: str,
    summary: str,
    purpose: str = "",
    technologies: str = "",
) -> dict:
    """Save or update knowledge about a project file."""

    file_path = normalize_file_path(file_path)
    summary = clean_text(summary, "summary")

    timestamp = now()

    with get_connection() as conn:
        require_project(conn, project_id)

        conn.execute("""
            INSERT INTO file_knowledge (
                project_id, file_path, summary, purpose,
                technologies, last_reviewed, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, file_path)
            DO UPDATE SET
                summary = excluded.summary,
                purpose = excluded.purpose,
                technologies = excluded.technologies,
                last_reviewed = excluded.last_reviewed,
                updated_at = excluded.updated_at
        """, (
            project_id, file_path, summary, purpose.strip(),
            technologies.strip(), timestamp, timestamp
        ))

        row = conn.execute("""
            SELECT id FROM file_knowledge
            WHERE project_id = ? AND file_path = ?
        """, (project_id, file_path)).fetchone()

    return {
        "success": True,
        "file_knowledge_id": row["id"],
        "file_path": file_path
    }


# ============================================================
# 7. Get File Knowledge
# ============================================================

@mcp.tool()
def get_file_knowledge(
    project_id: str,
    file_path: str,
) -> dict:
    """Retrieve stored knowledge about one project file."""

    file_path = normalize_file_path(file_path)

    with get_connection() as conn:
        require_project(conn, project_id)

        row = conn.execute("""
            SELECT *
            FROM file_knowledge
            WHERE project_id = ? AND file_path = ?
        """, (project_id, file_path)).fetchone()

    if not row:
        return {
            "success": False,
            "found": False,
            "file_path": file_path
        }

    return {
        "success": True,
        "found": True,
        "file": dict(row)
    }


# ============================================================
# 8. Record File Relationship
# ============================================================

@mcp.tool()
def record_file_relation(
    project_id: str,
    source_file: str,
    target_file: str,
    relation_type: str,
    description: str = "",
) -> dict:
    """Record a relationship between two project files."""

    source_file = normalize_file_path(source_file)
    target_file = normalize_file_path(target_file)
    relation_type = clean_text(relation_type, "relation_type", 100)

    with get_connection() as conn:
        require_project(conn, project_id)

        conn.execute("""
            INSERT INTO file_relations (
                project_id, source_file, target_file,
                relation_type, description, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(
                project_id, source_file, target_file, relation_type
            )
            DO UPDATE SET description = excluded.description
        """, (
            project_id, source_file, target_file,
            relation_type, description.strip(), now()
        ))

    return {
        "success": True,
        "source_file": source_file,
        "target_file": target_file,
        "relation_type": relation_type
    }


# ============================================================
# 9. Search Related Files
# ============================================================

@mcp.tool()
def search_related_files(
    project_id: str,
    file_path: str,
    limit: int = 20,
) -> dict:
    """Find files connected to a given file in either direction."""

    file_path = normalize_file_path(file_path)
    limit = max(1, min(int(limit), 1000))

    with get_connection() as conn:
        require_project(conn, project_id)

        rows = conn.execute("""
            SELECT *
            FROM file_relations
            WHERE project_id = ?
              AND (source_file = ? OR target_file = ?)
            ORDER BY created_at DESC
            LIMIT ?
        """, (project_id, file_path, file_path, limit)).fetchall()

    return {
        "count": len(rows),
        "results": rows_to_dict(rows)
    }


# ============================================================
# 10. Record Architecture Decision
# ============================================================

@mcp.tool()
def record_architecture_decision(
    project_id: str,
    title: str,
    context: str,
    decision: str,
    consequences: str = "",
    status: str = "accepted",
) -> dict:
    """Record an architectural decision."""

    title = clean_text(title, "title", 300)
    context = clean_text(context, "context")
    decision = clean_text(decision, "decision")

    allowed = {"proposed", "accepted", "rejected", "superseded"}

    if status not in allowed:
        raise ValueError(f"status must be one of: {sorted(allowed)}")

    timestamp = now()

    with get_connection() as conn:
        require_project(conn, project_id)

        cursor = conn.execute("""
            INSERT INTO architecture_decisions (
                project_id, title, context, decision,
                consequences, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            project_id, title, context, decision,
            consequences.strip(), status, timestamp, timestamp
        ))

        decision_id = cursor.lastrowid

    return {
        "success": True,
        "decision_id": decision_id,
        "status": status
    }


# ============================================================
# 11. Get Architecture Decisions
# ============================================================

@mcp.tool()
def get_architecture_decisions(
    project_id: str,
    status: str = "",
    limit: int = 20,
) -> dict:
    """Retrieve architecture decisions, optionally filtered by status."""

    limit = max(1, min(int(limit), 100))

    allowed = {"", "proposed", "accepted", "rejected", "superseded"}

    if status not in allowed:
        raise ValueError(f"Invalid status: {status}")

    with get_connection() as conn:
        require_project(conn, project_id)

        rows = conn.execute("""
            SELECT *
            FROM architecture_decisions
            WHERE project_id = ?
              AND (? = '' OR status = ?)
            ORDER BY updated_at DESC
            LIMIT ?
        """, (project_id, status, status, limit)).fetchall()

    return {
        "count": len(rows),
        "results": rows_to_dict(rows)
    }


# ============================================================
# Startup
# ============================================================

initialize_database()


if __name__ == "__main__":
    import asyncio
    asyncio.run(mcp.run_stdio_async())