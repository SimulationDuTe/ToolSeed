"""Repeatable retrieval baseline for ToolSeed (step 2).

The baseline answers three questions with synthetic data only:

1. does a known problem retrieve the right capability, and at which rank;
2. do weak matches, wrong tools and unavailable versions stay out;
3. how long do Core and the Codex Hook take at 100 / 1,000 / 5,000 ready
   capabilities, and how often is the Hook query unavailable.

Quality expectations are fixed before any query runs: samples are inserted
under stable labels, then labels are mapped to the real capability and version
ids. Nothing is inferred from the cards the program happens to return.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from toolseed import ToolSeed
from toolseed.core.registry import STATUS_READY, Registry
from toolseed.core.search import Search
from toolseed.core.storage import Store

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_ENTRY = REPO_ROOT / "integrations" / "codex" / "src" / "toolseed-hook.mjs"
TEST_DATA = REPO_ROOT / ".test-data" / "recall-baseline"

SCHEMA_VERSION = 1
DEFAULT_SIZES = (100, 1000, 5000)
DEFAULT_REPETITIONS = 10
WARMUP_RUNS = 1
HOOK_TIMEOUT_MS = 1500  # production default; the baseline never changes it
SUBPROCESS_TIMEOUT_S = 120
PATHS = ("core", "hook")
SMALL_LIBRARY = 100  # the hook must finish a query at or below this size

PROBE_TOOL = "mcp__baseline__probe_kestrel"
PROBE_CODE = "BASELINE-ERR-7F3A"
TASK_QUERY = "kestrel turbine alignment"
MISS_QUERY = "finance market forecast"


def iso_now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Fixed sample data
# ---------------------------------------------------------------------------


def experience(**changes: Any) -> dict[str, Any]:
    """The repository's reviewed sprite/alpha experience, reworded only here."""
    value: dict[str, Any] = {
        "problem": "Diagnose texture atlas alpha loss",
        "when_to_use": "An exported sprite shows an opaque background",
        "method": "Inspect the native alpha channel, export a transparent PNG, and reopen the exported artifact.",
        "reuse_reason": "Avoid repeating a misleading preview-only check across sprite exports.",
        "validation": "One exported PNG reopened with transparent corner pixels; other exporters untested.",
        "triggers": ["checkerboard-baked-into-png"],
        "pitfalls": [{
            "attempt": "Trust the editor checkerboard",
            "observed": "Export still had an opaque background",
            "lesson": "Inspect alpha in the reopened artifact, not just the editor preview",
        }],
        "tool_recipes": [{
            "purpose": "Validate transparency",
            "tool_hint": "inspect_alpha",
            "usage": "Inspect the alpha channel of the output path parameter",
            "check": "Background alpha is zero and subject remains intact",
        }],
        "checks": ["Reopen the exported file and check its alpha channel"],
        "not_for": ["Formats without an alpha channel"],
        "tags": ["sprite", "alpha"],
        "source_refs": ["task:A/export-check"],
    }
    value.update(changes)
    return value


def zh_experience(**changes: Any) -> dict[str, Any]:
    return experience(
        name="导出透明精灵",
        problem="图像导出后不透明",
        when_to_use="透明精灵导出后出现黑色背景",
        method="检查原图透明通道，导出 PNG，再重新打开检查。",
        triggers=[], aliases=[], pitfalls=[], tool_recipes=[], checks=[], tags=[],
        **changes,
    )


def alias_experience(**changes: Any) -> dict[str, Any]:
    return experience(
        name="bridge-cue",
        problem="Diagnose frobnication",
        when_to_use="Widget needs recalibration",
        method="Inspect widget state, reset calibration and compare readings.",
        aliases=["量子旋钮偏移复位"],
        triggers=["旋钮读数漂移"],
        pitfalls=[], tool_recipes=[], checks=[], tags=[],
        **changes,
    )


def scope_experience(name: str, applicability: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "problem": name,
        "when_to_use": f"{name} for the workspace check",
        "method": f"Run the {name.lower()} checklist and compare the sample.",
        "reuse_reason": "Keep the synthetic scope probe repeatable.",
        "validation": "Synthetic scope probe observed once.",
        "triggers": [], "aliases": [], "pitfalls": [], "tool_recipes": [], "checks": [], "tags": [],
        "not_for": [],
        "applicability": applicability or {},
    }


TASK_TARGET: dict[str, Any] = {
    "name": "Kestrel turbine alignment triage",
    "problem": "Kestrel turbine alignment drifts during the baseline pass",
    "when_to_use": "Kestrel turbine alignment drifts on the synthetic rig",
    "method": "Measure kestrel turbine alignment, then compare the drift against the previous run.",
    "reuse_reason": "Keep the synthetic alignment check repeatable.",
    "validation": "Synthetic alignment observed once.",
    "triggers": [], "aliases": [], "pitfalls": [], "tool_recipes": [], "checks": [], "tags": [],
}
ERROR_TARGET: dict[str, Any] = {
    "name": "Baseline probe failure triage",
    "problem": "Baseline probe failure triage for the synthetic rig",
    "when_to_use": f"A synthetic probe returns {PROBE_CODE} during the baseline run",
    "method": f"Read the probe output, confirm {PROBE_CODE}, then rerun the synthetic probe.",
    "reuse_reason": "Keep the synthetic probe failure check repeatable.",
    "validation": "Synthetic probe failure observed once.",
    "triggers": [PROBE_CODE], "aliases": [], "pitfalls": [], "tool_recipes": [], "checks": [], "tags": [],
}

