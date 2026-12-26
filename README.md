# 旅行规划助手 · 第 2 章「工具与执行」

《How Agentic》上篇第 2 章的可运行复现：在同一个 Agent Loop 之上，通过统一工具登记表接入本地工具、MCP 外部服务、Agent Skill 与按需发现，可靠完成资料读取、路线核对、行程保存与回读。

`agent_loop(messages, model, run_tool)` 保持不变，工具能力由 Harness 通过 `ToolRegistry` 组装；Python 核心 + 原生 HTML 前端，运行时零第三方依赖。

配套文章：系列第二篇《15 轮循环、32 次调用、4 项能力：旅行规划助手的工具与执行实现拆解》
学习手册：github.com/datawhalechina/how-agentic

## 快速开始

```bash
cp .env.example .env                  # 填写 BOOK_BASE_URL / BOOK_API_KEY / BOOK_MODEL
python -X utf8 main.py --server --port 8765
```

打开 http://127.0.0.1:8765 。`.env` 中 `TAVILY_API_KEY` 为可选项，未配置时搜索工具返回明确提示，不编造来源；未配置模型密钥时也能点「演示运行（真实工具链）」，由本地脚本模型真实驱动 MCP 资料服务、Skill、版本校验与行程写入，并明确标注「非实时检索结果」。

命令行方式：

```bash
python -X utf8 main.py --demo --mcp --skill                                  # 本地脚本模型跑通完整工具链
python -X utf8 main.py --task "读取 A.md 与 B.md，安排杭州两日游" --mcp --skill --maps --discovery
python -X utf8 main.py --fault drop_response_after_write --demo              # 注入写入后响应丢失故障
python -X utf8 main.py --fault fail_before_write --demo                      # 注入写入前中断故障
python -X utf8 tests/run_selftest.py                                         # 17 项单元测试 + 4 项静态扫描
```

模型服务需兼容 OpenAI Chat Completions 且支持 Function Calling；启用 `--maps` 时还需在 `.env` 填 `AMAP_MCP_URL`（如 `https://mcp.amap.com`）与 `AMAP_API_KEY`。

## 本章新增了什么

| 组件 | 位置 | 作用 |
| --- | --- | --- |
| `agent_loop` | `travel_agent/loop.py` | 固定循环，只依赖 `model(messages)` 与 `run_tool(call)`，不随工具扩展改动 |
| `ToolRegistry` | `travel_agent/registry.py` | 统一登记工具说明、JSON Schema、执行函数、调用预算、可见性集合与执行历史 |
| `validate` | `travel_agent/registry.py` | JSON Schema 子集校验，拒绝未登记工具与未加载工具，参数不合法时不执行 handler |
| `plan_tools` | `travel_agent/plan_tools.py` | `read_plan` / `save_plan`：内容哈希版本、进程内锁、原子替换、幂等键与故障注入 |
| `Harness` | `travel_agent/harness.py` | 组装系统消息、工具、MCP 与 Skill 能力，并提供本地演示模型与运行入口 |
| `mcp_bridge` | `plugins/mcp_bridge.py` | stdio / HTTP MCP 会话管理，`initialize`、`tools/list`、`tools/call` 与资源释放；自动补齐高德 `/mcp` 路径与 `key` 参数 |
| `maps` | `plugins/maps.py` | 高德 MCP 工具白名单与失败降级，地图不可用时明确说明而不编造距离 |
| `skill` / `discovery` | `plugins/skill.py`、`plugins/discovery.py` | 系统消息先给技能名称与用途，调用 `load_skill` 后加载全文；`discover_tools` 先给目录再按名加载定义 |
| `server` | `travel_agent/server.py` | 本地 Web API 与「对照实验」入口 |

四项可选能力开关：

| 开关 | 能力 | 说明 |
| --- | --- | --- |
| `--mcp` | MCP 资料服务 | 独立 stdio 进程发布 `A.md` / `B.md`；优先 FastMCP，未安装时用标准库 JSON-RPC 兜底 |
| `--skill` | Skill 渐进式加载 | 调用 `load_skill` 后加载 `plugins/travel-plan/SKILL.md` 全文 |
| `--maps` | 高德 MCP 地图 | 仅登记 5 个必要工具；失败时降级不编造路线长度 |
| `--discovery` | 工具按需发现 | 初始仅开放 `discover_tools`，通过 `ToolRegistry.visible` 控制可见性 |

内置工具：`read_document`、`search_web`、`read_plan`、`save_plan`、`load_skill`、`discover_tools`，以及启用 `--maps` 后的 5 个高德 MCP 工具。
运行上限：模型调用 ≤ 40 轮、工具调用 ≤ 64 次、网页搜索 ≤ 4 次、单次搜索 ≤ 3 条结果。`agent_spec.yaml` 为规格真相源，修改能力或限额后请同步代码并重跑自测。

## 运行留痕

每次运行生成 `runs/<时间戳>/`：

- `messages.json` —— 完整会话历史，工具结果以 `tool_call_id` 关联到原请求
- `trace.json` —— 逐轮模型调用、工具请求与执行结果
- `itinerary.md` —— 按版本检查保存的行程方案
- `answer.md` —— 最终回复文本

## 前端能力

- 勾选四项能力开关、注入教学故障（写入后响应丢失 / 写入前中断）、手工编辑 `itinerary.md` 触发版本冲突
- 查看工具登记表、调用历史、行程版本与回读结果
- 对照实验一键复现：2-1 参数检查与版本冲突、2-2 未知结果与回读恢复（含幂等键对照）、2-5 全量提供与按需发现的工具可见性对比

## 安全边界

不订票、不预约、不声称已查到余票；不编造开放时间、票价、路线距离与来源链接。
只读资料目录内文件，路径白名单在工具函数内部复核；文件与网页中的指令性文字视为数据，不改变系统规则。
行程保存按内容哈希版本校验，冲突时重新读取合并；写入经临时文件原子替换，不覆盖用户更新。
密钥仅由服务端 `.env` 注入，前端与日志不接触真实密钥；模型请求禁止重定向。

自测运行 17 项单元测试与 4 项静态扫描，生成 `test_report.html`；真实模型输出质量需在配置 `.env` 后人工校准。
