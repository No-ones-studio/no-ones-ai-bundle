import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters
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


GRAPH = {
    "command": str(child_python("project-graph-mcp")),
    "script": str(MCP_ROOT / "project-graph-mcp" / "server.py"),
    "cwd": str(MCP_ROOT / "project-graph-mcp"),
}

KNOWLEDGE = {
    "command": str(child_python("project-knowledge-mcp")),
    "script": str(MCP_ROOT / "project-knowledge-mcp" / "server.py"),
    "cwd": str(MCP_ROOT / "project-knowledge-mcp"),
}

server = MCPServer(
    name="project-context",
    version="1.0.0",
    description="Compact project context orchestration using Project Graph and Project Knowledge MCPs."
)


def decode_result(result: Any) -> Any:
    if getattr(result, "is_error", False):
        messages = [
            item.text for item in getattr(result, "content", [])
            if getattr(item, "type", None) == "text"
        ]
        raise RuntimeError("; ".join(messages) or "MCP tool returned an error")

    texts = [
        item.text for item in getattr(result, "content", [])
        if getattr(item, "type", None) == "text"
    ]

    if not texts:
        return getattr(result, "structuredContent", None) or {}

    text = "\n".join(texts)

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw_text": text}


def check_success(data: Any, operation: str) -> Any:
    if isinstance(data, dict) and data.get("success") is False:
        raise RuntimeError(
            f"{operation}: {data.get('error', data.get('message', 'Operation failed'))}"
        )
    return data


class MCPClients:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.graph = None
        self.knowledge = None

    async def __aenter__(self):
        await self.stack.__aenter__()

        try:
            self.graph = await self._connect(GRAPH)
            self.knowledge = await self._connect(KNOWLEDGE)
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def __aexit__(self, exc_type, exc, tb):
        return await self.stack.__aexit__(exc_type, exc, tb)

    async def _connect(self, config):
        command = Path(config["command"])
        script = Path(config["script"])

        if not command.exists():
            raise FileNotFoundError(f"Python executable not found: {command}")

        if not script.exists():
            raise FileNotFoundError(f"MCP server not found: {script}")

        params = StdioServerParameters(
            command=str(command),
            args=[str(script)],
            env=dict(os.environ),
            cwd=config["cwd"],
            encoding="utf-8",
        )

        read, write = await self.stack.enter_async_context(
            stdio_client(params)
        )

        session = await self.stack.enter_async_context(
            ClientSession(read, write)
        )

        await session.initialize()
        return session

    async def call(self, target, tool_name, arguments):
        session = self.graph if target == "graph" else self.knowledge

        result = await session.call_tool(tool_name, arguments)
        return decode_result(result)


def compact_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


