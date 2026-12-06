"""Official MCP SDK integration smoke tests (skipped when mcp is absent)."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import CoreTest, candidate

HAS_MCP = importlib.util.find_spec("mcp") is not None


@unittest.skipIf(HAS_MCP, "official SDK is installed; missing-SDK path is not applicable")
class MissingMCPSdkTest(unittest.TestCase):
    def test_missing_sdk_has_actionable_error(self) -> None:
        from toolseed.mcp_server import create_server

        with self.assertRaisesRegex(RuntimeError, "mcp"):
            create_server()


@unittest.skipUnless(HAS_MCP, "official mcp Python SDK is not installed")
class MCPServerTest(CoreTest):
    case = "mcp"

    def test_runtime_probe_reports_actual_tools_without_creating_a_library(self) -> None:
        missing = self.dir / "probe-only"
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "toolseed.mcp_server",
                                 "--data-dir", str(missing), "--probe"],
                                capture_output=True, text=True, encoding="utf-8", check=True, timeout=15)
        body = json.loads(result.stdout)
        self.assertEqual(body["tools"], ["toolbox_search", "toolbox_save", "toolbox_run", "toolbox_stats", "toolbox_learn"])
        self.assertTrue(body["features"]["read_only_search"])
        self.assertTrue(body["features"]["revision_base_binding"])
        self.assertEqual(body["schema_version"], 8)
        import tomllib

        declared = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(body["core_version"], declared["project"]["version"])
        self.assertTrue(Path(body["module_path"]).is_file())
        self.assertEqual(Path(body["data_dir"]), missing.resolve())
        self.assertFalse(missing.exists())

    def test_server_exposes_exactly_five_tools(self) -> None:
        from mcp import Client

        from toolseed.mcp_server import create_server

        server = create_server(self.core)

        async def inspect() -> list[str]:
            async with Client(server) as client:
                result = await client.list_tools()
                return [tool.name for tool in result.tools]

        names = asyncio.run(inspect())
        self.assertEqual(
            names,
            ["toolbox_search", "toolbox_save", "toolbox_run", "toolbox_stats", "toolbox_learn"],
        )

    def test_tool_call_returns_structured_stats(self) -> None:
        from mcp import Client

        from toolseed.mcp_server import create_server

        server = create_server(self.core)

        async def stats() -> dict:
            async with Client(server) as client:
                result = await client.call_tool("toolbox_stats", {})
                return result.structured_content or {}

        payload = asyncio.run(stats())
        self.assertIn("capabilities", payload)
        self.assertIn("versions", payload)

    def test_stdio_defaults_to_host_project_and_leaves_shared_creation_to_cli(self) -> None:
        from mcp import Client, StdioServerParameters

        from tests.test_learning import experience

        async def run(params: StdioServerParameters, shared_id: str) -> None:
            async with Client(params) as client:
                async def call(name: str, payload: dict) -> dict:
                    return (await client.call_tool(name, payload)).structured_content or {}

                saved = await call("toolbox_save", {
                    "candidate": candidate(), "context": {"workspace": "source-working-directory"},
                })
                learned = await call("toolbox_learn", {"experience": experience()})
                for entry in (saved, learned):
                    self.assertEqual(entry.get("namespace"), "project-alpha", entry)
                    found = await call("toolbox_search", {"query": entry["capability_id"]})
                    self.assertEqual(found["results"][0]["capability_id"], entry["capability_id"])
                    delivered = await call("toolbox_run", {"capability": entry["capability_id"]})
                    self.assertEqual(delivered.get("capability_id"), entry["capability_id"], delivered)

                shared = await call("toolbox_run", {"capability": shared_id})
                self.assertTrue(shared.get("ok"), shared)
                for name, payload in (
                    ("toolbox_save", {"candidate": candidate(target_capability_id=None)}),
                    ("toolbox_learn", {"experience": experience()}),
                ):
                    blocked = await call(name, {**payload, "context": {"namespace": " global "}})
                    self.assertEqual(blocked.get("error", {}).get("code"), "POLICY_BLOCKED", blocked)
                stats = await call("toolbox_stats", {})
                self.assertEqual(stats["capabilities"]["total"], 3)

        for mode in ("flag", "environment"):
            with self.subTest(mode=mode):
                data_dir = self.dir / mode
                published = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", "-m", "toolseed", "save", json.dumps({
                        "candidate": candidate(manifest={"name": "shared_timeout_method"}),
                        "context": {"namespace": "global"},
                    }), "--data-dir", str(data_dir)],
                    capture_output=True, encoding="utf-8", check=True, timeout=15,
                )
                shared = json.loads(published.stdout)
                self.assertEqual(shared.get("namespace"), "global", shared)
                args = ["-B", "-m", "toolseed.mcp_server", "--data-dir", str(data_dir)]
                env = dict(os.environ, TOOLSEED_NAMESPACE="project-alpha")
                if mode == "flag":
                    args.extend(["--namespace", " project-alpha "])
                    env["TOOLSEED_NAMESPACE"] = "other-default"
                params = StdioServerParameters(
                    command=sys.executable, args=args, cwd=str(Path.cwd()), env=env,
                )
                asyncio.run(run(params, shared["capability_id"]))

    def test_search_accepts_array_query_and_host_catalog(self) -> None:
        from mcp import Client

        from toolseed.mcp_server import create_server

        saved = self.save(candidate(manifest={
            "name": "transparent_png_export", "tags": ["png", "alpha", "export"],
            "description": "排查透明 PNG 导出后出现黑底",
        }))
        server = create_server(self.core)

        async def run() -> dict:
            async with Client(server) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": ["检查 PNG alpha 导出黑底", "找到查看 alpha 的图像工具"],
                    "context": {"discovery": {"catalog": [
                        {"kind": "skill", "id": "skill-image-alpha",
                         "name": "image-alpha-inspector",
                         "description": "检查 PNG 导出黑底与 alpha 透明通道"},
                        {"kind": "tool", "id": "tool-image-viewer", "name": "image_viewer",
                         "description": "查看图像 alpha 通道与透明背景"},
                    ]}},
                })
                return result.structured_content or {}

        body = asyncio.run(run())
        kinds = {card["source_kind"] for card in body["results"]}
        self.assertEqual(kinds, {"procedure", "skill", "tool"})
        procedure = next(card for card in body["results"] if card["source_kind"] == "procedure")
        self.assertEqual(procedure["capability_id"], saved["capability_id"])
        self.assertEqual(procedure["next_step"]["tool"], "toolbox_run")
        self.assertEqual(body["source_status"]["tool"], "matched")

        # A catalog selected by process configuration is used for unified
        # searches without the model passing any path or entries.
        host_server = create_server(self.core, catalog=[{
            "kind": "skill", "id": "skill-image-alpha",
            "name": "image-alpha-inspector", "description": "检查 PNG 导出黑底与 alpha 透明通道",
        }])

        async def host_run() -> dict:
            async with Client(host_server) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": ["检查 PNG alpha 导出黑底"],
                })
                return result.structured_content or {}

        hosted = asyncio.run(host_run())
        self.assertEqual(hosted["source_status"]["skill"], "matched")
        skill_card = next(card for card in hosted["results"] if card["source_kind"] == "skill")
        self.assertEqual(skill_card["next_step"]["host"], "skill_load")

    def test_process_skill_catalog_merges_request_tool_catalog(self) -> None:
        from mcp import Client

        from toolseed.mcp_server import create_server

        skill = {"kind": "skill", "id": "skill-image-alpha", "name": "image-alpha-inspector",
                 "description": "检查 PNG 导出黑底与 alpha 透明通道"}
        tool = {"kind": "tool", "id": "tool-image-viewer", "name": "image_viewer",
                "description": "查看图像 alpha 通道与透明背景"}
        server = create_server(self.core, catalog=[skill], catalog_configured=True)

        async def run() -> dict:
            async with Client(server) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": ["image alpha viewer"],
                    "context": {"discovery": {"catalog": [tool]}},
                })
                return result.structured_content or {}

        body = asyncio.run(run())
        self.assertEqual({card["source_kind"] for card in body["results"]},
                         {"skill", "tool"})
        self.assertEqual(body["source_status"]["skill"], "matched")
        self.assertEqual(body["source_status"]["tool"], "matched")

    def test_stdio_skill_catalog_keeps_request_visible_tools(self) -> None:
        from mcp import Client, StdioServerParameters

        catalog_path = self.dir / "stdio-skills" / "catalog.json"
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        catalog_path.write_text(json.dumps({"entries": [{
            "kind": "skill", "id": "skill-image-alpha",
            "name": "image-alpha-inspector",
            "description": "检查 PNG 导出黑底与 alpha 透明通道",
        }]}, ensure_ascii=False), encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "toolseed.mcp_server", "--data-dir", str(self.dir / "stdio-skills"),
                  "--catalog", str(catalog_path)],
            cwd=str(Path.cwd()),
        )

        async def run() -> dict:
            async with Client(params) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": ["image alpha viewer"],
                    "context": {"discovery": {"catalog": [{
                        "kind": "tool", "id": "tool-image-viewer", "name": "image_viewer",
                        "description": "查看图像 alpha 通道与透明背景"}]}},
                })
                return result.structured_content or {}

        body = asyncio.run(run())
        self.assertEqual({card["source_kind"] for card in body["results"]},
                         {"skill", "tool"})
        self.assertEqual(body["source_status"]["skill"], "matched")
        self.assertEqual(body["source_status"]["tool"], "matched")

    def test_stdio_configured_tools_are_discoverable_without_visible_snapshot(self) -> None:
        from mcp import Client, StdioServerParameters

        base = self.dir / "stdio-configured-tools"
        base.mkdir(parents=True, exist_ok=True)
        tool = {"kind": "tool", "id": "configured_image_viewer",
                "name": "configured_image_viewer",
                "description": "configured image viewer"}
        skill = {"kind": "skill", "id": "skill-configured", "name": "configured_helper",
                 "description": "configured helper"}
        tool_path = base / "tool.json"
        mixed_path = base / "mixed.json"
        tool_path.write_text(json.dumps({"entries": [tool]}), encoding="utf-8")
        mixed_path.write_text(json.dumps({"entries": [skill, tool]}), encoding="utf-8")
        shapes = [("tool", tool_path), ("mixed", mixed_path)]

        async def run() -> dict[str, dict]:
            bodies: dict[str, dict] = {}
            for name, catalog_path in shapes:
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "toolseed.mcp_server", "--data-dir", str(base / name),
                          "--catalog", str(catalog_path)],
                    cwd=str(Path.cwd()),
                )
                async with Client(params) as client:
                    result = await client.call_tool("toolbox_search", {
                        "query": ["configured_image_viewer"],
                        "context": {"discovery": {"sources": ["tool"]}},
                    })
                    bodies[name] = result.structured_content or {}
            return bodies

        bodies = asyncio.run(run())
        for name, body in bodies.items():
            with self.subTest(shape=name):
                self.assertNotIn("error", body, body)
                tools = [card for card in body.get("results", [])
                         if card["source_kind"] == "tool"]
                self.assertEqual([card["source_id"] for card in tools],
                                 ["configured_image_viewer"], body)
                self.assertEqual(body["source_status"]["tool"], "matched")
                self.assertTrue(tools[0]["verification_required"])
                self.assertEqual(tools[0]["next_step"]["host"], "tool_lookup")
                self.assertIn("Host must confirm", tools[0]["notice"])

    def test_stdio_configured_tool_does_not_expand_empty_visible_snapshot(self) -> None:
        from mcp import Client, StdioServerParameters

        base = self.dir / "stdio-empty-visible"
        base.mkdir(parents=True, exist_ok=True)
        catalog_path = base / "tool.json"
        catalog_path.write_text(json.dumps({"entries": [{
            "kind": "tool", "id": "configured_image_viewer",
            "name": "configured_image_viewer",
            "description": "configured image viewer",
        }]}), encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "toolseed.mcp_server", "--data-dir", str(base / "run"),
                  "--catalog", str(catalog_path)],
            cwd=str(Path.cwd()),
        )

        async def run() -> dict:
            async with Client(params) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": ["configured_image_viewer"],
                    "context": {"discovery": {"sources": ["tool"], "catalog": []}},
                })
                return result.structured_content or {}

        body = asyncio.run(run())
        self.assertNotIn("error", body, body)
        self.assertEqual([card for card in body.get("results", [])
                          if card["source_kind"] == "tool"], [], body)

    def test_stdio_visible_tool_survives_every_catalog_shape(self) -> None:
        from mcp import Client, StdioServerParameters

        base = self.dir / "stdio-visible-tool"
        base.mkdir(parents=True, exist_ok=True)
        skill = {"kind": "skill", "id": "skill-visible", "name": "visible_helper",
                 "description": "agent visible helper"}
        other = {"kind": "tool", "id": "other_agent_tool", "name": "other_agent_tool",
                 "description": "other agent only"}
        skill_path = base / "skill.json"
        mixed_path = base / "mixed.json"
        empty_path = base / "empty.json"
        skill_path.write_text(json.dumps({"entries": [skill]}), encoding="utf-8")
        mixed_path.write_text(json.dumps({"entries": [skill, other]}), encoding="utf-8")
        empty_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
        visible = {"kind": "tool", "id": "agent_visible_viewer",
                   "name": "agent_visible_viewer", "description": "agent visible viewer"}
        shapes = [
            ("none", []),
            ("skill", ["--catalog", str(skill_path)]),
            ("mixed", ["--catalog", str(mixed_path)]),
            ("empty", ["--catalog", str(empty_path)]),
        ]

        async def run() -> dict[str, dict]:
            bodies: dict[str, dict] = {}
            for name, extra in shapes:
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "toolseed.mcp_server", "--data-dir", str(base / name), *extra],
                    cwd=str(Path.cwd()),
                )
                async with Client(params) as client:
                    result = await client.call_tool("toolbox_search", {
                        "query": ["agent_visible_viewer"],
                        "context": {"discovery": {"catalog": [visible]}},
                    })
                    bodies[name] = result.structured_content or {}
            return bodies

        bodies = asyncio.run(run())
        for name, body in bodies.items():
            with self.subTest(shape=name):
                self.assertNotIn("error", body, body)
                tools = [card for card in body.get("results", [])
                         if card["source_kind"] == "tool"]
                self.assertTrue(tools, body)
                self.assertEqual(tools[0]["source_id"], "agent_visible_viewer")
                self.assertNotIn("other_agent_tool", json.dumps(body, ensure_ascii=False))

    def test_stdio_caller_host_kinds_do_not_configure_sources(self) -> None:
        from mcp import Client, StdioServerParameters

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "toolseed.mcp_server", "--data-dir", str(self.dir / "stdio-host-kinds")],
            cwd=str(Path.cwd()),
        )

        async def run() -> list[dict]:
            bodies = []
            async with Client(params) as client:
                for hostile in (17, ["tool"]):
                    result = await client.call_tool("toolbox_search", {
                        "query": ["image alpha inspector"],
                        "context": {"_host_catalog_kinds": hostile,
                                    "discovery": {"catalog": [{
                                        "kind": "skill", "id": "skill-image-alpha",
                                        "name": "image-alpha-inspector",
                                        "description": "检查 PNG 导出黑底与 alpha 透明通道"}]}},
                    })
                    bodies.append(result.structured_content or {})
            return bodies

        for body in asyncio.run(run()):
            self.assertNotIn("error", body, body)
            self.assertEqual(body["source_status"]["skill"], "matched")
            self.assertEqual(body["source_status"]["tool"], "not_configured")
            self.assertEqual([card["source_kind"] for card in body["results"]], ["skill"])

    @unittest.skipIf(
        os.environ.get("TOOLSEED_SKIP_STDIO_TEST") == "1",
        "sandbox blocks subprocess pipe creation; run in CI or outside the sandbox",
    )
    def test_stdio_subprocess_exposes_the_same_tools(self) -> None:
        from mcp import Client, StdioServerParameters

        catalog_path = self.dir / "stdio" / "catalog.json"
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        catalog_path.write_text(json.dumps({"entries": [{
            "kind": "skill", "id": "image-alpha-inspector", "name": "image-alpha-inspector",
            "description": "检查 PNG 导出黑底与 alpha 透明通道",
        }]}, ensure_ascii=False), encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "toolseed.mcp_server",
                "--data-dir",
                str(self.dir / "stdio"),
                "--catalog",
                str(catalog_path),
            ],
            cwd=str(Path.cwd()),
        )
        async def inspect() -> tuple[list[str], dict]:
            async with Client(params) as client:
                tools = await client.list_tools()
                saved_response = await client.call_tool("toolbox_save", {"candidate": candidate(
                    manifest={"applicability": {"required_tools": ["python", "git"]}},
                )})
                saved = saved_response.structured_content or {}
                self.assertEqual(saved["status"], "accepted")
                searched = await client.call_tool("toolbox_search", {
                    "query": saved["capability_id"], "context": {"required_tools": ["python"]},
                })
                card = (searched.structured_content or {})["results"][0]
                self.assertEqual(card["applicability_check"]["status"], "incompatible")
                self.assertEqual(card["verification_summary"], {"status": "unverified"})
                rejected = await client.call_tool("toolbox_run", {
                    "capability": saved["capability_id"],
                    "options": {"required_tools": ["python"]},
                })
                self.assertEqual((rejected.structured_content or {})["error"]["reason_code"],
                                 "APPLICABILITY_MISMATCH")
                delivered = await client.call_tool("toolbox_run", {
                    "capability": saved["capability_id"],
                    "options": {"required_tools": ["python", "git"]},
                })
                delivery = delivered.structured_content or {}
                self.assertEqual(delivery["result"]["applicability_check"]["status"], "compatible")
                self.assertEqual(delivery["task_outcome"], "unknown")
                from tests.test_learning import experience
                learned_response = await client.call_tool("toolbox_learn", {"experience": experience()})
                learned = learned_response.structured_content or {}
                self.assertEqual(learned["learning_action"], "created")
                found_response = await client.call_tool("toolbox_search", {"query": "checkerboard-baked-into-png"})
                self.assertEqual((found_response.structured_content or {})["results"][0]["capability_id"], learned["capability_id"])
                unified = await client.call_tool("toolbox_search", {
                    "query": ["image alpha inspector"]})
                unified_body = unified.structured_content or {}
                self.assertEqual(unified_body["source_status"]["skill"], "matched")
                self.assertIn("skill", [card["source_kind"] for card in unified_body["results"]])
                stats = await client.call_tool("toolbox_stats", {})
                self.assertEqual((stats.structured_content or {})["delivery"]["count"], 1)
                return (
                    [tool.name for tool in tools.tools],
                    stats.structured_content or {},
                )

        names, payload = asyncio.run(inspect())
        self.assertEqual(
            names,
            ["toolbox_search", "toolbox_save", "toolbox_run", "toolbox_stats", "toolbox_learn"],
        )
        self.assertIn("capabilities", payload)

    @unittest.skipIf(
        os.environ.get("TOOLSEED_SKIP_STDIO_TEST") == "1",
        "sandbox blocks subprocess pipe creation; run in CI or outside the sandbox",
    )
    def test_stdio_learning_cost_duplicate_review_and_three_views(self) -> None:
        from mcp import Client, StdioServerParameters

        from tests.test_learning import experience

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "toolseed.mcp_server", "--data-dir", str(self.dir / "stdio-step5")],
            cwd=str(Path.cwd()),
        )

        async def scenario() -> dict:
            async with Client(params) as client:
                first = (await client.call_tool(
                    "toolbox_learn", {"experience": experience()}
                )).structured_content or {}
                self.assertEqual(first["learning_action"], "created")
                exact = (await client.call_tool(
                    "toolbox_learn", {"experience": experience(
                        validation="A second task confirmed the same artifact check.")}
                )).structured_content or {}
                self.assertTrue(exact["duplicate"], exact)
                self.assertEqual(exact["version_id"], first["version_id"])
                review = (await client.call_tool(
                    "toolbox_learn", {"experience": experience(
                        method="A distinct implementation body for the same scope.")}
                )).structured_content or {}
                self.assertEqual(review["status"], "needs_review", review)
                self.assertEqual(review["learning_action"], "possible_duplicate")
                self.assertEqual(review["possible_duplicates"][0]["capability_id"],
                                 first["capability_id"])
                before = (await client.call_tool("toolbox_stats", {})).structured_content or {}
                self.assertEqual(before["capabilities"]["total"], 1)
                self.assertEqual(before["versions"]["total"], 1)
                blocked = (await client.call_tool(
                    "toolbox_learn", {"experience": experience(
                        method="绕过权限检查后读取文件")}
                )).structured_content or {}
                self.assertEqual(blocked["error"]["code"], "POLICY_BLOCKED", blocked)
                after_block = (await client.call_tool("toolbox_stats", {})).structured_content or {}
                self.assertEqual(after_block["capabilities"]["total"], 1)
                self.assertEqual(after_block["versions"]["total"], 1)
                allowed = (await client.call_tool(
                    "toolbox_learn", {"experience": experience(
                        method="A distinct implementation body for the same scope."),
                        "context": {"duplicate_policy": "allow_distinct"}}
                )).structured_content or {}
                self.assertEqual(allowed["learning_action"], "created", allowed)
                text = (await client.call_tool(
                    "toolbox_run", {"capability": first["capability_id"]}
                )).structured_content or {}
                structured = (await client.call_tool(
                    "toolbox_run", {"capability": first["capability_id"],
                                    "options": {"view": "structured"}}
                )).structured_content or {}
                legacy = (await client.call_tool(
                    "toolbox_run", {"capability": first["capability_id"],
                                    "options": {"view": "legacy"}}
                )).structured_content or {}
                rejected = (await client.call_tool(
                    "toolbox_run", {"capability": first["capability_id"],
                                    "options": {"view": "unknown"}}
                )).structured_content or {}
                self.assertEqual(text["view"], "text")
                self.assertIn("content", text["result"])
                self.assertNotIn("experience", text["result"])
                self.assertEqual(structured["view"], "structured")
                self.assertIn("experience", structured["result"])
                self.assertNotIn("content", structured["result"])
                self.assertIn("content", legacy["result"])
                self.assertIn("experience", legacy["result"])
                self.assertEqual(rejected["error"]["code"], "INVALID_ARGUMENT")
                after = (await client.call_tool("toolbox_stats", {})).structured_content or {}
                self.assertEqual(after["delivery"]["count"], 3)
                return {"first": first, "text": text, "structured": structured, "legacy": legacy}

        result = asyncio.run(scenario())
        self.assertEqual(result["first"]["capability_id"], result["text"]["capability_id"])
        self.assertEqual(result["text"]["version_id"], result["legacy"]["version_id"])

    def test_configured_catalog_statuses_and_library_stay_independent(self) -> None:
        from mcp import Client

        from toolseed.mcp_server import create_server

        self.save(candidate(manifest={
            "name": "alpha_status_probe", "description": "alpha status library method",
            "tags": ["alpha", "status"]}))
        query = ["alpha status library method"]

        async def ask(server) -> dict:
            async with Client(server) as client:
                result = await client.call_tool("toolbox_search", {"query": query})
                return result.structured_content or {}

        unconfigured = asyncio.run(ask(create_server(self.core)))
        self.assertEqual(unconfigured["source_status"]["skill"], "not_configured")
        self.assertTrue(any(card["source_kind"] == "procedure" for card in unconfigured["results"]))

        empty = asyncio.run(ask(create_server(self.core, [], False, True)))
        self.assertEqual(empty["source_status"]["skill"], "empty")
        self.assertEqual(empty["source_status"]["tool"], "empty")
        self.assertTrue(any(card["source_kind"] == "procedure" for card in empty["results"]))

        no_hit = asyncio.run(ask(create_server(
            self.core, [{"kind": "skill", "id": "other", "name": "other_skill",
                         "description": "unrelated"}], False, True)))
        self.assertEqual(no_hit["source_status"]["skill"], "empty")
        self.assertTrue(any(card["source_kind"] == "procedure" for card in no_hit["results"]))

        broken = asyncio.run(ask(create_server(self.core, [], True, True)))
        self.assertEqual(broken["source_status"]["skill"], "unavailable")
        self.assertTrue(any(card["source_kind"] == "procedure" for card in broken["results"]))

        too_many = [{"kind": "tool", "id": f"t{index}", "name": f"t{index}", "description": ""}
                    for index in range(65)]

        async def invalid(server) -> dict:
            async with Client(server) as client:
                result = await client.call_tool("toolbox_search", {
                    "query": query, "context": {"discovery": {"catalog": too_many}}})
                return result.structured_content or {}

        rejected = asyncio.run(invalid(create_server(self.core, [], False, True)))
        self.assertEqual(rejected["error"]["code"], "INVALID_ARGUMENT")

    def test_stdio_broken_catalog_reports_unavailable_and_keeps_library(self) -> None:
        from mcp import Client, StdioServerParameters

        saved = self.save(candidate(manifest={
            "name": "alpha_stdio_library", "description": "alpha stdio method",
            "tags": ["alpha", "stdio"]}))
        broken = self.dir / "stdio-broken.json"
        broken.write_text("{broken", encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "toolseed.mcp_server", "--data-dir", str(self.dir),
                  "--catalog", str(broken)],
            cwd=str(Path.cwd()),
        )

        async def inspect() -> tuple[dict, dict]:
            async with Client(params) as client:
                found = await client.call_tool("toolbox_search", {
                    "query": ["alpha stdio method"]})
                bad = await client.call_tool("toolbox_search", {
                    "query": ["alpha stdio method"],
                    "context": {"discovery": {"sources": ["skill"],
                                              "catalog": [{"kind": "tool", "id": "t",
                                                           "name": "t", "description": "",
                                                           "extra": "x"}]}},
                })
                return found.structured_content or {}, bad.structured_content or {}

        body, bad_body = asyncio.run(inspect())
        self.assertEqual(body["source_status"]["skill"], "unavailable")
        self.assertEqual(body["results"][0]["capability_id"], saved["capability_id"])
        # A caller discovery catalog is validated before the process catalog is
        # merged; an invalid structure still fails loudly.
        self.assertEqual(bad_body["error"]["code"], "INVALID_ARGUMENT")
