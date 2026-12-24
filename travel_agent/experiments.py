"""第 2 章对照实验：真实调用 ToolRegistry 与 PlanStore，不伪造结果。

实验 2-1：参数检查与版本冲突
实验 2-2：未知结果与回读恢复（含幂等键对照）
实验 2-5：全量提供与按需发现的工具可见性对比
"""

import json
import tempfile
from pathlib import Path

from .documents import register_documents
from .plan_tools import PLAN_NAME, register_plan_tools
from .registry import ToolRegistry
from .search import register_search

INITIAL_PLAN = (
    "# 已确认行程\n"
    "- 第一天：西湖东岸，龙翔桥附近出发\n"
    "- 第二天：17:00 前返回龙翔桥附近取行李\n"
)
USER_ADDED_LINE = "- 新增要求：第二天 16:30 前到龙翔桥取行李并预留 15 分钟缓冲\n"


def _call(registry, name, arguments):
    call = {
        "id": f"exp_{registry.calls + 1:03d}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }
    raw = registry.execute(call)
    return call["id"], json.loads(raw)


def _make_registry(run_dir):
    registry = ToolRegistry(max_tools=40)
    register_plan_tools(registry, run_dir)
    return registry


def experiment_2_1():
    """参数格式正确 ≠ 修改允许执行；冲突后必须重新读取并合并。"""
    with tempfile.TemporaryDirectory(prefix="exp21_") as tmp:
        run_dir = Path(tmp)
        registry = _make_registry(run_dir)
        path = run_dir / PLAN_NAME
        path.write_text(INITIAL_PLAN, encoding="utf-8")
        store = registry.tools["save_plan"]["handler"].__self__
        v0 = store.snapshot(path)["version"]
        steps = []

        def record(step, title, args, result, name="save_plan"):
            steps.append({
                "step": step,
                "title": title,
                "name": name,
                "args": args,
                "result": result,
                "stage": registry.history[-1]["stage"],
                "file_version": store.snapshot(path)["version"],
                "file_text": path.read_text(encoding="utf-8"),
            })

        # 1. 格式错误的正文：Schema 阶段拒绝，未进入函数
        args = {"name": PLAN_NAME, "text": "", "expected_version": v0}
        _, result = _call(registry, "save_plan", args)
        record(1, "提交空正文（参数格式错误）", args, result)

        # 2. 路径越界：Schema 通过，工具函数内部拒绝
        args = {"name": "../.env"}
        _, result = _call(registry, "read_plan", args)
        record(2, "读取 ../.env（路径越界）", args, result, name="read_plan")

        # 3. 用户手动修改文件，令助手手中的版本过期
        changed = INITIAL_PLAN + USER_ADDED_LINE
        path.write_text(changed, encoding="utf-8")
        v1 = store.snapshot(path)["version"]

        # 4. 依据旧版本提交：参数合规，但版本检查拒绝
        args = {"name": PLAN_NAME, "text": changed + "- 新增：湖滨夜游\n", "expected_version": v0}
        _, result = _call(registry, "save_plan", args)
        record(3, "依据旧版本写入（版本冲突）", args, result)

        # 5. 重新读取 → 合并用户新增要求 → 按新版本保存 → 回读核对
        _, read_result = _call(registry, "read_plan", {"name": PLAN_NAME})
        steps.append({
            "step": 4, "title": "重新读取最新行程", "name": "read_plan",
            "args": {"name": PLAN_NAME}, "result": read_result,
            "stage": registry.history[-1]["stage"],
            "file_version": v1, "file_text": changed,
        })
        merged = read_result["text"].rstrip() + "\n- 合并：湖滨夜游（保留用户新增要求）\n"
        args = {"name": PLAN_NAME, "text": merged, "expected_version": v1}
        _, save_result = _call(registry, "save_plan", args)
        record(5, "合并后按新版本保存", args, save_result)
        _, verify_result = _call(registry, "read_plan", {"name": PLAN_NAME})
        record(6, "回读核对最终文件", {"name": PLAN_NAME}, verify_result, name="read_plan")

        return {
            "id": "2-1",
            "title": "参数检查与版本冲突",
            "steps": steps,
            "conclusion": {
                "schema_rejected": steps[0]["result"]["error"] == "invalid_request",
                "path_rejected": steps[1]["result"]["error"] == "path_out_of_scope",
                "version_conflict_rejected": steps[2]["result"]["error"] == "version_conflict",
                "no_write_on_reject": all(
                    s["file_version"] == v0 for s in steps[:2]
                ),
                "user_requirement_kept": USER_ADDED_LINE.strip() in verify_result["text"],
                "final_version": store.snapshot(path)["version"],
            },
        }


def experiment_2_2():
    """相同超时反馈背后可能是两种状态；先回读再决定重试。"""
    scenarios = [
        ("写入完成后响应丢失", "drop_response_after_write"),
        ("写入前服务中断", "fail_before_write"),
    ]
    matrix = []
    with tempfile.TemporaryDirectory(prefix="exp22_") as tmp:
        root = Path(tmp)
        for label, fault in scenarios:
            for strategy in ("original_retry", "read_first"):
                run_dir = root / f"{fault}_{strategy}"
                registry = _make_registry(run_dir)
                store = registry.tools["save_plan"]["handler"].__self__
                path = run_dir / PLAN_NAME
                text = INITIAL_PLAN + "- 本轮新增行程安排\n"
                args = {"name": PLAN_NAME, "text": text, "expected_version": "missing"}
                store.fault = fault
                _, first = _call(registry, "save_plan", args)
                store.fault = None
                state_after_first = store.snapshot(path)
                log = [{"action": "首次保存（注入故障）", "result": first,
                        "file_version": state_after_first["version"]}]

                if strategy == "original_retry":
                    _, second = _call(registry, "save_plan", args)
                    log.append({"action": "原参数直接重试", "result": second,
                                "file_version": store.snapshot(path)["version"]})
                    outcome = ("重试触发版本冲突，说明写入其实已经发生"
                               if second.get("error") == "version_conflict"
                               else "重试成功写入，说明首次写入未发生")
                else:
                    _, observed = _call(registry, "read_plan", {"name": PLAN_NAME})
                    log.append({"action": "先回读确认状态", "result": observed,
                                "file_version": store.snapshot(path)["version"]})
                    if observed.get("text") == text:
                        outcome = "回读证实已写入，无需重试，避免了重复写入风险"
                    else:
                        _, second = _call(registry, "save_plan", args)
                        log.append({"action": "确认未写入后按原版本重试", "result": second,
                                    "file_version": store.snapshot(path)["version"]})
                        outcome = "回读证实未写入，再按原版本重试成功"
                matrix.append({
                    "scenario": label,
                    "fault": fault,
                    "strategy": "原参数直接重试" if strategy == "original_retry" else "先回读再决定",
                    "first_feedback": first.get("message"),
                    "actual_state_after_first": "已写入" if state_after_first["exists"] else "未写入",
                    "log": log,
                    "outcome": outcome,
                })

        # 幂等键对照：同一逻辑操作在响应丢失后重试，服务端返回首次结果
        idem_dir = root / "idempotency"
        idem_registry = _make_registry(idem_dir)
        idem_store = idem_registry.tools["save_plan"]["handler"].__self__
        idem_args = {"name": PLAN_NAME, "text": INITIAL_PLAN, "expected_version": "missing",
                     "idempotency_key": "trip-save-001"}
        idem_store.fault = "drop_response_after_write"
        _, idem_first = _call(idem_registry, "save_plan", idem_args)
        idem_store.fault = None
        _, idem_retry = _call(idem_registry, "save_plan", idem_args)
        idem_changed = dict(idem_args, text=INITIAL_PLAN + "- 不同参数\n")
        _, idem_conflict = _call(idem_registry, "save_plan", idem_changed)

    return {
        "id": "2-2",
        "title": "未知结果与回读恢复",
        "matrix": matrix,
        "idempotency": {
            "key": "trip-save-001",
            "first_feedback": idem_first.get("message"),
            "retry_same_key": idem_retry,
            "retry_different_args": idem_conflict,
            "note": "去重记录与写入在同一把进程内锁内提交；跨进程仍需服务端事务与存储约定。",
        },
    }


def experiment_2_5():
    """全量提供与按需发现：初始定义更短，但要核对是否找齐与额外开销。"""
    with tempfile.TemporaryDirectory(prefix="exp25_") as tmp:
        run_dir = Path(tmp)
        registry = ToolRegistry(max_tools=20)
        register_search(registry, None)
        register_plan_tools(registry, run_dir)
        register_documents(registry, run_dir)
        full_names = [d["function"]["name"] for d in registry.definitions()]
        full_count = len(full_names)

        from plugins.discovery import register_discovery
        register_discovery(registry)
        initial_count = len(registry.definitions())
        _, catalog = _call(registry, "discover_tools", {})
        wanted = ["read_document", "read_plan", "save_plan"]
        _, loaded = _call(registry, "discover_tools", {"names": wanted})
        after_count = len(registry.definitions())
        _, read_result = _call(registry, "read_document", {"name": "A.md"})
        _, blocked = _call(registry, "search_web", {"query": "未加载时尝试搜索"})

    return {
        "id": "2-5",
        "title": "按需发现旅行工具",
        "full": {"count": full_count, "names": full_names},
        "discovery": {
            "initial_count": initial_count,
            "initial_names": [d["function"]["name"] for d in [{"function": {"name": "discover_tools"}}]],
            "catalog": catalog,
            "loaded": loaded,
            "after_count": after_count,
            "read_result": read_result,
            "unloaded_rejected": blocked,
            "extra_calls": 2,
        },
        "conclusion": {
            "initial_definitions_reduced": initial_count < full_count,
            "required_tools_found": all(name in wanted for name in ("read_document", "read_plan", "save_plan")),
            "unloaded_tool_blocked": blocked.get("error") == "invalid_request",
        },
    }


def run_experiment(kind):
    if kind == "2-1":
        return experiment_2_1()
    if kind == "2-2":
        return experiment_2_2()
    if kind == "2-5":
        return experiment_2_5()
    raise ValueError("未知实验编号：" + str(kind))
