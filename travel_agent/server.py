#!/usr/bin/env python3
"""旅行规划助手本地 Web 服务（仅 Python 标准库）。

启动：python -X utf8 -m travel_agent.server --port 8765
访问：http://127.0.0.1:8765
"""

import argparse
import errno
import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .experiments import run_experiment
from .harness import ROOT, TASK, config_report, run_once
from .loop import MAX_MODEL_CALLS
from .plan_tools import PLAN_NAME, content_version
from .registry import MAX_TOOL_CALLS, ToolRegistry
from .search import MAX_SEARCHES, register_search

WEB_DIR = ROOT / "web"
DOCS_DIR = ROOT / "documents"
RUNS_DIR = ROOT / "runs"
SKILL_FILE = ROOT / "plugins" / "travel-plan" / "SKILL.md"
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
RUN_FILES = {"answer.md", "messages.json", "trace.json", "itinerary.md"}


def _default_tools():
    registry = ToolRegistry()
    register_search(registry, None)
    return [
        {"name": name, "summary": item["summary"]}
        for name, item in registry.tools.items()
    ] + [
        {"name": "read_plan", "summary": "回读 itinerary.md 并获取内容版本"},
        {"name": "save_plan", "summary": "按版本检查保存 itinerary.md，防止旧方案覆盖更新"},
        {"name": "load_skill", "summary": "按需加载 travel-plan/SKILL.md 操作指导"},
        {"name": "discover_tools", "summary": "发现工具目录 / 按需加载工具定义"},
    ]


def _read_plan(run_dir):
    path = Path(run_dir) / PLAN_NAME
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    return {"text": text, "version": content_version(text) if text else "missing",
            "exists": bool(text)}


def _latest_run():
    runs = _list_runs()
    return RUNS_DIR / runs[0] if runs else None


