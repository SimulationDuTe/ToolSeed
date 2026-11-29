"""Supplementary exact-key index and its independent pending queue."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .dedup import KEY_METHOD, KEY_NAME, method_key, name_key, version_method

DEDUP_SCHEMA = """
CREATE TABLE IF NOT EXISTS dedup_keys (
  key_kind TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  namespace TEXT NOT NULL,
  version_id TEXT NOT NULL,
  PRIMARY KEY (key_kind, key_hash, version_id)
);
CREATE INDEX IF NOT EXISTS idx_dedup_lookup
  ON dedup_keys(key_kind, namespace, key_hash);
CREATE INDEX IF NOT EXISTS idx_dedup_version ON dedup_keys(version_id);
CREATE TABLE IF NOT EXISTS dedup_pending (
  version_id TEXT PRIMARY KEY
);
"""

DEDUP_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_versions_dedup_pending
AFTER INSERT ON capability_versions
BEGIN
  INSERT OR IGNORE INTO dedup_pending (version_id) VALUES (NEW.version_id);
END
"""


def ensure_schema(db: sqlite3.Connection) -> None:
    for statement in DEDUP_SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)
    db.execute(DEDUP_TRIGGER)


def _row_keys(row: Any) -> tuple[str, str]:
    manifest = json.loads(row["manifest_json"])
    namespace = row["namespace"] or "global"
    return (
        name_key(namespace, manifest),
        method_key(namespace, manifest, version_method(row)),
    )


def index_version(db: sqlite3.Connection, version_id: str) -> int:
    row = db.execute(
        "SELECT version_id, namespace, manifest_json, content, knowledge_json "
        "FROM capability_versions WHERE version_id = ?",
        (version_id,),
    ).fetchone()
    if row is None:
        raise KeyError(version_id)
    name_hash, method_hash = _row_keys(row)
    db.execute("DELETE FROM dedup_keys WHERE version_id = ?", (version_id,))
    db.executemany(
        "INSERT OR IGNORE INTO dedup_keys "
        "(key_kind, key_hash, namespace, version_id) VALUES (?, ?, ?, ?)",
        [
            (KEY_NAME, name_hash, row["namespace"] or "global", version_id),
            (KEY_METHOD, method_hash, row["namespace"] or "global", version_id),
        ],
    )
    db.execute("DELETE FROM dedup_pending WHERE version_id = ?", (version_id,))
    return 2


def backfill(db: sqlite3.Connection) -> dict[str, int]:
    """Index every stored version; idempotent so a failed pass can be retried."""
    indexed = skipped = 0
    rows = db.execute(
        "SELECT version_id, namespace, manifest_json, content, knowledge_json "
        "FROM capability_versions"
    ).fetchall()
    for row in rows:
        try:
            index_version(db, row["version_id"])
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            skipped += 1
            continue
        indexed += 1
    return {"indexed": indexed, "skipped": skipped}


def reconcile_pending(db: sqlite3.Connection) -> dict[str, int]:
    rows = db.execute(
        "SELECT p.version_id FROM dedup_pending p "
        "JOIN capability_versions v ON v.version_id = p.version_id"
    ).fetchall()
    indexed = skipped = 0
    for row in rows:
        try:
            index_version(db, row["version_id"])
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            skipped += 1
            continue
        indexed += 1
    return {"indexed": indexed, "skipped": skipped}


def key_count(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT COUNT(*) FROM dedup_keys").fetchone()[0])


DEDUP_CANDIDATE_SQL = (
    "SELECT version_id FROM dedup_keys INDEXED BY idx_dedup_lookup "
    "WHERE key_kind = ? AND namespace = ? AND key_hash = ? "
    "UNION SELECT version_id FROM dedup_keys INDEXED BY idx_dedup_lookup "
    "WHERE key_kind = ? AND namespace = ? AND key_hash = ? "
    "UNION SELECT version_id FROM dedup_pending"
)


def candidate_sql(
    namespace: str, name_hash: str, method_hash: str
) -> tuple[str, list[Any]]:
    return (
        DEDUP_CANDIDATE_SQL,
        [KEY_NAME, namespace, name_hash, KEY_METHOD, namespace, method_hash],
    )


def candidate_version_ids(
    db: sqlite3.Connection, namespace: str, name_hash: str, method_hash: str
) -> set[str]:
    sql, params = candidate_sql(namespace, name_hash, method_hash)
    rows = db.execute(sql, params).fetchall()
    return {row[0] for row in rows}