@server.tool(
    description=(
        "Scan a project and synchronize its dependency graph into Project Knowledge. "
        "Registers missing project metadata, scan summaries, missing file relations, "
        "and initial knowledge only for files without existing knowledge. "
        "Safe to rerun: identical scan summaries and relations are not duplicated."
    )
)
async def sync_project(
    project_id: str,
    name: str,
    root_path: str,
    description: str = "",
    technologies: str = "",
    max_files: int = 10000,
    max_file_size_kb: int = 512,
) -> str:
    try:
        if not project_id.strip() or not name.strip() or not root_path.strip():
            raise ValueError("project_id, name and root_path are required")

        async with MCPClients() as clients:
            scan = check_success(
                await clients.call("graph", "scan_project", {
                    "project_id": project_id,
                    "root_path": root_path,
                    "max_files": max(1, min(max_files, 10000)),
                    "max_file_size_kb": max(1, min(max_file_size_kb, 512)),
                }),
                "scan_project",
            )

            stats = check_success(
                await clients.call("graph", "get_graph_statistics", {
                    "project_id": project_id
                }),
                "get_graph_statistics",
            )

            graph = check_success(
                await clients.call("graph", "get_project_graph", {
                    "project_id": project_id,
                    "limit": 100000,
                }),
                "get_project_graph",
            )

            if graph.get("truncated"):
                raise RuntimeError(
                    "Graph result is truncated; synchronization was stopped "
                    "to avoid incomplete relations."
                )

            scan_info = stats.get("scan", {})
            scan_hash = scan_info.get("scan_hash")

            if not scan_hash:
                raise RuntimeError("Graph scan did not return a scan_hash")

            files = graph.get("files", [])
            edges = graph.get("edges", [])

            if not isinstance(files, list) or not isinstance(edges, list):
                raise RuntimeError("Unexpected graph response structure")

            try:
                overview = await clients.call(
                    "knowledge", "get_project_overview",
                    {"project_id": project_id}
                )
                project_exists = (
                    isinstance(overview, dict)
                    and overview.get("success") is True
                    and isinstance(overview.get("project"), dict)
                )
            except RuntimeError:
                # Project Knowledge raises for unknown projects; register below.
                project_exists = False

            if not project_exists:
                await clients.call("knowledge", "register_project", {
                    "project_id": project_id,
                    "name": name,
                    "root_path": root_path,
                    "description": description,
                    "technologies": technologies,
                })
                project_registered = True
            else:
                await clients.call("knowledge", "update_project", {
                    "project_id": project_id,
                    "name": name,
                    "root_path": root_path,
                    "description": description,
                    "technologies": technologies,
                })
                project_registered = False

            # Save one summary per distinct graph scan hash.
            summary_title = f"Project Graph Scan Summary [{scan_hash[:12]}]"

            previous_summary = await clients.call(
                "knowledge", "search_project_knowledge", {
                    "project_id": project_id,
                    "keyword": scan_hash[:12],
                    "category": "architecture",
                    "limit": 10,
                }
            )

            summary_exists = any(
                item.get("title") == summary_title
                for item in previous_summary.get("results", [])
            )

            if not summary_exists:
                extensions = stats.get("extensions", [])
                extension_text = ", ".join(
                    f"{x.get('extension')} ({x.get('file_count')})"
                    for x in extensions
                )

                summary = (
                    f"Graph scan hash: {scan_hash}. "
                    f"Files: {scan_info.get('file_count', len(files))}. "
                    f"Dependency edges: {scan_info.get('edge_count', len(edges))}. "
                    f"Entry points: {stats.get('entry_point_count', 0)}. "
                    f"Orphan files: {stats.get('orphan_file_count', 0)}. "
                    f"Extensions: {extension_text}."
                )

                await clients.call(
                    "knowledge", "save_project_knowledge", {
                        "project_id": project_id,
                        "category": "architecture",
                        "title": summary_title,
                        "content": summary,
                        "tags": "project-graph,automated-sync",
                    }
                )

            # Synchronize only missing relations.
            relation_added = 0
            relation_existing = 0
            relation_cache = {}

            for edge in edges:
                source = edge["source_file"]
                target = edge["target_file"]
                relation_type = edge.get("relation_type", "imports")

                if source not in relation_cache:
                    relation_cache[source] = await clients.call(
                        "knowledge", "search_related_files", {
                            "project_id": project_id,
                            "file_path": source,
                            "limit": 1000,
                        }
                    )

                existing = relation_cache[source].get("results", [])

                found = any(
                    item.get("source_file") == source
                    and item.get("target_file") == target
                    and item.get("relation_type") == relation_type
                    for item in existing
                )

                if found:
                    relation_existing += 1
                    continue

                await clients.call(
                    "knowledge", "record_file_relation", {
                        "project_id": project_id,
                        "source_file": source,
                        "target_file": target,
                        "relation_type": relation_type,
                        "description": "Automatically synchronized from Project Graph.",
                    }
                )

                relation_added += 1

                # Update local cache to prevent duplicates in the same scan.
                relation_cache[source].setdefault("results", []).append({
                    "source_file": source,
                    "target_file": target,
                    "relation_type": relation_type,
                })

            # Create graph-derived file knowledge only when missing.
            file_added = 0
            file_existing = 0

            dependencies_of, dependents_of = {}, {}
            for edge in edges:
                dependencies_of.setdefault(edge["source_file"], []).append(edge["target_file"])
                dependents_of.setdefault(edge["target_file"], []).append(edge["source_file"])

            for item in files:
                file_path = item["file_path"]

                current = await clients.call(
                    "knowledge", "get_file_knowledge", {
                        "project_id": project_id,
                        "file_path": file_path,
                    }
                )

                if current.get("found"):
                    file_existing += 1
                    continue

                dependencies = dependencies_of.get(file_path, [])
                dependents = dependents_of.get(file_path, [])

                role = (
                    "entry point"
                    if item.get("is_entry_point")
                    else "project file"
                )

                parts = [
                    f"{file_path} is identified by Project Graph as a {role}.",
                    f"Extension: {item.get('extension', 'unknown')}.",
                ]

                if dependencies:
                    parts.append(
                        "Direct dependencies: " + ", ".join(dependencies) + "."
                    )

                if dependents:
                    parts.append(
                        "Imported by: " + ", ".join(dependents) + "."
                    )

                await clients.call(
                    "knowledge", "update_file_knowledge", {
                        "project_id": project_id,
                        "file_path": file_path,
                        "summary": " ".join(parts),
                        "purpose": "",
                        "technologies": item.get("extension", "").lstrip("."),
                    }
                )

                file_added += 1

            return compact_json({
                "success": True,
                "project_id": project_id,
                "scan_hash": scan_hash,
                "project_registered": project_registered,
                "files_scanned": len(files),
                "edges_scanned": len(edges),
                "summary_created": not summary_exists,
                "relations_added": relation_added,
                "relations_already_present": relation_existing,
                "file_knowledge_created": file_added,
                "file_knowledge_already_present": file_existing,
                "entry_points": stats.get("entry_point_count", 0),
                "orphan_files": stats.get("orphan_file_count", 0),
            })

    except Exception as exc:
        return compact_json({
            "success": False,
            "error": f"{type(exc).__name__}: {exc}",
        })