class Handler(BaseHTTPRequestHandler):
    server_version = "TravelPlanner/2.0"

    def log_message(self, fmt, *args):
        print("[web]", self.address_string(), fmt % args)

    def _json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, content_type):
        if not path.is_file():
            self._json({"ok": False, "error": "文件不存在"}, HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 2 * 1024 * 1024:
            raise ValueError("请求体为空或超过 2MB 限制")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path in ("/", "/index.html"):
                self._file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            elif path == "/api/status":
                latest = _latest_run()
                self._json({
                    "ok": True,
                    "config": config_report(),
                    "default_task": TASK,
                    "documents": {
                        name: (DOCS_DIR / name).read_text(encoding="utf-8")
                        if (DOCS_DIR / name).is_file() else ""
                        for name in ("A.md", "B.md")
                    },
                    "plan": _read_plan(latest) if latest else {"text": "", "version": "missing", "exists": False},
                    "runs": _list_runs(),
                    "tools": _default_tools(),
                    "limits": {"max_model_calls": MAX_MODEL_CALLS,
                               "max_tool_calls": MAX_TOOL_CALLS,
                               "max_searches": MAX_SEARCHES},
                })
            elif path == "/api/plan":
                run_id = parsed.query.split("run=", 1)[1] if "run=" in parsed.query else ""
                if run_id:
                    if not SAFE_NAME.match(run_id):
                        raise ValueError("非法运行目录")
                    plan = _read_plan(RUNS_DIR / run_id)
                else:
                    latest = _latest_run()
                    plan = _read_plan(latest) if latest else {"text": "", "version": "missing", "exists": False}
                self._json({"ok": True, "plan": plan})
            elif path == "/api/skill":
                self._json({"ok": True, "content": SKILL_FILE.read_text(encoding="utf-8")
                            if SKILL_FILE.is_file() else ""})
            elif path == "/api/runs":
                self._json({"ok": True, "runs": _list_runs()})
            elif path.startswith("/api/runs/"):
                parts = path[len("/api/runs/"):].split("/")
                if len(parts) != 2 or not SAFE_NAME.match(parts[0]) or parts[1] not in RUN_FILES:
                    self._json({"ok": False, "error": "非法路径"}, HTTPStatus.BAD_REQUEST)
                    return
                target = (RUNS_DIR / parts[0] / parts[1]).resolve()
                if not target.is_relative_to(RUNS_DIR.resolve()):
                    self._json({"ok": False, "error": "越界访问被拒绝"}, HTTPStatus.FORBIDDEN)
                    return
                ctype = ("text/markdown; charset=utf-8" if parts[1].endswith(".md")
                         else "application/json; charset=utf-8")
                self._file(target, ctype)
            else:
                self._json({"ok": False, "error": "接口不存在"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._json({"ok": False, "error": f"服务异常：{type(exc).__name__}"},
                       HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            data = self._read_json_body()
            if path == "/api/run":
                task = str(data.get("task") or TASK).strip()
                if not 1 <= len(task) <= 2000:
                    raise ValueError("任务描述必须为 1~2000 个字符")
                docs = {}
                for key in ("A.md", "B.md"):
                    value = data.get(key)
                    if value is not None:
                        if not isinstance(value, str) or len(value) > 8000:
                            raise ValueError(f"{key} 必须是 8000 字符以内的文本")
                        docs[key] = value
                caps = data.get("caps") or {}
                if not isinstance(caps, dict):
                    raise ValueError("caps 必须是对象")
                caps = {key: bool(caps.get(key, False))
                        for key in ("mcp", "skill", "maps", "discovery")}
                fault = data.get("fault") or None
                if fault not in (None, "drop_response_after_write", "fail_before_write"):
                    raise ValueError("故障注入类型无效")
                demo = bool(data.get("demo", False))
                status = config_report()
                if not demo and not status["ready"]:
                    self._json({
                        "ok": False,
                        "error": "尚未配置真实模型，请在 .env 中填写：" + ", ".join(status["missing"]),
                        "missing": status["missing"],
                        "demo_available": True,
                    }, HTTPStatus.PRECONDITION_FAILED)
                    return
                result = run_once(task=task, docs=docs, caps=caps, fault=fault, demo=demo)
                self._json({
                    "ok": True,
                    "answer": result["answer"],
                    "trace": result["trace"],
                    "sources": result["sources"],
                    "counts": result["counts"],
                    "meta": result["meta"],
                    "caps": result["caps"],
                    "run_dir": Path(result["run_dir"]).name,
                    "plan": _read_plan(result["run_dir"]),
                    "demo": result["demo"],
                    "error": result["error"],
                    "runs": _list_runs(),
                })
            elif path == "/api/docs":
                for key in ("A.md", "B.md"):
                    value = data.get(key)
                    if value is not None:
                        if not isinstance(value, str) or len(value) > 8000:
                            raise ValueError(f"{key} 必须是 8000 字符以内的文本")
                        (DOCS_DIR / key).write_text(value, encoding="utf-8")
                self._json({"ok": True, "message": "已保存到 documents/ 目录"})
            elif path == "/api/plan":
                run_id = str(data.get("run") or "")
                text = data.get("text")
                if not isinstance(text, str) or len(text) > 20000:
                    raise ValueError("行程正文必须是 20000 字符以内的文本")
                if run_id:
                    if not SAFE_NAME.match(run_id):
                        raise ValueError("非法运行目录")
                    base = RUNS_DIR / run_id
                else:
                    base = _latest_run()
                if base is None or not base.is_dir():
                    self._json({"ok": False, "error": "尚无运行目录，请先运行一次"}, HTTPStatus.NOT_FOUND)
                    return
                target = (base / PLAN_NAME).resolve()
                if not target.is_relative_to(RUNS_DIR.resolve()):
                    self._json({"ok": False, "error": "越界访问被拒绝"}, HTTPStatus.FORBIDDEN)
                    return
                target.write_text(text, encoding="utf-8")
                self._json({"ok": True, "plan": _read_plan(base),
                            "message": "已更新行程文件，新版本已生成；此刻用旧版本保存将触发版本冲突"})
            elif path == "/api/experiment":
                kind = str(data.get("kind") or "")
                self._json({"ok": True, "experiment": run_experiment(kind)})
            else:
                self._json({"ok": False, "error": "接口不存在"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except RuntimeError as exc:
            self._json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_GATEWAY)
        except Exception as exc:
            self._json({"ok": False, "error": f"服务异常：{type(exc).__name__}"},
                       HTTPStatus.INTERNAL_SERVER_ERROR)


def _list_runs():
    if not RUNS_DIR.is_dir():
        return []
    items = sorted(
        (p.name for p in RUNS_DIR.iterdir() if p.is_dir() and SAFE_NAME.match(p.name)),
        reverse=True,
    )
    return items[:20]


def create_server(host="127.0.0.1", port=8765):
    try:
        return ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise SystemExit(
                f"端口 {host}:{port} 已被占用：直接访问 http://{host}:{port}，"
                f"或改用 --port {port + 1} 启动。"
            ) from exc
        raise


def main():
    parser = argparse.ArgumentParser(description="旅行规划助手 Web 界面")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = create_server(args.host, args.port)
    print(f"旅行规划助手已启动：http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
