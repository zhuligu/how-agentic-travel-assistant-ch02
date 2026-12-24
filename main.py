#!/usr/bin/env python3
"""旅行规划助手（第 2 章：工具与执行）命令行入口。

示例：
    python -X utf8 main.py                         # 真实模型运行（需 .env）
    python -X utf8 main.py --demo --mcp --skill     # 本地脚本模型跑通完整工具链
    python -X utf8 main.py --server --port 8765     # 启动 HTML 交互界面
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from travel_agent.harness import TASK, config_report, run_once  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="旅行规划助手 v2.0.0（工具与执行）")
    parser.add_argument("--task", default=TASK, help="用户任务描述")
    parser.add_argument("--docs", default=None, help="资料目录，默认项目 documents/")
    parser.add_argument("--mcp", action="store_true", help="通过 MCP stdio 服务读取资料")
    parser.add_argument("--skill", action="store_true", help="启用 Skill 按需加载")
    parser.add_argument("--maps", action="store_true", help="接入高德 MCP 地图服务（需配置）")
    parser.add_argument("--discovery", action="store_true", help="启用工具按需发现")
    parser.add_argument("--demo", action="store_true", help="使用本地演示模型跑通真实工具链")
    parser.add_argument("--fault", choices=["drop_response_after_write", "fail_before_write"],
                        default=None, help="向行程保存注入教学故障")
    parser.add_argument("--server", action="store_true", help="启动本地 Web 界面")
    parser.add_argument("--port", type=int, default=8765, help="Web 服务端口，默认 8765")
    args = parser.parse_args()

    if args.server:
        from travel_agent.server import create_server
        server = create_server(port=args.port)
        print(f"旅行规划助手已启动：http://127.0.0.1:{args.port}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止")
        finally:
            server.server_close()
        return

    caps = {"mcp": args.mcp, "skill": args.skill, "maps": args.maps, "discovery": args.discovery}
    status = config_report()
    if not args.demo and not status["ready"]:
        print("尚未配置真实模型，请在 .env 中填写：" + ", ".join(status["missing"]))
        print("可先执行：python -X utf8 main.py --demo --mcp --skill 体验完整工具链")
        return

    docs = None
    if args.docs:
        directory = Path(args.docs)
        docs = {name: (directory / name).read_text(encoding="utf-8")
                for name in ("A.md", "B.md") if (directory / name).is_file()}

    try:
        result = run_once(task=args.task, docs=docs, caps=caps, fault=args.fault, demo=args.demo)
    except Exception as exc:
        print(f"运行失败：{type(exc).__name__}: {exc}")
        return

    print(f"输出目录：{result['run_dir']}")
    print(f"模型调用：{result['counts']['model_calls']} 轮，工具调用：{result['counts']['tools']} 次")
    print("\n--- 最终回复 ---\n" + result["answer"])
    print("\n--- 工具轨迹 ---")
    for round_item in result["trace"]:
        for call in round_item["calls"]:
            res = call.get("result") or {}
            print(f"  [{call['id']}] {call['name']} -> {call.get('stage')} / "
                  f"{'ok' if call.get('ok') else 'fail'} / {res.get('error', '')}")
    print("\n请打开输出目录中的 itinerary.md 与 messages.json 核对实际文件与调用记录。")


if __name__ == "__main__":
    main()
