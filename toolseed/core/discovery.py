"""One discovery request over procedures and host-provided catalog summaries.

The catalog is untrusted metadata supplied by the host for this request only:
its text is never executed, never grants a tool or skill any permission, and
never stands in for the host's own availability check. Matching is lexical and
deterministic; procedures keep their authority checks and ranking rules.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .errors import INVALID_ARGUMENT
from .manifest import CandidateError
from .recall import keywords

SOURCE_PROCEDURE = "procedure"
SOURCE_SKILL = "skill"
SOURCE_TOOL = "tool"
SOURCE_ORDER = (SOURCE_PROCEDURE, SOURCE_SKILL, SOURCE_TOOL)
SOURCE_RANK = {SOURCE_PROCEDURE: 0, SOURCE_SKILL: 1, SOURCE_TOOL: 2}

MAX_QUESTIONS = 3
MAX_QUESTION_CHARS = 600
MAX_CATALOG_ENTRIES = 64
MAX_ID_CHARS = 128
MAX_NAME_CHARS = 128
MAX_DESCRIPTION_CHARS = 220
MAX_CARDS = 5
CARD_BUDGET_BYTES = 4096
CATALOG_KEYS = frozenset({"kind", "id", "name", "description"})
ASCII_NAME = re.compile(r"[a-z0-9_]")


def _string(value: Any, field: str, limit: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise CandidateError(INVALID_ARGUMENT, f"{field} must be a string")
    text = value.strip()
    if not text and not allow_empty:
        raise CandidateError(INVALID_ARGUMENT, f"{field} must be a non-empty string")
    if len(text) > limit:
        raise CandidateError(INVALID_ARGUMENT, f"{field} exceeds {limit} characters")
    return text


def normalize_questions(query: Any) -> list[str]:
    """1-3 non-empty sub-questions; a bare string is one question."""
    if isinstance(query, str):
        return [_string(query, "query", MAX_QUESTION_CHARS)]
    if not isinstance(query, list):
        raise CandidateError(INVALID_ARGUMENT, "query must be a string or an array of 1 to 3 strings")
    if not 1 <= len(query) <= MAX_QUESTIONS:
        raise CandidateError(INVALID_ARGUMENT, f"query must contain 1 to {MAX_QUESTIONS} sub-questions")
    return [_string(item, f"query[{index}]", MAX_QUESTION_CHARS) for index, item in enumerate(query)]


def normalize_discovery(raw: Any) -> dict[str, Any]:
    """Validate context.discovery; absent means every source with no catalog."""
    discovery: dict[str, Any] = {
        "sources": list(SOURCE_ORDER),
        "catalog": [],
        "unavailable": [],
        "explicit": raw is not None,
    }
    if raw is None:
        return discovery
    if not isinstance(raw, dict):
        raise CandidateError(INVALID_ARGUMENT, "context.discovery must be an object")
    unknown = set(raw) - {"sources", "catalog", "unavailable"}
    if unknown:
        raise CandidateError(INVALID_ARGUMENT, "context.discovery contains unsupported keys")
    sources = raw.get("sources")
    if sources is not None:
        if not isinstance(sources, list) or not 1 <= len(sources) <= len(SOURCE_ORDER):
            raise CandidateError(
                INVALID_ARGUMENT, "context.discovery.sources must list 1 to 3 source kinds")
        chosen: list[str] = []
        for item in sources:
            if item not in SOURCE_ORDER:
                raise CandidateError(
                    INVALID_ARGUMENT, "context.discovery.sources accepts procedure, skill or tool")
            if item not in chosen:
                chosen.append(item)
        discovery["sources"] = chosen
    unavailable = raw.get("unavailable")
    if unavailable is not None:
        if not isinstance(unavailable, list) or any(item not in SOURCE_ORDER for item in unavailable):
            raise CandidateError(
                INVALID_ARGUMENT, "context.discovery.unavailable accepts procedure, skill or tool")
        discovery["unavailable"] = sorted(set(unavailable))
    discovery["catalog"] = normalize_catalog(raw.get("catalog"), discovery["sources"])
    return discovery


def normalize_catalog(raw: Any, sources: list[str]) -> list[dict[str, Any]]:
    """Keep only skill/tool entries for requested sources; reject excess."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise CandidateError(INVALID_ARGUMENT, "context.discovery.catalog must be an array")
    if len(raw) > MAX_CATALOG_ENTRIES:
        raise CandidateError(
            INVALID_ARGUMENT,
            f"context.discovery.catalog accepts at most {MAX_CATALOG_ENTRIES} entries")
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(raw):
        field = f"context.discovery.catalog[{index}]"
        if not isinstance(item, dict):
            raise CandidateError(INVALID_ARGUMENT, f"{field} must be an object")
        if set(item) - CATALOG_KEYS:
            raise CandidateError(INVALID_ARGUMENT, f"{field} accepts only kind, id, name, description")
        kind = item.get("kind")
        if kind not in (SOURCE_SKILL, SOURCE_TOOL):
            raise CandidateError(INVALID_ARGUMENT, f"{field}.kind must be skill or tool")
        entry_id = _string(item.get("id"), f"{field}.id", MAX_ID_CHARS)
        name = _string(item.get("name"), f"{field}.name", MAX_NAME_CHARS)
        description = _string(
            item.get("description"), f"{field}.description", MAX_DESCRIPTION_CHARS, allow_empty=True)
        key = (kind, entry_id)
        if key in seen:
            continue
        seen.add(key)
        entries.append({
            "kind": kind,
            "id": entry_id,
            "name": name,
            "description": description,
            "terms": keywords(f"{entry_id} {name} {description}"),
        })
    return [entry for entry in entries if entry["kind"] in sources]


