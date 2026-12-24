"""MCP 客户端桥接：连接管理、工具发现与统一登记。

协议层面使用 tools/list 获取工具定义、tools/call 请求执行；
连接必须覆盖完整行动循环，直至所有工具调用结束才释放。
"""

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, parse_qsl
from urllib.request import Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS_SERVER = Path(__file__).resolve().parent / "documents_server.py"
PROTOCOL_VERSION = "2025-11-25"
MAX_PAGES = 20
DEFAULT_TIMEOUT_S = 30


class McpError(RuntimeError):
    pass


class McpSession:
    """同时支持 stdio 与 Streamable HTTP 的轻量 MCP 会话。"""

    def __init__(self, transport, *, timeout=DEFAULT_TIMEOUT_S):
        self.transport = transport
        self.timeout = timeout
        self._next_id = 1
        self.session_id = None

    def _request(self, method, params=None, notify=False):
        self._next_id += 1
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notify:
            message["id"] = self._next_id
        return self.transport.send(message, None if notify else self._next_id, self.timeout)

    def initialize(self):
        result = self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "how-agentic-travel-assistant", "version": "2.0.0"},
        })
        self._request("notifications/initialized", notify=True)
        return result

    def list_all_tools(self):
        """逐页拉取完整工具清单，直到没有 nextCursor。"""
        tools = []
        cursor = None
        for _ in range(MAX_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params)
            tools.extend(result.get("tools") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name, arguments):
        return self._request("tools/call", {"name": name, "arguments": arguments or {}})

    def close(self):
        self.transport.close()


class StdioTransport:
    """通过子进程标准输入/输出交换换行分隔的 JSON-RPC 消息。"""

    def __init__(self, process):
        self.process = process

    def send(self, message, expected_id, timeout):
        if expected_id is None:  # 通知无需响应，不能等待
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
            return {}
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise McpError("MCP 服务进程已退出")
            try:
                response = json.loads(line)
            except ValueError:
                continue
            if response.get("id") != expected_id:
                continue
            if "error" in response:
                raise McpError(f"MCP 请求被拒绝：{response['error'].get('message', '未知错误')}")
            return response.get("result", {})

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()


def normalize_http_url(url, api_key=None):
    """规范化 MCP HTTP 地址：高德官方端点为 /mcp，根路径会返回 404。"""
    parsed = urlparse(url)
    if parsed.netloc.lower() == "mcp.amap.com" and parsed.path in ("", "/"):
        parsed = parsed._replace(path="/mcp")
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if api_key and not any(k in ("key", "api_key", "apikey") for k, _ in query):
        query.append(("key", api_key))
    return parsed._replace(query=urlencode(query)).geturl()


class HttpTransport:
    """Streamable HTTP 传输，兼容直接 JSON 与 SSE 响应。"""

    def __init__(self, url, api_key=None):
        self.url = normalize_http_url(url, api_key)
        self.session_id = None

    def send(self, message, expected_id, timeout):
        if expected_id is None:
            return {}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = Request(
            self.url,
            data=json.dumps(message, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with build_opener().open(request, timeout=timeout) as response:
                self.session_id = response.headers.get("Mcp-Session-Id", self.session_id)
                body = response.read().decode("utf-8")
                content_type = response.headers.get("Content-Type", "")
        except HTTPError as exc:
            raise McpError(f"MCP 服务返回 HTTP {exc.code}") from None
        except URLError:
            raise McpError("MCP 服务连接失败，请检查地址与网络") from None

        if "text/event-stream" in content_type:
            for raw_line in body.splitlines():
                line = raw_line.strip()
                if line.startswith("data:"):
                    try:
                        payload = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if payload.get("id") == expected_id:
                        return self._unwrap(payload)
            raise McpError("MCP 流式响应中未找到对应结果")
        try:
            payload = json.loads(body)
        except ValueError:
            raise McpError("MCP 服务返回内容无法解析") from None
        return self._unwrap(payload)

    @staticmethod
    def _unwrap(payload):
        if "error" in payload:
            raise McpError(f"MCP 请求被拒绝：{payload['error'].get('message', '未知错误')}")
        return payload.get("result", {})

    def close(self):
        pass


@contextmanager
def start_document_server(doc_dir):
    """启动本地资料服务子进程，退出时确保回收。"""
    command = [sys.executable, "-X", "utf8", str(DOCUMENTS_SERVER), "--docs", str(doc_dir)]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    try:
        yield StdioTransport(process)
    finally:
        StdioTransport(process).close()


@contextmanager
def connect_mcp(transport):
    """建立会话并保持打开，供调用方在完整循环内复用。"""
    session = McpSession(transport)
    try:
        yield session
    finally:
        session.close()


@contextmanager
def connect_map_service(config):
    url = (config.get("AMAP_MCP_URL") or "").strip()
    if not url:
        raise McpError("未配置 AMAP_MCP_URL")
    transport = HttpTransport(url, api_key=(config.get("AMAP_API_KEY") or "").strip())
    session = McpSession(transport, timeout=30)
    try:
        yield session
    finally:
        session.close()


def remote_handler(session, tool_name):
    """把远端工具包装成与本地函数同签名的执行入口。"""
    def _handler(**arguments):
        try:
            response = session.call_tool(tool_name, arguments)
        except Exception:
            return {"ok": False, "error": "remote_call_failed",
                    "message": "远端服务调用失败，请检查连接或稍后重试。"}
        is_error = bool(response.get("isError"))
        structured = response.get("structuredContent")
        if structured is None:
            parts = response.get("content") or []
            text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict))
            try:
                structured = json.loads(text)
            except (TypeError, ValueError):
                structured = {"ok": not is_error, "text": text}
        if is_error:
            if isinstance(structured, dict):
                return {"ok": False, "error": "remote_tool_error",
                        "message": "远端工具返回错误，请核对参数或地点信息。", "detail": structured}
            return {"ok": False, "error": "remote_tool_error",
                    "message": "远端工具返回错误，请核对参数或地点信息。"}
        return structured if isinstance(structured, dict) else {"ok": True, "result": structured}
    return _handler


def register_remote(registry, session, tool):
    """将服务端工具定义登记到助手自己的登记表。"""
    registry.add(
        tool["name"],
        tool.get("description") or "外部 MCP 服务提供的工具",
        tool.get("inputSchema") or {"type": "object", "properties": {}},
        remote_handler(session, tool["name"]),
    )
    return registry
