"""网页搜索工具：优先 tavily-python，未安装时用标准库调用 Tavily REST API。"""

import json
from urllib.request import Request, build_opener
from .model_client import NoRedirect
from .registry import error

TAVILY_URL = "https://api.tavily.com/search"
SEARCH_TIMEOUT_S = 30
MAX_SEARCHES = 4
MAX_SEARCH_RESULTS = 3
MAX_CONTENT_CHARS = 1500

SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 200},
    },
    "required": ["query"],
    "additionalProperties": False,
}


class TavilyRestClient:
    """与 TavilyClient.search 接口兼容的标准库实现。"""

    def __init__(self, api_key):
        if not api_key:
            raise ValueError("TAVILY_API_KEY 不能为空")
        self.api_key = api_key

    def search(self, query, search_depth="basic", max_results=3, include_answer=False,
               include_raw_content=False, timeout=SEARCH_TIMEOUT_S):
        payload = {
            "api_key": self.api_key,
            "query": query,
            "search_depth": search_depth,
            "max_results": max_results,
            "include_answer": include_answer,
            "include_raw_content": include_raw_content,
        }
        request = Request(
            TAVILY_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with build_opener(NoRedirect).open(request, timeout=timeout) as response:
            return json.load(response)


def make_search_client(api_key):
    if not api_key:
        return None
    try:
        from tavily import TavilyClient  # 可选依赖
        return TavilyClient(api_key=api_key)
    except ImportError:
        return TavilyRestClient(api_key=api_key)


def search_web(client, query):
    """返回标题、链接与有限长度摘要；摘要不是网页全文。"""
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
        return error("query 必须为 1 到 200 个字符", "invalid_query")
    if client is None:
        return error(
            "尚未配置 TAVILY_API_KEY，无法执行真实网页检索；请仅依据已有资料回答并标注需核实。",
            "search_not_configured",
        )
    try:
        response = client.search(
            query=query,
            search_depth="basic",
            max_results=MAX_SEARCH_RESULTS,
            include_answer=False,
            include_raw_content=False,
            timeout=SEARCH_TIMEOUT_S,
        )
    except Exception:
        return error("搜索服务请求失败，请检查配置、网络或额度。", "search_failed")
    results = [
        {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "content": (item.get("content") or "")[:MAX_CONTENT_CHARS],
        }
        for item in response.get("results", [])[:MAX_SEARCH_RESULTS]
    ]
    return {
        "ok": True,
        "query": query,
        "scope": "标题、链接与有限长度摘要，非网页全文",
        "results": results,
    }


def register_search(registry, client, max_searches=4):
    registry.add(
        "search_web",
        "检索公开网页，返回最多 3 条标题、链接与摘要（非网页全文）。",
        SEARCH_SCHEMA,
        lambda query: search_web(client, query),
        summary="检索公开资料，返回标题、链接与有限摘要",
        max_calls=max_searches,
    )
    return registry
