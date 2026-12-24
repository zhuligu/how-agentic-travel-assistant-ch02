"""行动循环（Agent Loop）。

与《How Agentic》第 1 章保持一致：循环只依赖 model(messages) 与 run_tool(call)
两个接入函数，不关心具体模型服务、工具种类或执行位置。新增能力只需在
ToolRegistry 中登记，无需修改本文件。
"""

MAX_MODEL_CALLS = 40


def agent_loop(messages, model, run_tool, max_calls=MAX_MODEL_CALLS):
    """反复推进任务：取得模型回复 → 逐个执行工具请求 → 按调用标识写回结果。"""
    for _ in range(max_calls):
        reply = model(messages)
        # 模型回复必须完整收齐后再解析工具调用；流式输出需等参数全部到达。
        messages.append(reply)
        calls = reply.get("tool_calls") or []
        if not calls:
            return reply.get("content") or ""
        # 逐个执行：同一条回复中的多个请求未必无依赖，保存与回读存在先后顺序。
        for call in calls:
            result = run_tool(call)
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],  # 沿用原请求标识，保证结果准确关联
                "content": result,
            })
    raise RuntimeError(f"已达到模型调用上限（{max_calls} 轮）")
