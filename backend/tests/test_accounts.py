"""凭证安全回归：不回显敏感字段、合并更新、解密失败失败关闭、登录状态白名单。"""
import time

from app.core.database import session_scope
from app.models import Account


def _raw_credentials(account_id: int) -> str:
    with session_scope() as db:
        acc = db.get(Account, account_id)
        assert acc is not None
        return acc.credentials


def test_sensitive_credentials_never_returned(admin_client, account):
    """响应只回显非敏感字段，令牌/密文都不出现。"""
    body = admin_client.get(f"/api/accounts/{account['id']}").json()
    assert body["credential_keys"] == ["username"]
    assert body["credentials"] == {"username": "alice"}
    assert "secret-token" not in str(body)
    assert body["has_credentials"] is True


def test_partial_update_merges_credentials(admin_client, account):
    """只提交部分凭证时，其余已保存字段保持不变。"""
    response = admin_client.put(
        f"/api/accounts/{account['id']}", json={"credentials": {"token": "rotated"}}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["credential_keys"] == ["username"]
    assert body["credentials"]["username"] == "alice"

    # 反向确认：合并结果里保留了两个字段，因此插件校验通过、密文可解密
    assert body["credentials_decryptable"] is True


def test_unreadable_ciphertext_is_reported_and_preserved(admin_client, account):
    """密文无法解密时：只读展示标记不可解密，写入被拒且旧密文不变。"""
    broken = "not-a-valid-fernet-token"
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        acc.credentials = broken

    listed = admin_client.get("/api/accounts").json()[0]
    assert listed["credentials_decryptable"] is False
    assert listed["has_credentials"] is True
    assert listed["credentials"] == {}

    rejected = admin_client.put(
        f"/api/accounts/{account['id']}", json={"credentials": {"token": "new"}}
    )
    assert rejected.status_code == 409
    assert _raw_credentials(account["id"]) == broken

    # 显式整体覆盖是唯一允许改写的路径
    replaced = admin_client.put(
        f"/api/accounts/{account['id']}",
        json={"credentials": {"username": "bob", "token": "fresh"}, "replace_credentials": True},
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["credentials_decryptable"] is True


def test_checkin_runs_as_background_job(admin_client, account):
    """手动签到返回 job_id，结果通过轮询获得。"""
    response = admin_client.post(f"/api/accounts/{account['id']}/checkin")
    assert response.status_code == 202, response.text
    job_id = response.json()["job_id"]

    job = _wait_job(admin_client, job_id)
    assert job["status"] == "success", job
    assert job["result"]["status"] == "success"

    logs = admin_client.get("/api/logs").json()
    assert logs["total"] == 1
    assert logs["items"][0]["source"] == "manual"


def _wait_job(client, job_id: str, timeout: float = 10.0) -> dict:
    """轮询任务直到结束。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 超时未结束")


class _FakeSession:
    """可控的登录会话替身。"""

    def __init__(self, state: dict) -> None:
        self._state = state
        self.closed = False
        self.started = False

    def start(self) -> None:
        self.started = True

    def show_qr(self) -> None:
        self.started = True

    def send_code(self, phone: str) -> None:
        self.started = True

    def submit_code(self, code: str) -> None:
        pass

    def solve_captcha(self, **kwargs) -> None:
        pass

    def status(self) -> dict:
        return dict(self._state)

    def close(self) -> None:
        self.closed = True


def test_login_status_never_exposes_cookies(admin_client, account, fake_plugin):
    """登录状态必须使用白名单输出：cookies 绝不出现在响应中。"""
    secret = "SESSDATA-VALUE-MUST-NOT-LEAK"
    fake_plugin.session_factory = lambda _account_id: _FakeSession(
        {
            "stage": "success",
            "message": "登录完成",
            "cookies": [{"name": "SESSDATA", "value": secret, "domain": ".example.com"}],
        }
    )

    assert admin_client.post(f"/api/accounts/{account['id']}/login/qr").status_code == 200
    response = admin_client.get(f"/api/accounts/{account['id']}/login")
    assert response.status_code == 200, response.text
    assert secret not in response.text
    body = response.json()
    assert body["stage"] == "success"
    assert body["saved"] is True
    assert "cookies" not in body

    # Cookie 已加密落到账户凭证里
    stored = _raw_credentials(account["id"])
    assert secret not in stored

    # 保存完成后会话即释放，再轮询返回 404（不会假装还在进行中）
    assert admin_client.get(f"/api/accounts/{account['id']}/login").status_code == 404


def test_login_save_failure_does_not_report_success(admin_client, account, fake_plugin):
    """既有密文不可解密时，Cookie 保存失败，不能报告最终成功。"""
    with session_scope() as db:
        acc = db.get(Account, account["id"])
        acc.credentials = "broken-ciphertext"
    before = _raw_credentials(account["id"])

    fake_plugin.session_factory = lambda _account_id: _FakeSession(
        {"stage": "success", "cookies": [{"name": "SESSDATA", "value": "v"}]}
    )
    admin_client.post(f"/api/accounts/{account['id']}/login/qr")

    first = admin_client.get(f"/api/accounts/{account['id']}/login").json()
    assert first["stage"] == "success"
    assert first["saved"] is False
    assert "解密" in (first.get("error") or "")
    # 失败关闭：旧密文原样保留
    assert _raw_credentials(account["id"]) == before

    # 重试用尽后不再保留会话，前端会收到 404 而不是无限「成功」
    for _ in range(5):
        admin_client.get(f"/api/accounts/{account['id']}/login")
    assert admin_client.get(f"/api/accounts/{account['id']}/login").status_code == 404


def test_failed_login_releases_session(admin_client, account, fake_plugin):
    """失败的登录会话是终态：立即释放，不占用全局名额。"""
    fake_plugin.session_factory = lambda _account_id: _FakeSession(
        {"stage": "failed", "error": "扫码超时"}
    )
    admin_client.post(f"/api/accounts/{account['id']}/login/qr")
    body = admin_client.get(f"/api/accounts/{account['id']}/login").json()
    assert body["stage"] == "failed"
    assert admin_client.get(f"/api/accounts/{account['id']}/login").status_code == 404


def test_sync_friends_job_result(admin_client, account, fake_plugin):
    """同步好友把结果写回 extra_config，并通过任务返回给前端。"""
    fake_plugin.friends_hook = lambda _creds: ["好友甲", "好友乙"]
    response = admin_client.post(f"/api/accounts/{account['id']}/sync-friends")
    assert response.status_code == 200, response.text

    job = _wait_job(admin_client, response.json()["job_id"])
    assert job["status"] == "success"
    assert job["result"]["friends"] == ["好友甲", "好友乙"]

    detail = admin_client.get(f"/api/accounts/{account['id']}").json()
    assert detail["extra_config"]["friends"] == ["好友甲", "好友乙"]
