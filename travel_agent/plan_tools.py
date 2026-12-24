"""行程文件的保存与回读。

核心约定（对应文章 2.2 / 2.3 节）：
- 只允许写入本次运行目录中的 itinerary.md，模型无需指定本机完整路径；
- 版本是正文内容的 SHA-256 哈希：内容相同则版本相同，文件不存在时为 missing；
- 版本比对与写入在同一把进程内锁保护下完成，先写临时文件再原子替换；
- 可选幂等键与写入在同一锁内记录，用于识别跨重试的同一逻辑操作；
- 进程内锁不提供跨进程事务保证，冲突后必须重新读取再修改。
"""

import hashlib
import json
import os
import threading
import uuid
from pathlib import Path
from .registry import error

PLAN_NAME = "itinerary.md"
IDEMPOTENCY_FILE = ".idempotency.json"

READ_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 64},
    },
    "required": ["name"],
    "additionalProperties": False,
}

SAVE_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 64},
        "text": {"type": "string", "minLength": 1, "maxLength": 20000},
        "expected_version": {"type": "string", "minLength": 1, "maxLength": 128},
        "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
    },
    "required": ["name", "text", "expected_version"],
    "additionalProperties": False,
}


class ResponseLostError(RuntimeError):
    """教学故障注入：写入已完成，但返回结果在传输中丢失。"""


class ServiceUnavailableError(RuntimeError):
    """教学故障注入：服务在真正写入之前中断。"""


def content_version(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _atomic_write(path, text):
    """先完整写入同目录临时文件，再替换目标，避免中断留下残缺内容。"""
    temporary = path.with_name(f".{path.name}.tmp.{uuid.uuid4().hex}")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


class PlanStore:
    """绑定单次运行目录的行程读写器。"""

    def __init__(self, run_dir, allowed_names=None):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.allowed_names = set(allowed_names or (PLAN_NAME,))
        self.plan_lock = threading.RLock()
        self.fault = None  # 仅用于实验台：drop_response_after_write / fail_before_write

    def allowed_path(self, name):
        """核实文件名与解析后的路径都位于允许范围内。"""
        if not isinstance(name, str) or name not in self.allowed_names:
            raise ValueError(f"只允许访问本次任务的行程文件：{', '.join(sorted(self.allowed_names))}")
        if Path(name).name != name:
            raise ValueError("行程文件名不能包含路径分隔符")
        path = (self.run_dir / name).resolve()
        if not path.is_relative_to(self.run_dir):
            raise ValueError("行程路径越界")
        return path

    def snapshot(self, path):
        """读取正文并计算内容版本。"""
        if not path.is_file():
            return {"ok": True, "name": path.name, "exists": False,
                    "version": "missing", "text": ""}
        text = path.read_text(encoding="utf-8")
        return {"ok": True, "name": path.name, "exists": True,
                "version": content_version(text), "text": text}

    def _load_idempotency(self):
        path = self.run_dir / IDEMPOTENCY_FILE
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def read_plan(self, name):
        try:
            path = self.allowed_path(name)
        except ValueError as exc:
            return error(str(exc), "path_out_of_scope")
        with self.plan_lock:
            return self.snapshot(path)

    def save_plan(self, name, text, expected_version, idempotency_key=None):
        try:
            path = self.allowed_path(name)
        except ValueError as exc:
            return error(str(exc), "path_out_of_scope")
        if not isinstance(text, str) or not text.strip():
            return error("text 必须非空", "invalid_text")
        if not isinstance(expected_version, str) or not expected_version:
            return error("expected_version 必须是读取时获得的版本字符串", "invalid_version")

        with self.plan_lock:
            # 幂等键查询与写入在同一锁内完成；仅成功写入后记录去重。
            if idempotency_key:
                records = self._load_idempotency()
                previous = records.get(idempotency_key)
                if previous is not None:
                    fingerprint = [name, text, expected_version]
                    if previous.get("request") == fingerprint:
                        return previous["result"]
                    return error("相同幂等键对应了不同的请求参数", "idempotency_conflict")

            current = self.snapshot(path)
            if current["version"] != expected_version:
                return error(
                    "行程已变化，请重新读取后修改。",
                    "version_conflict",
                    expected_version=expected_version,
                    current_version=current["version"],
                )

            if self.fault == "fail_before_write":
                raise ServiceUnavailableError("服务在写入前中断")
            _atomic_write(path, text)
            saved = self.snapshot(path)
            result = {
                "ok": True,
                "name": name,
                "version": saved["version"],
                "previous_version": expected_version,
                "chars": len(text),
                "message": "已保存行程，建议回读核对。",
            }
            # 去重记录与数据修改在同一把锁内提交，再模拟响应丢失。
            if idempotency_key:
                records = self._load_idempotency()
                records[idempotency_key] = {
                    "request": [name, text, expected_version],
                    "result": result,
                }
                _atomic_write(self.run_dir / IDEMPOTENCY_FILE,
                              json.dumps(records, ensure_ascii=False, indent=2))
            if self.fault == "drop_response_after_write":
                raise ResponseLostError("写入已完成，但响应在返回途中丢失")
            return result


def register_plan_tools(registry, run_dir):
    """把行程读取与保存登记进统一工具表，返回 PlanStore 供实验与界面使用。"""
    store = PlanStore(run_dir)
    registry.add(
        "read_plan",
        "读取本次任务的行程文件，返回正文和内容版本；文件不存在时版本为 missing。",
        READ_PLAN_SCHEMA,
        store.read_plan,
        summary="回读 itinerary.md 并获取内容版本",
    )
    registry.add(
        "save_plan",
        "保存本次任务的行程文件。必须携带 read_plan 取得的 expected_version；版本不一致会被拒绝。"
        "可选传入 idempotency_key 以识别跨重试的同一操作。",
        SAVE_PLAN_SCHEMA,
        store.save_plan,
        summary="按版本检查保存 itinerary.md，防止旧方案覆盖更新",
    )
    return store
