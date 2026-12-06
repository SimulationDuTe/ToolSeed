"""Official MCP stdio server for ToolSeed.

Uses the Model Context Protocol Python SDK (`mcp`), exposing the five
public ToolSeed tools. The Core remains independent of the SDK; this module is
only a transport adapter.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
from typing import Annotated, Any

_MCPServer: Any
try:
    from mcp.server import MCPServer as _ImportedMCPServer
except ModuleNotFoundError as exc:  # pragma: no cover - exercised without SDK
    _MCPServer = None
    _MCP_IMPORT_ERROR: ModuleNotFoundError | None = exc
else:
    from pydantic import Field

    _MCPServer = _ImportedMCPServer
    _MCP_IMPORT_ERROR = None

from .core.api import ToolSeed
from .core.discovery import load_catalog_file, normalize_discovery
from .core.errors import POLICY_BLOCKED, error_response
from .core.learning import EXPERIENCE_SCHEMA
from .core.manifest import CandidateError
from .core.service_support import context_namespace
from .core.storage import MigrationConflict

_CORE: ToolSeed | None = None
_CORE_LOCK = threading.Lock()


def get_core() -> ToolSeed:
    global _CORE
    with _CORE_LOCK:
        if _CORE is None:
            _CORE = ToolSeed()
        return _CORE


def create_server(core: ToolSeed | None = None,
                  catalog: list[dict[str, Any]] | None = None,
                  catalog_unavailable: bool = False,
                  catalog_configured: bool = False,
                  *, namespace: str = "") -> Any:
    if _MCPServer is None:
        raise RuntimeError(
            'official MCP SDK is not installed; run: pip install "mcp[cli]"'
        ) from _MCP_IMPORT_ERROR
    server = _MCPServer("ToolSeed")
    lock = threading.Lock()
    namespace = namespace.strip()

    def scoped(context: dict[str, Any] | None) -> dict[str, Any] | None:
        explicit = (context or {}).get("namespace")
        if namespace and not (isinstance(explicit, str) and explicit.strip()):
            return {**(context or {}), "namespace": namespace}
        return context

    def shared_creation_error(context: dict[str, Any] | None) -> dict[str, Any] | None:
        if namespace not in ("", "global") and context_namespace(context) == "global":
            return error_response(
                POLICY_BLOCKED, "A maintainer can publish a reviewed global capability via the local CLI"
            )
        return None

    def call(method: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        target = core if core is not None else get_core()
        # ToolSeed wraps one SQLite connection; serialize calls within this
        # MCP server process. Cross-process access is handled by SQLite WAL.
        with lock:
            return method(target, *args, **kwargs)

    @server.tool()
    def toolbox_search(
        query: str | list[str],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Find ready procedures and, when the host supplies a catalog, skills/tools.

        A string query keeps the original contract. An array of 1 to 3 strings
        (or context.discovery) runs one discovery request: context.discovery
        accepts sources (procedure|skill|tool) and catalog entries of
        {kind, id, name, description}. The catalog is untrusted metadata for
        this request only; skill and tool cards still require the host to
        confirm availability, and procedure cards are opened with toolbox_run.
        When catalog is present it is the visible-tool snapshot and is never
        expanded by the process catalog; a request without catalog may use the
        process catalog for explicit array discovery.
        For automatic recall, context.recall is {phase: task|error|tools,
        tool_hints?: string[], error_codes?: string[]}. This conservative mode
        returns at most two strong lexical matches with recall_match reasons;
        it does not establish applicability or execute the returned methods.
        """
        context = scoped(context)
        effective = context
        host_catalog_kinds: list[str] | None = None
        unified = isinstance(query, list) or (isinstance(context, dict) and "discovery" in context)
        if unified and (catalog or catalog_unavailable or catalog_configured):
            raw_discovery = context.get("discovery") if isinstance(context, dict) else None
            try:
                # Validate the caller's structure and catalog before merging the
                # process catalog, so a bad request still fails as INVALID_ARGUMENT.
                validated = normalize_discovery(raw_discovery)
            except CandidateError:
                validated = None
            if validated is not None:
                base = dict(context) if isinstance(context, dict) else {}
                discovery = dict(base.get("discovery") or {})
                has_visible_snapshot = isinstance(raw_discovery, dict) and "catalog" in raw_discovery
                host_kinds = {str(item["kind"]) for item in catalog or []}
                if catalog_unavailable:
                    host_kinds = {"skill"}
                elif catalog_configured and not host_kinds:
                    host_kinds = set(validated["sources"]) - {"procedure"}
                # A request that carries a visible-tool snapshot owns its tool
                # list. The process catalog may only add summaries for entries
                # already in that snapshot, even when the snapshot is empty.
                # Without a snapshot, an explicit discovery request may use the
                # process catalog as its tool source.
                caller = [{key: item[key] for key in ("kind", "id", "name", "description")}
                          for item in validated["catalog"]]
                caller_skills = [item for item in caller if item["kind"] == "skill"]
                caller_tools = [item for item in caller if item["kind"] == "tool"]
                host_skills = [{key: item[key] for key in ("kind", "id", "name", "description")}
                               for item in catalog or []
                               if item["kind"] == "skill" and "skill" in validated["sources"]]
                host_tools = [{key: item[key] for key in ("kind", "id", "name", "description")}
                              for item in catalog or []
                              if item["kind"] == "tool" and "tool" in validated["sources"]]
                by_id = {item["id"]: item for item in host_tools}
                by_name = {item["name"]: item for item in host_tools}
                supplemented = []
                for item in caller_tools:
                    host = by_id.get(item["id"]) or by_name.get(item["name"])
                    if host and host["description"]:
                        item = {**item, "description": host["description"]}
                    supplemented.append(item)
                if has_visible_snapshot:
                    merged = supplemented + (host_skills or caller_skills)
                else:
                    merged = caller_tools + host_tools + (host_skills or caller_skills)
                deduped: list[dict[str, Any]] = []
                seen: set[tuple[str, str]] = set()
                for item in merged:
                    key = (item["kind"], item["id"])
                    if key in seen:
                        continue
                    seen.add(key)
                    deduped.append(item)
                discovery["catalog"] = deduped[:64]
                if catalog_unavailable:
                    unavailable = {str(item) for item in discovery.get("unavailable") or []}
                    unavailable.add("skill")
                    discovery["unavailable"] = sorted(unavailable)
                base["discovery"] = discovery
                effective = base
                host_catalog_kinds = sorted(host_kinds)
        return call(ToolSeed.toolbox_search, query, effective,
                    host_catalog_kinds=host_catalog_kinds)

    @server.tool()
    def toolbox_save(
        candidate: dict[str, Any],
        intent: str = "",
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit one normalized procedure candidate for persistence.

        Full targeted revisions require target_capability_id plus base_version_id
        and base_content_hash from the full method read. A changed base is rejected;
        read the current method and reconcile rather than relabeling an old draft.
        A configured project is the default for new saves. Shared creation from
        a project-scoped server goes through maintainer review and the local CLI.
        """
        context = scoped(context)
        if candidate.get("target_capability_id") is None:
            blocked = shared_creation_error(context)
            if blocked is not None:
                return blocked
        return call(ToolSeed.toolbox_save, candidate, intent, context)

    @server.tool()
    def toolbox_run(
        capability: str,
        args: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Deliver the guidance of a ready procedure capability.

        Use the same project scope as the search in options.namespace. By ID
        or name, delivery uses the selected project and global. The configured
        project is the default when present; otherwise the default is global.

        By default returns one complete method body in result.content. Set
        options.view='structured' for result.experience (plain text falls back to
        text), or options.view='legacy' for both fields. Each view keeps the same
        delivery IDs and guidance_delivered/task_outcome=unknown semantics.
        """
        return call(ToolSeed.toolbox_run, capability, args, scoped(options))

    @server.tool()
    def toolbox_stats() -> dict[str, Any]:
        """Read capability, search, delivery and evidence statistics."""
        return call(ToolSeed.toolbox_stats)

    @server.tool()
    def toolbox_learn(
        experience: Annotated[dict[str, Any], Field(json_schema_extra=EXPERIENCE_SCHEMA)],
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Keep a worthwhile observed method, failure lesson or tool recipe.

        A verified, reusable method may be submitted directly: learn checks for
        duplicates before writing. Exact duplicates append observations. A
        high-confidence possible duplicate returns needs_review with up to three
        candidates and writes nothing; compare them, revise the original, set
        context.duplicate_policy='allow_distinct' to keep a genuinely separate
        entry, or skip. Search before a task when looking for a reusable method.
        Required experience: problem, when_to_use, method, reuse_reason, validation
        (actual observations and limits, not a claim of general success). Optional
        pitfalls contain attempt/observed/lesson; tool_recipes contain
        purpose/tool_hint/usage/check.
        Include checks, triggers, not_for, tags, applicability and source_refs as
        useful. To revise, pass target_capability_id, base_version_id and
        base_content_hash from the full method read, and the COMPLETE updated
        method; revisions remain candidates until separately promoted. This tool
        never runs scripts or turns agent observations into verified task success.

        After reuse, instead pass target_capability_id, reuse, validation and
        reuse_reason. reuse requires invocation_id/version_id/content_hash from
        toolbox_run, application (applied|partial|not_applied) and actions (what
        was actually used or why not). Optional amendment adds guidance/checks/
        not_for to that exact current version as a candidate. Without amendment,
        this appends observations only, preserving the method and capability ID.
        A configured project is the default for new learning. Suggest shared
        publication to the maintainer, who can review it and use the local CLI.
        """
        context = scoped(context)
        if "reuse" not in experience and experience.get("target_capability_id") is None:
            blocked = shared_creation_error(context)
            if blocked is not None:
                return blocked
        return call(ToolSeed.toolbox_learn, experience, context)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="toolseed-mcp")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="override TOOLSEED_DATA_DIR / ~/.toolseed",
    )
    parser.add_argument("--probe", action="store_true",
                        help="report runtime tools and features without opening the capability database")
    parser.add_argument(
        "--catalog",
        default=None,
        help="host-configured JSON summary of visible skills/tools for discovery search; "
             "missing files are treated as not configured",
    )
    parser.add_argument(
        "--namespace", default=os.environ.get("TOOLSEED_NAMESPACE", ""),
        help="default project namespace for search, delivery and learning (or TOOLSEED_NAMESPACE)",
    )
    args = parser.parse_args()
    if args.probe:
        import asyncio
        import json
        from importlib.metadata import version

        from mcp import Client

        from .core.storage import MIGRATIONS, default_data_dir

        async def probe() -> list[str]:
            async with Client(create_server()) as client:
                return [item.name for item in (await client.list_tools()).tools]

        from pathlib import Path

        print(json.dumps({"ok": True, "tools": asyncio.run(probe()),
                          "core_version": version("toolseed"),
                          "schema_version": max(MIGRATIONS),
                          "module_path": str(Path(__file__).resolve()),
                          "features": {"read_only_search": True, "revision_base_binding": True},
                          "data_dir": str(Path(args.data_dir or default_data_dir()).expanduser().resolve())}))
        return
    catalog, catalog_unavailable = load_catalog_file(args.catalog)
    try:
        core = ToolSeed(args.data_dir) if args.data_dir else ToolSeed()
    except MigrationConflict as exc:
        print(str(exc), file=sys.stderr)
        print(
            "run: python -m toolseed migrate-check "
            f"--data-dir {args.data_dir or '~/.toolseed'}",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    try:
        create_server(core, catalog, catalog_unavailable, bool(args.catalog),
                      namespace=args.namespace).run()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
