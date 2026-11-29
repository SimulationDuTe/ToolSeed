"""View selection keeps one full method body while allowing structured or legacy callers."""
from __future__ import annotations

import json

from tests.helpers import CoreTest
from tests.test_learning import experience


def wire_bytes(payload: dict) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class DeliveryViewTest(CoreTest):
    case = "delivery-views"

    def learn_structured(self, **changes):
        return self.core.toolbox_learn(experience(**changes))

    def test_default_view_returns_one_complete_method_body(self) -> None:
        saved = self.learn_structured()
        default = self.core.toolbox_run(saved["capability_id"])
        self.assertEqual(default["view"], "text")
        self.assertIn("content", default["result"])
        self.assertNotIn("experience", default["result"])
        self.assertEqual(default["execution_status"], "guidance_delivered")
        self.assertEqual(default["task_outcome"], "unknown")
        self.assertEqual(default["version_id"], saved["version_id"])
        self.assertEqual(default["content_hash"], saved["content_hash"])

    def test_structured_view_uses_experience_and_drops_rendered_content(self) -> None:
        saved = self.learn_structured()
        structured = self.core.toolbox_run(saved["capability_id"], options={"view": "structured"})
        self.assertEqual(structured["view"], "structured")
        self.assertIn("experience", structured["result"])
        self.assertNotIn("content", structured["result"])
        self.assertEqual(structured["result"]["experience"]["method"], experience()["method"])
        self.assertEqual(
            structured["result"]["experience"]["pitfalls"][0]["attempt"],
            "Trust the editor checkerboard",
        )
        self.assertEqual(structured["result"]["experience"]["pitfalls"][0]["lesson"],
                         "Inspect alpha in the reopened artifact, not just the editor preview")
        self.assertEqual(structured["execution_status"], "guidance_delivered")
        self.assertEqual(structured["task_outcome"], "unknown")

    def test_legacy_view_keeps_both_fields(self) -> None:
        saved = self.learn_structured()
        legacy = self.core.toolbox_run(saved["capability_id"], options={"view": "legacy"})
        self.assertNotIn("view", legacy)
        self.assertIn("content", legacy["result"])
        self.assertIn("experience", legacy["result"])
        self.assertEqual(legacy["result"]["experience"]["method"], experience()["method"])

    def test_plain_text_capability_falls_back_to_text_in_structured_view(self) -> None:
        saved = self.save()
        structured = self.core.toolbox_run(saved["capability_id"], options={"view": "structured"})
        self.assertEqual(structured["view"], "text")
        self.assertIn("content", structured["result"])
        self.assertNotIn("experience", structured["result"])

    def test_unknown_view_is_rejected_before_delivery_or_invocation(self) -> None:
        saved = self.save()
        before = self.core.store.db.execute("SELECT COUNT(*) FROM invocations").fetchone()[0]
        result = self.core.toolbox_run(saved["capability_id"], options={"view": "rendered"})
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        after = self.core.store.db.execute("SELECT COUNT(*) FROM invocations").fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(self.core.toolbox_stats()["delivery"]["count"], 0)
        missing = self.core.toolbox_run("cap_missing", options={"view": "rendered"})
        self.assertEqual(missing["error"]["code"], "INVALID_ARGUMENT")

    def test_four_kib_method_has_one_body_and_is_complete_in_every_view(self) -> None:
        method = ("Inspect the exported artifact before declaring success. " * 80)[:4095] + "x"
        saved = self.learn_structured(method=method)
        legacy = self.core.toolbox_run(saved["capability_id"], options={"view": "legacy"})
        default = self.core.toolbox_run(saved["capability_id"])
        structured = self.core.toolbox_run(saved["capability_id"], options={"view": "structured"})

        self.assertIn(method, legacy["result"]["content"])
        self.assertEqual(default["result"]["content"], legacy["result"]["content"])
        self.assertEqual(structured["result"]["experience"]["method"], method)
        self.assertNotIn("content", structured["result"])
        self.assertGreaterEqual(wire_bytes(legacy), 4096)
        self.assertLess(wire_bytes(default), wire_bytes(legacy))
        self.assertEqual(default["view"], "text")
        self.assertEqual(structured["view"], "structured")
        self.assertEqual(default["execution_status"], "guidance_delivered")
        self.assertEqual(default["task_outcome"], "unknown")

    def test_view_does_not_change_safe_context_or_delivery_semantics(self) -> None:
        saved = self.learn_structured()
        result = self.core.toolbox_run(
            saved["capability_id"],
            options={"view": "structured", "task_id": "task_5", "secret": "drop-me"},
        )
        row = self.core.store.db.execute(
            "SELECT context_json, delivery_status FROM invocations WHERE invocation_id = ?",
            (result["invocation_id"],),
        ).fetchone()
        context = json.loads(row["context_json"])
        self.assertEqual(context["task_id"], "task_5")
        self.assertNotIn("secret", context)
        self.assertEqual(row["delivery_status"], "guidance_delivered")
        self.assertEqual(result["task_outcome"], "unknown")
        self.assertEqual(result["result"]["when_to_use"], experience()["when_to_use"])
        self.assertEqual(result["result"]["not_for"], experience()["not_for"])


if __name__ == "__main__":
    import unittest
    unittest.main()
