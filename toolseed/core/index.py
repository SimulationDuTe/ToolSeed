"""Term index over version text, so search does not scan every body.

The index is a plain SQLite table keyed by (kind, term, version_id) and is only
a candidate filter. Authority (current pointer, ready status, namespace,
archive and quarantine) and ranking still come from the tables that own them,
so the index can never promote a version on its own.

Terms reuse the exact extraction the matcher already uses: ``tokens`` for every
searchable field, ``keywords`` for automatic recall, ``concepts`` for the
bilingual aliases, whole identifiers for error codes and tool names, and the
MCP leaf alias for tool hints.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from typing import Any

from .concepts import concepts
from .knowledge import version_structure
from .recall import keywords

KIND_TOKEN = "token"
KIND_CONCEPT = "concept"
KIND_IDENT = "ident"
KIND_LEAF = "leaf"

TOKEN_RE = re.compile(r"[a-z0-9_]+")
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
IDENTIFIER_RE = re.compile(r"[a-z0-9_]+(?:[-.:][a-z0-9_]+)*")
TOOL_LINE_RE = re.compile(r"^工具线索：([^\n]+)", re.MULTILINE)

INDEX_KINDS = (KIND_TOKEN, KIND_CONCEPT, KIND_IDENT, KIND_LEAF)
QUERY_CHUNK = 300


def tokens(text: str) -> set[str]:
    """ASCII words plus CJK unigrams/bigrams.

    P0 retrieval is deterministic keyword matching. Chinese manifests have no
    spaces, so a plain ``[a-z0-9_]+`` tokenizer would make every Chinese query
    empty. Bigrams keep phrase matches meaningful without a full tokenizer.
    """
    lowered = text.lower()
    found = set(TOKEN_RE.findall(lowered))
    for match in CJK_RUN_RE.finditer(lowered):
        run = match.group()
        found.update(run)
        found.update(run[index : index + 2] for index in range(len(run) - 1))
    return found


def identifiers(text: str) -> set[str]:
    return set(IDENTIFIER_RE.findall(text.casefold()))


def _leaves(names: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for name in names:
        lowered = name.casefold()
        if "__" in lowered:
            found.add(lowered.rsplit("__", 1)[-1])
    return found


def recognition_text(structure: dict[str, Any] | None) -> str:
    if not structure:
        return ""
    return " ".join([*structure["aliases"], *structure["triggers"]])


def terms_for(manifest: dict[str, Any], content: str,
              structure: dict[str, Any] | None) -> dict[str, set[str]]:
    """Every term the matcher can compare, grouped by index kind."""
    recognition = recognition_text(structure)
    metadata = " ".join([
        manifest["name"], manifest["description"], manifest["when_to_use"],
        *manifest["tags"], recognition,
    ])
    scope = metadata + " " + content
    required_tools = [str(item) for item in manifest["applicability"].get("required_tools", [])]
    tool_lines = TOOL_LINE_RE.findall(content)
    ident_text = scope + " " + " ".join(required_tools) + " " + " ".join(tool_lines)
    idents = identifiers(ident_text)
    idents.update(token for line in tool_lines for token in TOKEN_RE.findall(line.casefold()))
    tool_names = {item for item in idents if "_" in item}
    tool_names.update(name.casefold() for name in required_tools)
    return {
        # Explicit search compares ``tokens``; automatic recall compares
        # ``keywords``. The version side has to carry both spellings, otherwise
        # a digit-prefixed name (2alfable) or a casefolded ß (Straße) matches in
        # the full-scan matcher but never becomes an index candidate.
        KIND_TOKEN: tokens(scope) | keywords(scope),
        KIND_CONCEPT: concepts(scope),
        KIND_IDENT: idents,
        KIND_LEAF: _leaves(tool_names),
    }


def terms_for_row(row: Any) -> dict[str, set[str]]:
    manifest = json.loads(row["manifest_json"])
    content = row["content"] or ""
    return terms_for(manifest, content, version_structure(row))


def method_terms_for(method: str) -> dict[str, set[str]]:
    """Discriminative method terms only; never headings, tags or metadata."""
    terms = keywords(method)
    if not terms:
        terms = tokens(method)
    return {KIND_TOKEN: terms}


def lookup_terms(query: str, recall: dict[str, Any] | None) -> dict[str, set[str]]:
    """Index terms derived from one request, using the matcher's own rules."""
    groups: dict[str, set[str]] = {
        KIND_CONCEPT: concepts(query),
        KIND_TOKEN: set() if recall is not None else tokens(query),
        KIND_IDENT: set(),
        KIND_LEAF: set(),
    }
    if recall is not None:
        groups[KIND_TOKEN] = keywords(query)
        for code in recall["error_codes"]:
            groups[KIND_IDENT].add(code.casefold())
        for hint in recall["tool_hints"]:
            lowered = hint.casefold()
            groups[KIND_IDENT].add(lowered)
            if "__" in lowered:
                groups[KIND_LEAF].add(lowered.rsplit("__", 1)[-1])
    return {kind: values for kind, values in groups.items() if values}