FILLER_WORDS = ("cobalt", "palette", "ledger", "parcel", "granite",
                "harbor", "meadow", "lantern", "compass", "quarry")
FILLER_CONTENT_BYTES = 1024


def filler_record(index: int) -> tuple[str, dict[str, Any]]:
    """Deterministic filler: stable order, stable names, about 1 KiB of text."""
    word = FILLER_WORDS[index % len(FILLER_WORDS)]
    name = f"Synthetic routine {index:04d} {word}"
    description = f"Synthetic workload entry {index:04d} for {word} review"
    when_to_use = f"Synthetic batch {index:04d} keeps the {word} checklist"
    line = (f"Entry {index:04d} keeps the {word} checklist and the {word} ledger "
            f"aligned with the batch record. ")
    content = (line * 16)[:FILLER_CONTENT_BYTES]
    manifest = {
        "name": name,
        "kind": "procedure",
        "description": description,
        "when_to_use": when_to_use,
        "not_for": [],
        "tags": [word],
        "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []},
    }
    return content, manifest


def content_digest(manifest: dict[str, Any], content: str) -> str:
    payload = json.dumps({"protocol_version": 1, "manifest": manifest, "content": content},
                         ensure_ascii=False, sort_keys=True)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Quality cases
# ---------------------------------------------------------------------------


def core_context(phase: str, **extra: Any) -> dict[str, Any]:
    context: dict[str, Any] = {
        "harnesses": ["codex"],
        "operating_systems": ["windows"],
        "required_tools": [],
        "required_tools_complete": False,
        "recall": {"phase": phase},
    }
    for key, value in extra.items():
        if key == "recall":
            context["recall"].update(value)
        else:
            context[key] = value
    return context


def expected_text(spec: dict[str, Any]) -> str:
    if spec.get("expect_empty"):
        return "0 cards"
    if spec.get("expect_count") is not None:
        return f"{spec['expect_count']} cards from {', '.join(spec.get('expect_labels', []))}"
    suffix = f" (version {spec['expect_version']})" if spec.get("expect_version") else ""
    exact = "exactly" if spec.get("exact", True) else "at rank 1"
    return f"{exact}: {', '.join(spec.get('expect_labels', []))}{suffix}"


def judge(order: list[str], cards: list[dict[str, Any]], spec: dict[str, Any]) -> bool:
    if spec.get("expect_empty"):
        return len(cards) == 0
    labels = spec.get("expect_labels") or []
    if spec.get("expect_count") is not None:
        if len(cards) != spec["expect_count"]:
            return False
        return set(order) <= set(labels) if labels else True
    if not labels or not order or order[0] != labels[0]:
        return False
    if spec.get("exact", True) and order != labels:
        return False
    if spec.get("expect_version") and any(
        card["version_id"] != spec["expect_version"] for card in cards
    ):
        return False
    return not (spec.get("forbid_version") and any(
        card["version_id"] == spec["forbid_version"] for card in cards
    ))


def quality_record(case_id: str, step: str, phase: str, query: str, spec: dict[str, Any],
                   order: list[str], cards: list[dict[str, Any]],
                   passed: bool, detail: str | None = None,
                   error: dict[str, Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "case_id": case_id,
        "step": step,
        "phase": phase,
        "query": query,
        "expected": expected_text(spec),
        "actual_order": order,
        "card_count": len(cards),
        "passed": passed,
    }
    versions = [card.get("version_id") for card in cards]
    if versions:
        record["actual_versions"] = versions
    request = {"context": spec.get("context") or {}}
    for key in ("tools", "error_codes", "recall"):
        if spec.get(key):
            request[key] = spec[key]
    if any(request.values()):
        record["request"] = request
    if detail:
        record["detail"] = detail
    if error is not None:
        record["error"] = error
    return record


def run_check(search: Search, spec: dict[str, Any], labels: dict[str, dict[str, Any]],
              reverse: dict[str, str]) -> dict[str, Any]:
    context = core_context(spec.get("phase", "task"), **(spec.get("context") or {}))
    if spec.get("recall"):
        context["recall"].update(spec["recall"])
    body = search.search(spec["query"], context)
    if "error" in body:
        return quality_record(spec["case"], spec.get("step", ""), spec.get("phase", "task"),
                              spec["query"], spec, [], [], False, error=body["error"])
    cards = body.get("results") or []
    order = [reverse.get(card["capability_id"], card["capability_id"]) for card in cards]
    return quality_record(spec["case"], spec.get("step", ""), spec.get("phase", "task"),
                          spec["query"], spec, order, cards, judge(order, cards, spec))


def run_group(work_root: Path, group: str,
              samples: list[tuple[str, dict[str, Any], str | None]],
              checks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str], dict[str, dict[str, Any]]]:
    path = work_root / group
    labels: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    app = ToolSeed(str(path))
    try:
        for label, payload, namespace in samples:
            context = {"namespace": namespace} if namespace and namespace != "global" else {}
            result = app.toolbox_learn(payload, context)
            if result.get("status") != "accepted":
                failures.append(f"{group}/{label}: {json.dumps(result, ensure_ascii=False)}")
                continue
            labels[label] = {
                "capability_id": result["capability_id"],
                "version_id": result["version_id"],
                "content_hash": result["content_hash"],
            }
    finally:
        app.close()
    reverse = {value["capability_id"]: label for label, value in labels.items()}
    store = Store(path, read_only=True)
    try:
        search = Search(store, Registry(store))
        records = [run_check(search, spec, labels, reverse) for spec in checks]
    finally:
        store.close()
    return records, failures, labels


