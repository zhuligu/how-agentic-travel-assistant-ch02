"""高德官方 MCP 地图服务接入（HTTP 传输）。

只登记本次任务所需的地点搜索、详情、地理编码与步行规划工具；
未配置 AMAP_MCP_URL 时明确跳过，不编造路线距离或耗时。
"""

import os
from .mcp_bridge import connect_map_service, register_remote

# 与高德官方 MCP 服务 tools/list 实际返回的工具名保持一致
REQUIRED_MAP_TOOLS = (
    "maps_text_search",
    "maps_search_detail",
    "maps_geo",
    "maps_direction_walking",
    "maps_direction_transit_integrated",
)


class SessionGuard:
    """把已打开的会话交给 assemble 的 managed_connections 统一释放。"""

    def __init__(self, context_manager):
        self.context_manager = context_manager
        self.session = None

    def __enter__(self):
        self.session = self.context_manager.__enter__()
        return self.session

    def __exit__(self, exc_type, exc, tb):
        return self.context_manager.__exit__(exc_type, exc, tb)


def required_tools():
    custom = os.getenv("AMAP_MAP_TOOLS", "").strip()
    if custom:
        return tuple(name.strip() for name in custom.split(",") if name.strip())
    return REQUIRED_MAP_TOOLS


def connect_maps(connections, registry, config):
    """建立地图会话并登记所需工具；返回是否成功接入。"""
    if not (config.get("AMAP_MCP_URL") or "").strip():
        return False
    guard = SessionGuard(connect_map_service(config))
    session = guard.__enter__()
    connections.append(guard)
    session.initialize()
    wanted = set(required_tools())
    names = []
    for tool in session.list_all_tools():
        if tool["name"] in wanted:
            register_remote(registry, session, tool)
            names.append(tool["name"])
    return bool(names)
