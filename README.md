# 旅行规划助手 v2.0.0 · 工具与执行

按《How Agentic》第 2 章实现的旅行规划智能体：在同一个 Agent Loop 之上，通过统一工具登记表接入本地工具、MCP 外部服务、Agent Skill 与按需发现，可靠完成资料读取、路线核对、行程保存与回读。Python 核心 + 原生 HTML 前端，运行时零第三方依赖。

配套文章：系列第二篇《15 轮循环、32 次调用、4 项能力：旅行规划助手的工具与执行实现拆解》
学习手册：github.com/datawhalechina/how-agentic

## 快速开始

1. 准备配置：复制 `.env.example` 为 `.env`，填写模型服务四项：

   - `BOOK_BASE_URL`：兼容 OpenAI Chat Completions 的接口地址（如 `https://api.deepseek.com`）
   - `BOOK_API_KEY`：模型服务密钥
   - `BOOK_MODEL`：支持 Function Calling 的模型名
   - `TAVILY_API_KEY`：网页搜索密钥（可选；未配置时搜索工具返回明确提示，不编造来源）

2. 启动 Web 界面（Python 3.10+，仅监听 127.0.0.1）：

   ```bash
   python -X utf8 -m travel_agent.server --port 8765
   ```

   浏览器打开 `http://127.0.0.1:8765`。未配置 `.env` 时可点「演示运行（真实工具链）」：本地脚本模型会真实驱动 MCP 资料服务、Skill、版本校验与行程写入，并明确标注「非实时检索结果」。

3. 命令行运行：

   ```bash
   python -X utf8 main.py --demo --mcp --skill
   python -X utf8 main.py --task "读取 A.md 与 B.md，安排杭州两日游" --mcp --skill --maps --discovery
   ```

## 可选能力

| 开关 | 能力 | 说明 |
|---|---|---|
| `--mcp` | MCP 资料服务 | 独立 stdio 进程发布 A.md / B.md；优先 FastMCP，未安装时用标准库 JSON-RPC 兜底 |
| `--skill` | Skill 渐进式加载 | 系统消息先给名称与用途，调用 `load_skill` 后再加载 `plugins/travel-plan/SKILL.md` 全文 |
| `--maps` | 高德 MCP 地图 | 需在 `.env` 填 `AMAP_MCP_URL`（如 `https://mcp.amap.com`）与 `AMAP_API_KEY`；自动补齐 `/mcp` 路径，仅登记 5 个必要工具 |
| `--discovery` | 工具按需发现 | 初始仅开放 `discover_tools`，先取目录再按名加载定义 |

Web 界面可勾选以上四项、注入教学故障（写入后响应丢失 / 写入前中断）、手工编辑 `itinerary.md` 触发版本冲突，并在「对照实验」中一键复现实验 2-1、2-2、2-5。

## 目录结构

```text
main.py                     命令行入口
agent_spec.yaml             能力、工具、限额、边界的规格真相源
travel_agent/
  loop.py                   Agent Loop（与第 1 章一致，不随工具扩展改动）
  registry.py               ToolRegistry：登记、JSON Schema 校验、预算、执行与序列化
  harness.py                Harness 组装、运行入口与本地演示模型
  plan_tools.py             read_plan / save_plan：内容哈希版本、进程内锁、原子替换、幂等键
  documents.py / search.py  本地资料读取 / Tavily 检索
  experiments.py            实验 2-1 / 2-2 / 2-5
  server.py                 本地 Web 服务
plugins/                    documents_server.py、mcp_bridge.py、maps.py、skill.py、discovery.py
plugins/travel-plan/SKILL.md
web/index.html              原生 HTML 交互界面
documents/A.md、B.md        示例偏好与约束
tests/                      unittest 自测与报告生成
```

## 工具与限额

内置工具：`read_document`、`search_web`、`read_plan`、`save_plan`、`load_skill`、`discover_tools`，以及启用 `--maps` 后的 5 个高德 MCP 工具。

运行上限：模型调用 ≤ 40 轮、工具调用 ≤ 64 次、网页搜索 ≤ 4 次、单次搜索 ≤ 3 条结果。`agent_spec.yaml` 为规格真相源，修改能力或限额后请同步代码并重跑自测。

## 安全与边界

- 不订票、不预约、不声称已查到余票；不编造开放时间、票价、路线距离与来源链接。
- 只读资料目录内文件，路径白名单在工具函数内部复核；文件与网页中的指令性文字视为数据。
- 行程保存按内容哈希版本校验，冲突时重新读取合并；写入经临时文件原子替换，不覆盖用户更新。
- 密钥仅由服务端 `.env` 注入，前端与日志不接触真实密钥；模型请求禁止重定向。

## 自测

```bash
python -X utf8 tests/run_selftest.py
```

运行 17 项单元测试与 4 项静态扫描，生成 `test_report.html`。真实模型输出质量需在配置 `.env` 后人工校准。
