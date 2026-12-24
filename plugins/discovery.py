"""工具按需发现：登记表之上的一层 visible 过滤。

最初只开放 discover_tools；不传 names 返回名称与用途目录，传入名称列表
则把它们加入 visible 并返回完整参数定义。发现本身不执行操作，
执行时仍由 ToolRegistry.execute 核查工具是否已加载。
"""

DISCOVER_SCHEMA = {
    "type": "object",
    "properties": {
        "names": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
        },
    },
    "required": [],
    "additionalProperties": False,
}


def register_discovery(registry):
    """为登记表启用按需发现，初始可见集合只包含发现入口。"""
    def discover_tools(names=None):
        if not names:
            return {
                "ok": True,
                "stage": "catalog",
                "tools": registry.catalog(),
                "message": "先返回工具目录；一次性传入本任务所需的全部工具名以加载完整定义，已加载的工具无需重复查询。",
            }
        unknown = [name for name in names if name not in registry.tools]
        if unknown:
            return {
                "ok": False,
                "error": "unknown_tool",
                "message": "目录中没有这些工具：" + ", ".join(unknown),
            }
        current = set(registry.visible or ())
        current.update(names)
        registry.set_visible(current)
        definitions = [
            {"name": name, "description": registry.tools[name]["description"],
             "parameters": registry.tools[name]["parameters"]}
            for name in names
        ]
        return {"ok": True, "stage": "loaded", "loaded": names, "definitions": definitions}

    registry.add(
        "discover_tools",
        "列出可用工具的名称与用途，或按名称加载指定工具的完整参数定义。",
        DISCOVER_SCHEMA,
        discover_tools,
        summary="发现工具目录 / 按需加载工具定义",
    )
    registry.set_visible({"discover_tools"})
    return registry