def load_catalog_file(path: str | None) -> tuple[list[dict[str, Any]], bool]:
    """Host-configured catalog file: bounded summaries plus an unavailable flag.

    A missing file means the host never configured a catalog; unreadable or
    malformed content means a configured source is unavailable. Invalid entries
    are dropped rather than failing the search, so the file stays untrusted data.
    """
    if not path:
        return [], False
    try:
        with open(path, encoding="utf-8-sig") as handle:
            body = json.load(handle)
    except FileNotFoundError:
        return [], False
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return [], True
    raw = body if isinstance(body, list) else body.get("entries") if isinstance(body, dict) else []
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw if isinstance(raw, list) else []:
        try:
            entry = normalize_catalog([item], [SOURCE_SKILL, SOURCE_TOOL])[0]
        except (CandidateError, IndexError):
            continue
        key = (entry["kind"], entry["id"])
        if key in seen:
            continue
        seen.add(key)
        kept.append({key: entry[key] for key in CATALOG_KEYS})
    return kept[:MAX_CATALOG_ENTRIES], False


def _contains(haystack: str, needle: str) -> bool:
    """Whole-token containment for ASCII names, plain containment for CJK."""
    if not needle:
        return False
    if ASCII_NAME.search(needle):
        pattern = r"(?<![a-z0-9_])" + re.escape(needle) + r"(?![a-z0-9_])"
        return re.search(pattern, haystack) is not None
    return needle in haystack


