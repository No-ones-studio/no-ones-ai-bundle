
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

import tiktoken
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver import MCPServer


MCP_ROOT = Path(__file__).resolve().parent.parent


def child_python(server_dir: str) -> Path:
    override = os.environ.get("MCP_PYTHON")
    if override:
        return Path(override)
    for relative in ("Scripts/python.exe", "bin/python"):
        candidate = MCP_ROOT / server_dir / ".venv" / relative
        if candidate.exists():
            return candidate
    return Path(sys.executable)


PYTHON = child_python("project-context-mcp")
CONTEXT_SERVER = MCP_ROOT / "project-context-mcp" / "server.py"

GRAPH_PYTHON = child_python("project-graph-mcp")
GRAPH_SERVER = MCP_ROOT / "project-graph-mcp" / "server.py"

ENCODING_NAME = "cl100k_base"

SOURCE_COMPARISON_SCOPE = "source_based"
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")

server = MCPServer(
    name="context-optimizer",
    version="1.0.0"
)


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


def token_count(value: str):
    try:
        encoding = tiktoken.get_encoding(ENCODING_NAME)
    except Exception as exc:
        raise RuntimeError(
            f"Cannot count tokens: the {ENCODING_NAME} word list is not on this computer yet, "
            f"and its download from openaipublic.blob.core.windows.net failed ({type(exc).__name__})"
        ) from exc
    return len(encoding.encode(value, disallowed_special=()))


def check_success(data):
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected MCP response format")

    if data.get("success") is False:
        raise RuntimeError(data.get("error", "Upstream MCP operation failed"))

    return data


def make_context(data):
    project = data.get("project", {})
    target = data.get("target_file", {})

    lines = [
        f"Project: {project.get('name', '')}",
        f"Technologies: {project.get('technologies', '')}",
        "",
        f"Target file: {target.get('path', '')}",
        f"Known: {target.get('known', False)}",
        f"Summary: {target.get('summary', '')}",
    ]

    if target.get("purpose"):
        lines.append(f"Purpose: {target['purpose']}")

    if target.get("technologies"):
        lines.append(f"File technologies: {target['technologies']}")

    lines.append("")
    lines.append("Dependencies:")

    dependencies = data.get("dependencies", [])
    if dependencies:
        for item in dependencies:
            lines.append(
                f"- {item.get('file_path', '')} "
                f"({item.get('relation_type', '')})"
            )
    else:
        lines.append("- None")

    lines.append("")
    lines.append("Dependents:")

    dependents = data.get("dependents", [])
    if dependents:
        for item in dependents:
            lines.append(
                f"- {item.get('file_path', '')} "
                f"({item.get('relation_type', '')})"
            )
    else:
        lines.append("- None")

    lines.append("")
    lines.append("Known relations:")

    relations = data.get("known_relations", [])
    if relations:
        for item in relations:
            lines.append(
                f"- {item.get('source_file', '')} -> "
                f"{item.get('target_file', '')} "
                f"({item.get('relation_type', '')})"
            )
    else:
        lines.append("- None")

    return "\n".join(lines)


def build_profile(data, file_path, context_text):
    dependencies = data.get("dependencies", [])
    dependents = data.get("dependents", [])
    relations = data.get("known_relations", [])

    selected_files = {file_path}

    for item in dependencies + dependents:
        path = item.get("file_path")
        if path:
            selected_files.add(path)

    for item in relations:
        for key in ("source_file", "target_file"):
            path = item.get(key)
            if path:
                selected_files.add(path)

    return {
        "selected_file_count": len(selected_files),
        "selected_files": sorted(selected_files),
        "dependency_count": len(dependencies),
        "dependent_count": len(dependents),
        "known_relation_count": len(relations),
        "context_characters": len(context_text),
    }


class MCPClients:

    async def __aenter__(self):
        self.stack = AsyncExitStack()
        await self.stack.__aenter__()

        self.sessions = {}

        configs = {
            "context": (PYTHON, CONTEXT_SERVER),
            "graph": (GRAPH_PYTHON, GRAPH_SERVER),
        }

        for name, (python, script) in configs.items():

            if not python.exists():
                raise FileNotFoundError(f"Python executable not found: {python}")

            if not script.exists():
                raise FileNotFoundError(f"MCP server not found: {script}")

            params = StdioServerParameters(
                command=str(python),
                args=[str(script)],
                env=dict(os.environ),
            )

            read_stream, write_stream = await self.stack.enter_async_context(
                stdio_client(params)
            )

            session = await self.stack.enter_async_context(
                ClientSession(read_stream, write_stream)
            )

            await session.initialize()
            self.sessions[name] = session

        return self

    async def __aexit__(self, exc_type, exc, tb):
        return await self.stack.__aexit__(exc_type, exc, tb)

    async def call(self, server_name, tool_name, arguments):
        session = self.sessions[server_name]

        result = await session.call_tool(
            tool_name,
            arguments=arguments
        )

        if result.is_error:
            raise RuntimeError(
                f"{server_name}.{tool_name} failed"
            )

        for item in result.content:
            if hasattr(item, "text"):
                try:
                    return json.loads(item.text)
                except json.JSONDecodeError:
                    return {"raw": item.text}

        raise RuntimeError("MCP returned no readable content")


