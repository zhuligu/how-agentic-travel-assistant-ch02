"""第 2 章核心机制自测（仅 Python 标准库 unittest）。"""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.discovery import register_discovery  # noqa: E402
from plugins.mcp_bridge import connect_mcp, normalize_http_url, start_document_server  # noqa: E402
from plugins.maps import REQUIRED_MAP_TOOLS  # noqa: E402
from plugins.skill import load_skill, register_skill  # noqa: E402
from travel_agent.documents import read_document, register_documents  # noqa: E402
from travel_agent.experiments import run_experiment  # noqa: E402
from travel_agent.harness import run_once  # noqa: E402
from travel_agent.loop import agent_loop  # noqa: E402
from travel_agent.plan_tools import PLAN_NAME, PlanStore, register_plan_tools  # noqa: E402
from travel_agent.registry import InvalidRequest, ToolRegistry, validate  # noqa: E402
from travel_agent.server import create_server  # noqa: E402


def call(registry, name, args, call_id="c1"):
    raw = registry.execute({
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    })
    return json.loads(raw)


class TestSchemaAndRegistry(unittest.TestCase):
    def test_schema_rules(self):
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string", "minLength": 1}},
            "required": ["name"],
            "additionalProperties": False,
        }
        validate({"name": "A.md"}, schema)
        for bad in ({}, {"name": ""}, {"name": "A.md", "extra": 1}, {"name": 3}):
            with self.assertRaises(InvalidRequest):
                validate(bad, schema)

    def test_registry_budget_and_single_tool_limit(self):
        registry = ToolRegistry(max_tools=3)
        registry.add("ping", "测试", {"type": "object", "properties": {}}, lambda: {"ok": True}, max_calls=1)
        self.assertEqual(call(registry, "ping", {}, "c1")["ok"], True)
        self.assertEqual(call(registry, "ping", {}, "c2")["error"], "tool_limit_reached")
        self.assertEqual(call(registry, "ping", {}, "c3")["error"], "tool_limit_reached")
        with self.assertRaises(RuntimeError):
            call(registry, "ping", {}, "c4")

    def test_loop_unaffected_by_new_tool(self):
        """新增工具只需登记，agent_loop 不需要条件分支。"""
        registry = ToolRegistry()
        registry.add("echo", "回显", {
            "type": "object", "properties": {"text": {"type": "string"}},
            "required": ["text"], "additionalProperties": False,
        }, lambda text: {"ok": True, "text": text})
        messages = []
        rounds = 0

        def model(msgs):
            nonlocal rounds
            rounds += 1
            if rounds == 1:
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "echo_1", "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hello"}'},
                }]}
            return {"role": "assistant", "content": "完成", "tool_calls": []}

        answer = agent_loop(messages, model, registry.execute)
        self.assertEqual(answer, "完成")
        self.assertEqual(messages[1]["tool_call_id"], "echo_1")
        self.assertEqual(json.loads(messages[1]["content"])["text"], "hello")

    def test_call_id_associates_parallel_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "A.md").write_text("偏好：博物馆", encoding="utf-8")
            (base / "B.md").write_text("约束：17:00 返回", encoding="utf-8")
            registry = ToolRegistry()
            register_documents(registry, base)
            messages = []
            rounds = 0

            def model(msgs):
                nonlocal rounds
                rounds += 1
                if rounds == 1:
                    return {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "read_a", "type": "function",
                         "function": {"name": "read_document", "arguments": '{"name":"A.md"}'}},
                        {"id": "read_b", "type": "function",
                         "function": {"name": "read_document", "arguments": '{"name":"B.md"}'}},
                    ]}
                return {"role": "assistant", "content": "已读取", "tool_calls": []}

            agent_loop(messages, model, registry.execute)
            by_id = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
            self.assertIn("博物馆", by_id["read_a"]["text"])
            self.assertIn("17:00", by_id["read_b"]["text"])


