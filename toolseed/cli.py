"""Command line entry point for local inspection and management."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, cast

from .core.api import ToolSeed
from .core.migration import (
    flatten_merge_graph,
    inspect_duplicate_identities,
    repair_duplicate_identities,
)
from .core.storage import MigrationConflict


def _payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise SystemExit("payload must be a JSON object")
    return data


def _read_only_maintenance(data_dir: str | None, payload: dict[str, Any]) -> int:
    """Inspect a maintenance report without creating, migrating or mutating a library."""
    import sqlite3
    from pathlib import Path

    from .core.candidates import CandidateService
    from .core.evidence import Evidence
    from .core.maintenance_service import MaintenanceService
    from .core.registry import Registry
    from .core.storage import Store, default_data_dir

    root = Path(data_dir).expanduser() if data_dir else Path(default_data_dir()).expanduser()
    database = root / "toolseed.sqlite3"
    if not database.is_file():
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "LIBRARY_NOT_FOUND",
                        "message": "the ToolSeed library does not exist; maintenance is read-only",
                    },
                    "library": {"status": "missing"},
                },
                ensure_ascii=False,
            )
        )
        return 2

    store = None
    try:
        store = Store(root, read_only=True)
        service = MaintenanceService(
            store,
            Registry(store),
            Evidence(store),
            CandidateService(store, Registry(store), Evidence(store)),
        )
        result = service.maintenance_report(
            namespace=payload.get("namespace"),
            category=payload.get("category"),
            limit=payload.get("limit", 50),
            offset=payload.get("offset", 0),
            valid_for_days=payload.get("valid_for_days"),
            tool_changes=payload.get("tool_changes"),
        )
    except ValueError as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "LIBRARY_SCHEMA_OUTDATED",
                        "message": str(exc),
                    },
                    "library": {"status": "not_ready"},
                },
                ensure_ascii=False,
            )
        )
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": {"code": "LIBRARY_NOT_READABLE", "message": str(exc)},
                    "library": {"status": "unreadable"},
                },
                ensure_ascii=False,
            )
        )
        return 2
    finally:
        if store is not None:
            store.close()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 2


def main(argv: list[str] | None = None) -> int:
    from .install_cli import COMMANDS as HOST_COMMANDS
    from .install_cli import main as host_main
    from .management import COMMANDS
    from .management import main as management_main

    arguments = list(argv) if argv is not None else sys.argv[1:]
    if not arguments:
        # `uvx toolseed` with no arguments starts the MCP server, so MCP
        # registry clients that install the package by name reach the server
        # instead of the CLI. Any argument keeps the CLI behavior below.
        from .mcp_server import main as mcp_main

        mcp_main()
        return 0
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument("--data-dir")
    common.add_argument("--text", action="store_true")
    common.add_argument("--json", action="store_true")
    _, remaining = common.parse_known_args(arguments)
    if remaining and remaining[0] in HOST_COMMANDS:
        return host_main(arguments)
    if remaining and remaining[0] in COMMANDS:
        return management_main(arguments)
    parser = argparse.ArgumentParser(prog="toolseed")
    parser.add_argument(
        "operation",
        choices=[
            "search",
            "save",
            "learn",
            "run",
            "stats",
            "quarantine",
            "quarantine-version",
            "release",
            "release-version",
            "promote-version",
            "rollback",
            "version-report",
            "maintenance",
            "maintenance-run",
            "list-decisions",
            "dismiss-decision",
            "apply-decision",
            "record-observation",
            "list-observations",
            "set-observation-status",
            "expire-version-observations",
            "archive",
            "record-outcome",
            "record-verification",
            "prepare-revision-validation",
            "complete-revision-validation",
            "migrate-check",
            "migrate-repair",
            "migrate-flatten",
        ],
    )
    parser.add_argument("payload", nargs="?", default=None, help="JSON object; omitted reads stdin")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--read-only", action="store_true",
                        help="search only: use a read-only snapshot without creating or migrating a library")
    parser.add_argument("--canonical", action="append", default=None)
    parser.add_argument("--merge-capability", action="append", default=None)
    parser.add_argument("--no-backup", action="store_true")
    parser.epilog = ("只读管理命令：status、capabilities list、capabilities show ID、activity、evidence、ui。"
                     "例如 toolseed capabilities list --help；默认 JSON，--text 可读输出。")
    namespace = parser.parse_args(argv)
    if namespace.read_only and namespace.operation != "search":
        parser.error("--read-only is only supported for search")

    if namespace.operation == "migrate-check":
        result = inspect_duplicate_identities(namespace.data_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2

    if namespace.operation == "migrate-repair":
        if not namespace.canonical:
            print(json.dumps({"ok": False, "error": "--canonical is required"}, indent=2))
            return 2
        result = repair_duplicate_identities(
            namespace.data_dir,
            namespace.canonical,
            merge_capabilities=namespace.merge_capability,
            make_backup=not namespace.no_backup,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2

    if namespace.operation == "migrate-flatten":
        if not namespace.canonical:
            print(json.dumps({"ok": False, "error": "--canonical is required"}, indent=2))
            return 2
        result = flatten_merge_graph(
            namespace.data_dir,
            namespace.canonical,
            merge_capabilities=namespace.merge_capability,
            make_backup=not namespace.no_backup,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 2

    raw = namespace.payload
    if raw is None and namespace.operation != "stats" and not sys.stdin.isatty():
        raw = sys.stdin.read() or None
    payload = _payload(raw)

    if "candidate" in payload:
        candidate = payload["candidate"]
    else:
        candidate = {k: v for k, v in payload.items() if k not in ("intent", "context")}
    intent = payload.get("intent", "")
    context = payload.get("context")

    if namespace.read_only:
        import sqlite3

        from .core.registry import Registry
        from .core.search import Search
        from .core.storage import Store, default_data_dir

        try:
            store = Store(namespace.data_dir or default_data_dir(), read_only=True)
            try:
                result = Search(store, Registry(store)).search(payload.get("query", ""), context)
            finally:
                store.close()
        except (OSError, sqlite3.Error, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if namespace.operation == "maintenance":
        return _read_only_maintenance(namespace.data_dir, payload)

    try:
        app = ToolSeed(namespace.data_dir)
    except MigrationConflict as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(exc),
                    "hint": (
                        "run: python -m toolseed migrate-check "
                        f"--data-dir {namespace.data_dir or '~/.toolseed'}"
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2
    try:
        if namespace.operation == "search":
            result = app.toolbox_search(payload.get("query", ""), context)
        elif namespace.operation == "save":
            result = app.toolbox_save(candidate, intent, context)
        elif namespace.operation == "learn":
            result = app.toolbox_learn(payload.get("experience"), context)
        elif namespace.operation == "prepare-revision-validation":
            result = app.prepare_revision_validation(payload.get("binding"), payload.get("environment"))
        elif namespace.operation == "complete-revision-validation":
            result = app.complete_revision_validation(payload.get("receipt"))
        elif namespace.operation == "run":
            result = app.toolbox_run(
                payload.get("capability"), payload.get("args"), payload.get("options")
            )
        elif namespace.operation == "stats":
            result = app.toolbox_stats()
        elif namespace.operation == "quarantine":
            result = app.quarantine(
                payload.get("capability_id"), payload.get("reason", "manual quarantine")
            )
        elif namespace.operation == "quarantine-version":
            result = app.quarantine_version(
                payload.get("version_id"), payload.get("reason", "manual quarantine")
            )
        elif namespace.operation == "release":
            result = app.release_capability(
                payload.get("capability_id"),
                cast(str, payload.get("reason")),
                payload.get("evidence_ref"),
            )
        elif namespace.operation == "release-version":
            result = app.release_version(
                payload.get("version_id"),
                cast(str, payload.get("reason")),
                payload.get("evidence_ref"),
            )
        elif namespace.operation == "promote-version":
            result = app.promote_version(
                payload.get("version_id"),
                cast(str, payload.get("reason")),
                payload.get("evidence_ref"),
            )
        elif namespace.operation == "rollback":
            result = app.rollback_version(
                payload.get("capability_id"),
                payload.get("version_id"),
                payload.get("reason"),
                payload.get("evidence_ref"),
            )
        elif namespace.operation == "version-report":
            result = app.version_report(payload.get("version_id"))
        elif namespace.operation == "maintenance":
            result = app.maintenance_report(
                namespace=payload.get("namespace"),
                category=payload.get("category"),
                limit=payload.get("limit", 50),
                offset=payload.get("offset", 0),
                valid_for_days=payload.get("valid_for_days"),
                tool_changes=payload.get("tool_changes"),
            )
        elif namespace.operation == "maintenance-run":
            result = app.run_maintenance(
                namespace=payload.get("namespace"),
                category=payload.get("category"),
                limit=payload.get("limit", 50),
                offset=payload.get("offset", 0),
                valid_for_days=payload.get("valid_for_days"),
                tool_changes=payload.get("tool_changes"),
            )
        elif namespace.operation == "list-decisions":
            result = app.list_evolution_decisions(
                status=payload.get("status"),
                capability_id=payload.get("capability_id"),
            )
        elif namespace.operation == "dismiss-decision":
            result = app.dismiss_evolution_decision(
                payload.get("decision_id"),
                payload.get("resolution"),
            )
        elif namespace.operation == "apply-decision":
            result = app.apply_evolution_decision(
                payload.get("decision_id"),
                payload.get("resolution"),
            )
        elif namespace.operation == "record-observation":
            result = app.record_observation(
                capability_id=payload.get("capability_id"),
                observation_type=payload.get("observation_type"),
                summary=payload.get("summary"),
                version_id=payload.get("version_id"),
                evidence_ids=payload.get("evidence_ids"),
                applicability=payload.get("applicability"),
                generation_method=payload.get("generation_method", "human"),
                confidence=payload.get("confidence"),
            )
        elif namespace.operation == "list-observations":
            result = app.list_observations(
                capability_id=payload.get("capability_id"),
                version_id=payload.get("version_id"),
                status=payload.get("status"),
            )
        elif namespace.operation == "set-observation-status":
            result = app.set_observation_status(
                payload.get("observation_id"),
                payload.get("status"),
                payload.get("reason"),
            )
        elif namespace.operation == "expire-version-observations":
            result = app.expire_version_observations(
                payload.get("version_id"),
                payload.get("reason_code", "policy_or_environment_changed"),
            )
        elif namespace.operation == "record-verification":
            result = app.record_version_verification(
                version_id=payload.get("version_id"),
                content_hash=payload.get("content_hash"),
                outcome=payload.get("outcome"),
                source_type=payload.get("source_type"),
                verification_ref=payload.get("verification_ref"),
                verification=payload.get("verification"),
            )
        elif namespace.operation == "archive":
            result = app.archive(
                payload.get("capability_id"), payload.get("reason", "manual archive")
            )
        else:
            result = app.record_task_outcome(
                capability_id=payload.get("capability_id"),
                version_id=payload.get("version_id"),
                invocation_id=payload.get("invocation_id"),
                outcome=payload.get("outcome"),
                source_type=payload.get("source_type"),
                task_id=payload.get("task_id"),
                summary=payload.get("summary"),
            )
    finally:
        app.close()

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
