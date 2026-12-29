from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sqlite3
import asyncio
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

from mcp.server.mcpserver import MCPServer


# ============================================================
# Configuration
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "project_graph.db"

SERVER_NAME = "project-graph"
SERVER_VERSION = "1.0.0"

DEFAULT_IGNORED_DIRS = {
    # Version control and IDE
    ".git", ".hg", ".svn", ".idea", ".vscode",

    # Python
    "__pycache__", ".pytest_cache", ".mypy_cache",
    ".venv", "venv", "env",

    # JavaScript dependencies
    "node_modules",

    # Build outputs and generated files
    "dist", "build", "target", "coverage",
    "artifacts", "cache", "types",

    # Frontend caches
    ".next", ".nuxt", ".turbo", ".cache",

    # Third-party dependencies
    "vendor", "Pods", "DerivedData",

    # Project-specific generated data
    "benchmark-results",
}

EXTENSIONS = {
    ".py", ".pyi",
    ".js", ".jsx", ".mjs", ".cjs",
    ".ts", ".tsx", ".mts", ".cts",
    ".sol", ".rs",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx",
}

MAX_FILE_SIZE_KB_DEFAULT = 512
MAX_FILES_DEFAULT = 10000

mcp = MCPServer(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    instructions=(
        "Read-only project dependency graph MCP. "
        "Scan an explicitly supplied project directory, store file metadata "
        "and dependency edges in its own SQLite database, and answer graph "
        "queries without rereading project files. Never modify project files."
    ),
)


# ============================================================
# Database
# ============================================================

def get_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def migrate_scans_schema(conn: sqlite3.Connection) -> None:
    columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(scans)")
    }
    for column in ("truncated", "skipped_large", "skipped_unreadable"):
        if column not in columns:
            conn.execute(f"ALTER TABLE scans ADD COLUMN {column} INTEGER")