def run_scope_case(work_root: Path) -> tuple[list[dict[str, Any]], list[str], dict[str, dict[str, Any]]]:
    """Every filter is proven twice: visible before, absent after, same query."""
    path = work_root / "scope"
    records: list[dict[str, Any]] = []
    failures: list[str] = []
    specs = [
        ("scope_global", "Quasar lattice global probe", "global", None),
        ("scope_project", "Quasar helix project probe", "project-alpha", None),
        ("scope_other", "Quasar orbit other probe", "project-beta", None),
        ("scope_os", "Quasar prism linux probe", "global", {"operating_systems": ["linux"]}),
        ("scope_archived", "Quasar ember archived probe", "global", None),
        ("scope_quarantined", "Quasar cinder isolated probe", "global", None),
        ("scope_pending", "Quasar voyage pending probe", "global", None),
    ]
    labels: dict[str, dict[str, Any]] = {}
    app = ToolSeed(str(path))
    try:
        for label, name, namespace, applicability in specs:
            context = {"namespace": namespace} if namespace != "global" else {}
            result = app.toolbox_learn(scope_experience(name, applicability), context)
            if result.get("status") != "accepted":
                failures.append(f"scope/{label}: {json.dumps(result, ensure_ascii=False)}")
                continue
            labels[label] = {
                "capability_id": result["capability_id"],
                "version_id": result["version_id"],
                "content_hash": result["content_hash"],
            }
    finally:
        app.close()
    if failures:
        return records, failures, labels
    reverse = {value["capability_id"]: label for label, value in labels.items()}
    positive = [
        {"case": "scope_lifecycle", "step": "global_visible", "query": "quasar lattice",
         "phase": "task", "expect_labels": ["scope_global"]},
        {"case": "scope_lifecycle", "step": "project_visible", "query": "quasar helix",
         "phase": "task", "context": {"namespace": "project-alpha"}, "expect_labels": ["scope_project"]},
        {"case": "scope_lifecycle", "step": "other_project_visible_in_own_scope", "query": "quasar orbit",
         "phase": "task", "context": {"namespace": "project-beta"}, "expect_labels": ["scope_other"]},
        {"case": "scope_lifecycle", "step": "os_compatible_visible", "query": "quasar prism",
         "phase": "task", "context": {"operating_systems": ["linux"]}, "expect_labels": ["scope_os"]},
        {"case": "scope_lifecycle", "step": "archived_visible_before", "query": "quasar ember",
         "phase": "task", "expect_labels": ["scope_archived"]},
        {"case": "scope_lifecycle", "step": "quarantined_visible_before", "query": "quasar cinder",
         "phase": "task", "expect_labels": ["scope_quarantined"]},
        {"case": "scope_lifecycle", "step": "pending_base_visible", "query": "quasar voyage",
         "phase": "task", "expect_labels": ["scope_pending"],
         "expect_version": labels["scope_pending"]["version_id"]},
    ]
    store = Store(path, read_only=True)
    try:
        search = Search(store, Registry(store))
        records.extend(run_check(search, spec, labels, reverse) for spec in positive)
    finally:
        store.close()

    revision_id: str | None = None
    app = ToolSeed(str(path))
    try:
        app.archive(labels["scope_archived"]["capability_id"], "baseline scope case")
        app.quarantine(labels["scope_quarantined"]["capability_id"], "baseline scope case")
        revision = app.toolbox_learn({
            "problem": "Quasar voyage pending probe",
            "when_to_use": "Quasar voyage pending probe for the revised workspace check",
            "method": "Run the revised quasar voyage checklist and compare two samples.",
            "reuse_reason": "Synthetic pending revision for the baseline scope case.",
            "validation": "Synthetic revision observed once.",
            "target_capability_id": labels["scope_pending"]["capability_id"],
            "base_version_id": labels["scope_pending"]["version_id"],
            "base_content_hash": labels["scope_pending"]["content_hash"],
        }, {})
        old_version_id = labels["scope_pending"]["version_id"]
        new_version_id = revision.get("version_id")
        revision_check = {
            "case_id": "scope_revision", "step": "pending_revision_created", "phase": "learn",
            "query": "Quasar voyage pending probe",
            "expected": "status=accepted, version_status=candidate, "
                        "new version_id different from the ready version",
            "actual": {"status": revision.get("status"),
                       "version_status": revision.get("version_status"),
                       "ready_version_id": old_version_id,
                       "revision_version_id": new_version_id},
            "passed": revision.get("status") == "accepted"
            and revision.get("version_status") == "candidate"
            and bool(new_version_id) and new_version_id != old_version_id,
        }
        records.append(revision_check)
        if revision_check["passed"]:
            revision_id = new_version_id
        else:
            failures.append(f"scope/pending revision not isolated as a candidate: "
                            f"{json.dumps(revision, ensure_ascii=False)}")
    finally:
        app.close()

    negative = [
        {"case": "scope_lifecycle", "step": "other_project_hidden", "query": "quasar orbit",
         "phase": "task", "context": {"namespace": "project-alpha"}, "expect_empty": True},
        {"case": "scope_lifecycle", "step": "os_incompatible_hidden", "query": "quasar prism",
         "phase": "task", "context": {"operating_systems": ["windows"]}, "expect_empty": True},
        {"case": "scope_lifecycle", "step": "archived_hidden", "query": "quasar ember",
         "phase": "task", "expect_empty": True},
        {"case": "scope_lifecycle", "step": "quarantined_hidden", "query": "quasar cinder",
         "phase": "task", "expect_empty": True},
        {"case": "scope_lifecycle", "step": "pending_version_hidden", "query": "quasar voyage",
         "phase": "task", "expect_labels": ["scope_pending"],
         "expect_version": labels["scope_pending"]["version_id"],
         "forbid_version": revision_id},
    ]
    store = Store(path, read_only=True)
    try:
        search = Search(store, Registry(store))
        records.extend(run_check(search, spec, labels, reverse) for spec in negative)
    finally:
        store.close()
    if revision_id is None:
        failures.append("scope/pending revision id missing")
    else:
        labels["scope_pending"]["candidate_version_id"] = revision_id
    return records, failures, labels