async def get_context(clients, project_id, file_path, limit):
    data = await clients.call(
        "context",
        "get_project_context",
        {
            "project_id": project_id,
            "file_path": file_path,
            "limit": limit
        }
    )

    return check_success(data)


async def get_full_graph(clients, project_id):
    data = await clients.call(
        "graph",
        "get_project_graph",
        {
            "project_id": project_id,
            "limit": 10000
        }
    )

    return check_success(data)


@server.tool()
async def build_context(
    project_id: str,
    file_path: str,
    limit: int = 10
) -> str:
    """
    Build compact context for a target file using Project Context MCP.
    Returns selected context and estimated token count.
    """

    limit = max(1, min(limit, 30))

    try:
        async with MCPClients() as clients:
            data = await get_context(
                clients, project_id, file_path, limit
            )

        context_text = make_context(data)

        return encode({
            "success": True,
            "project_id": project_id,
            "file_path": file_path,
            "context_text": context_text,
            "token_estimate": token_count(context_text),
            "tokenizer": ENCODING_NAME,
            "tokenizer_note": "Approximation; not verified against the target model tokenizer.",
            "limit_per_section": limit
        })

    except Exception as exc:
        return encode({
            "success": False,
            "error": str(exc)
        })


@server.tool()
async def estimate_context_tokens(text: str) -> str:
    """
    Estimate token count for arbitrary context text.
    Uses tiktoken cl100k_base encoding.
    """

    try:
        tokens = token_count(text)

        return encode({
            "success": True,
            "characters": len(text),
            "estimated_tokens": tokens,
            "tokenizer": ENCODING_NAME,
            "method": "tiktoken"
        })

    except Exception as exc:
        return encode({
            "success": False,
            "error": str(exc)
        })


async def get_project_manifest(clients, project_id):
    data = await clients.call(
        "graph",
        "get_project_manifest",
        {"project_id": project_id}
    )
    if not isinstance(data, dict) or data.get("success") is not True:
        error = data.get("error") if isinstance(data, dict) else None
        raise RuntimeError(
            f"Manifest request failed: {error or 'success is not true'}"
        )
    return data


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get("success") is not True:
        error = manifest.get("error") if isinstance(manifest, dict) else None
        raise RuntimeError(
            f"Manifest validation failed: {error or 'success is not true'}"
        )

    root_path = manifest.get("root_path")
    if not isinstance(root_path, str) or not root_path.strip():
        raise RuntimeError("Manifest validation failed: root_path is missing")

    root = Path(root_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise RuntimeError(
            f"Manifest validation failed: root_path is not a directory: {root}"
        )

    scan_hash = manifest.get("scan_hash")
    if not isinstance(scan_hash, str) or not _HEX64_RE.fullmatch(scan_hash):
        raise RuntimeError(
            "Manifest validation failed: scan_hash is missing or invalid"
        )

    files = manifest.get("files")
    if not isinstance(files, list):
        raise RuntimeError("Manifest validation failed: files must be a list")

    file_count = manifest.get("file_count")
    if (
        isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or file_count != len(files)
    ):
        raise RuntimeError(
            "Manifest validation failed: file_count does not match files length"
        )

    truncated = manifest.get("truncated")
    if not isinstance(truncated, bool):
        raise RuntimeError(
            "Manifest completeness unknown or invalid: "
            f"truncated={truncated!r} (must be false)"
        )
    if truncated is not False:
        raise RuntimeError(
            "Manifest validation failed: scan is truncated (truncated=true)"
        )

    for field in ("skipped_unreadable", "skipped_large"):
        value = manifest.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            raise RuntimeError(
                "Manifest completeness unknown or invalid: "
                f"{field}={value!r} (must be 0)"
            )
        if value != 0:
            raise RuntimeError(
                f"Manifest validation failed: {field}={value} (must be 0)"
            )

    seen_paths = set()
    for item in files:
        if not isinstance(item, dict):
            raise RuntimeError(
                "Manifest validation failed: each file entry must be an object"
            )

        relative_path = item.get("file_path")
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise RuntimeError(
                "Manifest validation failed: file_path is missing or invalid"
            )
        if relative_path in seen_paths:
            raise RuntimeError(
                f"Manifest validation failed: duplicate file_path: {relative_path}"
            )
        seen_paths.add(relative_path)

        content_hash = item.get("content_hash")
        if not isinstance(content_hash, str) or not _HEX64_RE.fullmatch(content_hash):
            raise RuntimeError(
                f"Manifest validation failed: invalid content_hash for {relative_path}"
            )

    return root, scan_hash, files


def resolve_source_path(root: Path, relative_path: str) -> Path:
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise RuntimeError("Source loading failed: empty file path")

    relative = Path(relative_path)
    if relative.is_absolute() or relative.drive or relative_path.startswith(("/", "\\")):
        raise RuntimeError(
            f"Source loading failed: absolute path not allowed: {relative_path}"
        )
    if ".." in relative.parts:
        raise RuntimeError(
            f"Source loading failed: path traversal not allowed: {relative_path}"
        )

    candidate = root / relative
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RuntimeError(
                f"Source loading failed: symlink not allowed: {relative_path}"
            )

    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(
            f"Source loading failed: file is missing or unreadable: {relative_path}"
        ) from exc

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise RuntimeError(
            f"Source loading failed: path escapes project root: {relative_path}"
        ) from exc

    if not resolved.is_file():
        raise RuntimeError(
            f"Source loading failed: not a regular file: {relative_path}"
        )

    return resolved


def load_project_sources(root: Path, files):
    started = time.perf_counter()
    source_cache = {}

    for item in sorted(files, key=lambda entry: entry["file_path"]):
        relative_path = item["file_path"]
        path = resolve_source_path(root, relative_path)

        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(
                f"Source loading failed: cannot read {relative_path}: {exc}"
            ) from exc

        actual_hash = hashlib.sha256(raw).hexdigest()
        expected_hash = item["content_hash"].lower()
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"Source hash mismatch for {relative_path}: "
                f"expected {expected_hash}, got {actual_hash}"
            )

        try:
            text = raw.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise RuntimeError(
                f"Source decoding failed for {relative_path}: {exc}"
            ) from exc

        if "\x00" in text:
            raise RuntimeError(
                f"Source loading failed: non-text file contains NUL byte: {relative_path}"
            )

        source_cache[relative_path] = {
            "text": text,
            "metadata": item,
            "content_hash": actual_hash,
        }

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    return source_cache, duration_ms


