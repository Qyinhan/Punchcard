"""安全与错误恢复回归测试；仅使用 conftest 的隔离数据库和模拟插件。"""

from sqlalchemy import func, select

from app.core.database import session_scope
from app.models import Account, CheckinLog
from app.models.user import Session as UserSession
from app.plugins.base import CheckinResult
from app.plugins.registry import registry


def test_setup_creates_only_one_session(admin_client):
    """首次初始化应只签发一个服务端会话。"""
    with session_scope() as db:
        count = db.execute(select(func.count()).select_from(UserSession)).scalar_one()
    assert count == 1


def test_plugin_result_secrets_are_redacted(admin_client, account, fake_plugin):
    """插件结果既不能把凭证写入日志，也不能返回到任务查询接口。"""
    fake_plugin.checkin_hook = lambda _creds, _extra: CheckinResult(
        True, "请求成功 token=private-value password: dont-show-me"
    )
    from app.core.scheduler import run_checkin_job

    result = run_checkin_job(account["id"])
    assert result["status"] == "success"
    assert "private-value" not in result["message"]
    assert "dont-show-me" not in result["message"]
    with session_scope() as db:
        saved = db.execute(select(CheckinLog)).scalar_one()
        assert "private-value" not in saved.message
        assert "dont-show-me" not in saved.message


def test_broken_extra_config_does_not_break_account_list(admin_client, account):
    """历史坏数据应该降级展示，而不是造成全部账户接口 500。"""
    with session_scope() as db:
        db.get(Account, account["id"]).extra_config = "{broken-json"
    response = admin_client.get("/api/accounts")
    assert response.status_code == 200
    assert response.json()[0]["extra_config"] == {}


def test_plugin_enabled_requires_explicit_boolean(admin_client):
    """字符串 'false' 不得被 Python bool('false') 意外转换为 True。"""
    assert admin_client.put("/api/plugins/fake", json={"enabled": "false"}).status_code == 422
    assert admin_client.put("/api/plugins/fake", json={}).status_code == 422
    response = admin_client.put("/api/plugins/fake", json={"enabled": False})
    assert response.status_code == 200
    assert registry.is_enabled("fake") is False


def test_unsupported_login_mode_is_rejected(admin_client, account):
    """扫码插件不能通过通用入口错误启动短信登录。"""
    response = admin_client.post(f"/api/accounts/{account['id']}/login", json={"phone": "13000000000"})
    assert response.status_code == 400


def test_login_start_failure_closes_session(admin_client, account, fake_plugin):
    """启动插件会话时异常应立即释放占位，允许后续重试。"""
    from app.services.login_sessions import login_sessions

    class BrokenLogin:
        closed = False

        def start(self):
            raise RuntimeError("token=do-not-leak")

        def close(self):
            self.closed = True

    broken = BrokenLogin()
    fake_plugin.session_factory = lambda _id: broken
    response = admin_client.post(f"/api/accounts/{account['id']}/login/qr")
    assert response.status_code == 502
    assert "do-not-leak" not in response.text
    assert broken.closed is True
    assert login_sessions.get(account["id"]) is None


def test_numeric_config_rejects_non_finite_values(admin_client):
    """NaN / Infinity 不能写进 JSON 配置，破坏下一次加载。"""
    payload = {
        "platform": "fake",
        "name": "数字配置测试",
        "credentials": {"username": "alice", "token": "secret"},
        "extra_config": {"retries": "nan"},
    }
    assert admin_client.post("/api/accounts", json=payload).status_code == 422
    payload["extra_config"]["retries"] = "Infinity"
    assert admin_client.post("/api/accounts", json=payload).status_code == 422


def test_login_status_reads_plugin_state_once(admin_client, account, fake_plugin):
    """一次轮询读取同一个原始状态，避免前后两次读取结果不一致。"""
    class ChangingLogin:
        count = 0

        def start(self):
            pass

        def show_qr(self):
            pass

        def status(self):
            self.count += 1
            if self.count == 1:
                return {
                    "stage": "success",
                    "cookies": [{"name": "SESSDATA", "value": "good-cookie"}],
                }
            return {"stage": "failed", "error": "late error"}

        def close(self):
            pass

    session = ChangingLogin()
    fake_plugin.session_factory = lambda _id: session
    assert admin_client.post(f"/api/accounts/{account['id']}/login/qr").status_code == 200
    result = admin_client.get(f"/api/accounts/{account['id']}/login").json()
    assert result["stage"] == "success"
    assert result["saved"] is True
    assert session.count == 1


def test_validation_error_does_not_echo_secret(admin_client):
    """Pydantic 的 422 错误不得附带请求中的敏感 input。"""
    secret = "VERY-SENSITIVE-SHOULD-NOT-APPEAR"
    response = admin_client.post(
        "/api/accounts",
        json={
            "platform": "fake",
            "name": "test",
            "credentials": {"token": secret, "username": "alice"},
            "schedule_time": "not-a-time",
        },
    )
    assert response.status_code == 422
    assert secret not in response.text
    assert '"input"' not in response.text


def test_encrypted_non_object_json_is_not_safely_writable(admin_client, account):
    """合法 Fernet 密文不代表凭证格式合法；数组密文必须拒绝合并写入。"""
    from app.core.security import encrypt_text

    ciphertext = encrypt_text('["not", "credentials"]')
    with session_scope() as db:
        db.get(Account, account["id"]).credentials = ciphertext
    body = admin_client.get(f"/api/accounts/{account['id']}").json()
    assert body["credentials_decryptable"] is False
    result = admin_client.put(
        f"/api/accounts/{account['id']}",
        json={"credentials": {"token": "another"}},
    )
    assert result.status_code == 409
    with session_scope() as db:
        assert db.get(Account, account["id"]).credentials == ciphertext


def test_api_security_headers(admin_client):
    """凭证相关 API 不允许浏览器或共享代理缓存。"""
    response = admin_client.get("/api/accounts")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"


def test_forwarded_ip_requires_trusted_peer(monkeypatch):
    """仅开启代理标志不意味着可以信任来自未知对端的 X-Forwarded-For。"""
    from starlette.requests import Request

    from app.core.auth import client_ip

    monkeypatch.setenv("PUNCHCARD_TRUSTED_PROXY", "1")
    monkeypatch.delenv("PUNCHCARD_TRUSTED_PROXY_IPS", raising=False)
    request = Request({
        "type": "http",
        "headers": [(b"x-forwarded-for", b"10.20.30.40")],
        "client": ("192.0.2.11", 12345),
        "scheme": "http",
        "method": "GET",
        "path": "/",
    })
    assert client_ip(request) == "192.0.2.11"
    monkeypatch.setenv("PUNCHCARD_TRUSTED_PROXY_IPS", "192.0.2.11")
    assert client_ip(request) == "10.20.30.40"