class TestPathAndVersion(unittest.TestCase):
    def test_path_out_of_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "A.md").write_text("ok", encoding="utf-8")
            (base / ".env").write_text("SECRET=1", encoding="utf-8")
            result = read_document("../.env", base)
            self.assertEqual(result["error"], "path_out_of_scope")
            self.assertEqual(read_document("A.md", base)["text"], "ok")

    def test_version_check_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = ToolRegistry()
            store = register_plan_tools(registry, tmp)
            first = call(registry, "read_plan", {"name": PLAN_NAME}, "c1")
            self.assertEqual(first["version"], "missing")
            text = "# 行程\n17:00 前返回\n"
            saved = call(registry, "save_plan", {
                "name": PLAN_NAME, "text": text, "expected_version": "missing",
                "idempotency_key": "k1",
            }, "c2")
            self.assertTrue(saved["ok"])
            self.assertEqual(call(registry, "read_plan", {"name": PLAN_NAME}, "c3")["version"], saved["version"])
            # 同键同参重试返回首次结果
            self.assertEqual(call(registry, "save_plan", {
                "name": PLAN_NAME, "text": text, "expected_version": "missing",
                "idempotency_key": "k1",
            }, "c4")["version"], saved["version"])
            # 同键异参拒绝
            self.assertEqual(call(registry, "save_plan", {
                "name": PLAN_NAME, "text": "# 另一版", "expected_version": "missing",
                "idempotency_key": "k1",
            }, "c5")["error"], "idempotency_conflict")
            # 旧版本覆盖被拒绝
            conflict = call(registry, "save_plan", {
                "name": PLAN_NAME, "text": "# 旧方案", "expected_version": "missing",
            }, "c6")
            self.assertEqual(conflict["error"], "version_conflict")
            self.assertEqual(conflict["current_version"], saved["version"])
            self.assertEqual(store.snapshot(Path(tmp) / PLAN_NAME)["text"], text)
            # 按新版本保存成功
            updated = call(registry, "save_plan", {
                "name": PLAN_NAME, "text": "# 新方案", "expected_version": saved["version"],
            }, "c7")
            self.assertTrue(updated["ok"])
            self.assertEqual(list((Path(tmp)).glob(".*tmp*")), [])

    def test_plan_path_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = ToolRegistry()
            register_plan_tools(registry, tmp)
            self.assertEqual(call(registry, "read_plan", {"name": "../.env"}, "c1")["error"],
                             "path_out_of_scope")
            self.assertEqual(call(registry, "save_plan", {
                "name": "other.md", "text": "x", "expected_version": "missing",
            }, "c2")["error"], "path_out_of_scope")


class TestRecovery(unittest.TestCase):
    def test_fault_injection_and_recovery(self):
        for fault, written in (("drop_response_after_write", True), ("fail_before_write", False)):
            with self.subTest(fault=fault):
                with tempfile.TemporaryDirectory() as tmp:
                    store = PlanStore(tmp)
                    store.fault = fault
                    args = (PLAN_NAME, "# 行程内容", "missing")
                    with self.assertRaises(RuntimeError):
                        store.save_plan(*args)
                    store.fault = None
                    observed = store.read_plan(PLAN_NAME)
                    self.assertEqual(observed["exists"], written)

    def test_experiments_conclusions(self):
        e21 = run_experiment("2-1")
        self.assertTrue(all(e21["conclusion"].values()))
        e22 = run_experiment("2-2")
        self.assertIn("版本冲突", e22["matrix"][0]["outcome"])
        self.assertTrue(e22["idempotency"]["retry_same_key"]["ok"])
        e25 = run_experiment("2-5")
        self.assertTrue(all(e25["conclusion"].values()))


class TestLimits(unittest.TestCase):
    def test_budgets_cover_full_capability_run(self):
        from travel_agent.harness import MAX_MODEL_CALLS
        from travel_agent.registry import MAX_TOOL_CALLS
        self.assertGreaterEqual(MAX_MODEL_CALLS, 40)
        self.assertGreaterEqual(MAX_TOOL_CALLS, 64)


