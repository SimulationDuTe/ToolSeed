"""Indexed candidates replace whole-library body scans (schema v8).

Coverage: every field the matcher reads (name, description, when_to_use, tags,
body, aliases, triggers, error codes, tool names) must reach the index, while
lifecycle, namespace and archive filters still come from the owning tables.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

from tests.helpers import CONTENT, CoreTest, candidate, verify_version
from tests.test_learning import experience
from toolseed import ToolSeed
from toolseed.core import index as search_index
from toolseed.core import storage
from toolseed.core.manifest import canonical, content_hash
from toolseed.core.search import Search

MANIFEST = {
    "name": "gasket_retry", "kind": "procedure", "description": "generic",
    "when_to_use": "generic", "not_for": [], "tags": [],
    "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []},
}


def manifest(**changes):
    value = dict(MANIFEST)
    value.update(changes)
    return value


class IndexCoverageTest(CoreTest):
    case = "search-index"

    def inspect(self, query, context=None):
        search = Search(self.core.store, self.core.registry)
        result = search.search(query, context)
        return result, search.diagnostics

    def test_body_only_term_proposes_exactly_one_body(self) -> None:
        saved = self.save(candidate(manifest=manifest(), content="upstream gasket leak\n"))
        result, diagnostics = self.inspect("gasket")
        self.assertEqual([card["version_id"] for card in result["results"]], [saved["version_id"]])
        self.assertEqual(diagnostics["index_candidates"], 1)
        self.assertEqual(diagnostics["bodies_loaded"], 1)

    def test_concept_only_translation_proposes_the_english_body(self) -> None:
        saved = self.save(candidate(
            manifest=manifest(name="export_transparency", description="Alpha channel export",
                              when_to_use="Sprite shows an opaque background"),
            content="Inspect the alpha channel and reopen the exported artifact.\n",
        ))
        result, diagnostics = self.inspect("透明图像导出后出现黑色底图")
        self.assertEqual([card["capability_id"] for card in result["results"]], [saved["capability_id"]])
        self.assertEqual(diagnostics["index_candidates"], 1)
        self.assertTrue(diagnostics["terms"].get("concept"))

    def test_alias_and_trigger_terms_need_a_verified_structure(self) -> None:
        learned = self.core.toolbox_learn(experience(aliases=["量子旋钮偏移复位"]), {"task_id": "A"})
        self.assertEqual(learned.get("status"), "accepted", learned)
        version = self.core.registry.get_version(learned["version_id"])
        structure = search_index.version_structure(version)
        self.assertIsNotNone(structure)
        recognition = search_index.recognition_text(structure)
        self.assertIn("量子旋钮偏移复位", recognition)
        self.assertIn("checkerboard-baked-into-png", recognition)

        terms = search_index.terms_for_row(version)
        self.assertIn("checkerboard-baked-into-png", terms[search_index.KIND_IDENT])
        self.assertIn("旋钮", terms[search_index.KIND_TOKEN])
        self.assertTrue(self.core.toolbox_search("量子旋钮偏移复位")["results"])

        tampered = dict(version)
        tampered["content"] = version["content"] + "\n未校验的追加行"
        self.assertIsNone(search_index.version_structure(tampered))
        self.assertEqual(search_index.recognition_text(search_index.version_structure(tampered)), "")

    def test_complete_error_code_matches_and_partial_code_does_not(self) -> None:
        saved = self.save(candidate(manifest=manifest(tags=["api"]),
                                    content="On failure report GASKET-ERR-7F3A upstream.\n"))
        cue = {"recall": {"phase": "error", "error_codes": ["GASKET-ERR-7F3A"]}}
        result, diagnostics = self.inspect("GASKET-ERR-7F3A again", cue)
        self.assertEqual([card["capability_id"] for card in result["results"]], [saved["capability_id"]])
        self.assertEqual(result["results"][0]["recall_match"]["error_codes"], ["GASKET-ERR-7F3A"])
        self.assertEqual(diagnostics["terms"]["ident"], 1)

        wrong = {"recall": {"phase": "error", "error_codes": ["GASKET-ERR-9999"]}}
        missed, _ = self.inspect("GASKET-ERR-9999 again", wrong)
        self.assertEqual(missed["results"], [])

    def test_tool_name_and_mcp_leaf_alias_are_indexed_candidates(self) -> None:
        saved = self.save(candidate(
            manifest=manifest(),
            content="工具线索：mcp__vendor__pump_status\nRead the pump status.\n",
        ))
        version_ids = {saved["version_id"]}
        groups = search_index.lookup_terms("", {
            "phase": "tools", "tool_hints": ["mcp__vendor__pump_status"], "error_codes": [],
        })
        self.assertEqual(search_index.candidate_version_ids(self.core.store.db, groups), version_ids)
        other_server = search_index.lookup_terms("", {
            "phase": "tools", "tool_hints": ["mcp__other__pump_status"], "error_codes": [],
        })
        self.assertEqual(search_index.candidate_version_ids(self.core.store.db, other_server), version_ids)

    def test_long_explicit_query_chunks_lookup_and_deduplicates(self) -> None:
        saved = self.save(candidate(manifest=manifest(), content="gasket leak\n"))
        self.save(candidate(manifest=manifest(name="unrelated"), content="nothing here\n"))
        noise = " ".join(f"pad{i:03d}" for i in range(320))
        result = self.core.toolbox_search(f"{noise} gasket")
        self.assertEqual([card["version_id"] for card in result["results"]], [saved["version_id"]])

    def test_direct_id_lookup_never_consults_the_index(self) -> None:
        saved = self.save()
        search = Search(self.core.store, self.core.registry)
        result = search.search(saved["capability_id"])
        self.assertEqual(result["results"][0]["capability_id"], saved["capability_id"])
        self.assertEqual(search.diagnostics, {})

    def test_no_candidate_returns_empty_without_reading_bodies(self) -> None:
        for number in range(8):
            self.save(candidate(manifest=manifest(name=f"method_{number}"),
                                content=f"routine padding {number}\n"))
        result, diagnostics = self.inspect("kubernetes operator")
        self.assertEqual(result["results"], [])
        self.assertEqual(diagnostics["index_candidates"], 0)
        self.assertEqual(diagnostics["bodies_loaded"], 0)

    def test_larger_library_reads_only_the_matching_body(self) -> None:
        for number in range(30):
            self.save(candidate(manifest=manifest(name=f"method_{number}"),
                                content=f"routine padding {number}\n"))
        saved = self.save(candidate(manifest=manifest(name="rare_method"),
                                    content="zephyr coupling drift\n"))
        result, diagnostics = self.inspect("zephyr")
        self.assertEqual([card["version_id"] for card in result["results"]], [saved["version_id"]])
        self.assertEqual(diagnostics["index_candidates"], 1)
        self.assertEqual(diagnostics["bodies_loaded"], 1)


class IndexWriteTransactionTest(CoreTest):
    case = "search-index-write"

    def counts(self) -> tuple[int, int, int]:
        db = self.core.store.db
        return (
            db.execute("SELECT COUNT(*) FROM capabilities").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM capability_versions").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM search_terms").fetchone()[0],
        )

    def test_create_rolls_back_versions_when_indexing_fails(self) -> None:
        with (
            patch.object(search_index, "index_version", side_effect=RuntimeError("injected")),
            self.assertRaises(RuntimeError),
        ):
            self.core.toolbox_save(candidate(), "reuse the timeout triage method")
        self.assertEqual(self.counts(), (0, 0, 0))
        self.assertEqual(self.core.toolbox_search("timeout")["results"], [])

    def test_add_version_rolls_back_and_keeps_the_current_pointer(self) -> None:
        first = self.save()
        indexed = self.counts()
        with (
            patch.object(search_index, "index_version", side_effect=RuntimeError("injected")),
            self.assertRaises(RuntimeError),
        ):
            self.core.toolbox_save(
                candidate(revision_of=first, content=CONTENT + "\n4. 第二次。\n"), "version two"
            )
        capability = self.core.registry.get_capability(first["capability_id"])
        self.assertEqual(capability["current_version_id"], first["version_id"])
        self.assertEqual(self.counts(), (1, 1, indexed[2]))
        self.assertEqual([card["version_id"] for card in self.core.toolbox_search("timeout")["results"]],
                         [first["version_id"]])


class IndexLifecycleTest(CoreTest):
    case = "search-index-lifecycle"

    def versions(self, query="timeout"):
        return [card["version_id"] for card in self.core.toolbox_search(query)["results"]]

    def test_visibility_follows_the_current_pointer_and_gates(self) -> None:
        first = self.save()
        self.assertEqual(self.versions(), [first["version_id"]])

        second = self.save(candidate(revision_of=first, content=CONTENT + "\n4. 观察第二次。\n"))
        self.assertEqual(self.versions(), [first["version_id"]])

        verify_version(self.core, second)
        self.assertTrue(self.core.promote_version(second["version_id"], "verified")["promoted"])
        self.assertEqual(self.versions(), [second["version_id"]])

        self.core.rollback_version(first["capability_id"], first["version_id"], "regression")
        self.assertEqual(self.versions(), [first["version_id"]])

        self.core.quarantine(first["capability_id"], "content risk")
        self.assertEqual(self.versions(), [])
        self.core.release_capability(first["capability_id"], "reviewed")
        self.assertEqual(self.versions(), [first["version_id"]])

        self.core.archive(first["capability_id"], "retired")
        self.assertEqual(self.versions(), [])


class IndexMigrationTest(CoreTest):
    case = "search-index-migration"

    def legacy_library(self, schema: int = 7, duplicates: bool = False) -> Path:
        """A real pre-v8 library: v7 tables plus ready, current versions."""
        root = self.dir / ("legacy-duplicates" if duplicates else "legacy")
        payload = candidate()
        content = payload["content"]
        manifest_json = canonical(payload["manifest"])
        digest = content_hash(1, payload["manifest"], content)
        with patch.dict(storage.MIGRATIONS, {k: v for k, v in storage.MIGRATIONS.items() if k <= schema},
                        clear=True):
            store = storage.Store(root)
        try:
            self.assertEqual(store.schema_version, schema)
            tables = {row[0] for row in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertNotIn("search_terms", tables)
            with store.transaction() as db:
                db.execute(
                    "INSERT INTO capabilities (capability_id, name, created_at, current_version_id, namespace) "
                    "VALUES ('cap_legacy', 'triage_api_timeout', '2026-01-01T00:00:00', 'ver_legacy', 'global')"
                )
                rows = [("ver_legacy", 1)]
                if duplicates:
                    rows.append(("ver_legacy_dup", 2))
                db.executemany(
                    "INSERT INTO capability_versions (version_id, capability_id, version_number, manifest_json, "
                    "content, content_hash, status, origin, created_at, namespace, name) "
                    "VALUES (?, 'cap_legacy', ?, ?, ?, ?, 'ready', 'legacy', "
                    "'2026-01-01T00:00:00', 'global', 'triage_api_timeout')",
                    [(version_id, number, manifest_json, content, digest) for version_id, number in rows],
                )
        finally:
            store.close()
        self.saved = {"version_id": "ver_legacy", "capability_id": "cap_legacy"}
        return root

    def test_legacy_library_backfills_and_finds_the_same_version(self) -> None:
        root = self.legacy_library()
        upgraded = ToolSeed(str(root))
        try:
            self.assertEqual(upgraded.store.schema_version, 8)
            results = upgraded.toolbox_search("timeout")["results"]
            self.assertEqual([card["version_id"] for card in results], [self.saved["version_id"]])
            self.assertEqual(results[0]["capability_id"], self.saved["capability_id"])
            terms = upgraded.store.db.execute(
                "SELECT COUNT(*) FROM search_terms WHERE version_id = ?", (self.saved["version_id"],)
            ).fetchone()[0]
            self.assertGreater(terms, 0)
            pending = upgraded.store.db.execute("SELECT COUNT(*) FROM search_pending").fetchone()[0]
            self.assertEqual(pending, 0)
        finally:
            upgraded.close()

    def test_failed_backfill_rolls_back_the_migration_and_can_be_retried(self) -> None:
        root = self.legacy_library()
        database = root / "toolseed.sqlite3"
        with (
            patch.object(search_index, "terms_for_row", side_effect=RuntimeError("injected")),
            self.assertRaises(RuntimeError),
        ):
            ToolSeed(str(root))
        db = sqlite3.connect(database)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertNotIn("search_terms", tables)
            self.assertNotIn("search_pending", tables)
        finally:
            db.close()

        retry = ToolSeed(str(root))
        try:
            self.assertEqual(retry.store.schema_version, 8)
            self.assertEqual([card["version_id"] for card in retry.toolbox_search("timeout")["results"]],
                             [self.saved["version_id"]])
        finally:
            retry.close()

    def test_repaired_duplicate_library_supports_read_only_search(self) -> None:
        from toolseed.core.migration import repair_duplicate_identities
        from toolseed.core.registry import Registry
        from toolseed.core.storage import Store

        data = self.legacy_library(schema=4, duplicates=True)

        report = repair_duplicate_identities(data, "ver_legacy", make_backup=False)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["schema_version"], 8)
        self.assertEqual([item["version_id"] for item in report["merged"]], ["ver_legacy_dup"])

        store = Store(data, read_only=True)
        try:
            search = Search(store, Registry(store))
            results = search.search("timeout")
            self.assertEqual([card["version_id"] for card in results["results"]], ["ver_legacy"])
        finally:
            store.close()


class MixedWriterTest(CoreTest):
    case = "search-index-mixed"

    def test_read_only_search_sees_pending_versions_without_writing(self) -> None:
        from toolseed.core.registry import Registry
        from toolseed.core.storage import Store

        first = self.save(candidate(manifest=manifest(), content="gasket leak\n"))
        database = self.dir / "toolseed.sqlite3"
        self.core.close()

        manifest_json = json.dumps({
            "name": "old_process_method", "kind": "procedure", "description": "generic",
            "when_to_use": "generic", "not_for": [], "tags": [],
            "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []},
        })
        writer = sqlite3.connect(database)
        try:
            writer.execute(
                "INSERT INTO capabilities (capability_id, name, created_at, current_version_id, namespace) "
                "VALUES ('cap_old', 'old_process_method', '2026-11-27', 'ver_old', 'global')"
            )
            writer.execute(
                "INSERT INTO capability_versions (version_id, capability_id, version_number, manifest_json, "
                "content, content_hash, status, origin, created_at, namespace, name) "
                "VALUES ('ver_old', 'cap_old', 1, ?, 'titanium coupling drift\n', 'sha256:old', 'ready', "
                "'legacy', '2026-11-27T00:00:01', 'global', 'old_process_method')",
                (manifest_json,),
            )
            writer.commit()
        finally:
            writer.close()

        store = Store(self.dir, read_only=True)
        try:
            pending = [row[0] for row in store.db.execute("SELECT version_id FROM search_pending")]
            self.assertEqual(pending, ["ver_old"])
            indexed = store.db.execute(
                "SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_old'").fetchone()[0]
            self.assertEqual(indexed, 0)

            search = Search(store, Registry(store))
            results = search.search("titanium")
            self.assertEqual([card["version_id"] for card in results["results"]], ["ver_old"])
            self.assertEqual(search.diagnostics["terms"]["token"], 1)
            self.assertEqual(
                store.db.execute("SELECT COUNT(*) FROM search_pending").fetchone()[0], 1)
            self.assertEqual(
                store.db.execute("SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_old'").fetchone()[0], 0)
        finally:
            store.close()

        reopened = ToolSeed(str(self.dir))
        self.core = reopened
        self.assertEqual(
            reopened.store.db.execute("SELECT COUNT(*) FROM search_pending").fetchone()[0], 0)
        self.assertGreater(reopened.store.db.execute(
            "SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_old'").fetchone()[0], 0)
        results = reopened.toolbox_search("titanium")["results"]
        self.assertEqual([card["version_id"] for card in results], ["ver_old"])
        self.assertEqual([card["version_id"] for card in reopened.toolbox_search("gasket")["results"]],
                         [first["version_id"]])

class IndexTermParityTest(CoreTest):
    case = "search-index-terms"

    def learn_named(self, name: str) -> dict:
        payload = candidate(
            manifest=manifest(name=name, description="neutral text", when_to_use="neutral text"),
            content="neutral body text\n",
        )
        return self.save(payload)

    def assert_matcher_and_index_agree(self, name: str, query: str) -> None:
        from toolseed.core.recall import match_recall, normalize_recall

        saved = self.learn_named(name)
        version = self.core.registry.get_version(saved["version_id"])
        manifest_json = json.loads(version["manifest_json"])
        cue = normalize_recall({"phase": "task"}, query)
        assert cue is not None
        score, _ = match_recall(query, cue, manifest_json, version["content"], "")
        self.assertGreater(score, 0, (name, query))

        search = Search(self.core.store, self.core.registry)
        result = search.search(query, {"recall": {"phase": "task"}})
        self.assertEqual([card["version_id"] for card in result["results"]], [saved["version_id"]])
        self.assertEqual(search.diagnostics["index_candidates"], 1)

    def test_digit_prefixed_name_matches_recall_words(self) -> None:
        self.assert_matcher_and_index_agree("2alfable 3zabrim", "alfable zabrim")

    def test_casefolded_sharp_s_name_matches_recall_words(self) -> None:
        self.assert_matcher_and_index_agree("Straße 7jolment", "strasse jolment")


class PendingReconcileTest(CoreTest):
    case = "search-index-pending"

    def raw_version(self, capability_id: str, version_id: str, name: str,
                    content: str, number: int = 1, *, writer=None) -> None:
        manifest_json = json.dumps({
            "name": name, "kind": "procedure", "description": "neutral text",
            "when_to_use": "neutral text", "not_for": [], "tags": [],
            "applicability": {"harnesses": [], "operating_systems": [], "required_tools": []},
        })
        database = self.dir / "toolseed.sqlite3"
        connection = writer or sqlite3.connect(database, timeout=10)
        try:
            connection.execute(
                "INSERT INTO capabilities (capability_id, name, created_at, current_version_id, namespace) "
                "VALUES (?, ?, '2026-11-28', ?, 'global')",
                (capability_id, name, version_id),
            )
            connection.execute(
                "INSERT INTO capability_versions (version_id, capability_id, version_number, manifest_json, "
                "content, content_hash, status, origin, created_at, namespace, name) "
                "VALUES (?, ?, ?, ?, ?, ?, 'ready', 'legacy', '2026-11-28T00:00:01', 'global', ?)",
                (version_id, capability_id, number, manifest_json, content,
                 f"sha256:{version_id}", name),
            )
            connection.commit()
        finally:
            if writer is None:
                connection.close()

    def test_commit_during_reconcile_stays_indexed_or_pending(self) -> None:
        import threading

        from toolseed.core.registry import Registry
        from toolseed.core.storage import Store

        self.save(candidate(manifest=manifest(name="holder"), content="holder body\n"))
        self.core.close()
        self.raw_version("cap_old", "ver_old", "old_process_method", "titanium drift\n")

        started = threading.Event()
        committed = threading.Event()
        finished: list[BaseException | None] = []

        def late_writer() -> None:
            started.wait(10)
            deadline = time.time() + 8
            while True:
                try:
                    self.raw_version("cap_late", "ver_late", "late_writer_method",
                                     "zirconium alignment\n", number=1)
                except sqlite3.OperationalError as exc:
                    if ("locked" in str(exc) or "busy" in str(exc)) and time.time() < deadline:
                        time.sleep(0.02)
                        continue
                    finished.append(exc)
                    return
                except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
                    finished.append(exc)
                    return
                finished.append(None)
                committed.set()
                return

        thread = threading.Thread(target=late_writer, daemon=True)
        real = search_index.terms_for_row

        def around(row):
            if row["version_id"] == "ver_old" and not started.is_set():
                started.set()
                thread.start()
                # Give the other connection its chance to commit inside this
                # window; with an immediate write lock it cannot and will land
                # in the queue after the commit instead.
                committed.wait(2)
            return real(row)

        with patch.object(search_index, "terms_for_row", around):
            reopened = ToolSeed(str(self.dir))
        self.core = reopened
        thread.join(20)
        self.assertEqual(finished, [None])

        db = reopened.store.db
        indexed = db.execute(
            "SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_late'").fetchone()[0]
        pending = [row[0] for row in db.execute("SELECT version_id FROM search_pending")]
        self.assertTrue(indexed > 0 or "ver_late" in pending, (indexed, pending))

        reader = Store(self.dir, read_only=True)
        try:
            before = reader.db.total_changes
            results = Search(reader, Registry(reader)).search("zirconium")["results"]
            self.assertEqual([card["version_id"] for card in results], ["ver_late"])
            self.assertEqual(reader.db.total_changes, before)
        finally:
            reader.close()

        reopened.close()
        again = ToolSeed(str(self.dir))
        self.core = again
        self.assertEqual(
            again.store.db.execute("SELECT COUNT(*) FROM search_pending").fetchone()[0], 0)
        self.assertGreater(again.store.db.execute(
            "SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_late'").fetchone()[0], 0)
        self.assertEqual([card["version_id"] for card in again.toolbox_search("zirconium")["results"]],
                         ["ver_late"])

    def test_index_failure_keeps_marks_and_can_be_retried(self) -> None:
        self.save(candidate(manifest=manifest(name="holder"), content="holder body\n"))
        self.core.close()
        self.raw_version("cap_old", "ver_old", "old_process_method", "titanium drift\n")

        with (
            patch.object(search_index, "terms_for_row", side_effect=RuntimeError("injected")),
            self.assertRaises(RuntimeError),
        ):
            ToolSeed(str(self.dir))

        db = sqlite3.connect(self.dir / "toolseed.sqlite3")
        try:
            self.assertEqual([row[0] for row in db.execute("SELECT version_id FROM search_pending")],
                             ["ver_old"])
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM search_terms WHERE version_id = 'ver_old'").fetchone()[0], 0)
        finally:
            db.close()

        retry = ToolSeed(str(self.dir))
        self.core = retry
        self.assertEqual(
            retry.store.db.execute("SELECT COUNT(*) FROM search_pending").fetchone()[0], 0)
        self.assertEqual([card["version_id"] for card in retry.toolbox_search("titanium")["results"]],
                         ["ver_old"])


class V7MissingKnowledgeColumnTest(CoreTest):
    case = "search-index-v7"

    def save_v7(self, name: str = "triage_api_timeout", *, knowledge: str | None = None,
                content: str = CONTENT) -> Path:
        root = self.dir / "v7"
        payload = candidate()
        manifest_json = canonical(payload["manifest"])
        digest = content_hash(1, payload["manifest"], content)
        with patch.dict(storage.MIGRATIONS, {k: v for k, v in storage.MIGRATIONS.items() if k <= 7},
                        clear=True):
            store = storage.Store(root)
        try:
            self.assertEqual(store.schema_version, 7)
            with store.transaction() as db:
                db.execute(
                    "INSERT INTO capabilities (capability_id, name, created_at, current_version_id, namespace) "
                    "VALUES ('cap_v7', 'triage_api_timeout', '2026-01-01T00:00:00', 'ver_v7', 'global')"
                )
                db.execute(
                    "INSERT INTO capability_versions (version_id, capability_id, version_number, manifest_json, "
                    "content, content_hash, status, origin, created_at, namespace, name, knowledge_json) "
                    "VALUES ('ver_v7', 'cap_v7', 1, ?, ?, ?, 'ready', 'legacy', "
                    "'2026-01-01T00:00:00', 'global', 'triage_api_timeout', ?)",
                    (manifest_json, content, digest, knowledge),
                )
        finally:
            store.close()
        return root

    def drop_column(self, root: Path) -> None:
        db = sqlite3.connect(root / "toolseed.sqlite3")
        try:
            db.execute("ALTER TABLE capability_versions DROP COLUMN knowledge_json")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            db.commit()
        finally:
            db.close()

    def test_missing_column_is_added_before_backfill(self) -> None:
        from toolseed.core.registry import Registry
        from toolseed.core.storage import Store

        root = self.save_v7()
        self.drop_column(root)

        upgraded = ToolSeed(str(root))
        try:
            self.assertEqual(upgraded.store.schema_version, 8)
            columns = {row[1] for row in upgraded.store.db.execute(
                "PRAGMA table_info(capability_versions)")}
            self.assertIn("knowledge_json", columns)
            results = upgraded.toolbox_search("timeout")["results"]
            self.assertEqual([card["version_id"] for card in results], ["ver_v7"])
            self.assertEqual(results[0]["capability_id"], "cap_v7")
            saved = upgraded.toolbox_save(
                candidate(manifest=manifest(name="after_upgrade", tags=["timeout"])),
                "new capability", None,
            )
            self.assertEqual(saved.get("status"), "accepted", saved)
            self.assertIn(saved["version_id"],
                          [card["version_id"] for card in upgraded.toolbox_search("timeout")["results"]])
        finally:
            upgraded.close()

        reader = Store(root, read_only=True)
        try:
            search = Search(reader, Registry(reader))
            found = search.search("timeout")["results"]
            self.assertIn("ver_v7", [card["version_id"] for card in found])
            self.assertIn("cap_v7", [card["capability_id"] for card in found])
        finally:
            reader.close()

    def test_missing_column_failure_rolls_back_to_v7(self) -> None:
        root = self.save_v7()
        self.drop_column(root)

        with (
            patch.object(search_index, "terms_for_row", side_effect=RuntimeError("injected")),
            self.assertRaises(RuntimeError),
        ):
            ToolSeed(str(root))

        db = sqlite3.connect(root / "toolseed.sqlite3")
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertNotIn("knowledge_json", {row[1] for row in db.execute(
                "PRAGMA table_info(capability_versions)")})
        finally:
            db.close()

        retry = ToolSeed(str(root))
        try:
            self.assertEqual(retry.store.schema_version, 8)
            self.assertEqual([card["version_id"] for card in retry.toolbox_search("timeout")["results"]],
                             ["ver_v7"])
        finally:
            retry.close()

    def test_existing_structured_knowledge_survives_the_upgrade(self) -> None:
        from toolseed.core.knowledge import version_structure

        source = ToolSeed(str(self.dir / "source"))
        try:
            learned = source.toolbox_learn(experience(), {"task_id": "A"})
            self.assertEqual(learned.get("status"), "accepted", learned)
            row = dict(source.registry.get_version(learned["version_id"]))
        finally:
            source.close()
        self.assertIsNotNone(row["knowledge_json"])

        root = self.dir / "v7"
        with patch.dict(storage.MIGRATIONS, {k: v for k, v in storage.MIGRATIONS.items() if k <= 7},
                        clear=True):
            store = storage.Store(root)
        try:
            with store.transaction() as db:
                db.execute(
                    "INSERT INTO capabilities (capability_id, name, created_at, current_version_id, namespace) "
                    "VALUES (?, ?, '2026-01-01T00:00:00', ?, 'global')",
                    (row["capability_id"], row["name"], row["version_id"]),
                )
                db.execute(
                    "INSERT INTO capability_versions (version_id, capability_id, version_number, manifest_json, "
                    "content, content_hash, status, origin, created_at, namespace, name, knowledge_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'ready', 'legacy', '2026-01-01T00:00:00', 'global', ?, ?)",
                    (row["version_id"], row["capability_id"], row["version_number"],
                     row["manifest_json"], row["content"], row["content_hash"],
                     row["name"], row["knowledge_json"]),
                )
        finally:
            store.close()

        upgraded = ToolSeed(str(root))
        try:
            self.assertEqual(upgraded.store.schema_version, 8)
            kept = upgraded.registry.get_version(row["version_id"])
            self.assertEqual(kept["knowledge_json"], row["knowledge_json"])
            self.assertIsNotNone(version_structure(kept))
            self.assertEqual([card["version_id"] for card in upgraded.toolbox_search("transparent")["results"]],
                             [row["version_id"]])
        finally:
            upgraded.close()


class ReadSnapshotTest(CoreTest):
    case = "search-index-snapshot"

    def two_ready_versions(self) -> tuple[dict, dict]:
        first = self.save()
        second = self.core.toolbox_save(
            candidate(revision_of=first, content=CONTENT + "\n4. 第二版。\n"), "version two"
        )
        verify_version(self.core, second)
        self.assertTrue(self.core.promote_version(second["version_id"], "verified")["promoted"])
        self.core.rollback_version(first["capability_id"], first["version_id"], "restore v1")
        return first, second

    def test_one_snapshot_covers_candidates_and_body_load(self) -> None:
        from toolseed.core import search as search_module
        from toolseed.core.registry import Registry
        from toolseed.core.storage import Store

        first, second = self.two_ready_versions()
        database = self.dir / "toolseed.sqlite3"
        real = search_module.candidate_version_ids
        flipped: list[bool] = []

        def flip_after_candidates(db, groups):
            ids = real(db, groups)
            if not flipped:
                flipped.append(True)
                writer = sqlite3.connect(database, timeout=10)
                try:
                    writer.execute(
                        "UPDATE capabilities SET current_version_id = ? WHERE capability_id = ?",
                        (second["version_id"], first["capability_id"]),
                    )
                    writer.commit()
                finally:
                    writer.close()
            return ids

        with patch.object(search_module, "candidate_version_ids", flip_after_candidates):
            search = Search(self.core.store, self.core.registry)
            result = search.search("timeout")
        self.assertEqual([card["version_id"] for card in result["results"]], [first["version_id"]])

        later = Search(self.core.store, self.core.registry).search("timeout")
        self.assertEqual([card["version_id"] for card in later["results"]], [second["version_id"]])

        self.core.close()
        reader = Store(self.dir, read_only=True)
        try:
            counts = {
                table: reader.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("search_terms", "search_pending", "evidence_events")
            }
            before = reader.db.total_changes
            self.assertEqual([card["version_id"] for card in
                              Search(reader, Registry(reader)).search("timeout")["results"]],
                             [second["version_id"]])
            self.assertEqual(reader.db.total_changes, before)
            for table, count in counts.items():
                self.assertEqual(reader.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], count)
        finally:
            reader.close()
        self.core = ToolSeed(str(self.dir))

    def test_lazy_outer_scope_still_reads_one_snapshot(self) -> None:
        from toolseed.core import search as search_module

        first, second = self.two_ready_versions()
        database = self.dir / "toolseed.sqlite3"
        real = search_module.candidate_version_ids
        flipped: list[bool] = []

        def flip_after_candidates(db, groups):
            ids = real(db, groups)
            if not flipped:
                flipped.append(True)
                writer = sqlite3.connect(database, timeout=10)
                try:
                    writer.execute(
                        "UPDATE capabilities SET current_version_id = ? WHERE capability_id = ?",
                        (second["version_id"], first["capability_id"]),
                    )
                    writer.commit()
                finally:
                    writer.close()
            return ids

        with self.core.store.transaction():
            # Entered scope is deferred: no SQLite transaction exists yet, so it
            # cannot serve as a snapshot for the search.
            self.assertFalse(self.core.store.db.in_transaction)
            with patch.object(search_module, "candidate_version_ids", flip_after_candidates):
                result = Search(self.core.store, self.core.registry).search("timeout")
        self.assertEqual([card["version_id"] for card in result["results"]], [first["version_id"]])
        later = Search(self.core.store, self.core.registry).search("timeout")
        self.assertEqual([card["version_id"] for card in later["results"]], [second["version_id"]])

    def test_caller_transaction_stays_open_after_search(self) -> None:
        first, second = self.two_ready_versions()
        store = self.core.store
        with store.transaction() as db:
            db.execute(
                "UPDATE capabilities SET current_version_id = ? WHERE capability_id = ?",
                (second["version_id"], first["capability_id"]),
            )
            self.assertTrue(db.in_transaction)
            self.assertEqual([card["version_id"] for card in
                              Search(store, self.core.registry).search("timeout")["results"]],
                             [second["version_id"]])
            self.assertTrue(db.in_transaction)
        self.assertFalse(store.db.in_transaction)

        database = self.dir / "toolseed.sqlite3"
        reader = sqlite3.connect(database, timeout=10)
        try:
            row = reader.execute(
                "SELECT current_version_id FROM capabilities WHERE capability_id = ?",
                (first["capability_id"],),
            ).fetchone()
            self.assertEqual(row[0], second["version_id"])
        finally:
            reader.close()


class EqualScoreOrderTest(CoreTest):
    case = "search-index-order"

    def test_global_entry_wins_the_tie_before_a_project_entry(self) -> None:
        from toolseed.core.registry import Registry

        project = self.core.toolbox_save(
            candidate(manifest=manifest(name="same_name", tags=["timeout"])),
            "project copy", {"namespace": "project"},
        )
        self.assertEqual(project.get("status"), "accepted", project)
        global_entry = self.save(candidate(manifest=manifest(name="same_name", tags=["timeout"])))

        search = Search(self.core.store, self.core.registry, max_results=5)
        scoped = search.search("timeout", {"namespace": "project"})
        self.assertEqual([(card["namespace"], card["version_id"]) for card in scoped["results"]],
                         [("global", global_entry["version_id"]), ("project", project["version_id"])])

        with patch.object(Registry, "MAX_PARAMS", 1):
            chunked = Search(self.core.store, self.core.registry, max_results=5).search(
                "timeout", {"namespace": "project"})
        self.assertEqual([card["version_id"] for card in chunked["results"]],
                         [global_entry["version_id"], project["version_id"]])

        single = Search(self.core.store, self.core.registry, max_results=1).search(
            "timeout", {"namespace": "project"})
        self.assertEqual([card["version_id"] for card in single["results"]],
                         [global_entry["version_id"]])
