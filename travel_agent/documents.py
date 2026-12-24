"""本地资料读取工具：路径白名单在工具函数内部复核。"""

from pathlib import Path
from .registry import error

READ_DOCUMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 120},
    },
    "required": ["name"],
    "additionalProperties": False,
}


def read_document(name, base_dir):
    """只读取资料目录内的 UTF-8 文本；../.env 这类越界路径必须被拒绝。"""
    if not isinstance(name, str) or not name.strip():
        return error("name 必须是非空字符串", "invalid_path")
    base = Path(base_dir).resolve()
    relative = Path(name)
    if relative.is_absolute() or relative.drive:
        return error("只允许读取资料目录内的相对路径", "path_out_of_scope")
    path = (base / relative).resolve()
    if not path.is_relative_to(base):
        return error("只允许读取资料目录内的文件", "path_out_of_scope")
    if not path.is_file():
        return error(f"资料文件不存在：{name}", "file_not_found")
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return error("资料文件无法按 UTF-8 读取", "read_failed")
    return {"ok": True, "name": name, "text": text, "chars": len(text)}


def register_documents(registry, base_dir):
    """将资料读取入口登记到统一工具表。"""
    registry.add(
        "read_document",
        "按相对路径读取允许访问的旅行资料，返回文件名与正文。",
        READ_DOCUMENT_SCHEMA,
        lambda name: read_document(name, base_dir),
        summary="读取资料目录内的 A.md / B.md 等旅行资料",
    )
    return registry