class TestMapMcp(unittest.TestCase):
    def test_normalize_amap_endpoint(self):
        url = normalize_http_url("https://mcp.amap.com", "demo-key")
        self.assertTrue(url.startswith("https://mcp.amap.com/mcp?"))
        self.assertIn("key=demo-key", url)
        custom = normalize_http_url("https://mcp.amap.com/mcp?key=preset", "demo-key")
        self.assertEqual(custom, "https://mcp.amap.com/mcp?key=preset")

    def test_required_map_tools_match_official_names(self):
        self.assertIn("maps_text_search", REQUIRED_MAP_TOOLS)
        self.assertIn("maps_search_detail", REQUIRED_MAP_TOOLS)
        self.assertIn("maps_geo", REQUIRED_MAP_TOOLS)
        self.assertIn("maps_direction_walking", REQUIRED_MAP_TOOLS)
        self.assertNotIn("maps_place_detail", REQUIRED_MAP_TOOLS)
        self.assertNotIn("maps_geocode", REQUIRED_MAP_TOOLS)

    def test_maps_failure_degrades_without_crashing(self):
        from unittest.mock import patch
        from travel_agent.harness import assemble, managed_connections
        with patch("plugins.maps.connect_maps", side_effect=RuntimeError("HTTP 404")):
            with managed_connections() as conns:
                registry = ToolRegistry()
                system, meta = assemble(conns, registry, ".", {}, {"maps": True})
                self.assertFalse(meta["maps"])
                self.assertIn("maps_error", meta)
                self.assertIn("不要编造步行距离", system)


class TestPluginsAndHarness(unittest.TestCase):
    def test_mcp_stdio_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "A.md").write_text("MCP 资料内容", encoding="utf-8")
            with start_document_server(tmp) as transport:
                with connect_mcp(transport) as session:
                    session.initialize()
                    tools = session.list_all_tools()
                    self.assertEqual([t["name"] for t in tools], ["read_document"])
                    ok = session.call_tool("read_document", {"name": "A.md"})
                    self.assertFalse(ok["isError"])
                    self.assertIn("MCP 资料内容", ok["structuredContent"]["text"])
                    bad = session.call_tool("read_document", {"name": "../.env"})
                    self.assertTrue(bad["isError"])

    def test_skill_and_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = ToolRegistry()
            register_skill(registry)
            register_discovery(registry)
            self.assertEqual(len(registry.definitions()), 1)
            catalog = call(registry, "discover_tools", {}, "c1")
            self.assertIn("load_skill", [t["name"] for t in catalog["tools"]])
            loaded = call(registry, "discover_tools", {"names": ["load_skill"]}, "c2")
            self.assertEqual(loaded["loaded"], ["load_skill"])
            self.assertEqual(len(registry.definitions()), 2)
            self.assertIn("travel-plan", load_skill()["name"])
            self.assertIn("read_plan", call(registry, "load_skill", {}, "c3")["content"])

    def test_harness_demo_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_once(run_dir=tmp, demo=True,
                              caps={"mcp": True, "skill": True, "discovery": False})
            self.assertTrue(result["meta"]["mcp"])
            self.assertTrue(result["meta"]["skill"])
            self.assertNotEqual(result["trace"], [])
            self.assertTrue((Path(tmp) / PLAN_NAME).is_file())
            for name in ("answer.md", "messages.json", "trace.json"):
                self.assertTrue((Path(tmp) / name).is_file())
            names = [c["name"] for r in result["trace"] for c in r["calls"]]
            self.assertIn("load_skill", names)
            self.assertIn("read_document", names)
            self.assertIn("save_plan", names)
            self.assertIn("read_plan", names)

    def test_web_api_end_to_end(self):
        server = create_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urlopen(base + "/api/status", timeout=10) as r:
                status = json.load(r)
            self.assertTrue(status["ok"])
            self.assertIn("read_plan", [t["name"] for t in status["tools"]])
            payload = json.dumps({"demo": True, "caps": {"skill": True}}).encode("utf-8")
            from urllib.request import Request
            req = Request(base + "/api/run", data=payload,
                          headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=60) as r:
                run = json.load(r)
            self.assertTrue(run["ok"])
            self.assertNotEqual(run["plan"]["version"], "missing")
            with urlopen(base + "/api/runs/" + run["run_dir"] + "/itinerary.md", timeout=10) as r:
                self.assertIn("杭州两日游", r.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
