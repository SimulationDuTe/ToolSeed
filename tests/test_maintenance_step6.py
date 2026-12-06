"""Step-6 maintenance report, decision dedup and explicit action contracts."""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
from unittest.mock import patch

from tests.helpers import (
    CONTENT,
    CoreTest,
    candidate,
    verification_payload,
    verify_version,
)
from toolseed import ToolSeed, cli
from toolseed.core.evidence import VERIFICATION_WATERMARK_KEY


class MaintenanceStep6Test(CoreTest):
    case = "maintenance-step6"

    def _save(self, payload, namespace: str = "alpha"):
        result = self.core.toolbox_save(
            payload, "fixture save", {"namespace": namespace}
        )
        self.assertEqual(result.get("status"), "accepted", result)
        return result

    def _fixture(self):
        primary = self._save(
            candidate(
                manifest={
                    "name": "duplicate_timeout",
                    "applicability": {
                        "harnesses": [],
                        "operating_systems": [],
                        "required_tools": ["inspect_alpha"],
                    },
                },
            )
        )
        duplicate = self._save(
            candidate(
                content=CONTENT + "\n4. Variant duplicate.\n",
                manifest={
                    "name": "duplicate_timeout",
                    "applicability": {
                        "harnesses": [],
                        "operating_systems": [],
                        "required_tools": ["inspect_alpha"],
                    },
                },
            )
        )
        other_namespace = self._save(
            candidate(
                content=CONTENT + "\n4. Same name, other project.\n",
                manifest={"name": "duplicate_timeout"},
            ),
            namespace="beta",
        )
        revision = self._save(
            candidate(
                content=CONTENT + "\n4. Candidate revision.\n",
                manifest={"name": "duplicate_timeout"},
                revision_of=primary,
            )
        )
        self.assertEqual(revision["version_status"], "candidate")
        verify_version(self.core, primary)
        verify_version(self.core, duplicate)
        self.core.expire_version_evidence(primary["version_id"], "fixture_runtime_changed")

        for index in range(2):
            delivered = self.core.toolbox_run(
                primary["capability_id"], options={"namespace": primary["namespace"]}
            )
            self.assertTrue(delivered["ok"], delivered)
            self.core.record_task_outcome(
                capability_id=primary["capability_id"],
                version_id=primary["version_id"],
                invocation_id=delivered["invocation_id"],
                outcome="failure",
                source_type="test_runner",
                task_id=f"step6-task-{index}",
            )
        return primary, duplicate, other_namespace, revision

    def _report(self, **kwargs):
        result = self.core.maintenance_report(**kwargs)
        self.assertTrue(result.get("ok"), result)
        return result["report"]

    def _snapshot(self):
        return {
            "capabilities": [dict(row) for row in self.core.store.db.execute(
                "SELECT * FROM capabilities ORDER BY capability_id"
            )],
            "versions": [dict(row) for row in self.core.store.db.execute(
                "SELECT version_id, capability_id, status, content_hash "
                "FROM capability_versions ORDER BY version_id"
            )],
            "decisions": self.core.store.db.execute(
                "SELECT COUNT(*) FROM evolution_decisions"
            ).fetchone()[0],
        }

    def test_report_lists_four_categories_without_mutating_state_or_grouping_projects(self):
        primary, duplicate, other_namespace, revision = self._fixture()
        before = self._snapshot()
        report = self._report(
            namespace="alpha",
            limit=100,
            valid_for_days=1,
            tool_changes={"inspect_alpha": {"from": 1, "to": 2}},
        )
        self.assertEqual(self._snapshot(), before, "maintenance inspection must be read-only")

        self.assertEqual(report["summary"]["duplicate_groups"], 1)
        self.assertEqual(report["summary"]["pending_revisions"], 1)
        self.assertGreaterEqual(report["summary"]["evidence_or_dependency"], 2)
        self.assertEqual(report["summary"]["repeated_failures"], 1)
        self.assertEqual(report["duplicate_scan"]["body_reads"], 0)
        self.assertEqual(report["duplicate_scan"]["pairwise_comparisons"], 0)

        duplicate_item = next(
            item for item in report["pending_items"] if item["category"] == "duplicate"
        )
        members = duplicate_item["object"]["members"]
        self.assertEqual(
            {member["capability_id"] for member in members},
            {primary["capability_id"], duplicate["capability_id"]},
        )
        self.assertNotIn(other_namespace["capability_id"], {
            member["capability_id"] for member in members
        })
        for member in members:
            self.assertIn("version_id", member)
            self.assertEqual(member["current_version_id"], member["version_id"])
            self.assertTrue(member["content_hash"].startswith("sha256:"))
        self.assertEqual(duplicate_item["object"]["reasons"], ["name"])

        revision_item = next(
            item for item in report["pending_items"] if item["category"] == "pending_revision"
        )
        self.assertEqual(revision_item["object"]["candidate_version_id"], revision["version_id"])
        self.assertEqual(revision_item["object"]["base_state"], "waiting_validation")

        dependency = next(
            item for item in report["pending_items"]
            if item["reason"] == "dependency_changed"
        )
        self.assertEqual(dependency["object"]["tool"], "inspect_alpha")
        self.assertEqual(dependency["object"]["tool_change"], {"from": 1, "to": 2})

        # The beta capability shares a name but must remain a separate namespace.
        beta_report = self._report(namespace="beta")
        self.assertEqual(beta_report["summary"]["duplicate_groups"], 0)

    def test_filters_pagination_and_expired_verification(self):
        _, _, _, _ = self._fixture()
        page = self._report(namespace="alpha", category="duplicates", limit=1, offset=0)
        self.assertEqual(page["summary"]["duplicate_groups"], 1)
        self.assertEqual(page["pagination"]["total"], 1)
        self.assertEqual(len(page["pending_items"]), 1)
        after = self._report(namespace="alpha", category="duplicates", limit=1, offset=1)
        self.assertEqual(after["pending_items"], [])
        self.assertFalse(after["pagination"]["has_more"])

        dependency = self._report(
            namespace="alpha",
            category="dependency_change",
            tool_changes={"inspect_alpha": 2},
        )
        self.assertEqual(len(dependency["pending_items"]), 2)
        self.assertTrue(all(
            item["reason"] == "dependency_changed" for item in dependency["pending_items"]
        ))

        with patch("toolseed.core.evidence.now", return_value="2030-01-01T00:00:00+00:00"):
            aged = self._report(namespace="alpha", valid_for_days=1, limit=100)
        self.assertGreaterEqual(aged["evidence_health"]["expired_verifications"], 1)
        self.assertTrue(any(
            item["reason"] == "verification_expired" for item in aged["pending_items"]
        ))

    def test_decisions_dedup_dismiss_and_new_trigger(self):
        primary, _, _, _ = self._fixture()
        params = {
            "namespace": "alpha",
            "limit": 100,
            "tool_changes": {"inspect_alpha": {"from": 1, "to": 2}},
        }
        first = self.core.run_maintenance(**params)
        self.assertTrue(first["ok"], first)
        actions = {item["action"] for item in first["created"]}
        self.assertTrue({
            "review_duplicate", "review_revision", "revalidate_evidence",
            "review_dependency_change", "diagnose_failure",
        } <= actions, actions)

        second = self.core.run_maintenance(**params)
        self.assertEqual(second["created"], [])
        self.assertGreaterEqual(second["skipped"], len(first["created"]))

        duplicate_decision = next(
            item for item in first["created"] if item["action"] == "review_duplicate"
        )
        dismissed = self.core.dismiss_evolution_decision(
            duplicate_decision["decision_id"], "kept both"
        )
        self.assertTrue(dismissed["dismissed"])
        third = self.core.run_maintenance(**params)
        self.assertEqual(third["created"], [])
        self.assertEqual(
            self.core.evidence.get_decision(duplicate_decision["decision_id"])["status"],
            "dismissed",
        )

        # A new independent failure is a new trigger fact for the same version.
        delivered = self.core.toolbox_run(
            primary["capability_id"], options={"namespace": primary["namespace"]}
        )
        self.core.record_task_outcome(
            capability_id=primary["capability_id"],
            version_id=primary["version_id"],
            invocation_id=delivered["invocation_id"],
            outcome="failure",
            source_type="test_runner",
            task_id="step6-task-new",
        )
        fourth = self.core.run_maintenance(**params)
        self.assertIn("diagnose_failure", {item["action"] for item in fourth["created"]})

    def test_archive_and_rollback_are_explicit_and_audited(self):
        _, duplicate, other_namespace, _ = self._fixture()
        archived = self.core.archive(duplicate["capability_id"], "duplicate review")
        self.assertTrue(archived["archived"], archived)
        self.assertFalse(any(
            item["capability_id"] == duplicate["capability_id"]
            for item in self.core.toolbox_search(
                "timeout", {"namespace": "alpha"}
            )["results"]
        ))
        denied = self.core.toolbox_run(
            duplicate["capability_id"], options={"namespace": duplicate["namespace"]}
        )
        self.assertEqual(denied["error"]["code"], "CAPABILITY_ARCHIVED")
        audit = self.core.store.db.execute(
            "SELECT summary FROM evidence_events WHERE event_type = 'capability_archived' "
            "AND capability_id = ?", (duplicate["capability_id"],)
        ).fetchone()
        self.assertEqual(audit["summary"], "duplicate review")
        self.assertIsNotNone(self.core.registry.get_version(duplicate["version_id"]))
        self.assertEqual(
            self.core.version_report(duplicate["version_id"])["report"]["version_id"],
            duplicate["version_id"],
        )

        # Build two ready versions of a clean capability, then roll back.
        rollback_base = self._save(
            candidate(
                content=CONTENT + "\n4. Rollback baseline.\n",
                manifest={"name": "rollback_lifecycle"},
            )
        )
        second = self._save(
            candidate(
                content=CONTENT + "\n4. Promoted revision.\n",
                manifest={"name": "rollback_lifecycle"},
                revision_of=rollback_base,
            )
        )
        verify_version(self.core, second)
        self.assertTrue(self.core.promote_version(second["version_id"], "verified")["promoted"])
        rolled = self.core.rollback_version(
            rollback_base["capability_id"], rollback_base["version_id"], "restore step6 baseline"
        )
        self.assertTrue(rolled["rolled_back"], rolled)
        delivered = self.core.toolbox_run(
            rollback_base["capability_id"], options={"namespace": rollback_base["namespace"]}
        )
        self.assertEqual(delivered["version"], 1)
        search = self.core.toolbox_search(
            "rollback_lifecycle", {"namespace": "alpha"}
        )["results"]
        searched = next(
            item for item in search if item["capability_id"] == rollback_base["capability_id"]
        )
        self.assertEqual(searched["version"], 1)
        audit = self.core.store.db.execute(
            "SELECT summary FROM evidence_events WHERE event_type = 'version_rolled_back' "
            "AND version_id = ?", (rollback_base["version_id"],)
        ).fetchone()
        self.assertIn("restore step6 baseline", audit["summary"])

        # Candidate, quarantined and wrong-owner targets are refused.
        candidate_third = self._save(
            candidate(
                content=CONTENT + "\n4. Unpromoted candidate.\n",
                manifest={"name": "rollback_lifecycle"},
                revision_of=rollback_base,
            )
        )
        candidate_target = self.core.rollback_version(
            rollback_base["capability_id"], candidate_third["version_id"], "candidate"
        )
        self.assertEqual(candidate_target["error"]["code"], "CAPABILITY_NOT_READY")
        wrong_owner = self.core.rollback_version(
            rollback_base["capability_id"], other_namespace["version_id"], "wrong owner"
        )
        self.assertEqual(wrong_owner["error"]["code"], "INVALID_ARGUMENT")
        self.core.quarantine_version(second["version_id"], "fixture quarantine")
        quarantined = self.core.rollback_version(
            rollback_base["capability_id"], second["version_id"], "quarantined"
        )
        self.assertEqual(quarantined["error"]["code"], "CAPABILITY_NOT_READY")

    def test_rollback_pointer_and_audit_roll_back_together(self):
        primary = self._save(candidate())
        second = self._save(
            candidate(content=CONTENT + "\n4. Atomic revision.\n", revision_of=primary)
        )
        verify_version(self.core, second)
        self.assertTrue(self.core.promote_version(second["version_id"], "verified")["promoted"])
        with patch.object(
            self.core.evidence,
            "record",
            side_effect=sqlite3.OperationalError("audit unavailable"),
        ):
            result = self.core.rollback_version(
                primary["capability_id"], primary["version_id"], "atomic check"
            )
        self.assertEqual(result["error"]["code"], "SAVE_PERSISTENCE_FAILED")
        capability = self.core.registry.get_capability(primary["capability_id"])
        self.assertEqual(capability["current_version_id"], second["version_id"])

    def test_same_member_set_matching_name_and_method_merges_reasons(self):
        left = self._save(
            candidate(
                manifest={
                    "name": "merged_duplicate",
                    "description": "left description",
                    "applicability": {
                        "harnesses": [],
                        "operating_systems": [],
                        "required_tools": [],
                    },
                },
            )
        )
        right = self._save(
            candidate(
                manifest={
                    "name": "merged_duplicate",
                    "description": "right description",
                    "applicability": {
                        "harnesses": [],
                        "operating_systems": [],
                        "required_tools": [],
                    },
                },
            )
        )
        report = self._report(namespace="alpha", category="duplicate")
        self.assertEqual(len(report["pending_items"]), 1)
        group = report["pending_items"][0]["object"]
        self.assertEqual(
            {member["capability_id"] for member in group["members"]},
            {left["capability_id"], right["capability_id"]},
        )
        self.assertEqual(group["reasons"], ["method", "name"])

        self.core.archive(right["capability_id"], "reviewed duplicate")
        after = self._report(namespace="alpha", category="duplicate")
        self.assertEqual(after["pending_items"], [])

    def _cli(self, *args: str):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(list(args))
        return code, json.loads(output.getvalue())

    def test_expired_verification_requires_new_post_decision_passed_evidence(self):
        primary = self._save(
            candidate(manifest={"name": "expired_contract"},
                      content=CONTENT + "\n4. Expiry contract.\n")
        )
        verify_version(self.core, primary, ref="expired-before")
        future = "2030-01-01T00:00:00+00:00"
        with patch("toolseed.core.evidence.now", return_value=future):
            report = self._report(
                namespace="alpha", category="evidence", limit=100, valid_for_days=1
            )
            expired = next(
                item for item in report["pending_items"]
                if item["reason"] == "verification_expired"
            )
            first = self.core.run_maintenance(
                namespace="alpha", category="evidence", limit=100, valid_for_days=1
            )
            decision = next(
                item for item in first["created"]
                if item["action"] == "revalidate_evidence"
                and item["reason"] == "verification_expired"
            )
            self.assertEqual(decision["payload"]["valid_for_days"], 1)
            old_event = expired["object"]["evidence_ids"][0]

            # Re-marking the old event valid cannot prove a post-decision check.
            self.core.assess_evidence(old_event, "valid", "old_record_reassessed")
            denied_old = self.core.apply_evolution_decision(decision["decision_id"])
            self.assertFalse(denied_old["ok"])

            # Failed, unknown, agent and harness records must neither refresh the
            # report's expiry clock nor close the decision.
            bad_cases = (
                ("failed", {"outcome": "failed"}),
                ("unknown", {"outcome": "unknown"}),
                ("agent", {"source_type": "agent"}),
                ("harness", {"source_type": "harness"}),
            )
            for label, overrides in bad_cases:
                with self.subTest(label=label):
                    recorded = self.core.record_version_verification(
                        version_id=primary["version_id"],
                        content_hash=primary["content_hash"],
                        **verification_payload(1, ref=f"expired-{label}", **overrides),
                    )
                    self.assertTrue(recorded["ok"], recorded)
                    still_expired = self._report(
                        namespace="alpha", category="evidence", limit=100, valid_for_days=1
                    )
                    expired_item = next(
                        item for item in still_expired["pending_items"]
                        if item["reason"] == "verification_expired"
                        and item["object"]["version_id"] == primary["version_id"]
                    )
                    self.assertEqual(
                        expired_item["object"]["latest_verification_event_id"], old_event
                    )
                    denied = self.core.apply_evolution_decision(decision["decision_id"])
                    self.assertFalse(denied["ok"], (label, denied))

            # Another version's passed verification is out of scope.
            other = self._save(
                candidate(manifest={"name": "other_expiry"},
                          content=CONTENT + "\n4. Other version.\n")
            )
            verify_version(self.core, other, ref="other-version")
            denied_other = self.core.apply_evolution_decision(decision["decision_id"])
            self.assertFalse(denied_other["ok"])

            # New passed, valid, independently sourced evidence for the exact
            # capability/version/content hash closes it, even in the same second.
            passed = self.core.record_version_verification(
                version_id=primary["version_id"],
                content_hash=primary["content_hash"],
                **verification_payload(1, outcome="passed", ref="expired-after"),
            )
            self.assertTrue(passed["ok"], passed)
            applied = self.core.apply_evolution_decision(decision["decision_id"])
            self.assertTrue(applied["applied"], applied)
            after = self._report(
                namespace="alpha", category="evidence", limit=100, valid_for_days=1
            )
            self.assertFalse(any(
                item["reason"] == "verification_expired" for item in after["pending_items"]
            ))
            self.assertEqual(
                self.core.evidence.get_decision(decision["decision_id"])["status"],
                "applied",
            )

    def test_report_unknown_without_any_qualified_verification(self):
        cases = (
            ("failed", {"outcome": "failed"}),
            ("unknown", {"outcome": "unknown"}),
            ("agent", {"source_type": "agent"}),
            ("harness", {"source_type": "harness"}),
        )
        for index, (label, overrides) in enumerate(cases):
            with self.subTest(label=label):
                namespace = f"unqualified-{label}"
                saved = self._save(
                    candidate(manifest={"name": f"unqualified_{index}"}),
                    namespace=namespace,
                )
                recorded = self.core.record_version_verification(
                    version_id=saved["version_id"],
                    content_hash=saved["content_hash"],
                    **verification_payload(1, ref=f"unqualified-{label}", **overrides),
                )
                self.assertTrue(recorded["ok"], recorded)
                report = self._report(
                    namespace=namespace, category="evidence", limit=100, valid_for_days=1
                )
                self.assertEqual(report["evidence_health"]["unknown_verifications"], 1)
                self.assertEqual(report["evidence_health"]["expired_verifications"], 0)
                self.assertFalse(any(
                    item["reason"] == "verification_expired"
                    for item in report["pending_items"]
                ))

    def test_ineligible_verification_cannot_close_expired_decision(self):
        cases = (
            ("failed", {"outcome": "failed"}),
            ("unknown", {"outcome": "unknown"}),
            ("agent", {"source_type": "agent"}),
            ("harness", {"source_type": "harness"}),
        )
        fixtures = []
        for index, (label, _) in enumerate(cases):
            namespace = f"close-{label}"
            saved = self._save(
                candidate(manifest={"name": f"close_{index}"}),
                namespace=namespace,
            )
            verify_version(self.core, saved, ref=f"close-before-{label}")
            fixtures.append((label, namespace, saved))
        with patch("toolseed.core.evidence.now", return_value="2030-01-01T00:00:00+00:00"):
            for label, namespace, saved in fixtures:
                with self.subTest(label=label):
                    result = self.core.run_maintenance(
                        namespace=namespace, category="evidence", limit=100,
                        valid_for_days=1,
                    )
                    decision = next(
                        item for item in result["created"]
                        if item["reason"] == "verification_expired"
                    )
                    overrides = dict(cases)[label]
                    recorded = self.core.record_version_verification(
                        version_id=saved["version_id"],
                        content_hash=saved["content_hash"],
                        **verification_payload(
                            1, ref=f"close-after-{label}", **overrides
                        ),
                    )
                    self.assertTrue(recorded["ok"], recorded)
                    denied = self.core.apply_evolution_decision(decision["decision_id"])
                    self.assertFalse(denied["ok"], (label, denied))

    def test_expired_decision_records_verification_watermark_in_write_transaction(self):
        primary = self._save(
            candidate(manifest={"name": "watermark_expiry"},
                      content=CONTENT + "\n4. Watermark contract.\n")
        )
        verify_version(self.core, primary, ref="watermark-before")
        watermark = self.core.store.db.execute(
            "SELECT COALESCE(MAX(rowid), 0) FROM evidence_events"
        ).fetchone()[0]
        with patch("toolseed.core.evidence.now", return_value="2030-01-01T00:00:00+00:00"):
            result = self.core.run_maintenance(
                namespace="alpha", category="evidence", limit=100, valid_for_days=1
            )
        decision = next(
            item for item in result["created"]
            if item["reason"] == "verification_expired"
            and item["version_id"] == primary["version_id"]
        )
        self.assertEqual(decision["payload"][VERIFICATION_WATERMARK_KEY], watermark)

    def test_expired_decision_rechecks_after_report_before_write(self):
        primary = self._save(
            candidate(manifest={"name": "race_expiry"},
                      content=CONTENT + "\n4. Race contract.\n")
        )
        verify_version(self.core, primary, ref="race-before")
        other = ToolSeed(str(self.core.store.root))
        original = self.core.evidence.create_decision
        raced: list[str] = []

        def race_then_create(**kwargs):
            if kwargs.get("reason") == "verification_expired":
                recorded = other.record_version_verification(
                    version_id=primary["version_id"],
                    content_hash=primary["content_hash"],
                    **verification_payload(1, outcome="passed", ref="race-after"),
                )
                self.assertTrue(recorded["ok"], recorded)
                raced.append(recorded["event_id"])
            return original(**kwargs)

        try:
            self.assertIsNot(other.store.db, self.core.store.db)
            with (
                patch("toolseed.core.evidence.now", return_value="2030-01-01T00:00:00+00:00"),
                patch.object(
                    self.core.evidence, "create_decision", side_effect=race_then_create
                ),
            ):
                result = self.core.run_maintenance(
                    namespace="alpha", category="evidence", limit=100, valid_for_days=1
                )
        finally:
            other.close()
        self.assertEqual(len(raced), 1, raced)
        self.assertEqual(result["created"], [])
        self.assertEqual(
            self.core.store.db.execute(
                "SELECT COUNT(*) FROM evolution_decisions"
            ).fetchone()[0],
            0,
        )

    def test_expired_decision_orders_same_second_verification_by_rowid(self):
        primary = self._save(
            candidate(manifest={"name": "same_second_expiry"},
                      content=CONTENT + "\n4. Same-second contract.\n")
        )
        verify_version(self.core, primary, ref="same-second-before")
        future = "2030-01-01T00:00:00+00:00"
        with patch("toolseed.core.evidence.now", return_value=future):
            first = self.core.run_maintenance(
                namespace="alpha", category="evidence", limit=100, valid_for_days=1
            )
            decision = next(
                item for item in first["created"]
                if item["reason"] == "verification_expired"
            )
            # The new row has the same wall-clock second as the decision itself;
            # only the evidence rowid can establish that it came afterwards.
            passed = self.core.record_version_verification(
                version_id=primary["version_id"],
                content_hash=primary["content_hash"],
                **verification_payload(1, outcome="passed", ref="same-second-after"),
            )
            self.assertTrue(passed["ok"], passed)
            self.assertEqual(
                self.core.store.db.execute(
                    "SELECT created_at FROM evidence_events WHERE event_id = ?",
                    (passed["event_id"],),
                ).fetchone()[0],
                future,
            )
            applied = self.core.apply_evolution_decision(decision["decision_id"])
            self.assertTrue(applied["applied"], applied)

    def test_repeated_failure_dedup_uses_independent_tasks_not_event_ids(self):
        primary, _, _, _ = self._fixture()
        first = self.core.run_maintenance(
            namespace="alpha", category="repeated_failure", limit=100
        )
        diagnosis = next(
            item for item in first["created"] if item["action"] == "diagnose_failure"
        )
        self.core.dismiss_evolution_decision(diagnosis["decision_id"], "same task")

        # Another event for the same task is not a new independent failure.
        delivered = self.core.toolbox_run(
            primary["capability_id"], options={"namespace": primary["namespace"]}
        )
        self.core.record_task_outcome(
            capability_id=primary["capability_id"],
            version_id=primary["version_id"],
            invocation_id=delivered["invocation_id"],
            outcome="failure",
            source_type="test_runner",
            task_id="step6-task-0",
        )
        same = self.core.run_maintenance(
            namespace="alpha", category="repeated_failure", limit=100
        )
        self.assertEqual(same["created"], [])
        self.assertEqual(same["report"]["repeated_failures"][0]["failures"], 2)

        # A third distinct task is a new trigger and may be proposed again.
        delivered = self.core.toolbox_run(
            primary["capability_id"], options={"namespace": primary["namespace"]}
        )
        self.core.record_task_outcome(
            capability_id=primary["capability_id"],
            version_id=primary["version_id"],
            invocation_id=delivered["invocation_id"],
            outcome="failure",
            source_type="test_runner",
            task_id="step6-task-2",
        )
        third = self.core.run_maintenance(
            namespace="alpha", category="repeated_failure", limit=100
        )
        self.assertEqual(
            [item["action"] for item in third["created"]], ["diagnose_failure"]
        )
        self.assertEqual(third["report"]["repeated_failures"][0]["failures"], 3)

    def test_pagination_scopes_pending_items_scan_detail_and_decisions(self):
        for index in range(20):
            name = f"page_duplicate_{index:02d}"
            self._save(candidate(
                manifest={"name": name},
                content=CONTENT + f"\n4. Pair A {index}.\n",
            ))
            self._save(candidate(
                manifest={"name": name},
                content=CONTENT + f"\n4. Pair B {index}.\n",
            ))
        for index in range(2):
            stale = self._save(candidate(
                manifest={"name": f"page_stale_{index}"},
                content=CONTENT + f"\n4. Stale {index}.\n",
            ))
            verify_version(self.core, stale)
            self.core.expire_version_evidence(stale["version_id"], "page_stale")

        first = self._report(namespace="alpha", limit=1, offset=0)
        self.assertEqual(first["summary"]["duplicate_groups"], 20)
        self.assertEqual(first["summary"]["evidence_or_dependency"], 2)
        self.assertEqual(len(first["pending_items"]), 1)
        self.assertEqual(first["duplicate_scan"]["groups_total"], 20)
        self.assertEqual(len(first["duplicate_scan"]["groups"]), 1)

        second = self._report(namespace="alpha", limit=1, offset=1)
        self.assertEqual(len(second["pending_items"]), 1)
        self.assertEqual(len(second["duplicate_scan"]["groups"]), 1)
        empty = self._report(namespace="alpha", limit=1, offset=999)
        self.assertEqual(empty["pending_items"], [])
        self.assertFalse(empty["pagination"]["has_more"])
        stale_page = self._report(
            namespace="alpha", category="stale_evidence", limit=1, offset=0
        )
        self.assertEqual(len(stale_page["pending_items"]), 1)
        self.assertEqual(stale_page["duplicate_scan"]["groups"], [])

        before = self.core.store.db.execute(
            "SELECT COUNT(*) FROM evolution_decisions"
        ).fetchone()[0]
        one = self.core.run_maintenance(limit=1, offset=0)
        self.assertEqual(len(one["created"]), 1)
        self.assertEqual(len(one["report"]["pending_items"]), 1)
        empty_run = self.core.run_maintenance(limit=1, offset=999)
        self.assertEqual(empty_run["created"], [])
        after = self.core.store.db.execute(
            "SELECT COUNT(*) FROM evolution_decisions"
        ).fetchone()[0]
        self.assertEqual(after, before + 1)

    def test_cli_maintenance_is_read_only_for_missing_and_pending_libraries(self):
        missing = self.dir / "missing-view"
        code, report = self._cli(
            "maintenance", "{}", "--data-dir", str(missing)
        )
        self.assertEqual(code, 2)
        self.assertEqual(report["ok"], False)
        self.assertEqual(report["error"]["code"], "LIBRARY_NOT_FOUND")
        self.assertFalse(missing.exists())

        old = self.dir / "old-view"
        core = ToolSeed(str(old))
        try:
            saved = core.toolbox_save(candidate(), "old view")
        finally:
            core.close()
        database = old / "toolseed.sqlite3"
        with sqlite3.connect(database) as db:
            db.execute("DROP TABLE dedup_keys")
            db.execute("DROP TABLE dedup_pending")
            db.commit()
        before = database.read_bytes()
        code, report = self._cli(
            "maintenance", "{}", "--data-dir", str(old)
        )
        self.assertEqual(code, 0, report)
        self.assertEqual(report["report"]["duplicate_scan"]["status"], "not_ready")
        self.assertEqual(database.read_bytes(), before)

        pending = self.dir / "pending-view"
        core = ToolSeed(str(pending))
        try:
            saved = core.toolbox_save(candidate(), "pending view")
        finally:
            core.close()
        database = pending / "toolseed.sqlite3"
        with sqlite3.connect(database) as db:
            db.execute(
                "INSERT OR IGNORE INTO dedup_pending(version_id) VALUES (?)",
                (saved["version_id"],),
            )
            db.commit()
        before = database.read_bytes()
        code, report = self._cli(
            "maintenance", "{}", "--data-dir", str(pending)
        )
        self.assertEqual(code, 0, report)
        self.assertEqual(report["report"]["duplicate_scan"]["status"], "pending")
        self.assertGreaterEqual(report["report"]["duplicate_scan"]["pending"], 1)
        with sqlite3.connect(database) as db:
            remaining = db.execute("SELECT COUNT(*) FROM dedup_pending").fetchone()[0]
        self.assertEqual(remaining, 1)
        self.assertEqual(database.read_bytes(), before)

    def test_report_json_omits_method_bodies(self):
        self._fixture()
        report = self._report(namespace="alpha", limit=100)
        encoded = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("1. 先确认请求", encoded)
        self.assertEqual(report["duplicate_scan"]["body_reads"], 0)