def initialize_database() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL,
                root_path TEXT NOT NULL,
                scanned_at TEXT NOT NULL,
                file_count INTEGER NOT NULL DEFAULT 0,
                edge_count INTEGER NOT NULL DEFAULT 0,
                scan_hash TEXT NOT NULL DEFAULT '',
                truncated INTEGER,
                skipped_large INTEGER,
                skipped_unreadable INTEGER,
                UNIQUE(project_id)
            );

            CREATE TABLE IF NOT EXISTS graph_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                extension TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                modified_ns INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                is_entry_point INTEGER NOT NULL DEFAULT 0,
                UNIQUE(project_id, file_path)
            );

            CREATE TABLE IF NOT EXISTS graph_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL,
                source_file TEXT NOT NULL,
                target_file TEXT NOT NULL,
                relation_type TEXT NOT NULL DEFAULT 'imports',
                UNIQUE(project_id, source_file, target_file, relation_type)
            );

            CREATE INDEX IF NOT EXISTS idx_graph_files_project
                ON graph_files(project_id);
            CREATE INDEX IF NOT EXISTS idx_graph_edges_source
                ON graph_edges(project_id, source_file);
            CREATE INDEX IF NOT EXISTS idx_graph_edges_target
                ON graph_edges(project_id, target_file);
            CREATE INDEX IF NOT EXISTS idx_graph_files_path
                ON graph_files(project_id, file_path);
            """
        )
        migrate_scans_schema(conn)


def validate_project_id(project_id: str) -> str:
    value = (project_id or "").strip()
    if not value or len(value) > 128:
        raise ValueError("project_id must contain 1 to 128 characters.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("project_id may contain only letters, numbers, '.', '_' and '-'.")
    return value


def require_scan(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM scans WHERE project_id = ?", (project_id,)
    ).fetchone()
    if row is None:
        raise ValueError(
            f"No graph scan exists for project_id '{project_id}'. Run scan_project first."
        )
    return row


def rows_to_dict(rows):
    return [dict(row) for row in rows]


# ============================================================
# File and dependency parsing
# ============================================================

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_within_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def discover_files(root: Path, max_files: int, max_file_size_kb: int):
    found = []
    skipped_large = 0
    skipped_symlink = 0
    skipped_extension = 0
    skipped_unreadable = 0

    for current, dirs, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)

        # Prune ignored directories and symlinked directories.
        dirs[:] = [
            name for name in dirs
            if name not in DEFAULT_IGNORED_DIRS
            and not (current_path / name).is_symlink()
        ]

        for filename in filenames:
            path = current_path / filename

            if path.is_symlink():
                skipped_symlink += 1
                continue

            if path.suffix.lower() not in EXTENSIONS:
                skipped_extension += 1
                continue

            if not is_within_root(path, root):
                skipped_symlink += 1
                continue

            try:
                stat = path.stat()
            except OSError:
                skipped_unreadable += 1
                continue

            if stat.st_size > max_file_size_kb * 1024:
                skipped_large += 1
                continue

            relative = path.relative_to(root).as_posix()
            found.append((path, relative, stat))

            if len(found) >= max_files:
                return found, {
                    "skipped_large": skipped_large,
                    "skipped_symlink": skipped_symlink,
                    "skipped_extension": skipped_extension,
                    "skipped_unreadable": skipped_unreadable,
                    "truncated": True,
                }

    return found, {
        "skipped_large": skipped_large,
        "skipped_symlink": skipped_symlink,
        "skipped_extension": skipped_extension,
        "skipped_unreadable": skipped_unreadable,
        "truncated": False,
    }




def resolve_import(source_rel: str, import_text: str, language: str, known_paths: set[str]):
    """Resolve a parsed import to a file inside the scanned project."""
    source = Path(source_rel)
    source_dir = source.parent

    raw = (import_text or "").strip().replace("\\", "/")
    if not raw:
        return None

    # Ignore external package and URL imports.
    if raw.startswith(("http://", "https://", "data:", "node:")):
        return None

    candidates: list[str] = []

    def add_file_candidates(base: Path, extensions: tuple[str, ...] = ()):
        base = Path(os.path.normpath(base.as_posix()))
        candidates.append(base.as_posix())

        for extension in extensions:
            candidates.append(Path(base.as_posix() + extension).as_posix())

        index_names = (
            "__init__.py",
            "index.js", "index.jsx", "index.mjs", "index.cjs",
            "index.ts", "index.tsx", "index.mts", "index.cts",
            "mod.rs",
        )

        for index_name in index_names:
            candidates.append((base / index_name).as_posix())

    if language == "python":
        dots = len(raw) - len(raw.lstrip("."))
        module = raw[dots:].replace(".", "/")

        if dots:
            base = source_dir
            for _ in range(max(0, dots - 1)):
                base = base.parent
            bases = [base / module if module else base]
        else:
            module_path = Path(module)
            bases = [source_dir / module_path, module_path]

        for base in bases:
            add_file_candidates(base, (".py", ".pyi"))

    elif language == "rust":
        parts = [part for part in raw.split("::") if part]
        if not parts:
            return None

        if len(parts) == 1 and "::" not in raw:
            module_dir = source_dir
            if source.stem not in {"lib", "main", "mod"}:
                module_dir = source_dir / source.stem

            bases = [module_dir / parts[0], source_dir / parts[0]]

        elif parts[0] == "crate":
            module_parts = parts[1:]
            bases = []
            # `use crate::module::Type` refers to module.rs, not Type.rs.
            for end in range(len(module_parts), 0, -1):
                prefix = module_parts[:end]
                bases.extend([
                    Path("src").joinpath(*prefix),
                    source_dir.joinpath(*prefix),
                    Path(".").joinpath(*prefix),
                ])

        elif parts[0] == "self":
            module_parts = parts[1:]
            bases = [source_dir.joinpath(*module_parts[:end])
                     for end in range(len(module_parts), 0, -1)]

        elif parts[0] == "super":
            parent = source_dir
            index = 0
            while index < len(parts) and parts[index] == "super":
                parent = parent.parent
                index += 1
            module_parts = parts[index:]
            bases = [parent.joinpath(*module_parts[:end])
                     for end in range(len(module_parts), 0, -1)]

        else:
            bases = []
            for end in range(len(parts), 0, -1):
                prefix = parts[:end]
                bases.extend([
                    Path("src").joinpath(*prefix),
                    source_dir.joinpath(*prefix),
                    Path(".").joinpath(*prefix),
                ])

        for base in bases:
            add_file_candidates(base, (".rs",))

    else:
        base_path = Path(raw.lstrip("/") if raw.startswith("/") else raw)

        if raw.startswith("/"):
            bases = [base_path]
        else:
            bases = [source_dir / base_path, base_path]

        if language == "solidity":
            extensions = (".sol",)
        elif language == "c_cpp":
            extensions = (
                ".h", ".hh", ".hpp", ".hxx",
                ".c", ".cc", ".cpp", ".cxx",
            )
        else:
            extensions = (
                ".ts", ".tsx", ".mts", ".cts",
                ".js", ".jsx", ".mjs", ".cjs",
            )

        for base in bases:
            add_file_candidates(base, extensions)

    seen = set()

    for candidate in candidates:
        normalized = Path(os.path.normpath(candidate)).as_posix()

        if normalized in seen:
            continue

        seen.add(normalized)

        if normalized in known_paths and normalized != source_rel:
            return normalized

    return None


def extract_dependencies(path: Path, relative_path: str, known_paths: set[str]):
    """Extract and resolve dependencies from a supported source file."""

    ext = path.suffix.lower()

    language = (
        "python" if ext in {".py", ".pyi"} else
        "javascript" if ext in {".js", ".jsx", ".mjs", ".cjs"} else
        "typescript" if ext in {".ts", ".tsx", ".mts", ".cts"} else
        "solidity" if ext == ".sol" else
        "rust" if ext == ".rs" else
        "c_cpp"
    )

    try:
        source = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []

    imports: list[str] = []

    # Python
    if language == "python":
        try:
            tree = ast.parse(source)

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)

                elif isinstance(node, ast.ImportFrom):
                    prefix = "." * node.level

                    if node.module:
                        imports.append(prefix + node.module)

                    elif node.level:
                        imports.extend(
                            prefix + alias.name
                            for alias in node.names
                        )

        except SyntaxError:
            pass

    # JavaScript / TypeScript
    elif language in {"javascript", "typescript"}:
        patterns = [
            # import x from "./module"
            # export { x } from "./module"
            # import "./module"
            r"""(?:\bimport|\bexport)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']""",

            # require("./module")
            # import("./module")
            r"""\b(?:require|import)\s*\(\s*["']([^"']+)["']\s*\)""",
        ]

        for pattern in patterns:
            imports.extend(re.findall(pattern, source))

    # Solidity
    elif language == "solidity":
        pattern = (
            r"""\bimport\s+"""
            r"""(?:[^;]*?\s+from\s+)?"""
            r"""["']([^"']+)["']"""
            r"""\s*(?:as\s+\w+\s*)?;"""
        )

        imports.extend(re.findall(pattern, source))

    # Rust
    elif language == "rust":
        imports.extend(
            re.findall(
                r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;",
                source,
                flags=re.MULTILINE,
            )
        )

        for use_path in re.findall(
            r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);",
            source,
            flags=re.MULTILINE,
        ):
            use_path = use_path.strip()
            use_path = re.sub(r"::\s*\{.*\}$", "", use_path)
            use_path = re.sub(r"\s+as\s+\w+$", "", use_path)

            if use_path and not use_path.startswith("{"):
                imports.append(use_path)

    # C / C++
    else:
        imports.extend(
            re.findall(
                r'^\s*#\s*include\s*"([^"]+)"',
                source,
                flags=re.MULTILINE,
            )
        )

    edges = set()

    for import_text in imports:
        target = resolve_import(
            relative_path,
            import_text,
            language,
            known_paths,
        )

        if target:
            edges.add((relative_path, target, "imports"))

    return sorted(edges)