def source_block(file_path: str, text: str) -> str:
    ending = "" if text.endswith("\n") else "\n"
    return (
        f"<<<FILE: {file_path}>>>\n"
        f"{text}{ending}"
        f"<<<END FILE: {file_path}>>>\n"
    )


def build_baseline_text(source_cache) -> str:
    return "".join(
        source_block(path, source_cache[path]["text"])
        for path in sorted(source_cache)
    )


def build_optimized_text(
    metadata_text: str,
    file_path: str,
    selected_files,
    source_cache,
) -> str:
    ordered_paths = [file_path] + sorted(
        path for path in selected_files if path != file_path
    )
    blocks = "".join(
        source_block(path, source_cache[path]["text"])
        for path in ordered_paths
    )
    return (
        metadata_text.rstrip("\n")
        + "\n\nSelected file sources:\n\n"
        + blocks
    )


def validate_context_data(context_data, limit: int):
    if not isinstance(context_data, dict) or context_data.get("success") is not True:
        error = context_data.get("error") if isinstance(context_data, dict) else None
        raise RuntimeError(
            f"Context data validation failed: {error or 'success is not true'}"
        )

    for field in ("dependencies", "dependents", "known_relations"):
        items = context_data.get(field, [])
        if not isinstance(items, list):
            raise RuntimeError(
                f"Context data validation failed: {field} must be a list"
            )
        if len(items) >= limit:
            raise RuntimeError(
                f"Context truncated: {field} returned {len(items)} items "
                f"at limit {limit}"
            )


def collect_selected_files(context_data, file_path: str):
    selected = {file_path}

    for section in ("dependencies", "dependents"):
        items = context_data.get(section, [])
        for item in items:
            if not isinstance(item, dict):
                raise RuntimeError(
                    f"Context data validation failed: invalid {section} item"
                )
            candidate = item.get("file_path")
            if not isinstance(candidate, str) or not candidate.strip():
                raise RuntimeError(
                    f"Context data validation failed: invalid {section} file_path"
                )
            selected.add(candidate)

    relations = context_data.get("known_relations", [])
    for item in relations:
        if not isinstance(item, dict):
            raise RuntimeError(
                "Context data validation failed: invalid known_relations item"
            )
        for key in ("source_file", "target_file"):
            candidate = item.get(key)
            if not isinstance(candidate, str) or not candidate.strip():
                raise RuntimeError(
                    f"Context data validation failed: invalid known_relations {key}"
                )
            selected.add(candidate)

    return selected


