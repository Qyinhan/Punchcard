"""认证并发、凭证保护、请求边界及 Linux 运行期安全回归。"""
import hashlib
import logging
import sqlite3
import threading
from collections import defaultdict

import pytest
from fastapi.testclient import TestClient

from app.core import auth, security
from app.core.errors import SafeLogFilter, redact


def test_setup_already_initialized_never_hashes(admin_client, monkeypatch):
    from app.api import auth as routes

    def fail(*_args):
        raise AssertionError("initialized setup must not hash")
    monkeypatch.setattr(routes, "hash_password", fail)
    response = admin_client.post(
        "/api/auth/setup", json={"username": "duplicate", "password": "long-password"}
    )
    assert response.status_code == 403


def test_login_reserves_rate_slot_atomically(monkeypatch):
    monkeypatch.setattr(auth, "_attempts_user", {})
    monkeypatch.setattr(auth, "_attempts_ip", {})
    monkeypatch.setattr(auth, "_pending_user", defaultdict(int))
    monkeypatch.setattr(auth, "_pending_ip", defaultdict(int))
    monkeypatch.setattr(auth, "_LOGIN_USER_MAX", 1)
    entered = threading.Event()
    finish = threading.Event()

    def worker():
        with auth.login_attempt("Alice", "192.0.2.1"):
            entered.set()
            finish.wait(3)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(3)
        with pytest.raises(auth.AuthBusy):
            with auth.login_attempt("ALICE", "192.0.2.2"):
                pass
    finally:
        finish.set()
        thread.join(3)
    with pytest.raises(auth.AuthBusy):
        with auth.login_attempt("Alice", "192.0.2.3"):
            pass


def test_password_change_revokes_sessions(admin_client):
    original = admin_client.cookies.get(auth.SESSION_COOKIE)
    response = admin_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "test-password-123"}
    )
    assert response.status_code == 200
    second = admin_client.cookies.get(auth.SESSION_COOKIE)
    assert second != original
    response = admin_client.post(
        "/api/auth/password",
        json={"current_password": "test-password-123", "new_password": "changed-password-123"}
    )
    assert response.status_code == 200
    for token in (original, second):
        assert auth.get_user_from_token(token) is None
    assert admin_client.get("/api/auth/me").status_code == 401
    assert admin_client.post(
        "/api/auth/login", json={"username": "admin", "password": "changed-password-123"}
    ).status_code == 200
    assert admin_client.post("/api/auth/logout-all").status_code == 200
    assert admin_client.get("/api/auth/me").status_code == 401