_JS_TS_EXTENSIONS = {
    ".js", ".jsx", ".mjs", ".cjs",
    ".ts", ".tsx", ".mts", ".cts",
}

_SOLIDITY_CONTRACT_RE = re.compile(
    r"\b(?:abstract\s+)?contract\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)

_JS_STRING_RE = re.compile(
    r'"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\'|`((?:\\.|[^`\\])*)`',
    re.DOTALL,
)

_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def _strip_c_like_comments(text: str) -> str:
    """Remove // and /* */ comments while preserving string literals."""
    out: list[str] = []
    i = 0
    quote: Optional[str] = None

    while i < len(text):
        ch = text[i]

        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in "\"'`":
            quote = ch
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            i += 2
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue

        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text) and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] in "\r\n":
                    out.append(text[i])
                i += 1
            i += 2
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _js_string_literals(text: str) -> list[str]:
    values: list[str] = []
    for match in _JS_STRING_RE.finditer(text or ""):
        value = next(group for group in match.groups() if group is not None)
        if "${" not in value:
            values.append(value)
    return values


def _find_matching_index(
    text: str,
    open_index: int,
    open_char: str,
    close_char: str,
) -> int:
    if open_index < 0 or open_index >= len(text) or text[open_index] != open_char:
        return -1

    depth = 0
    quote: Optional[str] = None
    i = open_index

    while i < len(text):
        ch = text[i]

        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in "\"'`":
            quote = ch
        elif ch == open_char:
            depth += 1
        elif ch == close_char:
            depth -= 1
            if depth == 0:
                return i

        i += 1

    return -1


def _extract_balanced(
    text: str,
    open_index: int,
    open_char: str = "(",
    close_char: str = ")",
) -> Optional[str]:
    close_index = _find_matching_index(text, open_index, open_char, close_char)
    if close_index == -1:
        return None
    return text[open_index + 1:close_index]


def _first_call_argument(arguments: str) -> str:
    depth = 0
    quote: Optional[str] = None
    i = 0

    while i < len(arguments):
        ch = arguments[i]

        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue

        if ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            return arguments[:i].strip()

        i += 1

    return arguments.strip()


def _infer_project_root(path: Path, relative_path: str) -> Path:
    root = path.resolve()
    for _ in Path(relative_path).parts:
        root = root.parent
    return root


def _collect_solidity_contracts(
    root: Path,
    known_paths: set[str],
) -> dict[str, set[str]]:
    contracts: dict[str, set[str]] = {}

    for relative_path in sorted(known_paths):
        if Path(relative_path).suffix.lower() != ".sol":
            continue

        path = root / Path(relative_path)
        try:
            source = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue

        cleaned = _strip_c_like_comments(source)
        for name in _SOLIDITY_CONTRACT_RE.findall(cleaned):
            contracts.setdefault(name, set()).add(relative_path)

    return contracts


def _resolve_js_module(
    source_rel: str,
    specifier: str,
    known_paths: set[str],
) -> Optional[str]:
    if not specifier or not specifier.startswith("."):
        return None

    direct = resolve_import(source_rel, specifier, "typescript", known_paths)
    if direct:
        return direct

    extensions = (
        ".ts", ".tsx", ".mts", ".cts",
        ".js", ".jsx", ".mjs", ".cjs",
    )
    matched = next(
        (ext for ext in extensions if specifier.endswith(ext)),
        None,
    )
    if matched is None:
        return None

    base = specifier[:-len(matched)]
    for extension in extensions:
        found = resolve_import(
            source_rel,
            base + extension,
            "typescript",
            known_paths,
        )
        if found:
            return found

    return None


