"""错误分类、敏感数据脱敏和安全日志。"""
import logging
import re
import traceback

_SECRET_KEYS = (
    r"token|access[_-]?token|refresh[_-]?token|old[_-]?token|refresh[_-]?pending|ac[_-]?time[_-]?value|sessdata|sessionid(?:_ss)?|"
    r"session[_-]?key|punchcard_session|(?:current[_-]?|new[_-]?)?password|passwd|secret|api[_-]?key|"
    r"csrf(?:token)?|refresh[_-]?csrf|bili_jct|authorization|cookie(?:s|[_-]?header)?|set-cookie|"
    r"captcha[_-]?key|sms[_-]?code|verify[_-]?code|device[_-]?code|validate|seccode|signature|nonce|qr[_-]?token"
)
# JSON、Python repr 和普通键值语法均可能出现在插件错误中。
_QUOTED = r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
_QUOTED_SECRET = re.compile(
    rf"""(?i)(["'](?:{_SECRET_KEYS}|value)["']\s*:\s*){_QUOTED}"""
)
_STRUCTURED_SECRET = re.compile(
    rf"""(?is)(["'](?:{_SECRET_KEYS})["']\s*:\s*)(?:\[[^\]]*\]|\{{[^}}]*\}})"""
)
_HEADER_COOKIE = re.compile(
    r"(?i)\b(cookie|set-cookie)\s*:\s*[^\s;]+(?:;\s*[^=\s;]+=[^\s;]+)*"
)
_KV_SECRET = re.compile(
    rf"""(?i)\b({_SECRET_KEYS})\b\s*[:=]\s*(?:{_QUOTED}|[^\s,;&]+)"""
)
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]*")
_REQUEST_QUERY = re.compile(r"(\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /[^\s?#]*)\?[^\s]*")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_LONG_COOKIE_VALUE = re.compile(r"(?:^|[\s;,])([A-Za-z0-9_\-]{2,})=([A-Za-z0-9%._~+/=-]{16,})")
_LONG_TOKEN = re.compile(r"\b(?:[A-Fa-f0-9]{32,}|[A-Za-z0-9_+/=-]{40,})\b")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_MAX_MESSAGE_LEN = 300


def redact(text: object, limit: int = _MAX_MESSAGE_LEN) -> str:
    """启发式脱敏平台返回的文本，并限制日志长度。"""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    cleaned = _URL_QUERY.sub(r"\1?***", raw)
    cleaned = _REQUEST_QUERY.sub(r"\1?***", cleaned)
    cleaned = _STRUCTURED_SECRET.sub(r'\1"***"', cleaned)
    cleaned = _QUOTED_SECRET.sub(r'\1"***"', cleaned)
    cleaned = _HEADER_COOKIE.sub(lambda m: f"{m.group(1)}: ***", cleaned)
    cleaned = _BEARER.sub(lambda m: f"{m.group(1)} ***", cleaned)
    cleaned = _KV_SECRET.sub(
        lambda m: f"{m.group(1)}: ***" if m.group(1).lower() in {"cookie", "set-cookie"}
        else f"{m.group(1)}=***",
        cleaned,
    )
    cleaned = _LONG_COOKIE_VALUE.sub(r"\1=***", cleaned)
    cleaned = _LONG_TOKEN.sub("***", cleaned)
    cleaned = _CONTROL.sub(" ", cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "…"
    return cleaned


_PUBLIC_ERRORS = {
    "plugin_unavailable": "该平台插件当前不可用",
    "unsupported": "该平台不支持此查询",
    "credentials_unreadable": "已保存的凭证无法解密，请检查密钥",
    "credentials_missing": "请先配置账号登录凭证",
    "account_changed": "账号或配置已变更，请重新查询",
    "account_config_invalid": "账号配置格式异常，请先修复配置",
    "profile_response_invalid": "平台未返回有效的账号资料或关注列表",
    "platform_login_invalid": "平台登录凭证无效或已过期，请重新登录",
    "platform_query_failed": "平台查询失败，请检查平台访问状态后重试",
}


class KnownPublicError(RuntimeError):
    """仅使用核心定义的固定提示，不对外透传第三方错误内容。"""

    def __init__(self, code: str):
        self.code = code if code in _PUBLIC_ERRORS else "internal"
        self.message = _PUBLIC_ERRORS.get(self.code, "内部错误")
        super().__init__(self.message)


def classify_error(exc: BaseException) -> str:
    """以稳定错误码分类。"""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (ConnectionError, OSError)):
        return "network"
    name = type(exc).__name__.lower()
    if "timeout" in name:
        return "timeout"
    if any(word in name for word in ("connect", "network", "httpx", "socket")):
        return "network"
    return "internal"


def public_error(exc: BaseException, fallback: str = "执行失败") -> tuple[str, str]:
    """原始异常无法保证不含裸凭证，只公开分类而非异常内容。"""
    if isinstance(exc, KnownPublicError):
        return exc.code, f"{fallback}：{exc.message}"
    code = classify_error(exc)
    messages = {"timeout": "请求超时", "network": "网络请求异常", "internal": "内部错误"}
    return code, f"{fallback}：{messages[code]}"


class SafeLogFilter(logging.Filter):
    """保留异常类型和位置，不在日志泄露异常对象和堆栈中的源码行。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = redact(record.getMessage(), 4000)
        except Exception:
            message = "日志格式化失败"
        if record.exc_info:
            exc_type, _, tb = record.exc_info
            frames = traceback.extract_tb(tb, limit=8)
            locations = " <- ".join(
                f"{frame.filename.rsplit('/', 1)[-1]}:{frame.lineno}:{frame.name}"
                for frame in frames
            )
            message = f"{message} [{getattr(exc_type, '__name__', 'Exception')}: {locations}]"
        record.msg = message
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        return True


class SafeAccessLogFilter(logging.Filter):
    """保留 Uvicorn 访问日志的结构化参数，避免其格式化器解析失败。"""

    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn AccessFormatter 独立解析五元组 args；仅修改其中请求路径。
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            safe_path = str(path).partition("?")[0] + ("?***" if "?" in str(path) else "")
            record.args = (redact(client), method, redact(safe_path, 512), version, status)
        return True


def install_log_filters() -> None:
    """应用日志和 Uvicorn 异常日志统一脱敏。"""
    for name in ("", "uvicorn", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, SafeLogFilter) for f in handler.filters):
                handler.addFilter(SafeLogFilter())
    for handler in logging.getLogger("uvicorn.access").handlers:
        if not any(isinstance(f, SafeAccessLogFilter) for f in handler.filters):
            handler.addFilter(SafeAccessLogFilter())
