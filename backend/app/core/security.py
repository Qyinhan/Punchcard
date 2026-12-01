"""Fernet 凭证加密；已有数据时禁止静默重建密钥。"""
import json
import os
import secrets
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing

from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from .config import settings

_key_file = settings.data_dir / "secret.key"


def _has_encrypted_data() -> bool:
    """只读检查旧数据库，任何无法确认的情况都拒绝生成新密钥。"""
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite":
        raise RuntimeError("非 SQLite 数据库必须显式提供原加密密钥")
    if not url.database or url.database == ":memory:":
        return False
    if url.query.get("uri") or url.database.startswith("file:"):
        raise RuntimeError("SQLite URI 数据库必须显式提供原加密密钥")
    path = Path(url.database).resolve()
    if not path.exists():
        return False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounts'"
            ).fetchone()
            return bool(exists and conn.execute(
                "SELECT 1 FROM accounts WHERE credentials IS NOT NULL AND credentials != '' LIMIT 1"
            ).fetchone())
    except (sqlite3.Error, OSError) as exc:
        raise RuntimeError("无法确认数据库凭证状态；拒绝生成替代密钥") from exc


def _load_or_create_key() -> bytes:
    """读取原密钥，或仅在不存在旧凭证时原子生成新密钥。"""
    if settings.secret_key:
        return settings.secret_key.encode()
    if _key_file.exists():
        return _key_file.read_bytes().strip()
    if _has_encrypted_data():
        raise RuntimeError("已有加密凭证但密钥文件缺失，请恢复原密钥")

    # 在同目录写完后以硬链接原子发布，避免另一进程读到半写入密钥。
    key = Fernet.generate_key()
    fd, temp_path = tempfile.mkstemp(prefix=".secret.", dir=_key_file.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(key)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(temp_path, _key_file)
        except FileExistsError:
            return _key_file.read_bytes().strip()
        if os.name == "posix":
            directory_fd = os.open(_key_file.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        Path(temp_path).unlink(missing_ok=True)
    return key


try:
    _fernet = Fernet(_load_or_create_key())
except ValueError as exc:
    raise RuntimeError("加密密钥格式无效，请检查原密钥") from exc


def encrypt_text(plain: str) -> str:
    return _fernet.encrypt(plain.encode()).decode()


def decrypt_text(token: str) -> str:
    return _fernet.decrypt(token.encode()).decode()


def encrypt_json(data: dict) -> str:
    return encrypt_text(json.dumps(data, ensure_ascii=False))


def decrypt_json(token: str) -> dict:
    return json.loads(decrypt_text(token))


def generate_api_token() -> str:
    return secrets.token_hex(24)
