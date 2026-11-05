"""对外错误文案的脱敏与分类。

异常文本经常携带 Cookie、Token、带签名的 URL 或请求头。这些内容一旦进入
API 响应、后台任务结果或普通日志，就等于把凭证复制到了浏览器与磁盘上。
所有面向用户/前端的错误都必须先经过本模块，只在服务端日志保留原始堆栈。

这里的规则是**启发式**的：宁可多打码，也不要把疑似凭证原样透出。
"""
import re

# Cookie / Set-Cookie 请求头（值由 `name=value; name=value` 组成）。
# 只吃到「不再是 name=value 序列」为止：日志常把整个请求压成一行，
# 不能用 [^\r\n]+ 一口气吞掉后面的 URL 与上下文。
_HEADER_COOKIE = re.compile(r"(?i)\b(cookie|set-cookie)\s*:\s*[^\s;]+(?:;\s*[^\s;]+)*")
# 形如 `token=xxx` / `password: xxx` 的键值对（Cookie/Authorization 单独处理）
_KV_SECRET = re.compile(
    r"(?i)\b(token|access_token|refresh_token|sessdata|password|passwd|secret|"
    r"api[_-]?key|csrf|bili_jct)\b\s*[:=]\s*[^\s,;&]+"
)
# URL 查询串（平台接口常把签名/票据放在 query 里）
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]*")
# Authorization: Bearer xxx
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
# `name=<较长随机值>`：Cookie 头 / 序列化凭证里的典型形态
_LONG_COOKIE_VALUE = re.compile(r"(?:^|[\s;,])([A-Za-z0-9_\-]{2,})=([A-Za-z0-9%._~+/=-]{16,})")
# 裸的十六进制 / base64 令牌
_LONG_TOKEN = re.compile(r"\b(?:[A-Fa-f0-9]{32,}|[A-Za-z0-9+/]{40,}={0,2})\b")

_MAX_MESSAGE_LEN = 300


def redact(text: object, limit: int = _MAX_MESSAGE_LEN) -> str:
    """把一段可能含凭证的文本转为可安全展示的文案。

    Args:
        text: 任意对象，内部会转成字符串。
        limit: 最大保留长度，超出部分截断。

    Returns:
        脱敏并截断后的文本；空输入返回空串。
    """
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    cleaned = _URL_QUERY.sub(r"\1?***", raw)
    cleaned = _HEADER_COOKIE.sub(lambda m: f"{m.group(1)}: ***", cleaned)
    cleaned = _BEARER.sub("Bearer ***", cleaned)
    cleaned = _KV_SECRET.sub(lambda m: f"{m.group(1)}=***", cleaned)
    cleaned = _LONG_COOKIE_VALUE.sub(lambda m: f"{m.group(1)}=***", cleaned)
    cleaned = _LONG_TOKEN.sub("***", cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + "…"
    return cleaned


def classify_error(exc: BaseException) -> str:
    """把异常归类为稳定的错误码，供前端区分展示（不泄露内部类型细节）。

    Args:
        exc: 捕获到的异常。

    Returns:
        ``timeout`` / ``network`` / ``internal`` 之一。
    """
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
    """返回可直接返回给前端的 ``(error_code, message)``。

    Args:
        exc: 捕获到的异常。
        fallback: 异常本身没有可用文本时的兜底文案。

    Returns:
        ``(错误码, 脱敏后的文案)``。
    """
    code = classify_error(exc)
    detail = redact(exc)
    if not detail:
        return code, fallback
    return code, f"{fallback}：{detail}"
