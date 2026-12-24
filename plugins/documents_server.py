#!/usr/bin/env python3
"""独立资料 MCP 服务（stdio 传输）。

优先使用 MCP Python SDK 的 FastMCP；未安装时用标准库实现 MCP 所需的
JSON-RPC 2.0 消息（initialize / tools/list / tools/call），因此零第三方依赖也能运行。
标准输出被协议消息占用，任何诊断信息只写到标准错误。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from travel_agent.documents import READ_DOCUMENT_SCHEMA, read_document as read_local  # noqa: E402
from travel_agent.registry import error  # noqa: E402

SERVER_NAME = "travel-documents"
PROTOCOL_VERSION = "2025-11-25"
TOOL_DEFINITION = {
    "name": "read_document",
    "description": "按相对路径读取允许访问的旅行资料，返回文件名与正文。",
    "inputSchema": READ_DOCUMENT_SCHEMA,
}


def _handle_call(name, arguments, base_dir):
    if name != "read_document":
        return error(f"未登记的远端工具：{name}", "unknown_tool"), True
    if not isinstance(arguments, dict) or "name" not in arguments:
        return error("请按工具说明修正名称或参数", "invalid_request"), True
    result = read_local(arguments["name"], base_dir)
    return result, not bool(result.get("ok", True))


def run_stdlib_server(base_dir):
    """按 MCP stdio 约定逐行处理 JSON-RPC 消息。"""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            continue
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        # 通知没有 id，也无需响应。
        if msg_id is None:
            continue

        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": "2.0.0"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [TOOL_DEFINITION]}
        elif method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments") or {}
            result_payload, is_error = _handle_call(tool_name, arguments, base_dir)
            text = json.dumps(result_payload, ensure_ascii=False)
            result = {
                "content": [{"type": "text", "text": text}],
                "structuredContent": result_payload,
                "isError": is_error,
            }
        else:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": result,
        }, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def run_fastmcp_server(base_dir):
    """安装 mcp SDK 时，用 FastMCP 将原有读取函数发布为服务工具。"""
    from mcp.server.fastmcp import FastMCP

    server = FastMCP(SERVER_NAME)

    @server.tool()
    def read_document(name: str) -> dict:
        """按相对路径读取允许访问的旅行资料。"""
        return read_local(name, base_dir)

    server.run(transport="stdio")


def main():
    parser = argparse.ArgumentParser(description="旅行资料 MCP 服务（stdio）")
    parser.add_argument("--docs", default=str(ROOT / "documents"), help="允许读取的资料目录")
    args = parser.parse_args()
    base_dir = Path(args.docs).resolve()

    try:
        import mcp  # noqa: F401
        run_fastmcp_server(base_dir)
    except ImportError:
        run_stdlib_server(base_dir)


if __name__ == "__main__":
    main()
