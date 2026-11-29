"""Supplementary exact-key index: old v8, retry and cross-process visibility."""
from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

from tests.helpers import CoreTest, candidate
from tests.test_learning import experience
from toolseed import ToolSeed
from toolseed.core.dedup import method_key, name_key
from toolseed.core.dedup_index import candidate_version_ids


class DedupIndexTest(CoreTest):
    case = "dedup-index"

    def _drop_supplementary_schema(self) -> None:
        self.core.close()
        db = sqlite3.connect(self.dir / "toolseed.sqlite3")
        try:
            db.execute("DROP TRIGGER IF EXISTS trg_versions_dedup_pending")
            db.execute("DROP TABLE IF EXISTS dedup_keys")
            db.execute("DROP TABLE IF EXISTS dedup_pending")
            db.commit()
        finally:
            db.close()

    def test_old_v8_is_backfilled_on_first_writable_open(self) -> None:
        saved = self.core.toolbox_save(candidate())
        self.assertEqual(saved["status"], "accepted", saved)
        self._drop_supplementary_schema()

        reopened = ToolSeed(self.dir)
        try:
            db = reopened.store.db
            versions = db.execute(
                "SELECT COUNT(*) FROM capability_versions"
            ).fetchone()[0]
            keys = db.execute("SELECT COUNT(*) FROM dedup_keys").fetchone()[0]
            pending = db.execute("SELECT COUNT(*) FROM dedup_pending").fetchone()[0]
            self.assertEqual(keys, versions * 2)
            self.assertEqual(pending, 0)
            ids = candidate_version_ids(
                db,
                "global",
                name_key("global", candidate()["manifest"]),
                method_key("global", candidate()["manifest"], candidate()["content"]),
            )
            self.assertIn(saved["version_id"], ids)
        finally:
            reopened.close()

    def test_failed_backfill_rolls_back_and_retries(self) -> None:
        first = self.core.toolbox_save(candidate())
        self.assertEqual(first["status"], "accepted", first)
        second = self.core.toolbox_save(candidate(manifest={
            "name": "triage_api_timeout_second",
        }))
        self.assertEqual(second["status"], "accepted", second)
        self._drop_supplementary_schema()

        from toolseed.core import dedup_index

        real_index = dedup_index.index_version
        calls = 0

        def flaky_index(db, version_id):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("injected mid-backfill failure")
            return real_index(db, version_id)

        with mock.patch("toolseed.core.dedup_index.index_version",
                        side_effect=flaky_index):
            with self.assertRaises(RuntimeError):
                ToolSeed(self.dir)

        db = sqlite3.connect(self.dir / "toolseed.sqlite3")
        try:
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
        finally:
            db.close()
        self.assertFalse({"dedup_keys", "dedup_pending"} & tables)
        self.assertGreaterEqual(calls, 2)

        reopened = ToolSeed(self.dir)
        try:
            db = reopened.store.db
            versions = db.execute(
                "SELECT COUNT(*) FROM capability_versions"
            ).fetchone()[0]
            keys = db.execute("SELECT COUNT(*) FROM dedup_keys").fetchone()[0]
            self.assertEqual(keys, versions * 2)
        finally:
            reopened.close()

    def test_reopen_existing_index_only_drains_pending(self) -> None:
        first = self.core.toolbox_save(candidate())
        self.assertEqual(first["status"], "accepted", first)
        self.core.toolbox_save(candidate(manifest={"name": "dedup-second"}))
        self.core.close()

        old = sqlite3.connect(self.dir / "toolseed.sqlite3")
        try:
            old.execute(
                "INSERT INTO capabilities "
                "(capability_id, name, namespace, created_at, current_version_id) "
                "VALUES (?, ?, 'global', ?, ?)",
                ("cap_old_reopen", "renamed-old-reopen",
                 "2026-11-28T00:00:00+00:00", "ver_old_reopen"),
            )
            old.execute(
                "INSERT INTO capability_versions "
                "(version_id, capability_id, version_number, manifest_json, content, "
                "content_hash, status, origin, created_at, namespace, name, duplicate_of, "
                "knowledge_json) "
                "SELECT ?, ?, 1, manifest_json, content, content_hash, 'ready', "
                "'learned', created_at, 'global', ?, NULL, knowledge_json "
                "FROM capability_versions WHERE version_id = ?",
                ("ver_old_reopen", "cap_old_reopen", "renamed-old-reopen",
                 first["version_id"]),
            )
            old.execute(
                "DELETE FROM search_pending WHERE version_id = ?",
                ("ver_old_reopen",),
            )
            old.commit()
        finally:
            old.close()

        with mock.patch(
            "toolseed.core.dedup_index.backfill",
            side_effect=AssertionError("existing index must not be rebuilt"),
        ):
            reopened = ToolSeed(self.dir)
        try:
            db = reopened.store.db
            versions = db.execute(
                "SELECT COUNT(*) FROM capability_versions"
            ).fetchone()[0]
            keys = db.execute("SELECT COUNT(*) FROM dedup_keys").fetchone()[0]
            pending = db.execute("SELECT COUNT(*) FROM dedup_pending").fetchone()[0]
            self.assertEqual(versions, 3)
            self.assertEqual(keys, versions * 2)
            self.assertEqual(pending, 0)
            ids = candidate_version_ids(
                db, "global",
                name_key("global", candidate()["manifest"]),
                method_key("global", candidate()["manifest"], candidate()["content"]),
            )
            self.assertIn("ver_old_reopen", ids)
            self.assertIn(first["version_id"], ids)
        finally:
            reopened.close()

    def test_open_new_process_sees_version_written_by_old_process(self) -> None:
        first = self.core.toolbox_save(candidate())
        self.assertEqual(first["status"], "accepted", first)
        self.core.close()

        new_process = ToolSeed(self.dir)
        try:
            old = sqlite3.connect(self.dir / "toolseed.sqlite3")
            try:
                old.execute(
                    "INSERT INTO capabilities "
                    "(capability_id, name, namespace, created_at, current_version_id) "
                    "VALUES (?, ?, 'global', ?, ?)",
                    ("cap_old_process", "renamed-old-process",
                     "2026-11-28T00:00:00+00:00", "ver_old_process"),
                )
                old.execute(
                    "INSERT INTO capability_versions "
                    "(version_id, capability_id, version_number, manifest_json, content, "
                    "content_hash, status, origin, created_at, namespace, name, duplicate_of, "
                    "knowledge_json) "
                    "SELECT ?, ?, 1, manifest_json, content, content_hash, 'ready', "
                    "'learned', created_at, 'global', ?, NULL, knowledge_json "
                    "FROM capability_versions WHERE version_id = ?",
                    ("ver_old_process", "cap_old_process", "renamed-old-process",
                     first["version_id"]),
                )
                old.execute(
                    "DELETE FROM search_pending WHERE version_id = ?",
                    ("ver_old_process",),
                )
                old.commit()
            finally:
                old.close()

            pending = new_process.store.db.execute(
                "SELECT 1 FROM dedup_pending WHERE version_id = ?",
                ("ver_old_process",),
            ).fetchone()
            self.assertIsNotNone(pending)

            review = new_process.toolbox_learn(experience(
                name="renamed-old-process-again",
                problem="A different problem statement",
                method=candidate()["content"],
                when_to_use=candidate()["manifest"]["when_to_use"],
                not_for=candidate()["manifest"]["not_for"],
                applicability=candidate()["manifest"]["applicability"],
            ))
            self.assertEqual(review["status"], "needs_review", review)
            self.assertEqual(review["learning_action"], "possible_duplicate")
            candidates = review["possible_duplicates"]
            self.assertIn(
                ("cap_old_process", "ver_old_process"),
                {(item["capability_id"], item["version_id"]) for item in candidates},
            )
            pending_after = new_process.store.db.execute(
                "SELECT COUNT(*) FROM dedup_pending"
            ).fetchone()[0]
            self.assertEqual(pending_after, 0)
            self.assertEqual(
                new_process.store.db.execute(
                    "SELECT COUNT(*) FROM dedup_keys WHERE version_id = ?",
                    ("ver_old_process",),
                ).fetchone()[0],
                2,
            )

            unrelated = new_process.toolbox_learn(experience(
                name="unrelated-after-old",
                problem="An unrelated butterfly ledger",
                method="Validate the unrelated butterfly ledger with a quartz checksum.",
                when_to_use="an unrelated ledger is requested",
                not_for=["a texture atlas"],
                tags=["unrelated", "butterfly"],
                applicability={},
            ))
            self.assertEqual(unrelated["status"], "accepted", unrelated)
            self.assertEqual(unrelated["learning_action"], "created")
            trace = new_process.candidates.last_dedup_trace
            self.assertEqual(trace["candidate_rows"], 0)
            self.assertEqual(trace["body_reads"], 0)
        finally:
            new_process.close()


if __name__ == "__main__":
    unittest.main()