def _parse_js_imports(
    cleaned: str,
    source_rel: str,
    known_paths: set[str],
) -> dict[str, tuple[str, str]]:
    imports: dict[str, tuple[str, str]] = {}

    def add_named(entries: str, target_rel: str) -> None:
        for entry in entries.split(","):
            entry = entry.strip()
            if not entry or entry.startswith("type "):
                continue

            if ":" in entry:
                imported, local = (part.strip() for part in entry.split(":", 1))
            else:
                parts = re.split(r"\s+as\s+", entry, maxsplit=1)
                imported = parts[0].strip()
                local = parts[1].strip() if len(parts) > 1 else imported

            if _IDENTIFIER_RE.fullmatch(imported) and _IDENTIFIER_RE.fullmatch(local):
                imports[local] = (target_rel, imported)

    named_pattern = re.compile(
        r"""\bimport\s+(?:type\s+)?\{([^}]*)\}\s+from\s+["']([^"']+)["']""",
        re.DOTALL,
    )
    for entries, specifier in named_pattern.findall(cleaned):
        target = _resolve_js_module(source_rel, specifier, known_paths)
        if target:
            add_named(entries, target)

    default_pattern = re.compile(
        r"""\bimport\s+(?:type\s+)?([A-Za-z_$][\w$]*)"""
        r"""(?:\s*,\s*\{([^}]*)\})?\s+from\s+["']([^"']+)["']""",
        re.DOTALL,
    )
    for default_name, entries, specifier in default_pattern.findall(cleaned):
        target = _resolve_js_module(source_rel, specifier, known_paths)
        if not target:
            continue
        imports[default_name] = (target, "default")
        if entries:
            add_named(entries, target)

    require_pattern = re.compile(
        r"""(?:const|let|var)\s*\{([^}]*)\}\s*=\s*require\s*\(\s*["']([^"']+)["']\s*\)""",
        re.DOTALL,
    )
    for entries, specifier in require_pattern.findall(cleaned):
        target = _resolve_js_module(source_rel, specifier, known_paths)
        if target:
            add_named(entries, target)

    return imports


def _find_js_function_body_brace(cleaned: str, start: int) -> int:
    """Find the body brace after a function signature, skipping return types."""
    i = start
    while i < len(cleaned) and cleaned[i].isspace():
        i += 1

    if i >= len(cleaned):
        return -1
    if cleaned[i] != ":":
        return cleaned.find("{", i)

    i += 1
    angle_depth = 0
    paren_depth = 0
    bracket_depth = 0

    while i < len(cleaned):
        ch = cleaned[i]

        if ch in "\"'`":
            quote = ch
            i += 1
            while i < len(cleaned):
                if cleaned[i] == "\\":
                    i += 2
                    continue
                if cleaned[i] == quote:
                    i += 1
                    break
                i += 1
            continue

        if ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "{" and angle_depth == 0 and paren_depth == 0 and bracket_depth == 0:
            close_index = _find_matching_index(cleaned, i, "{", "}")
            if close_index == -1:
                return -1

            after = close_index + 1
            while after < len(cleaned) and cleaned[after].isspace():
                after += 1
            next_char = cleaned[after:after + 1]
            if next_char and (next_char in ">|&[?:" or next_char == "{"):
                i = close_index + 1
                continue
            return i

        i += 1

    return -1


def _extract_js_functions(cleaned: str) -> dict[str, list[str]]:
    functions: dict[str, list[str]] = {}

    declaration_pattern = re.compile(
        r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)"
    )
    for match in declaration_pattern.finditer(cleaned):
        open_index = _find_js_function_body_brace(cleaned, match.end())
        if open_index == -1:
            continue
        body = _extract_balanced(cleaned, open_index, "{", "}")
        if body is not None:
            functions.setdefault(match.group(1), []).append(body)

    arrow_pattern = re.compile(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        r"(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*"
        r"(?::[^=;]+)?=>\s*"
    )
    for match in arrow_pattern.finditer(cleaned):
        name = match.group(1)
        position = match.end()

        if position < len(cleaned) and cleaned[position] == "{":
            body = _extract_balanced(cleaned, position, "{", "}")
        else:
            end = cleaned.find(";", position)
            if end == -1:
                end = len(cleaned)
            body = cleaned[position:end].strip()

        if body is not None:
            functions.setdefault(name, []).append(body)

    return functions


def _collect_js_variables(cleaned: str) -> dict[str, list[str]]:
    variables: dict[str, list[str]] = {}
    declaration_pattern = re.compile(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?="
    )

    for match in declaration_pattern.finditer(cleaned):
        name = match.group(1)
        start = match.end()
        i = start
        depth = 0
        quote: Optional[str] = None

        while i < len(cleaned):
            ch = cleaned[i]

            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue

            if ch in "\"'`":
                quote = ch
                i += 1
                continue

            if ch in "([{":
                depth += 1
                i += 1
                continue

            if ch in ")]}":
                depth = max(0, depth - 1)
                i += 1
                continue

            if depth == 0 and ch == ";":
                break

            if depth == 0 and ch in "\r\n":
                before = cleaned[start:i].rstrip()
                previous = before[-1:] if before else ""
                ahead_index = i + 1
                while ahead_index < len(cleaned) and cleaned[ahead_index] in " \t\r\n":
                    ahead_index += 1
                ahead = cleaned[ahead_index:ahead_index + 1]

                if previous not in "?:=+-*/&|,(" and ahead not in "?:.":
                    break

            i += 1

        expression = cleaned[start:i].strip()
        if expression:
            variables.setdefault(name, []).append(expression)

    return variables