@server.tool()
async def compare_context(
    project_id: str,
    file_path: str,
    limit: int = 10
) -> str:
    """
    Compare full-project source baseline with source-inclusive targeted context.
    Returns metrics and identifiers only; never returns source text.
    """

    limit = max(1, min(limit, 30))
    operation_started = time.perf_counter()

    try:
        async with MCPClients() as clients:
            manifest = await get_project_manifest(clients, project_id)
            root, scan_hash, files = validate_manifest(manifest)
            source_cache, source_loading_ms = load_project_sources(root, files)

            context_data = await get_context(
                clients, project_id, file_path, limit
            )
            validate_context_data(context_data, limit)

        selected_files = collect_selected_files(context_data, file_path)
        missing_selected = sorted(
            path for path in selected_files if path not in source_cache
        )
        if missing_selected:
            raise RuntimeError(
                "Selected file missing from manifest: "
                + ", ".join(missing_selected)
            )

        metadata_text = make_context(context_data)
        baseline_text = build_baseline_text(source_cache)
        optimized_text = build_optimized_text(
            metadata_text,
            file_path,
            selected_files,
            source_cache,
        )

        tokenization_started = time.perf_counter()
        baseline_tokens = token_count(baseline_text)
        optimized_tokens = token_count(optimized_text)
        tokenization_ms = round(
            (time.perf_counter() - tokenization_started) * 1000, 2
        )

        baseline_characters = len(baseline_text)
        optimized_characters = len(optimized_text)

        if baseline_tokens == 0:
            raise RuntimeError(
                "Token reduction cannot be computed: baseline token count is zero"
            )
        if baseline_characters == 0:
            raise RuntimeError(
                "Character reduction cannot be computed: baseline character count is zero"
            )

        token_reduction = round(
            (baseline_tokens - optimized_tokens) / baseline_tokens * 100,
            2,
        )
        character_reduction = round(
            (baseline_characters - optimized_characters)
            / baseline_characters
            * 100,
            2,
        )

        profile = build_profile(context_data, file_path, optimized_text)
        if profile["selected_file_count"] != len(selected_files):
            raise RuntimeError(
                "Profile selected_file_count does not match selected files"
            )
        profile = {
            **profile,
            "estimated_tokens": optimized_tokens,
            "tokenizer": ENCODING_NAME,
        }

        graph_truncated = manifest["truncated"]
        benchmark_duration_ms = round(
            (time.perf_counter() - operation_started) * 1000, 2
        )

        return encode({
            "success": True,
            "comparison_scope": SOURCE_COMPARISON_SCOPE,
            "source_code_included": True,
            "project_id": project_id,
            "file_path": file_path,
            "scan_hash": scan_hash,
            "baseline_characters": baseline_characters,
            "optimized_characters": optimized_characters,
            "baseline_tokens": baseline_tokens,
            "optimized_tokens": optimized_tokens,
            "total_project_file_count": len(files),
            "selected_file_count": len(selected_files),
            "dependency_count": len(context_data.get("dependencies", [])),
            "dependent_count": len(context_data.get("dependents", [])),
            "token_reduction_percent": token_reduction,
            "character_reduction_percent": character_reduction,
            "tokenizer": ENCODING_NAME,
            "tokenizer_method": "tiktoken",
            "graph_truncated": graph_truncated,
            "source_loading_duration_ms": source_loading_ms,
            "tokenization_duration_ms": tokenization_ms,
            "benchmark_duration_ms": benchmark_duration_ms,
            "profile": profile,
            "baseline": {
                "characters": baseline_characters,
                "estimated_tokens": baseline_tokens,
                "file_count": len(files),
            },
            "optimized": {
                "characters": optimized_characters,
                "estimated_tokens": optimized_tokens,
            },
            "estimated_token_reduction_percent": token_reduction,
        })

    except Exception as exc:
        return encode({
            "success": False,
            "error": str(exc)
        })


@server.tool()
async def get_context_profile(
    project_id: str,
    file_path: str,
    limit: int = 10
) -> str:
    """
    Return context statistics and the selected files for a target file.
    """

    limit = max(1, min(limit, 30))

    try:
        async with MCPClients() as clients:
            data = await get_context(
                clients, project_id, file_path, limit
            )

        context_text = make_context(data)
        profile = build_profile(data, file_path, context_text)

        return encode({
            "success": True,
            "project_id": project_id,
            "target_file": file_path,
            **profile,
            "estimated_tokens": token_count(context_text),
            "tokenizer": ENCODING_NAME,
            "project_statistics": data.get("project", {}).get(
                "statistics", {}
            )
        })

    except Exception as exc:
        return encode({
            "success": False,
            "error": str(exc)
        })


if __name__ == "__main__":
    asyncio.run(server.run_stdio_async())