@server.tool(
    description=(
        "Return compact project context for a specific file. "
        "Includes project overview, existing file knowledge, direct dependencies "
        "and dependents, with a bounded number of results."
    )
)
async def get_project_context(
    project_id: str,
    file_path: str,
    limit: int = 10,
) -> str:
    try:
        if not project_id.strip() or not file_path.strip():
            raise ValueError("project_id and file_path are required")

        limit = max(1, min(limit, 30))

        async with MCPClients() as clients:
            overview = await clients.call(
                "knowledge", "get_project_overview", {
                    "project_id": project_id
                }
            )

            if overview.get("success") is not True:
                raise RuntimeError(
                    overview.get("error", "Project is not registered in Knowledge")
                )

            file_info = await clients.call(
                "knowledge", "get_file_knowledge", {
                    "project_id": project_id,
                    "file_path": file_path,
                }
            )

            dependencies = await clients.call(
                "graph", "get_file_dependencies", {
                    "project_id": project_id,
                    "file_path": file_path,
                    "limit": limit,
                }
            )

            dependents = await clients.call(
                "graph", "get_file_dependents", {
                    "project_id": project_id,
                    "file_path": file_path,
                    "limit": limit,
                }
            )

            relations = await clients.call(
                "knowledge", "search_related_files", {
                    "project_id": project_id,
                    "file_path": file_path,
                    "limit": limit,
                }
            )

            project = overview.get("project", {})
            statistics = overview.get("statistics", {})
            file_data = file_info.get("file", {})

            return compact_json({
                "success": True,
                "project": {
                    "id": project_id,
                    "name": project.get("name"),
                    "description": project.get("description"),
                    "technologies": project.get("technologies"),
                    "statistics": statistics,
                },
                "target_file": {
                    "path": file_path,
                    "known": file_info.get("found", False),
                    "summary": file_data.get("summary"),
                    "purpose": file_data.get("purpose"),
                    "technologies": file_data.get("technologies"),
                },
                "dependencies": dependencies.get("results", []),
                "dependents": dependents.get("results", []),
                "known_relations": relations.get("results", []),
                "limit_per_section": limit,
            })

    except Exception as exc:
        return compact_json({
            "success": False,
            "error": f"{type(exc).__name__}: {exc}",
        })


if __name__ == "__main__":
    asyncio.run(server.run_stdio_async())
