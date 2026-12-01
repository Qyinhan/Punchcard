"""抖音私聊协议：UID 绑定当前会话，发送原生续火花表情并回查消息。

协议参考 xianyulolo8/douyin-spark（MIT，附许可及表情模板）、
yunsur/douyin-mcp 的 PC IM 读接口及 Rockedw/douyin-web-api-sdk 的发送回执定义。
这些是非官方接口，可能变更。登录仍由原扫码流程完成。
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from app.plugins.base import CheckinResult

from .browser import CHROME_UA, validate_cookie_list

logger = logging.getLogger(__name__)
_IM = "https://imapi.douyin.com"
_WEB = "https://www.douyin.com"
_UID = re.compile(r"[1-9][0-9]{0,19}\Z")
_CONV = re.compile(r"0:1:([1-9][0-9]{0,19}):([1-9][0-9]{0,19})\Z")
_MAX_RESPONSE = 8 * 1024 * 1024
_TASK_SECONDS = 300
_MAX_TARGETS = 200
_STICKER_PATH = Path(__file__).with_name("spark_sticker.json")
_BASE_QUERY = {
    "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
    "pc_client_type": "1", "update_version_code": "170400",
    "version_code": "170400", "version_name": "17.4.0",
}


class ProtocolError(RuntimeError):
    """尚未发起消息操作，或者服务器明确拒绝请求。"""


class OutcomeUnknown(RuntimeError):
    """发送请求可能已经执行，不能自动重试。"""


def valid_uid(value: object) -> bool:
    return isinstance(value, str) and bool(_UID.fullmatch(value))


def _display_text(value: object) -> str:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    return "".join(
        c for c in str(value)[:128]
        if unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"}
        and c not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    ).strip()


def _varint(n: int) -> bytes:
    if type(n) is not int or not 0 <= n < 2**64:
        raise ProtocolError("协议整数无效")
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    return bytes(out + bytes([n]))


def _v(field: int, n: int) -> bytes:
    return _varint(field << 3) + _varint(n)


def _b(field: int, data: bytes | str) -> bytes:
    raw = data.encode() if isinstance(data, str) else data
    return _varint((field << 3) | 2) + _varint(len(raw)) + raw


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(buf):
            break
        byte = buf[pos]
        pos += 1
        value |= (byte & 127) << shift
        if not byte & 128:
            if value < 2**64:
                return value, pos
            break
    raise ProtocolError("协议数据不完整")


def _fields(buf: bytes) -> dict[int, list[int | bytes]]:
    if not isinstance(buf, bytes) or len(buf) > _MAX_RESPONSE:
        raise ProtocolError("协议数据格式无效")
    out: dict[int, list[int | bytes]] = {}
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field, wire = tag >> 3, tag & 7
        if not 0 < field < 2**29:
            raise ProtocolError("协议字段无效")
        if wire == 0:
            value, pos = _read_varint(buf, pos)
        elif wire in (1, 2, 5):
            length = 8 if wire == 1 else 4
            if wire == 2:
                length, pos = _read_varint(buf, pos)
            if length > len(buf) - pos:
                raise ProtocolError("协议数据不完整")
            value = buf[pos:pos + length]
            pos += length
        else:
            raise ProtocolError("不支持的协议字段")
        out.setdefault(field, []).append(value)
    return out


def _one(fields: dict, key: int, default=None):
    entries = fields.get(key, [])
    if len(entries) > 1:
        raise ProtocolError("重复的协议字段")
    return entries[0] if entries else default


def _string(fields: dict, key: int) -> str:
    raw = _one(fields, key, b"")
    if not isinstance(raw, bytes):
        raise ProtocolError("协议字符串无效")
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise ProtocolError("协议字符串无效") from exc


def _int(fields: dict, key: int, default: int = 0) -> int:
    raw = _one(fields, key, default)
    if type(raw) is not int:
        raise ProtocolError("协议整数无效")
    return raw


def _nested(fields: dict, key: int) -> dict:
    raw = _one(fields, key)
    if not isinstance(raw, bytes):
        raise ProtocolError("缺少协议响应字段")
    return _fields(raw)


def _kv(field: int, key: str, value: str) -> bytes:
    return _b(field, _b(1, key) + _b(2, value))


def _envelope(cmd: int, seq: int, body: bytes) -> bytes:
    # Cookie 鉴权的 PC web 请求信封；从零构造，避免带入抓包者的帐号或设备数据。
    headers = {
        "session_aid": "6383", "session_did": "0", "app_name": "douyin_pc",
        "priority_region": "cn", "user_agent": CHROME_UA, "cookie_enabled": "true",
        "browser_language": "zh-CN", "browser_platform": "Win32",
        "browser_name": "Mozilla", "browser_version": CHROME_UA.removeprefix("Mozilla/"),
        "browser_online": "true", "screen_width": "1400", "screen_height": "900",
        "referer": _WEB + "/", "timezone_name": "Asia/Shanghai", "deviceId": "0",
        "is-retry": "0",
    }
    return (
        _v(1, cmd) + _v(2, seq) + _b(3, "0.1.6") + _b(4, "") + _v(5, 3)
        + _v(6, 0) + _b(7, "fef1a80:p/lzg/store") + _b(8, _b(cmd, body))
        + _b(9, "0") + _b(11, "douyin_pc") + _b(14, "360000")
        + b"".join(_kv(15, k, v) for k, v in headers.items())
        + _v(18, 1) + _b(21, "douyin_web") + _b(22, "web_sdk")
    )


def _client(cookies: list[dict]) -> httpx.Client:
    jar = httpx.Cookies()
    for row in validate_cookie_list(cookies):
        if row.get("expires", -1) >= 0 and row["expires"] <= time.time():
            continue
        domain = row.get("domain") or urlsplit(row["url"]).hostname
        # Cookie 域/路径继承原始值，而非复制到其他站点。
        jar.set(row["name"], row["value"], domain=domain, path=row.get("path", "/"))
    if not any(c.name == "sessionid" and c.value for c in jar.jar):
        raise ProtocolError("Cookie 缺少 sessionid，请重新扫码登录")
    return httpx.Client(
        cookies=jar, headers={"User-Agent": CHROME_UA, "Origin": _WEB, "Referer": _WEB + "/"},
        follow_redirects=False, timeout=12.0, trust_env=False,
    )


@dataclass(frozen=True)
class Conversation:
    uid: str
    id: str
    short_id: int
    ticket: str


class IM:
    def __init__(self, client: httpx.Client):
        self.client = client
        self.deadline = time.monotonic() + _TASK_SECONDS
        self.seq = 11000

    def timeout(self) -> float:
        remain = self.deadline - time.monotonic()
        if remain <= 0:
            raise ProtocolError("任务已达到执行时限")
        return min(12.0, remain)

    def pause(self, seconds: float) -> None:
        if self.deadline - time.monotonic() < seconds:
            raise ProtocolError("任务已达到执行时限")
        time.sleep(seconds)

    def _request(self, method: str, url: str, **kwargs) -> bytes:
        # 流式限制响应大小，且没有自动重试；发送超时会被调用方标为未知。
        with self.client.stream(method, url, timeout=self.timeout(), **kwargs) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                self.timeout()
                if len(data) + len(chunk) > _MAX_RESPONSE:
                    raise ProtocolError("平台响应超出大小限制")
                data.extend(chunk)
            return bytes(data)

    def profile(self, uid: str | None = None) -> dict:
        mode = "self" if uid is None else "other"
        query = dict(_BASE_QUERY)
        if uid is not None:
            query.update(user_id=uid, publish_video_strategy_type="2", source="channel_pc_web")
        raw = self._request("GET", f"{_WEB}/aweme/v1/web/user/profile/{mode}/", params=query,
                            headers={"Accept": "application/json"})
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("status_code") != 0:
                raise ValueError
            user = data["user"]
            if not isinstance(user, dict):
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise ProtocolError("无法读取抖音账号资料，请检查登录状态") from exc
        actual = str(user.get("uid") or "")
        if not valid_uid(actual) or (uid is not None and actual != uid):
            raise ProtocolError("抖音账号身份无法确认")
        return user

    def call(self, path: str, cmd: int, body: bytes) -> dict:
        self.seq += 1
        payload = _envelope(cmd, self.seq, body)
        raw = self._request("POST", _IM + path, content=payload,
                            headers={"Accept": "application/x-protobuf", "Content-Type": "application/x-protobuf"})
        env = _fields(raw)
        if _int(env, 1) != cmd or _int(env, 2) != self.seq:
            raise ProtocolError("平台响应与请求不一致")
        if _int(env, 3) != 0 or _string(env, 4) != "OK":
            raise ProtocolError("平台拒绝私信接口请求")
        return _nested(_nested(env, 6), cmd)

    def conversations(self, me: str) -> dict[str, Conversation]:
        data = self.call("/v1/message/get_message_by_init", 2043, b"")
        result = {}
        ambiguous = set()
        for blob in data.get(1, []):
            core = _nested(_fields(blob), 1)
            if _int(core, 3) != 1:
                continue
            cid = _string(core, 1)
            match = _CONV.fullmatch(cid)
            if not match or me not in match.groups() or match[1] == match[2]:
                continue
            uid = match[2] if match[1] == me else match[1]
            short_id = _int(core, 2)
            ticket = _string(core, 4)
            if not 0 < short_id < 2**63 or not ticket or len(ticket) > 8192:
                continue
            conv = Conversation(uid, cid, short_id, ticket)
            if uid in result and result[uid] != conv:
                ambiguous.add(uid)
            result[uid] = conv
        return {uid: conv for uid, conv in result.items() if uid not in ambiguous}

    def history(self, conv: Conversation) -> dict:
        body = (_b(1, conv.id) + _v(2, 1) + _v(3, conv.short_id)
                + _v(4, 1) + _v(5, 0) + _v(6, 30))
        return self.call("/v1/message/get_by_conversation", 301, body)

    def send(self, conv: Conversation, me: str, sticker: str) -> int:
        # 只发一次，回执确认阶段仅重复读接口。
        client_id = str(uuid.uuid4()).upper()
        now = str(int(time.time() * 1000))
        ext = {
            "s:client_message_id": client_id, "s:stime": now, "s:mentioned_users": "",
            "a:light_interaction": '{"name":"续火花","role":1}',
            "a:enter_method": "click_message", "a:im_client_send_msg_time": now,
        }
        body = (_b(1, conv.id) + _v(2, 1) + _v(3, conv.short_id) + _b(4, sticker)
                + b"".join(_kv(5, k, v) for k, v in ext.items())
                + _v(6, 5) + _b(7, conv.ticket) + _b(8, client_id))
        self.timeout()
        try:
            ack = self.call("/v1/message/send", 100, body)
            server_id = _int(ack, 1)
            # Positive server ID alone is insufficient: validate per-message status and client ID.
            if _int(ack, 3) != 0 or not 0 < server_id < 2**63 or _string(ack, 4).lower() != client_id.lower():
                raise OutcomeUnknown("发送回执未确认")
            for attempt in range(3):
                if attempt:
                    self.pause(0.8)
                try:
                    history = self.history(conv)
                except (ProtocolError, httpx.HTTPError):
                    continue
                for blob in history.get(1, []):
                    msg = _fields(blob)
                    if (
                        _int(msg, 3) == server_id and _string(msg, 1) == conv.id
                        and _int(msg, 2) == 1 and _int(msg, 5) == conv.short_id
                        and str(_int(msg, 7)) == me and _int(msg, 6) == 5
                    ):
                        content = json.loads(_string(msg, 8))
                        if (
                            isinstance(content, dict) and content.get("aweType") == 507
                            and content.get("display_name") == "续火花"
                            and content.get("emoji_type") == "lite_emoji"
                        ):
                            return server_id
            raise OutcomeUnknown("平台历史记录未确认该表情")
        except Exception as exc:
            raise OutcomeUnknown("发送已发起，未确认消息记录；不会重复发送") from exc


def _sticker() -> str:
    data = json.loads(_STICKER_PATH.read_text(encoding="utf-8"))
    if data.get("display_name") != "续火花" or data.get("aweType") != 507 or data.get("emoji_type") != "lite_emoji":
        raise ProtocolError("续火花表情模板无效")
    # 模板资源来自抖音 CDN，签名会到期。到期必须更新模板，不能悄悄改发普通文字。
    url = urlsplit(data["url"]["url_list"][0])
    expiry = parse_qs(url.query).get("x-expires", ["0"])[0]
    if (url.scheme != "https" or not url.hostname or not url.hostname.endswith(".douyinpic.com")
            or not expiry.isdigit() or int(expiry) <= time.time()):
        raise ProtocolError("续火花表情资源已过期，请更新插件")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def list_friends(cookies: list[dict]) -> list[dict]:
    """仅列出当前登录账号有明确私聊会话的用户；ID 永远来自对方 UID。"""
    try:
        with _client(cookies) as client:
            im = IM(client)
            me = str(im.profile()["uid"])
            conversations = im.conversations(me)
            result = []
            for uid in conversations:
                # 昵称、抖音号、头像均仅展示。资料拉取失败时显示 UID，不影响身份。
                item = {"id": uid, "name": f"UID {uid}"}
                try:
                    profile = im.profile(uid)
                    nickname = _display_text(profile.get("nickname"))
                    if any(c.isprintable() and not c.isspace() for c in nickname):
                        item["name"] = nickname
                    handle = _display_text(profile.get("unique_id") or profile.get("short_id"))
                    if handle:
                        item["handle"] = handle
                    urls = (profile.get("avatar_thumb") or {}).get("url_list", [])
                    if isinstance(urls, list) and urls and isinstance(urls[0], str):
                        item["avatar"] = urls[0]
                except (ProtocolError, httpx.HTTPError, ValueError, AttributeError):
                    pass
                result.append(item)
            return result
    except ProtocolError:
        raise
    except Exception as exc:
        raise ProtocolError("抖音好友同步失败，请检查登录状态或平台接口") from exc


def send_messages(cookies: list[dict], targets: list[str]) -> CheckinResult:
    if not targets or len(targets) > _MAX_TARGETS or not all(valid_uid(uid) for uid in targets):
        return CheckinResult(False, "目标用户配置无效，请重新同步并选择", retryable=False)
    targets = list(dict.fromkeys(targets))
    results: list[dict] = []

    def record(uid: str, status: str, detail: str = "", server_id: int | None = None):
        item = {"target": uid, "status": status, "detail": detail}
        if server_id is not None:
            item["server_message_id"] = str(server_id)
        results.append(item)

    try:
        sticker = _sticker()
        with _client(cookies) as client:
            im = IM(client)
            me = str(im.profile()["uid"])
            conversations = im.conversations(me)
            for uid in targets:
                if uid not in conversations:
                    record(uid, "failed", "未找到当前账号与该用户的私聊会话")
                    continue
                try:
                    im.timeout()
                    if any(r["status"] == "success" for r in results):
                        im.pause(0.8)
                except ProtocolError:
                    break
                try:
                    server_id = im.send(conversations[uid], me, sticker)
                except Exception:
                    record(uid, "unknown", "发送结果未确认，不重复发送")
                    break
                record(uid, "success", server_id=server_id)
    except Exception as exc:
        # 不把非公开接口响应、Cookie 或会话票据写入日志。
        logger.warning("抖音任务初始化失败 type=%s", type(exc).__name__)
        detail = str(exc) if isinstance(exc, ProtocolError) else "读取会话失败，请检查登录状态或平台接口"
        for uid in targets[len(results):]:
            record(uid, "failed", detail)
    for uid in targets[len(results):]:
        record(uid, "failed", "前序结果未知或任务超时，未发送")
    counts = {status: sum(r["status"] == status for r in results) for status in ("success", "failed", "unknown")}
    message = (f"聊天记录确认 {counts['success']} 个，失败/未发送 {counts['failed']} 个，"
               f"结果未知 {counts['unknown']} 个（未验证实际送达或火花状态）")
    details = [f"{r['target']}：{r['detail']}" for r in results if r["detail"]][:4]
    if details:
        message += "；" + "；".join(details)
    status = ("unknown" if counts["unknown"] else
              "success" if counts["success"] == len(targets) else
              "partial" if counts["success"] else "failed")
    return CheckinResult(status in ("success", "partial"), message, {"targets": results},
                         status=status, retryable=False)
