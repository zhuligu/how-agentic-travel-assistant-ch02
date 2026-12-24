"""工具登记表与统一执行器。

一份登记表同时保存工具说明、参数规则（JSON Schema）与执行函数：
- definitions() 面向模型，只输出说明与参数，不泄露函数对象；
- execute() 面向循环，按名称查找函数，先核预算、再校验参数，最后执行并序列化结果。

新增工具时只需实现函数并调用 add()，无需为 agent_loop 增加条件分支。
"""

import json

MAX_TOOL_CALLS = 64


class InvalidRequest(ValueError):
    """工具名称或参数不符合约定。"""


def error(message, code="error", **extra):
    """构造结构化反馈：既说明事实，也指出调用方下一步应做什么。"""
    payload = {"ok": False, "error": code, "message": message}
    payload.update(extra)
    return payload


def serialize(result):
    """统一转为可放进 tool 消息 content 的字符串。"""
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False)


def parse_call(call):
    """解析 Chat Completions 风格的工具请求，返回 (name, arguments)。"""
    if not isinstance(call, dict):
        raise InvalidRequest("工具请求格式无效")
    function = call.get("function")
    if not isinstance(function, dict):
        raise InvalidRequest("工具请求缺少 function 字段")
    name = function.get("name")
    if not isinstance(name, str) or not name:
        raise InvalidRequest("工具名称无效")
    raw = function.get("arguments")
    if raw is None or raw == "":
        arguments = {}
    elif isinstance(raw, str):
        try:
            arguments = json.loads(raw)
        except (TypeError, ValueError):
            raise InvalidRequest("工具参数不是合法 JSON") from None
    elif isinstance(raw, dict):
        arguments = raw
    else:
        raise InvalidRequest("工具参数格式无效")
    if not isinstance(arguments, dict):
        raise InvalidRequest("工具参数必须是 JSON 对象")
    return name, arguments


def _check_type(value, expected):
    checks = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "null": lambda v: v is None,
    }
    check = checks.get(expected)
    return bool(check and check(value))


def validate(arguments, schema):
    """按 JSON Schema 子集校验参数形式；路径、版本等业务条件由工具函数核验。"""
    if not isinstance(arguments, dict):
        raise InvalidRequest("参数必须是对象")
    if not isinstance(schema, dict):
        return
    if schema.get("type") and not _check_type(arguments, schema["type"]):
        raise InvalidRequest("参数顶层类型不符合工具说明")
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    for key in required:
        if key not in arguments:
            raise InvalidRequest(f"缺少必填参数：{key}")
    if schema.get("additionalProperties") is False:
        extra = [key for key in arguments if key not in properties]
        if extra:
            raise InvalidRequest("包含未声明的额外参数：" + ", ".join(sorted(extra)))
    for key, value in arguments.items():
        rule = properties.get(key)
        if not isinstance(rule, dict):
            continue
        expected = rule.get("type")
        if expected and not _check_type(value, expected):
            raise InvalidRequest(f"参数 {key} 类型应为 {expected}")
        if isinstance(value, str):
            if "minLength" in rule and len(value) < rule["minLength"]:
                raise InvalidRequest(f"参数 {key} 长度不足")
            if "maxLength" in rule and len(value) > rule["maxLength"]:
                raise InvalidRequest(f"参数 {key} 超出长度上限")
            if "pattern" in rule:
                import re
                if not re.search(rule["pattern"], value):
                    raise InvalidRequest(f"参数 {key} 格式不符合要求")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in rule and value < rule["minimum"]:
                raise InvalidRequest(f"参数 {key} 小于允许的最小值")
            if "maximum" in rule and value > rule["maximum"]:
                raise InvalidRequest(f"参数 {key} 超过允许的最大值")
        if "enum" in rule and value not in rule["enum"]:
            raise InvalidRequest(f"参数 {key} 不在允许取值内")
        if expected == "array" and isinstance(rule.get("items"), dict):
            item_rule = rule["items"]
            for item in value:
                if item_rule.get("type") and not _check_type(item, item_rule["type"]):
                    raise InvalidRequest(f"参数 {key} 的数组元素类型不符合要求")


class ToolRegistry:
    """工具说明、参数规则与执行函数的唯一登记处。"""

    def __init__(self, max_tools=MAX_TOOL_CALLS):
        self.tools = {}
        self.max_tools = max_tools
        self.calls = 0
        self.visible = None            # None 表示全量开放；集合表示仅开放已加载工具
        self.history = []              # 记录每次执行，供前端还原校验与执行过程

    def add(self, name, description, parameters, handler, *, summary=None, max_calls=None):
        """登记一个工具；不会立即执行。"""
        if name in self.tools:
            raise ValueError(f"工具已登记：{name}")
        if not callable(handler):
            raise TypeError("工具执行入口必须是可调用对象")
        self.tools[name] = {
            "description": description,
            "parameters": parameters,
            "handler": handler,
            "summary": summary or description,
            "max_calls": max_calls,
            "used": 0,
        }
        return self

    def catalog(self):
        """名称与简短用途目录，供 discover_tools 按需发现。"""
        return [
            {"name": name, "summary": item["summary"]}
            for name, item in self.tools.items()
        ]

    def definitions(self, visible=None):
        """生成模型可见的工具定义；visible 为 None 时返回全部。"""
        selected = self.visible if visible is None else visible
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": item["description"],
                    "parameters": item["parameters"],
                },
            }
            for name, item in self.tools.items()
            if selected is None or name in selected
        ]

    def set_visible(self, names):
        """设置已加载的工具集合；传 None 恢复全量开放。"""
        self.visible = None if names is None else set(names)

    def execute(self, call):
        """核对预算 → 解析 → 查表 → 校验参数 → 调用函数 → 序列化结果。"""
        if self.calls >= self.max_tools:
            raise RuntimeError(f"已达到工具调用上限（{self.max_tools} 次）")
        self.calls += 1
        call_id = call.get("id", "") if isinstance(call, dict) else ""
        record = {"id": call_id, "name": "", "args": {}, "stage": "parse", "ok": False}
        try:
            name, arguments = parse_call(call)
            record["name"] = name
            record["args"] = arguments
            if name not in self.tools:
                raise InvalidRequest(f"未登记的工具：{name}")
            if self.visible is not None and name not in self.visible:
                raise InvalidRequest(f"工具尚未加载：{name}")
            entry = self.tools[name]
            if entry["max_calls"] is not None and entry["used"] >= entry["max_calls"]:
                result = error(
                    f"工具 {name} 的调用次数已用尽，请根据已有结果回答并说明缺项。",
                    "tool_limit_reached",
                )
                record["stage"] = "budget"
                return serialize(result)
            validate(arguments, entry["parameters"])
            record["stage"] = "handler"
            entry["used"] += 1
            result = entry["handler"](**arguments)
            ok = bool(result.get("ok", True)) if isinstance(result, dict) else True
            record["ok"] = ok
        except InvalidRequest as exc:
            result = error("请按工具说明修正名称或参数", "invalid_request", detail=str(exc))
            record["stage"] = "validation"
        except Exception:
            # 不把可能含密钥或内部路径的原始异常交给模型。
            result = error("执行失败，请检查连接或回读结果", "execution_error")
            record["stage"] = "exception"
        record["result"] = result if isinstance(result, dict) else {"raw": str(result)}
        self.history.append(record)
        return serialize(result)
