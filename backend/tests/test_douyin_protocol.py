"""抖音 HTTP / Protobuf 协议回归：伪造响应与 Cookie，不访问第三方服务器。

Fixture 使用独立的最小 Protobuf 编码函数，避免实现与测试共享编码错误。
发送请求也逐项检验真实目标会话、会话票据及表情消息，不仅检查结果布尔值。
"""

import importlib
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from test_plugin_contract import _load_plugin


SELF = "100"
ALICE = "200"
BOB = "300"
ABSENT = "400"
COOKIES = [{"name": "sessionid", "value": "mock-only", "domain": ".douyin.com", "path": "/"}]
RECEIPT_ID = 7550591814018582074
SPARK = {"display_name": "续火花", "aweType": 507, "emoji_type": "lite_emoji"}


def _varint(number):
    result = bytearray()
    while number >= 128:
        result.append((number & 127) | 128)
        number >>= 7
    result.append(number)
    return bytes(result)


def _v(field, n):
    return _varint(field * 8) + _varint(n)


def _b(field, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return _varint(field * 8 + 2) + _varint(len(data)) + data


def _envelope(cmd, seq, inner, *, status=0, message="OK"):
    return _v(1, cmd) + _v(2, seq) + _v(3, status) + _b(4, message) + _b(6, _b(cmd, inner))


def _conversation(conv_id, short_id, ticket, conv_type=1):
    core = _b(1, conv_id) + _v(2, short_id) + _v(3, conv_type) + _b(4, ticket)
    return _b(1, _b(1, core))


def _history_message(conv_id, short_id, server_id=RECEIPT_ID, sender=SELF, content=None, message_type=5):
    return _b(1, (
        _b(1, conv_id) + _v(2, 1) + _v(3, server_id) + _v(4, 99)
        + _v(5, short_id) + _v(6, message_type) + _v(7, int(sender))
        + _b(8, json.dumps(SPARK if content is None else content, ensure_ascii=False))
    ))


@pytest.fixture
def douyin_im():
    plugin = _load_plugin("douyin")
    im = importlib.import_module(plugin.__class__.__module__.rsplit(".", 1)[0] + ".im")
    return plugin, im


class _FakeIM:
    """模拟同名好友、非本账号会话、群聊和发送后的历史回读。"""

    def __init__(self, im):
        self.im = im
        self.sent = []
        self.history_calls = []
        self.commands = []
        self.profiles = []
        self.send_mode = "ok"
        self.timeout_after = None
        self.history_overrides = {}
        self.init_extra = b""
        self.history_empty_count = 0
        self.other_profile_status = 0
        self.self_profile = {"status_code": 0, "user": {"uid": SELF}}

    def install(self, monkeypatch):
        real_client = httpx.Client

        def client(*args, **kwargs):
            assert kwargs.get("follow_redirects", False) is False
            assert kwargs.get("trust_env") is False
            kwargs["transport"] = httpx.MockTransport(self.handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", client)
        # 固定平台时间在当前表情资源有效期内；避免多年后测试随资源过期而失败。
        monkeypatch.setattr(self.im, "time", SimpleNamespace(
            time=lambda: 1788000000, monotonic=time.monotonic, sleep=lambda *_: None,
        ))

    def _decode(self, request):
        fields = self.im._fields(request.content)
        cmd = self.im._one(fields, 1)
        seq = self.im._one(fields, 2)
        body = self.im._fields(self.im._one(fields, 8))
        return cmd, seq, self.im._fields(self.im._one(body, cmd))

    def handler(self, request):
        assert request.url.scheme == "https"
        assert request.url.host == "douyin.com" or request.url.host.endswith(".douyin.com")
        assert "sessionid=mock-only" in request.headers.get("cookie", "")
        if request.method == "GET":
            if request.url.path == "/aweme/v1/web/user/profile/self/":
                return httpx.Response(200, json=self.self_profile)
            if request.url.path == "/aweme/v1/web/user/profile/other/":
                uid = request.url.params["user_id"]
                self.profiles.append(uid)
                assert uid in (ALICE, BOB), f"不应查询无关账号: {uid}"
                return httpx.Response(200, json={"status_code": self.other_profile_status, "user": {
                    "uid": uid, "nickname": "同名", "unique_id": f"mock_{uid}",
                    "avatar_thumb": {"url_list": [f"https://example.invalid/avatar/{uid}"]},
                }})
            raise AssertionError(f"未预期的 GET 路径: {request.url.path}")

        assert request.method == "POST"
        cmd, seq, data = self._decode(request)
        self.commands.append(cmd)
        get = self.im._one
        if cmd == 2043:
            assert "get_message_by_init" in request.url.path
            inner = (
                _conversation("0:1:100:200", 111, "mock-ticket-200")
                + _conversation("0:1:300:100", 222, "mock-ticket-300")
                # 这条私人会话不含当前登录 UID，即使它包含一个目标也不能发送。
                + _conversation("0:1:300:400", 333, "mock-other-account-ticket")
                # 群聊不能被当作好友。
                + _conversation("0:1:100:400", 444, "mock-group-ticket", conv_type=2)
                + self.init_extra
            )
        elif cmd == 100:
            assert "send" in request.url.path
            conv_id = get(data, 1).decode()
            short_id = get(data, 3)
            ticket = get(data, 7).decode()
            client_id = get(data, 8)
            self.sent.append((conv_id, short_id, ticket, client_id))
            assert get(data, 2) == 1
            assert get(data, 6) == 5
            assert client_id
            assert json.loads(get(data, 4)).items() >= SPARK.items()
            if self.send_mode == "timeout" or (self.timeout_after is not None and len(self.sent) > self.timeout_after):
                raise httpx.ReadTimeout("模拟已发出但无回执", request=request)
            if self.send_mode == "missing":
                inner = _v(3, 0)
            elif self.send_mode == "zero":
                inner = _v(1, 0) + _v(3, 0) + _b(4, client_id)
            elif self.send_mode == "invalid":
                inner = _b(1, "not-an-integer") + _v(3, 0) + _b(4, client_id)
            elif self.send_mode == "wrong_client":
                inner = _v(1, RECEIPT_ID) + _v(3, 0) + _b(4, "another-message-id")
            elif self.send_mode == "malformed":
                return httpx.Response(200, content=b"\xff")
            elif self.send_mode == "explicit_error":
                inner = _v(1, RECEIPT_ID) + _v(3, 9) + _b(4, client_id)
            else:
                inner = _v(1, RECEIPT_ID) + _v(3, 0) + _b(4, client_id) + _v(5, 0)
        elif cmd == 301:
            conv_id = get(data, 1).decode()
            short_id = get(data, 3)
            assert get(data, 2) == 1
            self.history_calls.append((conv_id, short_id))
            values = {"conv_id": conv_id, "short_id": short_id}
            values.update(self.history_overrides)
            inner = b"" if len(self.history_calls) <= self.history_empty_count else _history_message(**values)
        else:
            raise AssertionError(f"未预期的 IM cmd: {cmd}")
        return httpx.Response(200, content=_envelope(cmd, seq, inner))


@pytest.fixture
def fake_im(douyin_im, monkeypatch):
    _, im = douyin_im
    fake = _FakeIM(im)
    fake.install(monkeypatch)
    return fake


def test_list_friends_uses_private_conversations_of_current_uid(douyin_im, fake_im):
    _, im = douyin_im
    friends = im.list_friends(COOKIES)
    assert {item["id"] for item in friends} == {ALICE, BOB}
    assert [item["name"] for item in friends] == ["同名", "同名"]
    # 同名不合并；票据不出现在返回前端的好友列表中。
    assert set(fake_im.profiles) == {ALICE, BOB}
    assert "ticket" not in json.dumps(friends)
    assert not fake_im.sent


def test_send_uses_stable_exact_target_and_verifies_history(douyin_im, fake_im):
    _, im = douyin_im
    result = im.send_messages(COOKIES, [BOB])
    assert result.success and result.status == "success" and not result.retryable
    assert len(fake_im.sent) == 1
    assert fake_im.sent[0][:3] == ("0:1:300:100", 222, "mock-ticket-300")
    assert fake_im.history_calls == [("0:1:300:100", 222)]


def test_timeout_after_send_is_unknown_and_never_retried(douyin_im, fake_im):
    _, im = douyin_im
    fake_im.send_mode = "timeout"
    result = im.send_messages(COOKIES, [ALICE, BOB])
    assert result.status == "unknown" and not result.success and not result.retryable
    assert len(fake_im.sent) == 1
    assert fake_im.sent[0][0] == "0:1:100:200"


@pytest.mark.parametrize("mode", ["missing", "zero", "invalid", "malformed", "wrong_client"])
def test_missing_or_invalid_receipt_is_unknown(douyin_im, fake_im, mode):
    _, im = douyin_im
    fake_im.send_mode = mode
    result = im.send_messages(COOKIES, [ALICE, BOB])
    assert result.status == "unknown" and not result.success and not result.retryable
    assert len(fake_im.sent) == 1


@pytest.mark.parametrize("overrides", [
    {"server_id": RECEIPT_ID - 1},
    {"sender": ALICE},
    {"conv_id": "0:1:100:300"},
    {"short_id": 222},
    {"message_type": 7},
    {"content": {"display_name": "续火花"}},
    {"content": {**SPARK, "aweType": 0}},
    {"content": {**SPARK, "emoji_type": "other"}},
])
def test_history_must_confirm_exact_receipt_and_spark(douyin_im, fake_im, overrides):
    _, im = douyin_im
    fake_im.history_overrides = overrides
    result = im.send_messages(COOKIES, [ALICE, BOB])
    assert result.status == "unknown" and not result.success and not result.retryable
    assert len(fake_im.sent) == 1
    assert len(fake_im.history_calls) == 3


def test_partial_result_when_other_peer_has_no_valid_private_conversation(douyin_im, fake_im):
    _, im = douyin_im
    result = im.send_messages(COOKIES, [ALICE, ABSENT])
    assert result.status == "partial" and result.success and not result.retryable
    assert len(fake_im.sent) == 1
    assert fake_im.sent[0][0] == "0:1:100:200"
    assert [item["status"] for item in result.extra["targets"]] == ["success", "failed"]


@pytest.mark.parametrize("extra", [
    {"targets": ["同名", "[续火花]"]},
    {"targets": [ALICE]},
    {"targets": [ALICE], "targets_kind": "legacy"},
    {"targets": ["同名"], "targets_kind": "id"},
])
def test_plugin_rejects_legacy_names_instead_of_guessing_target(douyin_im, fake_im, extra):
    plugin, _ = douyin_im
    result = plugin.checkin({"cookies": COOKIES}, extra)
    assert not result.success
    assert not fake_im.sent


def test_jitter_zero_and_duplicate_stable_targets(douyin_im, fake_im):
    plugin, _ = douyin_im
    schedule = plugin.on_schedule_time_set("09:31", {"random_offset": 0})
    assert schedule["random_offset"] == 0
    assert schedule["next_schedule_time"] == "09:31"
    credentials = {"cookies": COOKIES}
    result = plugin.checkin(credentials, {"targets": [ALICE, ALICE], "targets_kind": "id"})
    assert result.status == "success"
    assert len(fake_im.sent) == 1
    result = plugin.checkin(credentials, {"targets": [str(i + 1000) for i in range(201)], "targets_kind": "id"})
    assert not result.success
    assert len(fake_im.sent) == 1


@pytest.mark.parametrize("self_profile", [
    {"status_code": -1, "user": {"uid": SELF}},
    {"status_code": 0, "user": {}},
    {"status_code": 0, "user": {"uid": "not-a-uid"}},
])
def test_self_identity_must_be_verified_before_any_send(douyin_im, fake_im, self_profile):
    _, im = douyin_im
    fake_im.self_profile = self_profile
    result = im.send_messages(COOKIES, [ALICE])
    assert not result.success
    assert not fake_im.sent
    assert not fake_im.history_calls


def test_rejected_send_receipt_does_not_report_success(douyin_im, fake_im):
    _, im = douyin_im
    fake_im.send_mode = "explicit_error"
    result = im.send_messages(COOKIES, [ALICE])
    assert not result.success
    assert len(fake_im.sent) == 1


def test_ambiguous_conversation_is_not_selected(douyin_im, fake_im):
    _, im = douyin_im
    # 同一 UID 有两个不同 short ID/票据，不能猜测哪个会话可安全发送。
    fake_im.init_extra = _conversation("0:1:100:200", 777, "conflicting-ticket")
    assert {item["id"] for item in im.list_friends(COOKIES)} == {BOB}
    result = im.send_messages(COOKIES, [ALICE])
    assert not result.success and not result.retryable
    assert not fake_im.sent


def test_history_delay_only_retries_reading_not_sending(douyin_im, fake_im):
    _, im = douyin_im
    fake_im.history_empty_count = 2
    result = im.send_messages(COOKIES, [ALICE])
    assert result.success and result.status == "success"
    assert len(fake_im.sent) == 1
    assert len(fake_im.history_calls) == 3


def test_expired_sticker_refuses_to_send_instead_of_falling_back_to_text(douyin_im, fake_im, monkeypatch):
    _, im = douyin_im
    monkeypatch.setattr(im.time, "time", lambda: 2_000_000_000)
    result = im.send_messages(COOKIES, [ALICE])
    assert not result.success and not result.retryable
    assert not fake_im.commands
    assert "过期" in result.message


def test_send_timeout_after_prior_success_preserves_prior_target_and_stops(douyin_im, fake_im):
    _, im = douyin_im
    # 首个确认成功，第二个请求提交后超时，第三个不得继续发送。
    fake_im.timeout_after = 1
    fake_im.init_extra = _conversation("0:1:100:400", 555, "mock-ticket-400")
    result = im.send_messages(COOKIES, [ALICE, BOB, ABSENT])
    assert result.status == "unknown" and not result.success and not result.retryable
    assert len(fake_im.sent) == 2
    assert [row["status"] for row in result.extra["targets"]] == ["success", "unknown", "failed"]