def match_catalog(catalog: list[dict[str, Any]], question: str) -> list[dict[str, Any]]:
    """Rank catalog entries for one sub-question.

    A whole id or name wins; otherwise at least two shared keyword terms are
    required, so a single common word cannot pull a host summary in.
    """
    lowered = question.casefold()
    wanted = keywords(question)
    matched: list[dict[str, Any]] = []
    for order, entry in enumerate(catalog):
        exact = (_contains(lowered, entry["id"].casefold())
                 or _contains(lowered, entry["name"].casefold()))
        hits = wanted & entry["terms"]
        if exact:
            rank = (0, 0)
            basis = "full_id" if _contains(lowered, entry["id"].casefold()) else "full_name"
        elif len(hits) >= 2:
            rank = (1, -len(hits))
            basis = f"terms:{len(hits)}"
        else:
            continue
        matched.append({
            "source_kind": entry["kind"],
            "source_id": entry["id"],
            "name": entry["name"],
            "summary": entry["description"],
            "match": basis,
            "rank": rank,
            "namespace_rank": 0,
            "source_order": order,
        })
    matched.sort(key=lambda item: (
        item["rank"], SOURCE_RANK[item["source_kind"]], item["source_order"],
        item["source_id"]))
    return matched


def merge_candidates(
    per_question: list[list[dict[str, Any]]], limit: int
) -> list[dict[str, Any]]:
    """Dedupe every match first, then fill cards round-robin, then by rank.

    Each entry's ``sub_questions`` is built from the complete match map before
    the card limit applies, so an entry ranked past another question's cut line
    still keeps that question index once it is selected.
    """
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    queues: list[list[dict[str, Any]]] = []
    for position, items in enumerate(per_question):
        queue: list[dict[str, Any]] = []
        for item in items:
            key = (item["source_kind"], item["source_id"])
            entry = entries.get(key)
            if entry is None:
                entry = {**item, "sub_questions": []}
                entries[key] = entry
            if position not in entry["sub_questions"]:
                entry["sub_questions"].append(position)
            queue.append(entry)
        # Each question already sorted its own merged procedure/skill/tool list.
        queues.append(queue)

    chosen: list[dict[str, Any]] = []
    picked: set[tuple[str, str]] = set()
    cursors = [0] * len(queues)
    progressed = True
    while progressed and len(chosen) < limit:
        progressed = False
        for position, queue in enumerate(queues):
            cursor = cursors[position]
            while cursor < len(queue):
                entry = queue[cursor]
                cursor += 1
                key = (entry["source_kind"], entry["source_id"])
                if key in picked:
                    continue
                picked.add(key)
                chosen.append(entry)
                progressed = True
                break
            cursors[position] = cursor
            if len(chosen) >= limit:
                break

    if len(chosen) < limit:
        rest: list[tuple[Any, ...]] = []
        for position, queue in enumerate(queues):
            for offset, entry in enumerate(queue):
                key = (entry["source_kind"], entry["source_id"])
                if key in picked:
                    continue
                rest.append((entry["rank"], SOURCE_RANK[entry["source_kind"]],
                             entry.get("namespace_rank", 0), entry.get("source_order", 0),
                             entry["source_id"], position, offset, entry))
        rest.sort(key=lambda row: row[:7])
        seen_rest: set[tuple[str, str]] = set()
        for *_, entry in rest:
            key = (entry["source_kind"], entry["source_id"])
            if key in picked or key in seen_rest:
                continue
            seen_rest.add(key)
            if len(chosen) >= limit:
                break
            picked.add(key)
            chosen.append(entry)

    for entry in chosen:
        entry["sub_questions"].sort()
    return chosen[:limit]


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _trim_summary(card: dict[str, Any], allowance: int) -> dict[str, Any] | None:
    """Shrink one card's summary to fit, keeping identity and applicability."""
    summary = card.get("summary")
    if not isinstance(summary, str) or allowance <= 0:
        return None
    trimmed = dict(card)
    trimmed["summary"] = ""
    baseline = _json_bytes(trimmed)
    room = allowance - baseline
    if room <= 0:
        return None
    text = summary
    while text and len(text.encode("utf-8")) > room:
        cut = max(0, room // 3 - 1)  # CJK is 3 bytes; ASCII needs less.
        text = text[:cut].rstrip()
        if not text:
            break
        trimmed["summary"] = text
        if _json_bytes(trimmed) <= allowance:
            return trimmed
    trimmed["summary"] = text
    return trimmed if _json_bytes(trimmed) <= allowance else None


def fit_card(card: dict[str, Any], allowance: int) -> dict[str, Any] | None:
    """Fit one card by trimming summary and optional evidence, never identity."""
    if _json_bytes(card) <= allowance:
        return card
    trimmed = _trim_summary(card, allowance)
    if trimmed is not None:
        return trimmed

    compact = dict(card)
    learning = compact.get("learning_summary")
    if isinstance(learning, dict):
        learning = dict(learning)
        for key, limit in (("validation", 120), ("reuse_reason", 120)):
            if isinstance(learning.get(key), str):
                learning[key] = learning[key][:limit]
        if isinstance(learning.get("source_refs"), list):
            learning["source_refs"] = learning["source_refs"][:2]
        compact["learning_summary"] = learning
    reuse = compact.get("reuse_summary")
    if isinstance(reuse, dict):
        reuse = dict(reuse)
        if isinstance(reuse.get("observations"), list):
            reuse["observations"] = reuse["observations"][:1]
            if reuse["observations"]:
                first = dict(reuse["observations"][0])
                if isinstance(first.get("validation"), str):
                    first["validation"] = first["validation"][:120]
                if isinstance(first.get("actions"), str):
                    first["actions"] = first["actions"][:120]
                reuse["observations"] = [first]
        compact["reuse_summary"] = reuse
    verification = compact.get("verification_summary")
    if isinstance(verification, dict):
        verification = dict(verification)
        if isinstance(verification.get("verification_ref"), str):
            verification["verification_ref"] = verification["verification_ref"][:120]
        if isinstance(verification.get("case_ids"), list):
            verification["case_ids"] = verification["case_ids"][:2]
        compact["verification_summary"] = verification
    if _json_bytes(compact) <= allowance:
        return compact

    compact = dict(compact)
    compact["learning_summary"] = None
    compact["reuse_summary"] = {"source_type": "agent", "independently_verified": False,
                                "observations": []}
    if _json_bytes(compact) <= allowance:
        return compact

    compact = dict(compact)
    if isinstance(compact.get("verification_summary"), dict):
        compact["verification_summary"] = {
            key: value for key, value in compact["verification_summary"].items()
            if key in ("status", "outcome", "validity", "content_hash_matches")}
    if _json_bytes(compact) <= allowance:
        return compact

    compact = dict(compact)
    compact.pop("content_excerpt", None)
    if _json_bytes(compact) <= allowance:
        return compact
    return _trim_summary(compact, allowance)


def fit_budget(cards: list[dict[str, Any]], budget: int = CARD_BUDGET_BYTES) -> list[dict[str, Any]]:
    """Keep as many ordered cards as fit, trimming a summary before skipping it.

    A card that still cannot fit is skipped rather than truncating the whole
    tail, so a smaller later candidate can still be returned.
    """
    kept: list[dict[str, Any]] = []
    used = 2  # [] around the results array
    for card in cards:
        allowance = budget - used - (1 if kept else 0)
        fitted = fit_card(card, allowance)
        if fitted is not None:
            kept.append(fitted)
            used = _json_bytes(kept)
    return kept


def source_status(
    sources: list[str],
    unavailable: list[str],
    matched: dict[str, int],
    catalog: list[dict[str, Any]],
    configured_kinds: list[str] | None = None,
) -> dict[str, str]:
    """Per-source state: matched, empty, not_configured or unavailable."""
    configured = set(configured_kinds or ())
    configured.update(entry["kind"] for entry in catalog)
    status: dict[str, str] = {}
    for source in sources:
        if source in unavailable:
            status[source] = "unavailable"
        elif source == SOURCE_PROCEDURE:
            status[source] = "matched" if matched.get(source) else "empty"
        elif source not in configured:
            status[source] = "not_configured"
        else:
            status[source] = "matched" if matched.get(source) else "empty"
    return status
