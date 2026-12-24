"""Agent Skill 渐进式加载。

先只把名称与一句话用途加入系统消息；模型判断相关时再调用 load_skill，
完整 SKILL.md 正文作为工具结果进入下一轮输入。加载指导不会自动授予权限，
版本检查等硬性约束仍由工具函数在代码层面落实。
"""

from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent / "travel-plan"
SKILL_FILE = SKILL_DIR / "SKILL.md"

LOAD_SKILL_SCHEMA = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}


def read_skill_file(path=None):
    """解析 frontmatter 与正文，返回 name / description / content。"""
    target = Path(path) if path is not None else SKILL_FILE
    text = target.read_text(encoding="utf-8")
    name, description, body = "travel-plan", "", text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].strip().splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    if key.strip() == "name":
                        name = value.strip()
                    elif key.strip() == "description":
                        description = value.strip()
            body = parts[2].lstrip("\n")
    return {"name": name, "description": description, "content": body}


def load_skill(path=None):
    try:
        skill = read_skill_file(path)
    except (OSError, ValueError):
        return {"ok": False, "error": "skill_not_found", "message": "技能指导文件无法读取。"}
    return {"ok": True, **skill}


def register_skill(registry, path=None):
    """登记 load_skill 并返回一句简短用途，由 Harness 加入系统消息。"""
    summary = read_skill_file(path)["description"]
    registry.add(
        "load_skill",
        "按需加载旅行方案整理指导（SKILL.md）。先返回名称与用途，调用后返回完整步骤。",
        LOAD_SKILL_SCHEMA,
        lambda: load_skill(path),
        summary=summary,
    )
    return summary
