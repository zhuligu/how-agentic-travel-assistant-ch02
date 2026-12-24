"""模型接入与配置读取。

兼容 OpenAI Chat Completions 接口；仅使用标准库，若安装 python-dotenv 则优先使用。
密钥只在本模块从服务端 .env 读取，前端与运行日志均不接触真实密钥。
"""

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_ENV = ("BOOK_BASE_URL", "BOOK_API_KEY", "BOOK_MODEL")
OPTIONAL_ENV = ("TAVILY_API_KEY", "AMAP_MCP_URL", "AMAP_API_KEY")
MODEL_TIMEOUT_S = 45


class NoRedirect(HTTPRedirectHandler):
    """禁止重定向，避免把 Authorization 密钥转发到服务返回的其他地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _parse_env_file(path):
    """解析简单 KEY=VALUE 格式的 .env，不覆盖已有环境变量。"""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _find_env_file():
    for candidate in (ROOT / ".env", ROOT.parent / ".env"):
        if candidate.is_file():
            return candidate
    return None


def _load_env(env_path=None):
    if env_path is not None:
        path = Path(env_path)
        if not path.is_file():
            raise ValueError(f"指定的 .env 文件不存在：{path}")
        _parse_env_file(path)
        return
    try:
        from dotenv import load_dotenv  # 可选依赖
        env_file = _find_env_file()
        if env_file is not None:
            load_dotenv(env_file, override=False)
    except ImportError:
        env_file = _find_env_file()
        if env_file is not None:
            _parse_env_file(env_file)


def load_config(env_path=None):
    """读取模型与服务配置；缺少模型必需项时给出明确提示。"""
    _load_env(env_path)
    config = {name: os.getenv(name, "").strip() for name in REQUIRED_ENV + OPTIONAL_ENV}
    missing = [name for name in REQUIRED_ENV if not config[name]]
    if missing:
        raise ValueError("请在 .env 中填写：" + ", ".join(missing))
    return config


def config_status():
    """供前端展示配置就绪状态；只返回变量名，不返回密钥值。"""
    _load_env()
    present = [name for name in REQUIRED_ENV + OPTIONAL_ENV if os.getenv(name, "").strip()]
    missing = [name for name in REQUIRED_ENV if name not in present]
    return {
        "ready": not missing,
        "present": present,
        "missing": missing,
        "env_file": str(_find_env_file()) if _find_env_file() else None,
    }


def call_model(messages, config, tools=None, timeout=MODEL_TIMEOUT_S):
    """调用兼容 OpenAI Chat Completions 的接口，取回完整的一条 assistant 消息。"""
    payload = {
        "model": config["BOOK_MODEL"],
        "messages": messages,
        "tools": tools or [],
        "tool_choice": "auto",
        "stream": False,
    }
    url = config["BOOK_BASE_URL"].rstrip("/") + "/chat/completions"
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + config["BOOK_API_KEY"],
            "Content-Type": "application/json",
        },
    )
    try:
        with build_opener(NoRedirect).open(request, timeout=timeout) as response:
            choice = json.load(response)["choices"][0]
    except HTTPError as exc:
        raise RuntimeError(f"模型接口返回 HTTP {exc.code}，请检查服务配置与额度。") from None
    except URLError:
        raise RuntimeError("模型连接失败，请检查接口地址与网络。") from None

    # finish_reason 非 stop / tool_calls 说明输出被截断或被拒绝，不能当作正常回复。
    if choice.get("finish_reason") not in ("stop", "tool_calls"):
        raise RuntimeError("模型输出未正常结束，请检查服务返回。")
    return choice["message"]