def _chunks(values: list[Any], size: int = QUERY_CHUNK) -> Iterator[list[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def candidate_sql(groups: dict[str, set[str]]) -> list[tuple[str, list[Any]]]:
    """The candidate statements, with bound parameters, for one request.

    Exposed so a diagnostic can EXPLAIN the exact statement the search runs.
    """
    pairs = sorted({
        (kind, term)
        for kind in INDEX_KINDS
        for term in (groups.get(kind) or ())
        if term
    })
    if not pairs:
        return [("SELECT version_id FROM search_pending", [])]
    statements: list[tuple[str, list[Any]]] = []
    for chunk in _chunks(pairs, 200):
        clause = " OR ".join("(kind = ? AND term = ?)" for _ in chunk)
        params: list[Any] = [value for pair in chunk for value in pair]
        statements.append((
            "SELECT DISTINCT version_id FROM search_terms WHERE " + clause
            + " UNION SELECT version_id FROM search_pending",
            params,
        ))
    return statements


def candidate_version_ids(db: sqlite3.Connection,
                          groups: dict[str, set[str]]) -> set[str]:
    """Version ids sharing an indexed term, plus versions an old process queued.

    The index contributes candidates only; the pending set is unioned in so a
    version written by an older process is still scored. One statement per term
    chunk, always with bound parameters.
    """
    found: set[str] = set()
    for sql, params in candidate_sql(groups):
        found.update(row[0] for row in db.execute(sql, params))
    return found


def candidate_sql_narrow(
    db: sqlite3.Connection,
    groups: dict[str, set[str]],
    max_terms: int = 3,
    *,
    limit: int | None = None,
) -> list[tuple[str, list[Any]]]:
    """Use the rarest method terms to avoid loading a broad heading/tag match."""
    pairs = sorted({
        (kind, term)
        for kind in INDEX_KINDS
        for term in (groups.get(kind) or ())
        if term
    })
    if not pairs:
        return [("SELECT version_id FROM search_pending", [])]
    counts: dict[tuple[str, str], int] = {}
    for start in range(0, len(pairs), 200):
        chunk = pairs[start : start + 200]
        clause = " OR ".join("(kind = ? AND term = ?)" for _ in chunk)
        params: list[Any] = [value for pair in chunk for value in pair]
        for row in db.execute(
            "SELECT kind, term, COUNT(*) AS n FROM search_terms WHERE " + clause
            + " GROUP BY kind, term",
            params,
        ):
            counts[(row["kind"], row["term"])] = row["n"]
    chosen = sorted(pairs, key=lambda pair: (
        counts.get(pair, 0), -len(pair[1]), pair[0], pair[1],
    ))[:max_terms]
    statements = [
        ("SELECT DISTINCT version_id FROM search_terms WHERE kind = ? AND term = ?",
         [kind, term])
        for kind, term in chosen
    ]
    sql = " INTERSECT ".join(statement for statement, _ in statements)
    sql += " UNION SELECT version_id FROM search_pending"
    params = [value for _, params in statements for value in params]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return [(sql, params)]


def candidate_version_ids_narrow(
    db: sqlite3.Connection,
    groups: dict[str, set[str]],
    max_terms: int = 3,
) -> set[str]:
    """Narrow method lookup; caller still applies authority and exact filters."""
    found: set[str] = set()
    for sql, params in candidate_sql_narrow(db, groups, max_terms=max_terms):
        found.update(row[0] for row in db.execute(sql, params))
    return found


def _write(db: sqlite3.Connection, version_id: str, terms: dict[str, set[str]]) -> int:
    db.execute("DELETE FROM search_terms WHERE version_id = ?", (version_id,))
    rows = [(kind, term, version_id) for kind in INDEX_KINDS
            for term in sorted(terms.get(kind) or ()) if term]
    db.executemany(
        "INSERT OR IGNORE INTO search_terms (kind, term, version_id) VALUES (?, ?, ?)",
        rows,
    )
    return len(rows)


def index_version(db: sqlite3.Connection, version_id: str) -> int:
    """Index one stored version inside the caller's transaction."""
    row = db.execute(
        "SELECT version_id, manifest_json, content, knowledge_json "
        "FROM capability_versions WHERE version_id = ?",
        (version_id,),
    ).fetchone()
    if row is None:
        raise KeyError(version_id)
    written = _write(db, version_id, terms_for_row(row))
    db.execute("DELETE FROM search_pending WHERE version_id = ?", (version_id,))
    return written


def delete_versions(db: sqlite3.Connection, version_ids: Iterable[str]) -> None:
    for chunk in _chunks(sorted(set(version_ids))):
        placeholders = ", ".join("?" for _ in chunk)
        db.execute(f"DELETE FROM search_terms WHERE version_id IN ({placeholders})", chunk)
        db.execute(f"DELETE FROM search_pending WHERE version_id IN ({placeholders})", chunk)


def _version_columns(db: sqlite3.Connection) -> set[str]:
    return {row[1] for row in db.execute("PRAGMA table_info(capability_versions)")}


def ensure_knowledge_column(db: sqlite3.Connection) -> bool:
    """Give a v7 library the column an old repair command forgot to add.

    ``migrate-repair`` used to stamp ``user_version = 7`` without running the
    v7 ``ALTER``. Such a library is real: it has searchable versions but no
    ``knowledge_json``. Adding the nullable column keeps the backfill possible
    instead of skipping the whole library and still reporting v8.
    """
    columns = _version_columns(db)
    if "knowledge_json" in columns:
        return False
    if not {"version_id", "manifest_json", "content"} <= columns:
        return False
    db.execute("ALTER TABLE capability_versions ADD COLUMN knowledge_json TEXT")
    return True


def backfill(db: sqlite3.Connection) -> dict[str, int]:
    """Index every stored version, clearing only the marks it indexed."""
    if not {"version_id", "manifest_json", "content"} <= _version_columns(db):
        # A pre-v1 fixture without these columns has nothing searchable to index.
        return {"indexed": 0, "skipped": 0}
    indexed = skipped = 0
    cursor = db.execute(
        "SELECT version_id, manifest_json, content, knowledge_json FROM capability_versions"
    )
    for row in cursor:
        try:
            _write(db, row["version_id"], terms_for_row(row))
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            skipped += 1
            continue
        db.execute("DELETE FROM search_pending WHERE version_id = ?", (row["version_id"],))
        indexed += 1
    return {"indexed": indexed, "skipped": skipped}


def reconcile_pending(db: sqlite3.Connection) -> dict[str, int]:
    """Index versions written by an older process that never indexed them.

    Only versions indexed in this pass lose their mark, so a row another writer
    commits later stays visible to readers instead of being cleared unchecked.
    """
    rows = db.execute(
        "SELECT v.version_id, v.manifest_json, v.content, v.knowledge_json "
        "FROM search_pending p JOIN capability_versions v ON v.version_id = p.version_id"
    ).fetchall()
    indexed = skipped = 0
    for row in rows:
        try:
            _write(db, row["version_id"], terms_for_row(row))
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            skipped += 1
            continue
        db.execute("DELETE FROM search_pending WHERE version_id = ?", (row["version_id"],))
        indexed += 1
    return {"indexed": indexed, "skipped": skipped}
