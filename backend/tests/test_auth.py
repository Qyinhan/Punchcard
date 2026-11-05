"""鉴权相关回归：首次初始化只能成功一次、未登录拦截、登录/登出。"""
import threading

from fastapi.testclient import TestClient
from sqlalchemy import func, select


def test_protected_api_requires_login(client):
    """未登录访问受保护接口返回 401。"""
    assert client.get("/api/accounts").status_code == 401
    assert client.get("/api/dashboard/stats").status_code == 401
    assert client.get("/api/plugins").status_code == 401


def test_health_is_public(client):
    """健康检查不需要登录（只代表进程存活）。"""
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_setup_only_once(admin_client):
    """初始化完成后再次初始化必须被拒绝。"""
    response = admin_client.post(
        "/api/auth/setup", json={"username": "another", "password": "password-123"}
    )
    assert response.status_code == 403
    assert admin_client.get("/api/auth/setup-state").json()["setup_required"] is False


def test_setup_concurrent_creates_single_admin():
    """并发初始化不能产生两个管理员。"""
    from app.core.database import SessionLocal
    from app.main import app
    from app.models.user import User

    barrier = threading.Barrier(2)
    results: list[int] = []
    lock = threading.Lock()

    with TestClient(app) as first, TestClient(app) as second:

        def attempt(test_client, username: str) -> None:
            barrier.wait()
            status = test_client.post(
                "/api/auth/setup",
                json={"username": username, "password": "password-123"},
            ).status_code
            with lock:
                results.append(status)

        threads = [
            threading.Thread(target=attempt, args=(first, "admin-one")),
            threading.Thread(target=attempt, args=(second, "admin-two")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

    assert sorted(results) == [200, 403]
    with SessionLocal() as db:
        assert db.execute(select(func.count()).select_from(User)).scalar_one() == 1


def test_login_and_logout(admin_client):
    """错误密码被拒绝；正确密码可登录；登出后会话失效。"""
    admin_client.post("/api/auth/logout")
    assert admin_client.get("/api/auth/me").status_code == 401

    bad = admin_client.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong-password"}
    )
    assert bad.status_code == 401

    ok = admin_client.post(
        "/api/auth/login", json={"username": "admin", "password": "test-password-123"}
    )
    assert ok.status_code == 200
    assert admin_client.get("/api/auth/me").json()["username"] == "admin"

    admin_client.post("/api/auth/logout")
    assert admin_client.get("/api/auth/me").status_code == 401
