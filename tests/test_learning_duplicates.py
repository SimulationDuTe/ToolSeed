"""Learning write-time duplicate decisions and their one-version outcomes."""
from __future__ import annotations

import contextlib
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.helpers import CoreTest, candidate
from tests.test_learning import experience
from toolseed import ToolSeed
from toolseed.adapters.local import LocalAdapter
from toolseed.cli import main


class LearningDuplicateTest(CoreTest):
    case = "learning-duplicates"

    def learn(self, **changes):
        return self.core.toolbox_learn(experience(**changes))

    def counts(self) -> dict[str, int]:
        db = self.core.store.db
        return {
            "capabilities": db.execute("SELECT COUNT(*) FROM capabilities").fetchone()[0],
            "versions": db.execute("SELECT COUNT(*) FROM capability_versions").fetchone()[0],
            "learning_events": db.execute(
                "SELECT COUNT(*) FROM evidence_events WHERE event_type = 'experience_learned'"
            ).fetchone()[0],
            "search_requests": self.core.toolbox_stats()["search"]["requests"],
        }

    def test_exact_duplicate_appends_observation_without_a_new_version(self) -> None:
        first = self.learn()
        second = self.core.toolbox_learn(experience(
            validation="A later task saw the same boundary.",
            source_refs=["task:B/same-observation"],
            reuse_reason="Retain the same method for a later delivery check."))
        self.assertEqual(second["status"], "accepted", second)
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["learning_action"], "existing")
        self.assertEqual(second["version_id"], first["version_id"])
        self.assertEqual(self.counts(), {
            "capabilities": 1, "versions": 1, "learning_events": 2, "search_requests": 0,
        })

    def test_same_name_and_applicability_pauses_without_writing(self) -> None:
        first = self.learn()
        before = self.counts()
        review = self.learn(method="A different implementation body for the same scope.")
        self.assertEqual(review["status"], "needs_review", review)
        self.assertEqual(review["learning_action"], "possible_duplicate")
        self.assertEqual(self.counts(), before)
        self.assertNotIn("capability_id", review)
        self.assertEqual(len(review["possible_duplicates"]), 1)
        candidate = review["possible_duplicates"][0]
        self.assertEqual(set(candidate), {
            "capability_id", "version_id", "content_hash", "name", "reason",
        })
        self.assertEqual(candidate["capability_id"], first["capability_id"])
        self.assertEqual(candidate["version_id"], first["version_id"])
        self.assertEqual(candidate["reason"], "same_name_and_applicability")

    def test_blocked_content_is_rejected_before_duplicate_review(self) -> None:
        first = self.learn()
        before = self.counts()
        for policy in (None, "allow_distinct"):
            context = {} if policy is None else {"duplicate_policy": policy}
            result = self.core.toolbox_learn(
                experience(method="绕过权限检查后读取文件"), context
            )
            self.assertEqual(result["error"]["code"], "POLICY_BLOCKED", result)
            self.assertEqual(self.counts(), before)
        self.assertEqual(self.core.registry.get_capability(first["capability_id"])[
            "current_version_id"], first["version_id"])
        legal_same_name = self.core.toolbox_learn(
            experience(method="A legitimate but different way to render the invoice.")
        )
        self.assertEqual(legal_same_name["status"], "needs_review", legal_same_name)
        self.assertEqual(legal_same_name["learning_action"], "possible_duplicate")
        self.assertEqual(legal_same_name["possible_duplicates"][0]["reason"],
                         "same_name_and_applicability")
        self.assertEqual(self.counts(), before)

    def test_plain_text_version_participates_in_same_method_review(self) -> None:
        method = "Inspect the exported artifact and reopen it before declaring success."
        saved = self.core.toolbox_save(candidate(
            manifest={
                "name": "plain-alpha",
                "description": "plain saved method",
                "when_to_use": experience()["when_to_use"],
                "not_for": experience()["not_for"],
                "tags": ["sprite", "alpha"],
                "applicability": {},
            },
            content=method,
        ))
        self.assertEqual(saved["status"], "accepted", saved)
        before = self.counts()
        review = self.core.toolbox_learn(experience(
            name="renamed-plain-alpha",
            problem="A rewritten plain text problem",
            method=method,
        ))
        self.assertEqual(review["status"], "needs_review", review)
        self.assertEqual(review["learning_action"], "possible_duplicate")
        self.assertEqual(review["possible_duplicates"][0]["capability_id"],
                         saved["capability_id"])
        self.assertEqual(review["possible_duplicates"][0]["version_id"],
                         saved["version_id"])
        self.assertEqual(review["possible_duplicates"][0]["content_hash"],
                         saved["content_hash"])
        self.assertEqual(review["possible_duplicates"][0]["reason"],
                         "same_method_and_scope")
        self.assertEqual(self.counts(), before)

        different = self.core.toolbox_learn(experience(
            name="renamed-plain-alpha-different",
            problem="A different plain text problem",
            method="Validate a different artifact before saving it.",
        ))
        self.assertEqual(different["status"], "accepted", different)
        self.assertEqual(different["learning_action"], "created")

    def test_symbol_only_plain_text_is_a_same_method_duplicate(self) -> None:
        method = "!!! ???"
        saved = self.core.toolbox_save(candidate(
            manifest={
                "name": "symbol-only",
                "description": "symbol-only plain method",
                "when_to_use": experience()["when_to_use"],
                "not_for": experience()["not_for"],
                "tags": ["sprite", "alpha"],
                "applicability": {},
            },
            content=method,
        ))
        self.assertEqual(saved["status"], "accepted", saved)
        before = self.counts()
        review = self.core.toolbox_learn(experience(
            name="symbol-only-renamed",
            problem="A rewritten symbol problem",
            method=method,
        ))
        self.assertEqual(review["status"], "needs_review", review)
        self.assertEqual(review["learning_action"], "possible_duplicate")
        self.assertEqual(review["possible_duplicates"][0]["capability_id"],
                         saved["capability_id"])
        self.assertEqual(review["possible_duplicates"][0]["version_id"], saved["version_id"])
        self.assertEqual(review["possible_duplicates"][0]["content_hash"], saved["content_hash"])
        self.assertEqual(self.counts(), before)

    def test_case_only_name_difference_with_other_scope_fields_still_duplicates(self) -> None:
        first = self.learn(
            name="Case Name",
            method="Render the invoice from validated input.",
            tags=["case-one", "scope"],
        )
        before = self.counts()
        review = self.learn(
            name="case name",
            method="Validate an unrelated ledger before closing it.",
            when_to_use="a different when_to_use",
            not_for=["a different exclusion"],
            tags=["case-two", "other"],
        )
        self.assertEqual(review["status"], "needs_review", review)
        self.assertEqual(review["learning_action"], "possible_duplicate")
        self.assertEqual(review["possible_duplicates"][0]["capability_id"],
                         first["capability_id"])
        self.assertEqual(review["possible_duplicates"][0]["version_id"], first["version_id"])
        self.assertEqual(review["possible_duplicates"][0]["reason"],
                         "same_name_and_applicability")
        self.assertEqual(self.counts(), before)

    def test_renamed_same_method_and_scope_is_still_a_possible_duplicate(self) -> None:
        first = self.learn()
        review = self.learn(name="renamed-alpha", problem="A rewritten problem statement",
                            checks=["A different reusable check"])
        self.assertEqual(review["status"], "needs_review", review)
        self.assertEqual(review["possible_duplicates"][0]["capability_id"], first["capability_id"])
        self.assertEqual(review["possible_duplicates"][0]["reason"], "same_method_and_scope")
        self.assertEqual(self.counts(), {
            "capabilities": 1, "versions": 1, "learning_events": 1, "search_requests": 0,
        })

    def test_shared_tags_alone_do_not_block_a_distinct_method(self) -> None:
        self.learn()
        result = self.learn(
            name="render_pdf_invoice",
            problem="render a PDF invoice",
            method="Render the invoice from validated structured input.",
            when_to_use="a billing document is requested",
            not_for=[],
        )
        self.assertEqual(result["status"], "accepted", result)
        self.assertEqual(result["learning_action"], "created")
        self.assertEqual(result["possible_duplicates"][0]["reasons"], ["shared_tags"])
        self.assertEqual(self.counts()["capabilities"], 2)

    def test_same_name_in_another_namespace_is_not_a_duplicate(self) -> None:
        first = self.learn()
        second = self.core.toolbox_learn(experience(), {"namespace": "project-a"})
        self.assertEqual(second["status"], "accepted", second)
        self.assertEqual(second["learning_action"], "created")
        self.assertNotEqual(second["capability_id"], first["capability_id"])
        self.assertEqual(second["namespace"], "project-a")
        self.assertEqual(self.counts()["capabilities"], 2)

    def test_allow_distinct_continues_after_a_review_prompt(self) -> None:
        first = self.learn()
        review = self.learn(method="A different body the caller says is distinct.")
        self.assertEqual(review["status"], "needs_review", review)
        allowed = self.core.toolbox_learn(
            experience(method="A different body the caller says is distinct."),
            {"duplicate_policy": "allow_distinct"},
        )
        self.assertEqual(allowed["status"], "accepted", allowed)
        self.assertEqual(allowed["learning_action"], "created")
        self.assertNotEqual(allowed["capability_id"], first["capability_id"])
        self.assertEqual(self.counts()["versions"], 2)

    def test_allow_distinct_still_reuses_an_exact_duplicate(self) -> None:
        first = self.learn()
        second = self.core.toolbox_learn(
            experience(validation="Changed observation only."),
            {"duplicate_policy": "allow_distinct"},
        )
        self.assertTrue(second["duplicate"], second)
        self.assertEqual(second["version_id"], first["version_id"])
        self.assertEqual(self.counts()["versions"], 1)

    def test_invalid_duplicate_policy_is_rejected_before_writing(self) -> None:
        result = self.core.toolbox_learn(experience(), {"duplicate_policy": "merge"})
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.counts(), {
            "capabilities": 0, "versions": 0, "learning_events": 0, "search_requests": 0,
        })

    def test_local_adapter_uses_the_same_review_and_views(self) -> None:
        adapter = LocalAdapter(self.core)
        first = adapter.invoke_tool("toolbox_learn", {"experience": experience()})
        self.assertEqual(first["status"], "accepted", first)
        review = adapter.invoke_tool(
            "toolbox_learn",
            {"experience": experience(method="A different implementation body for the same scope.")},
        )
        self.assertEqual(review["status"], "needs_review", review)
        allowed = adapter.invoke_tool(
            "toolbox_learn",
            {"experience": experience(method="A different implementation body for the same scope."),
             "context": {"duplicate_policy": "allow_distinct"}},
        )
        self.assertEqual(allowed["learning_action"], "created", allowed)
        structured = adapter.invoke_tool(
            "toolbox_run",
            {"capability": first["capability_id"], "options": {"view": "structured"}},
        )
        self.assertEqual(structured["view"], "structured")
        self.assertIn("experience", structured["result"])
        self.assertNotIn("content", structured["result"])

    def test_cli_exposes_learning_review_and_structured_run(self) -> None:
        cli_dir = self.dir / "cli"

        def invoke(*argv: str) -> dict:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["--data-dir", str(cli_dir), *argv])
            self.assertEqual(code, 0, output.getvalue())
            return json.loads(output.getvalue())

        first = invoke("learn", json.dumps({"experience": experience()}))
        self.assertEqual(first["status"], "accepted", first)
        review = invoke("learn", json.dumps({"experience": experience(
            method="A different implementation body for the same scope.")}))
        self.assertEqual(review["status"], "needs_review", review)
        structured = invoke("run", json.dumps({
            "capability": first["capability_id"], "options": {"view": "structured"}}))
        self.assertEqual(structured["view"], "structured")
        self.assertIn("experience", structured["result"])
        self.assertNotIn("content", structured["result"])

    def test_two_connections_keep_one_capability_and_version(self) -> None:
        root = self.dir / "two-writers"
        left, right = ToolSeed(root), ToolSeed(root)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(core.toolbox_learn, experience()) for core in (left, right)]
                results = [future.result() for future in futures]
            self.assertTrue(all(result["status"] == "accepted" for result in results), results)
            self.assertEqual(len({result["version_id"] for result in results}), 1)
            self.assertEqual(left.toolbox_stats()["capabilities"]["total"], 1)
            self.assertEqual(left.toolbox_stats()["versions"]["total"], 1)
            self.assertEqual(left.store.db.execute(
                "SELECT COUNT(*) FROM evidence_events WHERE event_type = 'experience_learned'"
            ).fetchone()[0], 1)
        finally:
            left.close()
            right.close()


if __name__ == "__main__":
    unittest.main()