class _ContractReferenceAnalyzer:
    def __init__(
        self,
        root: Path,
        known_paths: set[str],
        solidity_contracts: dict[str, set[str]],
    ) -> None:
        self.root = root
        self.known_paths = known_paths
        self.solidity_contracts = solidity_contracts
        self.contract_names = set(solidity_contracts)
        self.file_cache: dict[str, Optional[dict]] = {}

    def _load_file(self, relative_path: str) -> Optional[dict]:
        if relative_path in self.file_cache:
            return self.file_cache[relative_path]

        path = self.root / Path(relative_path)
        try:
            source = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            self.file_cache[relative_path] = None
            return None

        cleaned = _strip_c_like_comments(source)
        info = {
            "rel": relative_path,
            "cleaned": cleaned,
            "imports": _parse_js_imports(cleaned, relative_path, self.known_paths),
            "functions": _extract_js_functions(cleaned),
            "variables": _collect_js_variables(cleaned),
        }
        self.file_cache[relative_path] = info
        return info

    def _contract_literals(self, text: str) -> set[str]:
        return {
            value
            for value in _js_string_literals(text)
            if value in self.contract_names
        }

    def _resolve_expr(
        self,
        expression: str,
        info: dict,
        visited: set[tuple[str, str, str]],
    ) -> set[str]:
        expression = (expression or "").strip()
        if not expression:
            return set()

        names = self._contract_literals(expression)

        for identifier in _IDENTIFIER_RE.findall(expression):
            if identifier in info["variables"]:
                key = (info["rel"], "variable", identifier)
                if key in visited:
                    continue
                visited.add(key)
                for variable_expression in info["variables"][identifier]:
                    names |= self._resolve_expr(variable_expression, info, visited)
            elif identifier in info["imports"]:
                target_rel, imported_name = info["imports"][identifier]
                target_info = self._load_file(target_rel)
                if not target_info:
                    continue
                if imported_name in target_info["variables"]:
                    key = (target_rel, "variable", imported_name)
                    if key in visited:
                        continue
                    visited.add(key)
                    for variable_expression in target_info["variables"][imported_name]:
                        names |= self._resolve_expr(
                            variable_expression,
                            target_info,
                            visited,
                        )

        call_pattern = re.compile(
            r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\("
        )
        for match in call_pattern.finditer(expression):
            function_name = match.group(1)

            if function_name in info["functions"]:
                names |= self._function_return_contracts(
                    info,
                    function_name,
                    visited,
                )
            elif function_name in info["imports"]:
                target_rel, imported_name = info["imports"][function_name]
                target_info = self._load_file(target_rel)
                if target_info and imported_name in target_info["functions"]:
                    names |= self._function_return_contracts(
                        target_info,
                        imported_name,
                        visited,
                    )

        return names

    def _function_return_contracts(
        self,
        info: dict,
        function_name: str,
        visited: set[tuple[str, str, str]],
    ) -> set[str]:
        key = (info["rel"], "function", function_name)
        if key in visited:
            return set()
        visited.add(key)

        names: set[str] = set()
        for body in info["functions"].get(function_name, []):
            names |= self._contract_literals(body)
            for return_match in re.finditer(r"\breturn\b\s*([^;]+)", body):
                names |= self._resolve_expr(
                    return_match.group(1),
                    info,
                    visited,
                )

        return names

    def _factory_call_names(
        self,
        code: str,
        info: dict,
        visited: set[tuple[str, str, str]],
    ) -> set[str]:
        names: set[str] = set()

        for match in re.finditer(r"\bgetContractFactory\s*\(", code):
            open_index = code.find("(", match.start())
            arguments = _extract_balanced(code, open_index, "(", ")")
            if arguments is not None:
                first_argument = _first_call_argument(arguments)
                names |= self._resolve_expr(first_argument, info, visited)

        for match in re.finditer(r"\bdeployContract\s*\(", code):
            open_index = code.find("(", match.start())
            arguments = _extract_balanced(code, open_index, "(", ")")
            if arguments is not None and arguments.strip():
                first_argument = _first_call_argument(arguments)
                names |= self._resolve_expr(first_argument, info, visited)

        return names

    def _called_identifiers(self, code: str) -> set[str]:
        called: set[str] = set()

        for match in re.finditer(
            r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(",
            code,
        ):
            name = match.group(1)
            start = match.start()

            before = start - 1
            while before >= 0 and code[before].isspace():
                before -= 1
            if before >= 0 and code[before] == ".":
                continue

            prefix = code[max(0, start - 20):start]
            if re.search(r"\bfunction\s+$", prefix):
                continue

            called.add(name)

        return called

    def _target_files(self, contract_names: set[str]) -> set[str]:
        targets: set[str] = set()
        for name in contract_names:
            targets.update(self.solidity_contracts.get(name, set()))
        return targets

    def _targets_in_code(
        self,
        code: str,
        info: dict,
        visited: set[tuple[str, str, str]],
    ) -> set[str]:
        targets = self._target_files(
            self._factory_call_names(code, info, visited)
        )

        for callee in self._called_identifiers(code):
            if callee in info["imports"]:
                target_rel, imported_name = info["imports"][callee]
                target_info = self._load_file(target_rel)
                if not target_info:
                    continue
                if imported_name in target_info["functions"]:
                    targets |= self._targets_for_function(
                        target_info,
                        imported_name,
                        visited,
                    )
            elif callee in info["functions"]:
                targets |= self._targets_for_function(info, callee, visited)

        return targets

    def _targets_for_function(
        self,
        info: dict,
        function_name: str,
        visited: set[tuple[str, str, str]],
    ) -> set[str]:
        key = (info["rel"], "targets", function_name)
        if key in visited:
            return set()
        visited.add(key)

        targets: set[str] = set()
        for body in info["functions"].get(function_name, []):
            targets |= self._targets_in_code(body, info, visited)
        return targets

    def targets_for_file(self, relative_path: str) -> set[str]:
        info = self._load_file(relative_path)
        if not info:
            return set()
        return self._targets_in_code(info["cleaned"], info, set())


def extract_contract_references(
    path: Path,
    relative_path: str,
    known_paths: set[str],
    solidity_contracts: Optional[dict[str, set[str]]] = None,
    root: Optional[Path] = None,
):
    """Extract Hardhat/Solidity contract_reference edges for a JS/TS file."""
    if path.suffix.lower() not in _JS_TS_EXTENSIONS:
        return []

    project_root = root or _infer_project_root(path, relative_path)
    contracts = (
        solidity_contracts
        if solidity_contracts is not None
        else _collect_solidity_contracts(project_root, known_paths)
    )
    if not contracts:
        return []

    analyzer = _ContractReferenceAnalyzer(project_root, known_paths, contracts)
    targets = analyzer.targets_for_file(relative_path)

    return sorted(
        (relative_path, target, "contract_reference")
        for target in targets
    )


def detect_entry_point(relative_path: str) -> bool:
    name = Path(relative_path).name.lower()
    entry_names = {
        "main.py", "__main__.py", "app.py", "manage.py",
        "main.js", "main.ts", "index.js", "index.ts",
        "index.jsx", "index.tsx", "app.js", "app.ts",
        "main.sol", "main.c", "main.cpp", "main.cc",
        "main.rs", "lib.rs",
    }
    return name in entry_names




# ============================================================
# MCP tools
# ============================================================

@mcp.tool()
def scan_project(
    project_id: str,
    root_path: str,
    max_files: int = MAX_FILES_DEFAULT,
    max_file_size_kb: int = MAX_FILE_SIZE_KB_DEFAULT,
) -> dict:
    """
    Scan a project directory and persist its file/dependency graph.
    Read-only: never writes to the supplied project directory.
    """
    project_id = validate_project_id(project_id)

    if not root_path or not root_path.strip():
        raise ValueError("root_path is required and must be an explicit directory.")

    root = Path(root_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValueError("root_path must point to an existing directory.")

    if max_files < 1 or max_files > 100000:
        raise ValueError("max_files must be between 1 and 100000.")
    if max_file_size_kb < 1 or max_file_size_kb > 10240:
        raise ValueError("max_file_size_kb must be between 1 and 10240.")

    discovered, skipped = discover_files(root, max_files, max_file_size_kb)
    skipped_unreadable = skipped.get("skipped_unreadable", 0)
    known_paths = {relative for _, relative, _ in discovered}
    solidity_contracts = _collect_solidity_contracts(root, known_paths)

    file_rows = []
    edge_rows = []
    aggregate = hashlib.sha256()

    for path, relative, stat in discovered:
        try:
            content_hash = sha256_file(path)
        except OSError:
            skipped_unreadable += 1
            continue

        aggregate.update(relative.encode("utf-8", errors="replace"))
        aggregate.update(content_hash.encode("ascii"))

        file_rows.append((
            project_id,
            relative,
            path.suffix.lower(),
            stat.st_size,
            stat.st_mtime_ns,
            content_hash,
            int(detect_entry_point(relative)),
        ))

        edge_rows.extend(
            (project_id, source, target, relation)
            for source, target, relation
            in extract_dependencies(path, relative, known_paths)
        )
        edge_rows.extend(
            (project_id, source, target, relation)
            for source, target, relation in extract_contract_references(
                path,
                relative,
                known_paths,
                solidity_contracts,
                root,
            )
        )

    skipped["skipped_unreadable"] = skipped_unreadable
    skipped["truncated"] = bool(skipped["truncated"] or skipped_unreadable > 0)
    truncated = skipped["truncated"]

    scanned_at = datetime.now(timezone.utc).isoformat()
    scan_hash = aggregate.hexdigest()

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM graph_edges WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM graph_files WHERE project_id = ?", (project_id,))

        conn.executemany(
            """
            INSERT INTO graph_files
            (project_id, file_path, extension, size_bytes, modified_ns,
             content_hash, is_entry_point)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            file_rows,
        )

        conn.executemany(
            """
            INSERT OR IGNORE INTO graph_edges
            (project_id, source_file, target_file, relation_type)
            VALUES (?, ?, ?, ?)
            """,
            edge_rows,
        )

        actual_edges = conn.execute(
            "SELECT COUNT(*) FROM graph_edges WHERE project_id = ?", (project_id,)
        ).fetchone()[0]
        import_edge_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_edges
            WHERE project_id = ? AND relation_type = 'imports'
            """,
            (project_id,),
        ).fetchone()[0]
        contract_reference_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_edges
            WHERE project_id = ? AND relation_type = 'contract_reference'
            """,
            (project_id,),
        ).fetchone()[0]
        import_orphan_file_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_files f
            WHERE f.project_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_edges e
                  WHERE e.project_id = f.project_id
                    AND e.relation_type = 'imports'
                    AND (e.source_file = f.file_path OR e.target_file = f.file_path)
              )
            """,
            (project_id,),
        ).fetchone()[0]
        semantic_orphan_file_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_files f
            WHERE f.project_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_edges e
                  WHERE e.project_id = f.project_id
                    AND (e.source_file = f.file_path OR e.target_file = f.file_path)
              )
            """,
            (project_id,),
        ).fetchone()[0]

        conn.execute(
            """
            INSERT INTO scans
            (project_id, root_path, scanned_at, file_count, edge_count, scan_hash,
             truncated, skipped_large, skipped_unreadable)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                root_path = excluded.root_path,
                scanned_at = excluded.scanned_at,
                file_count = excluded.file_count,
                edge_count = excluded.edge_count,
                scan_hash = excluded.scan_hash,
                truncated = excluded.truncated,
                skipped_large = excluded.skipped_large,
                skipped_unreadable = excluded.skipped_unreadable
            """,
            (
                project_id,
                str(root),
                scanned_at,
                len(file_rows),
                actual_edges,
                scan_hash,
                int(truncated),
                skipped["skipped_large"],
                skipped_unreadable,
            ),
        )

    return {
        "success": True,
        "project_id": project_id,
        "root_path": str(root),
        "scanned_at": scanned_at,
        "file_count": len(file_rows),
        "import_edge_count": import_edge_count,
        "contract_reference_count": contract_reference_count,
        "edge_count": actual_edges,
        "import_orphan_file_count": import_orphan_file_count,
        "semantic_orphan_file_count": semantic_orphan_file_count,
        "scan_hash": scan_hash,
        "truncated": truncated,
        "skipped_large": skipped["skipped_large"],
        "skipped_unreadable": skipped_unreadable,
        "skipped": skipped,
        "message": "Project graph scanned and stored. Project files were not modified.",
    }


@mcp.tool()
def get_project_graph(project_id: str, limit: int = 100) -> dict:
    """Return graph overview and a bounded list of dependency edges."""
    project_id = validate_project_id(project_id)
    limit = max(1, min(limit, 1000))

    with get_connection() as conn:
        scan = require_scan(conn, project_id)
        files = conn.execute(
            """
            SELECT file_path, extension, size_bytes, is_entry_point
            FROM graph_files WHERE project_id = ?
            ORDER BY file_path LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()
        edges = conn.execute(
            """
            SELECT source_file, target_file, relation_type
            FROM graph_edges WHERE project_id = ?
            ORDER BY source_file, target_file LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()

    return {
        "success": True,
        "scan": dict(scan),
        "files": rows_to_dict(files),
        "edges": rows_to_dict(edges),
        "returned_files": len(files),
        "returned_edges": len(edges),
        "truncated": scan["file_count"] > limit or scan["edge_count"] > limit,
    }


@mcp.tool()
def get_project_manifest(project_id: str) -> dict:
    """Return complete file metadata for the latest project scan."""
    project_id = validate_project_id(project_id)

    with get_connection() as conn:
        scan = require_scan(conn, project_id)
        files = conn.execute(
            """
            SELECT file_path, extension, size_bytes, modified_ns,
                   content_hash, is_entry_point
            FROM graph_files
            WHERE project_id = ?
            ORDER BY file_path
            """,
            (project_id,),
        ).fetchall()

    truncated = scan["truncated"]

    return {
        "success": True,
        "project_id": project_id,
        "root_path": scan["root_path"],
        "scan_hash": scan["scan_hash"],
        "scanned_at": scan["scanned_at"],
        "file_count": scan["file_count"],
        "edge_count": scan["edge_count"],
        "truncated": None if truncated is None else bool(truncated),
        "skipped_large": scan["skipped_large"],
        "skipped_unreadable": scan["skipped_unreadable"],
        "files": rows_to_dict(files),
    }


@mcp.tool()
def get_file_dependencies(project_id: str, file_path: str, limit: int = 100) -> dict:
    """Return files imported or included by the specified file."""
    project_id = validate_project_id(project_id)
    file_path = Path(file_path).as_posix().lstrip("./")
    limit = max(1, min(limit, 1000))

    with get_connection() as conn:
        require_scan(conn, project_id)
        rows = conn.execute(
            """
            SELECT target_file AS file_path, relation_type
            FROM graph_edges
            WHERE project_id = ? AND source_file = ?
            ORDER BY target_file LIMIT ?
            """,
            (project_id, file_path, limit),
        ).fetchall()

    return {"count": len(rows), "results": rows_to_dict(rows)}


@mcp.tool()
def get_file_dependents(project_id: str, file_path: str, limit: int = 100) -> dict:
    """Return files that import or include the specified file."""
    project_id = validate_project_id(project_id)
    file_path = Path(file_path).as_posix().lstrip("./")
    limit = max(1, min(limit, 1000))

    with get_connection() as conn:
        require_scan(conn, project_id)
        rows = conn.execute(
            """
            SELECT source_file AS file_path, relation_type
            FROM graph_edges
            WHERE project_id = ? AND target_file = ?
            ORDER BY source_file LIMIT ?
            """,
            (project_id, file_path, limit),
        ).fetchall()

    return {"count": len(rows), "results": rows_to_dict(rows)}


@mcp.tool()
def search_graph(project_id: str, keyword: str, limit: int = 50) -> dict:
    """Search indexed project file paths by a case-insensitive substring."""
    project_id = validate_project_id(project_id)
    keyword = (keyword or "").strip()
    if not keyword:
        raise ValueError("keyword is required.")
    limit = max(1, min(limit, 500))

    with get_connection() as conn:
        require_scan(conn, project_id)
        rows = conn.execute(
            """
            SELECT file_path, extension, size_bytes, is_entry_point
            FROM graph_files
            WHERE project_id = ? AND file_path LIKE ? ESCAPE '\\'
            ORDER BY file_path LIMIT ?
            """,
            (project_id, "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", limit),
        ).fetchall()

    return {"count": len(rows), "results": rows_to_dict(rows)}


@mcp.tool()
def get_entry_points(project_id: str, limit: int = 100) -> dict:
    """Return files identified by common entry-point filenames."""
    project_id = validate_project_id(project_id)
    limit = max(1, min(limit, 500))

    with get_connection() as conn:
        require_scan(conn, project_id)
        rows = conn.execute(
            """
            SELECT file_path, extension, size_bytes
            FROM graph_files
            WHERE project_id = ? AND is_entry_point = 1
            ORDER BY file_path LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()

    return {"count": len(rows), "results": rows_to_dict(rows)}


@mcp.tool()
def get_orphan_files(project_id: str, limit: int = 100) -> dict:
    """Return files with no incoming or outgoing import edges."""
    project_id = validate_project_id(project_id)
    limit = max(1, min(limit, 1000))

    with get_connection() as conn:
        require_scan(conn, project_id)
        rows = conn.execute(
            """
            SELECT f.file_path, f.extension, f.size_bytes
            FROM graph_files f
            WHERE f.project_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_edges e
                  WHERE e.project_id = f.project_id
                    AND e.relation_type = 'imports'
                    AND (e.source_file = f.file_path OR e.target_file = f.file_path)
              )
            ORDER BY f.file_path LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()

    return {"count": len(rows), "results": rows_to_dict(rows)}


@mcp.tool()
def get_graph_statistics(project_id: str) -> dict:
    """Return graph statistics, extension counts, and scan metadata."""
    project_id = validate_project_id(project_id)

    with get_connection() as conn:
        scan = require_scan(conn, project_id)

        extensions = conn.execute(
            """
            SELECT extension, COUNT(*) AS file_count
            FROM graph_files WHERE project_id = ?
            GROUP BY extension ORDER BY file_count DESC, extension
            """,
            (project_id,),
        ).fetchall()

        top_imported = conn.execute(
            """
            SELECT target_file AS file_path, COUNT(*) AS imported_by_count
            FROM graph_edges
            WHERE project_id = ? AND relation_type = 'imports'
            GROUP BY target_file
            ORDER BY imported_by_count DESC, target_file
            LIMIT 10
            """,
            (project_id,),
        ).fetchall()

        top_importers = conn.execute(
            """
            SELECT source_file AS file_path, COUNT(*) AS dependency_count
            FROM graph_edges
            WHERE project_id = ? AND relation_type = 'imports'
            GROUP BY source_file
            ORDER BY dependency_count DESC, source_file
            LIMIT 10
            """,
            (project_id,),
        ).fetchall()

        entry_count = conn.execute(
            "SELECT COUNT(*) FROM graph_files WHERE project_id = ? AND is_entry_point = 1",
            (project_id,),
        ).fetchone()[0]

        import_edge_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_edges
            WHERE project_id = ? AND relation_type = 'imports'
            """,
            (project_id,),
        ).fetchone()[0]

        contract_reference_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_edges
            WHERE project_id = ? AND relation_type = 'contract_reference'
            """,
            (project_id,),
        ).fetchone()[0]

        edge_count = conn.execute(
            "SELECT COUNT(*) FROM graph_edges WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]

        import_orphan_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_files f
            WHERE f.project_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_edges e
                  WHERE e.project_id = f.project_id
                    AND e.relation_type = 'imports'
                    AND (e.source_file = f.file_path OR e.target_file = f.file_path)
              )
            """,
            (project_id,),
        ).fetchone()[0]

        semantic_orphan_count = conn.execute(
            """
            SELECT COUNT(*) FROM graph_files f
            WHERE f.project_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM graph_edges e
                  WHERE e.project_id = f.project_id
                    AND (e.source_file = f.file_path OR e.target_file = f.file_path)
              )
            """,
            (project_id,),
        ).fetchone()[0]

    return {
        "success": True,
        "scan": dict(scan),
        "entry_point_count": entry_count,
        "import_edge_count": import_edge_count,
        "contract_reference_count": contract_reference_count,
        "edge_count": edge_count,
        "orphan_file_count": import_orphan_count,
        "import_orphan_file_count": import_orphan_count,
        "semantic_orphan_file_count": semantic_orphan_count,
        "extensions": rows_to_dict(extensions),
        "most_imported_files": rows_to_dict(top_imported),
        "files_with_most_dependencies": rows_to_dict(top_importers),
    }


# ============================================================
# Startup
# ============================================================

initialize_database()

if __name__ == "__main__":
    asyncio.run(mcp.run_stdio_async())