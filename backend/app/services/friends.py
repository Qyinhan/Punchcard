"""通用好友同步输出边界：保留旧昵称列表，新列表使用不随昵称变化的标识。"""
import re
import unicodedata
from urllib.parse import urlsplit

MAX_FRIENDS = 1000
MAX_TARGETS = 200
_MAX_ID_LENGTH = 128
_MAX_NAME_LENGTH = 128
_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z"
)
_AVATAR_PATH = re.compile(r"/[A-Za-z0-9/_.@!,~:-]+\Z")


def valid_friend_id(value: object) -> bool:
    """标识必须是稳定的不透明文本；不做大小写、Unicode 或数值转换。"""
    return (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_ID_LENGTH
        and all(c.isprintable() and not c.isspace() for c in value)
    )


def _valid_text(value: object) -> bool:
    # 保留 Emoji/Symbol 的必要组合字符；禁止控制符、代理码及双向覆盖字符。
    return (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_NAME_LENGTH
        and any(c.isprintable() and not c.isspace() for c in value)
        and all(
            unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"}
            and c not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
            for c in value
        )
    )


def safe_friend_avatar(value: object) -> str | None:
    """只输出安全 HTTPS URL，不接触原图，不回显查询、片段和认证信息。

    浏览器还须按 CSP/客户端可信图床名单限制实际图片来源。
    """
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 1024
        or any(not c.isprintable() or c.isspace() or c == "\\" for c in value)
    ):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (
            url.scheme != "https" or not _HOST.fullmatch(host)
            or host.endswith((".localhost", ".local", ".internal", ".test", ".invalid"))
            or url.username is not None or url.password is not None
            or url.port not in (None, 443)
            or url.netloc.lower() not in (host, f"{host}:443")
            or not _AVATAR_PATH.fullmatch(url.path)
            or ".." in url.path.split("/")
        ):
            return None
    except ValueError:
        return None
    return f"https://{host}{url.path}"


def normalize_friends(raw: object, *, require_ids: bool = False) -> list[str] | list[dict[str, str]]:
    """校验完整结果并去重；不悄悄把非法或超限结果作为成功的空名单保存。"""
    if not isinstance(raw, list) or len(raw) > MAX_FRIENDS:
        raise ValueError("好友列表格式或数量无效")
    if not raw:
        return []
    if all(isinstance(item, str) for item in raw):
        if require_ids or not all(_valid_text(item) for item in raw):
            raise ValueError("好友列表缺少有效标识或名称")
        # 旧插件目标以原字符串匹配，不对昵称作额外转换。
        return list(dict.fromkeys(raw))
    if not all(isinstance(item, dict) for item in raw):
        raise ValueError("好友列表条目格式不一致")
    friends: dict[str, dict[str, str]] = {}
    for row in raw:
        friend_id, name = row.get("id"), row.get("name")
        if not valid_friend_id(friend_id) or not _valid_text(name):
            raise ValueError("好友条目缺少有效标识或名称")
        friend = {"id": friend_id, "name": name}
        avatar = safe_friend_avatar(row.get("avatar"))
        if avatar:
            friend["avatar"] = avatar
        handle = row.get("handle")
        if _valid_text(handle):
            friend["handle"] = handle
        # 具有相同昵称的不同 id 一定保留；重复 id 只保留一个展示条目。
        friends.setdefault(friend_id, friend)
    return list(friends.values())


def normalize_id_targets(targets: object, friends: object) -> list[str]:
    """显式保存 ID 目标时必须来自当前已同步名单；允许显式清空。"""
    if (
        not isinstance(targets, list)
        or len(targets) > MAX_TARGETS
        or not all(valid_friend_id(item) for item in targets)
    ):
        raise ValueError("目标好友格式或数量无效")
    if not targets:
        return []
    try:
        rows = normalize_friends(friends, require_ids=True)
    except ValueError:
        raise ValueError("请先重新同步好友列表") from None
    selectable = {row["id"] for row in rows}
    if any(target not in selectable for target in targets):
        raise ValueError("部分目标不在当前同步的好友列表，请重新选择")
    return list(dict.fromkeys(targets))


def friend_display_names(friends: object) -> dict[str, str]:
    """执行结果仅在日志展示层把精确 id 映射成昵称；不改变发送目标。"""
    try:
        rows = normalize_friends(friends, require_ids=True)
    except ValueError:
        return {}
    counts: dict[str, int] = {}
    for row in rows:
        name = row["name"]
        counts[name] = counts.get(name, 0) + 1
    out = {}
    for row in rows:
        name, friend_id = row["name"], row["id"]
        if counts[name] > 1:
            # 同名时优先保留完整稳定 ID，而不是截断后显示两个相同目标。
            suffix = f"（{friend_id}）"
            name = name[:max(0, _MAX_NAME_LENGTH - len(suffix))] + suffix
            if len(name) > _MAX_NAME_LENGTH:
                name = friend_id
        out[friend_id] = name
    return out
