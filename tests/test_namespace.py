"""Project/workspace namespace isolation on a shared database."""
from __future__ import annotations

import os
from unittest import mock

from tests.helpers import CONTENT, CoreTest, candidate
from toolseed import ToolSeed


class NamespaceTest(CoreTest):
    case = "namespace"

    def test_default_data_dir_can_be_overridden_by_env(self) -> None:
        shared = self.dir / "shared"
        with mock.patch.dict(os.environ, {"TOOLSEED_DATA_DIR": str(shared)}):
            core = ToolSeed()
            try:
                self.assertEqual(
                    core.store.root, shared.resolve()
                )
            finally:
                core.close()

    def test_global_and_workspace_saves_are_isolated_but_share_database(self) -> None:
        global_save = self.core.toolbox_save(candidate(), "global method")
        project_save = self.core.toolbox_save(
            candidate(manifest={"name": "project_method"}),
            "project method",
            context={"namespace": "project-a"},
        )

        self.assertEqual(global_save["namespace"], "global")
        self.assertEqual(project_save["namespace"], "project-a")

        global_results = self.core.toolbox_search("timeout")["results"]
        self.assertEqual(
            [card["capability_id"] for card in global_results],
            [global_save["capability_id"]],
        )

        project_results = self.core.toolbox_search(
            "timeout", context={"namespace": "project-a"}
        )["results"]
        self.assertEqual(
            {card["capability_id"] for card in project_results},
            {global_save["capability_id"], project_save["capability_id"]},
        )

        project_id = project_save["capability_id"]
        for query in (project_id, [project_id]):
            with self.subTest(query=query):
                self.assertEqual(self.core.toolbox_search(query)["results"], [])
                outside = self.core.toolbox_search(query, {"namespace": "project-b"})
                self.assertEqual(outside["results"], [])
                results = self.core.toolbox_search(query, {"workspace": " project-a "})
                self.assertEqual(
                    [card["capability_id"] for card in results["results"]], [project_id]
                )

    def test_exact_duplicate_detection_is_namespace_scoped(self) -> None:
        first = self.core.toolbox_save(candidate(), "global")
        second = self.core.toolbox_save(
            candidate(), "project", context={"namespace": "project-a"}
        )
        self.assertFalse(second["duplicate"])
        self.assertNotEqual(first["capability_id"], second["capability_id"])

        duplicate = self.core.toolbox_save(
            candidate(), "project again", context={"namespace": "project-a"}
        )
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["capability_id"], second["capability_id"])

    def test_duplicate_hints_do_not_cross_namespaces(self) -> None:
        self.core.toolbox_save(candidate(), "global")
        project = self.core.toolbox_save(
            candidate(content=CONTENT + "\n4. project variant."),
            "project",
            context={"namespace": "project-a"},
        )
        self.assertEqual(project["possible_duplicates"], [])

    def test_run_by_name_and_id_use_namespace_scope(self) -> None:
        global_save = self.core.toolbox_save(candidate(), "global")
        project_save = self.core.toolbox_save(
            candidate(manifest={"name": "project_timeout_method"}),
            "project",
            context={"namespace": "project-a"},
        )

        for name, saved in (
            ("triage_api_timeout", global_save),
            ("project_timeout_method", project_save),
        ):
            for reference in (name, saved["capability_id"]):
                result = self.core.toolbox_run(reference, options={"namespace": "project-a"})
                self.assertEqual(result.get("capability_id"), saved["capability_id"], result)

        for reference in ("project_timeout_method", project_save["capability_id"]):
            for options in (None, {"namespace": "project-b"}):
                with self.subTest(reference=reference, options=options):
                    outside = self.core.toolbox_run(reference, options=options)
                    self.assertEqual(
                        outside.get("error", {}).get("code"), "CAPABILITY_NOT_FOUND", outside
                    )
        self.assertEqual(self.core.toolbox_stats()["delivery"]["count"], 4)
        failure_targets = self.core.store.db.execute(
            "SELECT capability_id FROM evidence_events WHERE event_type='tool_call_failed'"
        ).fetchall()
        self.assertEqual([row["capability_id"] for row in failure_targets], [None] * 4)