def test_missing_key_with_old_ciphertext_is_not_recreated(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE accounts (credentials TEXT)")
        conn.execute("INSERT INTO accounts VALUES ('existing-ciphertext')")
    key_file = tmp_path / "secret.key"
    monkeypatch.setattr(security, "_key_file", key_file)
    monkeypatch.setattr(security.settings, "secret_key", "")
    monkeypatch.setattr(security.settings, "database_url", f"sqlite:///{db}")
    with pytest.raises(RuntimeError, match="原密钥"):
        security._load_or_create_key()
    assert not key_file.exists()


def test_first_start_creates_key(tmp_path, monkeypatch):
    key_file = tmp_path / "secret.key"
    monkeypatch.setattr(security, "_key_file", key_file)
    monkeypatch.setattr(security.settings, "secret_key", "")
    monkeypatch.setattr(security.settings, "database_url", f"sqlite:///{tmp_path / 'fresh.db'}")
    key = security._load_or_create_key()
    assert security._load_or_create_key() == key
    if hasattr(key_file.stat(), "st_mode"):
        # 新密钥不允许其他用户或组读取（Windows 无完整 POSIX mode）。
        import os
        if os.name == "posix":
            assert key_file.stat().st_mode & 0o077 == 0


def test_browser_cross_origin_write_blocked(admin_client):
    payload = {"platform": "fake", "name": "csrf", "credentials": {"username": "alice", "token": "mock"}}
    for headers in (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Referer": "http://other.test/attack"},
        {"Sec-Fetch-Site": "same-site"},
    ):
        response = admin_client.post("/api/accounts", json=payload, headers=headers)
        assert response.status_code == 403
    response = admin_client.post("/api/accounts", json=payload, headers={"Origin": "http://testserver"})
    assert response.status_code == 201


def test_large_body_rejected_before_validation(admin_client):
    response = admin_client.post(
        "/api/auth/login", content=b"x" * (16384 + 1),
        headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413
    # 无 Content-Length 的分段上传同样受限。
    response = admin_client.post(
        "/api/auth/login", content=iter([b"a" * 10000, b"b" * 10000])
    )
    assert response.status_code == 413


def test_security_headers_and_docs(client):
    response = client.get("/api/auth/setup-state")
    csp = response.headers["Content-Security-Policy"]
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src ", 1)[1].split(";", 1)[0]
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    response = client.get("/api/auth/setup-state", headers={"Origin": "http://localhost:5173"})
    assert "Access-Control-Allow-Origin" not in response.headers


def test_json_secrets_and_exception_log_sanitized():
    clean = redact('{"token":"dummy-value","sessionid":"dummy-session",'
                   '"cookies":[{"name":"cookie-name","value":"dummy-cookie"}]}')
    assert all(raw not in clean for raw in ("dummy-value", "dummy-session", "dummy-cookie"))
    try:
        raise ValueError("unstructured-password-should-not-appear")
    except ValueError:
        import sys
        record = logging.LogRecord(
            "test", logging.ERROR, __file__, 1, "执行异常", (), sys.exc_info()
        )
    assert SafeLogFilter().filter(record)
    assert record.exc_info is None
    assert "ValueError" in record.getMessage()
    assert "unstructured-password-should-not-appear" not in record.getMessage()


def test_obsolete_password_cannot_issue_session(admin_client):
    from app.core.database import SessionLocal
    from app.models.user import User

    with SessionLocal() as db:
        user = db.query(User).first()
        user_id, old_hash = user.id, user.password_hash
    assert admin_client.post("/api/auth/password", json={
        "current_password": "test-password-123", "new_password": "rotated-password-123"
    }).status_code == 200
    with SessionLocal() as db, pytest.raises(auth.PasswordChanged):
        auth.create_session(db, user_id, expected_hash=old_hash)


def test_old_long_lived_session_respects_new_max_age(admin_client, monkeypatch):
    from datetime import timedelta

    from app.core.config import now
    from app.core.database import session_scope
    from app.models.user import Session

    monkeypatch.setattr(auth, "SESSION_MAX_AGE_SECONDS", 86400)
    with session_scope() as db:
        session = db.query(Session).first()
        session.created_at = now() - timedelta(days=2)
        session.expires_at = now() + timedelta(days=20)
    token = admin_client.cookies.get(auth.SESSION_COOKIE)
    assert auth.get_user_from_token(token) is None
    auth.cleanup_expired_sessions()
    with session_scope() as db:
        assert db.query(Session).count() == 0


def test_api_capacity_fails_fast(admin_client, monkeypatch):
    from app import main

    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(main, "_REQUEST_SLOTS", slots)
    response = admin_client.get("/api/accounts")
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.headers["Cache-Control"] == "no-store"


def test_bilibili_refresh_fields_are_redacted():
    from app.core.errors import redact

    raw = 'cookie_header="private-cookie"; ac_time_value=private-refresh old_token=private-old refresh_csrf=private-csrf'
    safe = redact(raw)
    for secret in ("private-cookie", "private-refresh", "private-old", "private-csrf"):
        assert secret not in safe


def test_temporary_login_tokens_are_redacted():
    safe = redact("nonce=private-nonce; qr_token=private-qr")
    assert "private-nonce" not in safe and "private-qr" not in safe


def test_theme_prepaint_script_matches_csp_hash():
    import base64
    import hashlib
    import re
    from pathlib import Path

    from app.main import _THEME_HASH

    frontend = Path(__file__).resolve().parents[2] / "frontend"
    paths = [frontend / "index.html", frontend / "dist" / "index.html"]
    for path in paths:
        if not path.is_file():
            continue
        scripts = re.findall(r"<script>(.*?)</script>", path.read_text(), re.S)
        assert len(scripts) == 1
        digest = base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode()
        assert _THEME_HASH == f"'sha256-{digest}'"