def run_quality(work_root: Path) -> tuple[list[dict[str, Any]], list[str], dict[str, dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    failures: list[str] = []
    mapping: dict[str, dict[str, Any]] = {}
    budget_samples = [
        (f"budget_{suffix}", experience(
            name=f"Hologram mosaic calibration {suffix}",
            problem="Hologram mosaic calibration drift",
            when_to_use="Hologram mosaic calibration check",
            method=f"Compare hologram mosaic calibration samples on the bench for {suffix}.",
            triggers=[], aliases=[], pitfalls=[], tool_recipes=[], checks=[], tags=[],
        ), None)
        for suffix in ("selene", "titan", "nereid")
    ]
    groups = [
        ("transparency_en", [("en_alpha", experience(), None)], [
            {"case": "task_en", "query": "texture atlas alpha export", "phase": "task",
             "expect_labels": ["en_alpha"]},
            {"case": "task_zh_to_en", "query": "透明图像导出后出现黑色底图", "phase": "task",
             "expect_labels": ["en_alpha"]},
            {"case": "weak_term", "query": "透明", "phase": "task", "expect_empty": True},
            {"case": "unrelated", "query": "finance market forecast", "phase": "task", "expect_empty": True},
        ]),
        ("transparency_zh", [("zh_sprite", zh_experience(), None)], [
            {"case": "task_en_to_zh", "query": "export transparent sprite black background",
             "phase": "task", "expect_labels": ["zh_sprite"]},
        ]),
        ("alias", [("alias_bridge", alias_experience(), None)], [
            {"case": "task_alias", "query": "量子旋钮偏移复位", "phase": "task",
             "expect_labels": ["alias_bridge"]},
        ]),
        ("error_rank", [
            ("err_general", experience(), None),
            ("err_specific", experience(name="alpha-error-specific",
                                        method="Handle EXPORT_FAILED before checking alpha"), None),
        ], [
            {"case": "error_exact_rank", "query": "alpha export", "phase": "error",
             "recall": {"error_codes": ["EXPORT_FAILED"]}, "expect_labels": ["err_specific"],
             "exact": False},
        ]),
        ("error_partial", [
            ("err_partial", experience(triggers=["ERR-ALPHA-0042"], aliases=[]), None),
        ], [
            {"case": "error_partial", "query": "irrelevant ledger", "phase": "error",
             "recall": {"error_codes": ["ALPHA-0042"]}, "expect_empty": True},
        ]),
        ("tools", [("tool_alpha", experience(), None)], [
            {"case": "tools_fit", "query": "alpha", "phase": "tools",
             "recall": {"tool_hints": ["mcp__images__inspect_alpha"]},
             "expect_labels": ["tool_alpha"]},
            {"case": "tools_mismatch", "step": "tool_ok_task_wrong", "query": "finance",
             "phase": "tools", "recall": {"tool_hints": ["mcp__images__inspect_alpha"]},
             "expect_empty": True},
            {"case": "tools_mismatch", "step": "task_ok_tool_wrong", "query": "alpha",
             "phase": "tools", "recall": {"tool_hints": ["mcp__images__inspect_beta"]},
             "expect_empty": True},
        ]),
        ("budget", budget_samples, [
            {"case": "card_budget", "step": "budget_cap", "query": "hologram mosaic calibration",
             "phase": "task", "expect_labels": [label for label, _, _ in budget_samples],
             "expect_count": 2},
            *[
                {"case": "card_budget", "step": f"fit_{label}", "query": f"hologram mosaic calibration {label.split('_')[1]}",
                 "phase": "task", "expect_labels": [label], "exact": False}
                for label, _, _ in budget_samples
            ],
        ]),
    ]
    for group, samples, checks in groups:
        group_records, group_failures, group_mapping = run_group(work_root, group, samples, checks)
        records.extend(group_records)
        failures.extend(group_failures)
        mapping.update(group_mapping)
    scope_records, scope_failures, scope_mapping = run_scope_case(work_root)
    records.extend(scope_records)
    failures.extend(scope_failures)
    mapping.update(scope_mapping)
    return records, failures, mapping


# ---------------------------------------------------------------------------
# Timing corpus and measurement
# ---------------------------------------------------------------------------


def seed_corpus(path: Path, size: int) -> tuple[dict[str, Any], dict[str, str]]:
    app = ToolSeed(str(path))
    targets: dict[str, str] = {}
    filler_bytes: list[int] = []
    try:
        for label, payload in (("task_hit", TASK_TARGET), ("error_hit", ERROR_TARGET)):
            result = app.toolbox_learn(payload, {})
            if result.get("status") != "accepted":
                raise RuntimeError(f"target {label} was rejected: {json.dumps(result, ensure_ascii=False)}")
            targets[label] = result["capability_id"]
        fillers = size - len(targets)
        if fillers < 0:
            raise ValueError(f"size {size} is smaller than the fixed target set")
        with app.store.transaction():
            for index in range(fillers):
                content, manifest = filler_record(index)
                digest = content_digest(manifest, content)
                app.registry.create_with_version(manifest["name"], manifest, content, digest,
                                                 status=STATUS_READY, origin="baseline-fixture")
                filler_bytes.append(len(content.encode("utf-8")))
        ready = len(app.registry.deliverable_capabilities())
        measured = app.store.db.execute(
            "SELECT AVG(LENGTH(CAST(content AS BLOB))) AS avg_bytes FROM capability_versions"
        ).fetchone()["avg_bytes"]
    finally:
        app.close()
    if ready != size:
        raise RuntimeError(f"expected {size} ready capabilities, found {ready}")
    stats = {
        "size": size,
        "ready": ready,
        "targets": len(targets),
        "fillers": fillers,
        "avg_filler_content_bytes": round(statistics.mean(filler_bytes), 1) if filler_bytes else 0.0,
        "avg_content_bytes": round(float(measured or 0), 1),
        "synthetic": True,
    }
    return stats, targets


SCENARIOS = (
    {"name": "task_hit", "phase": "task", "query": TASK_QUERY, "prompt": TASK_QUERY,
     "expected": "task_hit"},
    {"name": "task_miss", "phase": "task", "query": MISS_QUERY, "prompt": MISS_QUERY,
     "expected": None},
    {"name": "error_hit", "phase": "error", "query": f"{PROBE_TOOL} {PROBE_CODE}",
     "tool": PROBE_TOOL, "code": PROBE_CODE, "expected": "error_hit"},
)
POSITIVE_SCENARIOS = frozenset(item["name"] for item in SCENARIOS if item["expected"])


def nearest_rank_p95(values: list[float]) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def hook_payload(scenario: dict[str, Any], session: str) -> dict[str, Any]:
    if scenario["phase"] == "error":
        return {
            "session_id": session, "turn_id": "t1", "hook_event_name": "PostToolUse",
            "tool_name": scenario["tool"], "tool_use_id": f"{session}-use",
            "tool_response": {"error": {"code": scenario["code"]}},
        }
    return {"session_id": session, "turn_id": "t1", "hook_event_name": "UserPromptSubmit",
            "prompt": scenario["prompt"]}


def hook_events(log_dir: Path) -> list[dict[str, Any]]:
    path = log_dir / "events.jsonl"
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def context_cards(text: str) -> list[dict[str, Any]]:
    line = next((item for item in reversed(text.splitlines()) if item.startswith("[")), None)
    if line is None:
        return []
    try:
        cards = json.loads(line)
    except json.JSONDecodeError:
        return []
    return cards if isinstance(cards, list) else []


def core_sample(search: Search, scenario: dict[str, Any], targets: dict[str, str]) -> dict[str, Any]:
    started = time.perf_counter()
    body = search.search(scenario["query"], core_context(
        scenario["phase"],
        **({"recall": {"tool_hints": [scenario["tool"]], "error_codes": [scenario["code"]]}}
           if scenario["phase"] == "error" else {}),
    ))
    elapsed_ms = (time.perf_counter() - started) * 1000
    if "error" in body:
        return {"elapsed_ms": elapsed_ms, "status": "error", "cards": 0, "queried": False,
                "expected_hit": False, "detail": body["error"]}
    cards = body.get("results") or []
    ids = {card.get("capability_id") for card in cards}
    expected = scenario["expected"]
    return {"elapsed_ms": elapsed_ms, "status": "candidate" if cards else "empty",
            "cards": len(cards), "queried": True,
            "expected_hit": bool(expected and targets[expected] in ids)}


def hook_sample(data_dir: Path, work: Path, size: int, scenario: dict[str, Any],
                repetition: int, node_bin: str, targets: dict[str, str]) -> dict[str, Any]:
    session = f"baseline-{size}-{scenario['name']}-{repetition}"
    sample_dir = work / f"hook-{size}-{scenario['name']}-{repetition}"
    state_dir = sample_dir / "state"
    log_dir = sample_dir / "logs"
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    command = [node_bin, str(HOOK_ENTRY), "--state-dir", str(state_dir), "--log-dir", str(log_dir),
               "--python", sys.executable, "--data-dir", str(data_dir)]
    payload = json.dumps(hook_payload(scenario, session), ensure_ascii=False).encode("utf-8")
    started = time.perf_counter()
    try:
        proc = subprocess.run(command, check=False, input=payload, capture_output=True,
                              timeout=SUBPROCESS_TIMEOUT_S)
        elapsed_ms = (time.perf_counter() - started) * 1000
    except (OSError, subprocess.TimeoutExpired) as exc:
        elapsed_ms = (time.perf_counter() - started) * 1000
        return {"elapsed_ms": elapsed_ms, "status": "error", "cards": 0, "queried": False,
                "expected_hit": False, "detail": type(exc).__name__, "stages": []}
    stdout = proc.stdout.decode("utf-8", errors="replace").strip()
    parsed: dict[str, Any] | None = None
    if stdout:
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            parsed = None
    context = ""
    if isinstance(parsed, dict):
        context = (parsed.get("hookSpecificOutput") or {}).get("additionalContext") or ""
    cards = context_cards(context) if context else []
    events = hook_events(log_dir)
    stages = [event.get("stage") for event in events]
    queried = "recall_searched" in stages or "recall_unavailable" in stages
    logged_cards = max(
        [event.get("candidate_count") or 0 for event in events
         if event.get("stage") in ("recall_searched", "recall_context_returned")] or [0])
    detail = None
    if proc.returncode != 0:
        status = "error"
        detail = proc.stderr.decode("utf-8", "replace")[-400:] or f"exit {proc.returncode}"
    elif "workflow_error" in stages:
        status = "error"
        detail = "workflow_error logged by the hook"
    elif stdout and not isinstance(parsed, dict):
        status = "error"
        detail = f"unparseable hook stdout: {stdout[:200]}"
    elif logged_cards and not cards:
        status = "error"
        detail = f"{logged_cards} card(s) logged but no card could be parsed from stdout"
    elif cards:
        status = "candidate"
    elif "recall_unavailable" in stages:
        status = "unavailable"
    elif "recall_searched" in stages:
        status = "empty"
    else:
        status = "not_queried"
    expected = scenario["expected"]
    hit = bool(expected) and any(card.get("capability_id") == targets[expected] for card in cards)
    return {"elapsed_ms": elapsed_ms, "status": status, "cards": len(cards),
            "expected_hit": hit, "queried": queried, "logged_cards": logged_cards,
            "stages": stages, "detail": detail}


def hit_rate(hits: int, positive_samples: int) -> float | None:
    return round(hits / positive_samples, 3) if positive_samples else None


def summarize(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for sample in samples:
        groups.setdefault((sample["path"], sample["size"], sample["scenario"]), []).append(sample)
    rows = []
    for (path, size, scenario), items in sorted(groups.items()):
        durations = [item["elapsed_ms"] for item in items]
        counts = Counter(item["status"] for item in items)
        positive = scenario in POSITIVE_SCENARIOS
        hits = sum(1 for item in items if item["expected_hit"]) if positive else 0
        rows.append({
            "path": path, "size": size, "scenario": scenario, "samples": len(items),
            "median_ms": round(statistics.median(durations), 3),
            "p95_ms": round(nearest_rank_p95(durations), 3),
            "min_ms": round(min(durations), 3), "max_ms": round(max(durations), 3),
            "status_counts": dict(sorted(counts.items())),
            "unavailable": counts.get("unavailable", 0),
            "positive_samples": len(items) if positive else 0,
            "hits": hits, "hit_rate": hit_rate(hits, len(items) if positive else 0),
        })
    return rows


def aggregate(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for sample in samples:
        groups.setdefault((sample["path"], sample["size"]), []).append(sample)
    rows = []
    for (path, size), items in sorted(groups.items()):
        durations = [item["elapsed_ms"] for item in items]
        counts = Counter(item["status"] for item in items)
        positive_items = [item for item in items if item["scenario"] in POSITIVE_SCENARIOS]
        hits = sum(1 for item in positive_items if item["expected_hit"])
        rows.append({"path": path, "size": size, "samples": len(items),
                     "median_ms": round(statistics.median(durations), 3),
                     "p95_ms": round(nearest_rank_p95(durations), 3),
                     "status_counts": dict(sorted(counts.items())),
                     "unavailable": counts.get("unavailable", 0),
                     "positive_samples": len(positive_items), "hits": hits,
                     "hit_rate": hit_rate(hits, len(positive_items))})
    return rows


def run_timing(work_root: Path, sizes: list[int], repetitions: int,
               node_bin: str) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    warmups: list[dict[str, Any]] = []
    corpus: list[dict[str, Any]] = []
    for size in sizes:
        data_dir = work_root / f"corpus-{size}"
        stats, targets = seed_corpus(data_dir, size)
        corpus.append(stats)
        store = Store(data_dir, read_only=True)
        try:
            search = Search(store, Registry(store))
            for scenario in SCENARIOS:
                for repetition in range(WARMUP_RUNS + repetitions):
                    result = core_sample(search, scenario, targets)
                    row = {"path": "core", "size": size, "scenario": scenario["name"],
                           "repetition": repetition - WARMUP_RUNS, **result}
                    (warmups if repetition < WARMUP_RUNS else samples).append(row)
        finally:
            store.close()
        for scenario in SCENARIOS:
            for repetition in range(WARMUP_RUNS + repetitions):
                result = hook_sample(data_dir, work_root, size, scenario,
                                     repetition - WARMUP_RUNS, node_bin, targets)
                row = {"path": "hook", "size": size, "scenario": scenario["name"],
                       "repetition": repetition - WARMUP_RUNS, **result}
                (warmups if repetition < WARMUP_RUNS else samples).append(row)
    return {
        "corpus": corpus,
        "samples": samples,
        "warmups": warmups,
        "summary": summarize(samples),
        "aggregate": aggregate(samples),
    }


def judge_sample(path: str, size: int, name: str, sample: dict[str, Any]) -> dict[str, Any] | None:
    """Return a failure record for one formal sample, or None when it is acceptable."""
    status = sample.get("status")
    cards = sample.get("cards", 0)
    if status == "error":
        return {"expected": "a sample without an execution error",
                "actual": f"error: {sample.get('detail') or 'unknown'}"}
    if path == "hook" and status == "not_queried":
        return {"expected": "a completed hook query", "actual": "not_queried: no search log"}
    if status == "unavailable":
        if path == "hook" and size > SMALL_LIBRARY:
            return None
        return {"expected": "a completed query",
                "actual": f"unavailable at {size} entries (status={status})"}
    if name in POSITIVE_SCENARIOS:
        if status == "candidate" and cards == 1 and sample.get("expected_hit") is True:
            return None
        return {"expected": "exactly 1 card carrying the expected capability",
                "actual": f"status={status} cards={cards} "
                          f"expected_hit={sample.get('expected_hit')}"}
    if status != "empty":
        return {"expected": "0 cards after a real search",
                "actual": f"status={status} cards={cards}"}
    if path == "hook" and not sample.get("queried"):
        return {"expected": "0 cards with recall_searched evidence",
                "actual": "no search log"}
    return None


def verify_timing(timing: dict[str, Any], sizes: list[int],
                  repetitions: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Coverage plus per-sample acceptance for exactly the requested sizes."""
    coverage: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    keyed: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for sample in timing["samples"]:
        keyed.setdefault((sample["path"], sample["size"], sample["scenario"]), []).append(sample)
    expected_reps = list(range(repetitions))
    requested = [(path, size, scenario["name"])
                 for size in sizes for path in PATHS for scenario in SCENARIOS]
    for path, size, name in sorted(requested, key=lambda cell: (cell[1], cell[0], cell[2])):
        items = keyed.get((path, size, name), [])
        reps = sorted(item["repetition"] for item in items)
        ok = reps == expected_reps
        coverage.append({"path": path, "size": size, "scenario": name,
                         "expected_samples": repetitions, "actual_samples": len(items),
                         "passed": ok})
        if not ok:
            failures.append({"path": path, "size": size, "scenario": name, "repetition": None,
                             "expected": f"formal samples at repetitions {expected_reps}",
                             "actual": f"repetitions {reps}"})
        for item in items:
            problem = judge_sample(path, size, name, item)
            if problem is not None:
                failures.append({"path": path, "size": size, "scenario": name,
                                 "repetition": item["repetition"],
                                 "status": item.get("status"),
                                 "elapsed_ms": item.get("elapsed_ms"), **problem})
    for (path, size, name), items in keyed.items():
        if (path, size, name) not in requested:
            failures.append({"path": path, "size": size, "scenario": name, "repetition": None,
                             "expected": "no samples for an unrequested cell",
                             "actual": f"{len(items)} samples"})
    for warmup in timing["warmups"]:
        if warmup.get("repetition", -1) >= 0:
            failures.append({"path": warmup["path"], "size": warmup["size"],
                             "scenario": warmup["scenario"],
                             "repetition": warmup.get("repetition"),
                             "expected": "warmups kept outside the formal samples",
                             "actual": "warmup recorded as a formal sample"})
    return coverage, failures


# ---------------------------------------------------------------------------
# Report and CLI
# ---------------------------------------------------------------------------


def git_value(*args: str) -> str | None:
    try:
        proc = subprocess.run(["git", *args], check=False, cwd=REPO_ROOT, capture_output=True,
                              text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.rstrip("\n") if proc.returncode == 0 else None


def node_version(node_bin: str) -> str | None:
    try:
        proc = subprocess.run([node_bin, "--version"], check=False, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def environment(node_bin: str) -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "node": node_version(node_bin),
        "platform": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
    }


def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks.recall_baseline",
        description="Repeatable ToolSeed retrieval baseline with synthetic data only.",
    )
    parser.add_argument("--quality-only", action="store_true",
                        help="run the fixed quality cases and skip timing")
    parser.add_argument("--sizes", nargs="+", type=int, default=list(DEFAULT_SIZES),
                        help="ready-capability counts for the timing corpus (default: 100 1000 5000)")
    parser.add_argument("--repetitions", type=int, default=DEFAULT_REPETITIONS,
                        help="timed samples per size, path and scenario (default: 10)")
    parser.add_argument("--out", default=str(TEST_DATA / "baseline.json"),
                        help="JSON report path (default: .test-data/recall-baseline/baseline.json)")
    parser.add_argument("--keep-work", action="store_true",
                        help="keep the temporary libraries under .test-data/recall-baseline/work")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if any(size < 10 for size in args.sizes):
        raise SystemExit("--sizes values must be at least 10")
    if args.repetitions < 1:
        raise SystemExit("--repetitions must be at least 1")
    node_bin = shutil.which("node") or "node"
    (TEST_DATA / "work").mkdir(parents=True, exist_ok=True)
    work_root = Path(tempfile.mkdtemp(prefix="run-", dir=TEST_DATA / "work"))
    started = time.perf_counter()
    quality: list[dict[str, Any]] = []
    quality_failures: list[str] = []
    mapping: dict[str, dict[str, Any]] = {}
    timing = None
    coverage: list[dict[str, Any]] = []
    sample_failures: list[dict[str, Any]] = []
    internal_error: str | None = None
    try:
        try:
            quality, quality_failures, mapping = run_quality(work_root)
        except Exception as exc:  # noqa: BLE001 - the report must be written regardless
            internal_error = f"quality: {type(exc).__name__}: {exc}"
        if internal_error is None and not args.quality_only:
            try:
                timing = run_timing(work_root, args.sizes, args.repetitions, node_bin)
                coverage, sample_failures = verify_timing(timing, args.sizes, args.repetitions)
            except Exception as exc:  # noqa: BLE001 - the report must be written regardless
                internal_error = f"timing: {type(exc).__name__}: {exc}"
        quality_ok = not quality_failures and all(item["passed"] for item in quality)
        when_quality_only = args.quality_only or timing is None
        verification_passed = (internal_error is None and quality_ok
                               and (when_quality_only or not sample_failures))
        status = git_value("status", "--porcelain")
        report = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": iso_now(),
            "mode": "quality" if args.quality_only else "full",
            "git": {
                "head": git_value("rev-parse", "HEAD"),
                "dirty": bool(status),
                "status_porcelain": status.splitlines() if status else [],
            },
            "environment": environment(node_bin),
            "config": {
                "quality_only": args.quality_only,
                "sizes": args.sizes,
                "repetitions": args.repetitions,
                "warmup_runs": 0 if args.quality_only else WARMUP_RUNS,
                "hook_timeout_ms": HOOK_TIMEOUT_MS,
                "hook_source": "integrations/codex/src/toolseed-hook.mjs",
                "python": Path(sys.executable).name,
                "node": Path(node_bin).name,
                "synthetic_load": True,
            },
            "quality": {
                "cases": quality,
                "passed": sum(1 for item in quality if item["passed"]),
                "failed": sum(1 for item in quality if not item["passed"]),
                "setup_failures": quality_failures,
                "mapping": mapping,
            },
            "timing": timing,
            "verification": {
                "coverage": coverage,
                "sample_failures": sample_failures,
                "quality_passed": quality_ok,
                "passed": verification_passed,
            },
            "error": internal_error,
            "notes": [
                "Synthetic corpus only; no user library, host install or real model call.",
                "Hook latency includes Node and Python process startup.",
                "Core latency reuses one read-only Store per corpus size.",
                "p95 uses the nearest-rank rule on all formal samples.",
                "Hook unavailable means the hook could not obtain a search result; it is not proof of a timeout.",
                "Hit rate counts only the positive scenarios (task_hit, error_hit).",
            ],
            "duration_ms": None,
        }
        report["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        out = Path(args.out)
        write_report(out, report)
    finally:
        if args.keep_work:
            print(f"work directory kept: {work_root}")
        else:
            shutil.rmtree(work_root, ignore_errors=True)
    print(f"report: {Path(args.out).resolve()}")
    print(f"quality: {report['quality']['passed']} passed, {report['quality']['failed']} failed")
    if report["timing"]:
        for row in report["timing"]["aggregate"]:
            print(f"{row['path']:5s} {row['size']:5d} n={row['samples']:2d} "
                  f"median={row['median_ms']:.1f}ms p95={row['p95_ms']:.1f}ms "
                  f"unavailable={row['unavailable']} "
                  f"hit={row['hits']}/{row['positive_samples']}")
        print(f"verification: {'passed' if report['verification']['passed'] else 'failed'}")
        for cell in report["verification"]["coverage"]:
            if not cell["passed"]:
                print(f"  coverage: {cell['path']}/{cell['size']}/{cell['scenario']} "
                      f"expected {cell['expected_samples']} got {cell['actual_samples']}")
        for item in report["verification"]["sample_failures"]:
            print(f"  failed: {item['path']}/{item['size']}/{item['scenario']} "
                  f"rep={item['repetition']} expected={item['expected']} actual={item['actual']}")
    if report["error"]:
        print(f"internal error: {report['error']}")
        return 2
    return 0 if report["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
