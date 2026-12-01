#!/usr/bin/env python3
"""Create and verify an online SQLite snapshot without importing the app."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DEFAULT_DATA = Path("/opt/punchcard/backend/data")
DEFAULT_BACKUPS = Path("/var/backups/punchcard")
SNAPSHOT_NAME = re.compile(r"punchcard-\d{8}T\d{6}Z-[0-9a-f]{8}$")


def private_directory(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("备份目录不能是符号链接")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077:
        raise ValueError("备份目录必须由当前用户拥有且权限不超过 700")
    return path.resolve()


@contextmanager
def backup_lock(path: Path):
    """Serialize maintenance and scheduled backup of the same snapshot root."""
    output = private_directory(path)
    lock_path = output / ".backup.lock"
    if lock_path.is_symlink():
        raise ValueError("备份锁不能是符号链接")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield output


def copy_private_tree(source: Path, target: Path) -> None:
    """Only copy real files, never follow third-party plugin symlinks."""
    if source.is_symlink() or not source.is_dir():
        raise ValueError("插件目录必须是实际目录")
    target.mkdir(mode=0o700)
    for child in sorted(source.iterdir()):
        if child.name == "__pycache__":
            continue
        if child.suffix in {".pyc", ".pyo"}:
            continue
        mode = child.lstat().st_mode
        dest = target / child.name
        if stat.S_ISDIR(mode):
            copy_private_tree(child, dest)
        elif stat.S_ISREG(mode):
            with child.open("rb") as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            dest.chmod(0o700 if mode & 0o111 else 0o600)
        else:
            raise ValueError("插件目录含符号链接或特殊文件，须先核查")


def read_key(data: Path, key_file: Path | None) -> bytes:
    # Application gives the environment override priority. Do not put secrets
    # on the command line or print them in error messages.
    env = os.environ.get("PUNCHCARD_SECRET_KEY")
    if key_file is not None:
        if env:
            raise ValueError("同时提供环境密钥和 --key-file，无法确定备份使用的密钥")
        path = key_file
    elif env:
        return env.encode()
    else:
        path = data / "secret.key"
    if path.is_symlink() or not path.is_file():
        raise ValueError("找不到现有普通密钥文件，或密钥为符号链接")
    return path.read_bytes().strip()


def database_path(data: Path, explicit: Path | None) -> Path:
    url = os.environ.get("PUNCHCARD_DATABASE_URL", "")
    if explicit is not None:
        if url:
            raise ValueError("同时提供数据库环境变量和 --database")
        return explicit
    if not url:
        return data / "punchcard.db"
    # Do not silently back up the wrong file under a non-SQLite/custom URI.
    prefix = "sqlite:///"
    if not url.startswith(prefix) or url == prefix + ":memory:" or "?" in url:
        raise ValueError("仅支持 SQLite 文件数据库；其他配置请显式使用 --database")
    path = Path(url[len(prefix):])
    if not path.is_absolute():
        raise ValueError("数据库环境变量必须使用绝对路径，或显式使用 --database")
    return path


def snapshot_db(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError("找不到现有普通数据库，或数据库为符号链接；不会创建空库")
    source = source.resolve()
    deadline = time.monotonic() + 300

    def progress(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("数据库备份超时")

    # SQLite backup API takes a consistent snapshot, including committed WAL.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)) as src:
        with closing(sqlite3.connect(target, timeout=10)) as dst:
            src.backup(dst, pages=256, progress=progress, sleep=0.1)
            dst.commit()
            dst.execute("PRAGMA journal_mode=DELETE")
    target.chmod(0o600)


def verify_db_key(database: Path, key: bytes) -> int:
    try:
        fernet = Fernet(key)
    except ValueError as exc:
        raise ValueError("密钥格式无效") from exc
    if not database.is_file():
        raise ValueError("备份中数据库缺失")
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite 完整性检查失败")
            count = 0
            for (credentials,) in db.execute("SELECT credentials FROM accounts"):
                try:
                    decoded = json.loads(fernet.decrypt(credentials.encode()))
                    if not isinstance(decoded, dict):
                        raise ValueError
                except (InvalidToken, AttributeError, TypeError, ValueError, UnicodeError):
                    raise ValueError("备份密钥无法解密部分账户凭证，拒绝标记为已验证") from None
                count += 1
            return count
    except sqlite3.Error as exc:
        raise ValueError("无法验证备份中的 SQLite 数据库或账户表") from exc


def checkpoint_files(snapshot: Path) -> dict[str, str]:
    result = {}
    for path in sorted(snapshot.rglob("*")):
        if path.is_symlink():
            raise ValueError("快照中不允许符号链接")
        if path.is_file() and path != snapshot / "manifest.json":
            with path.open("rb") as handle:
                result[path.relative_to(snapshot).as_posix()] = hashlib.file_digest(
                    handle, "sha256"
                ).hexdigest()
    return result


def verify_snapshot(snapshot: Path) -> int:
    if snapshot.is_symlink() or not snapshot.is_dir():
        raise ValueError("快照必须是实际目录")
    manifest_path = snapshot / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("快照缺少验证清单")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or manifest.get("sha256") != checkpoint_files(snapshot):
        raise ValueError("快照文件校验失败")
    if not (snapshot / "plugins").is_dir():
        raise ValueError("快照缺少插件目录")
    key_file = snapshot / "secret.key"
    if not key_file.is_file():
        raise ValueError("快照缺少密钥")
    return verify_db_key(snapshot / "punchcard.db", key_file.read_bytes().strip())


def sync_tree(path: Path) -> None:
    """Flush snapshot before publishing it under its final name."""
    for file in path.rglob("*"):
        if file.is_file():
            with file.open("rb") as handle:
                os.fsync(handle.fileno())
    for directory in sorted(
        (p for p in path.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True
    ):
        fsync_dir(directory)
    fsync_dir(path)


def fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create_backup(
    data: Path, output: Path, database: Path | None = None, key_file: Path | None = None
) -> Path:
    if data.is_symlink() or not data.is_dir():
        raise ValueError("数据目录必须是实际存在的目录")
    output = private_directory(output)
    if output == data.resolve() or data.resolve() in output.parents:
        raise ValueError("备份目录不能位于运行时数据目录内")
    # Key and DB are kept together; plugin code must not be edited during backup.
    key = read_key(data, key_file)
    source = database_path(data, database)
    name = datetime.now(timezone.utc).strftime("punchcard-%Y%m%dT%H%M%SZ-")
    # No existing backups are overwritten. Failed verification leaves no
    # misleading snapshot, and never modifies the existing DB or key.
    stage = Path(tempfile.mkdtemp(prefix=".partial-", dir=output))
    try:
        snapshot_db(source, stage / "punchcard.db")
        (stage / "secret.key").write_bytes(key)
        (stage / "secret.key").chmod(0o600)
        copy_private_tree(data / "plugins", stage / "plugins")
        count = verify_db_key(stage / "punchcard.db", key)
        manifest = {
            "format": 1,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "accounts_verified": count,
            "sha256": checkpoint_files(stage),
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (stage / "manifest.json").chmod(0o600)
        sync_tree(stage)
        # mkdtemp creates a random private staging directory. Derive a separate
        # high-entropy suffix for the published name.
        import secrets

        final = output / (name + secrets.token_hex(4))
        if final.exists():
            raise ValueError("备份名称冲突")
        stage.rename(final)
        fsync_dir(output)
        return final
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def retain_backups(output: Path, count: int, newest: Path) -> None:
    """Explicit opt-in pruning; keep at least two verified complete snapshots."""
    if count < 2:
        raise ValueError("至少保留两份备份")
    output = output.resolve()
    candidates = sorted(
        (p for p in output.iterdir() if SNAPSHOT_NAME.fullmatch(p.name) and not p.is_symlink()),
        reverse=True,
    )
    # Keep corrupt/unrecognized snapshots for manual investigation. Never remove
    # a backup merely because it looks old or has an arbitrary name.
    verified = []
    for path in candidates:
        try:
            verify_snapshot(path)
        except (OSError, ValueError, sqlite3.Error):
            continue
        verified.append(path)
    keep = set(verified[:count]) | {newest}
    for path in verified:
        if path not in keep:
            shutil.rmtree(path)
    fsync_dir(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a verified backup")
    create.add_argument("--data-dir", type=Path, default=Path(
        os.getenv("PUNCHCARD_DATA_DIR") or DEFAULT_DATA
    ))
    create.add_argument("--database", type=Path)
    create.add_argument("--key-file", type=Path)
    create.add_argument("--backup-root", type=Path, default=DEFAULT_BACKUPS)
    create.add_argument("--retain", type=int, help="opt-in: keep this many verified backups")
    verify = commands.add_parser("verify", help="verify a previously created snapshot")
    verify.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "verify":
            print(f"备份校验通过；验证账户 {verify_snapshot(args.snapshot)} 个")
        else:
            if args.retain is not None and args.retain < 2:
                raise ValueError("至少保留两份备份")
            with backup_lock(args.backup_root) as output:
                result = create_backup(args.data_dir, output, args.database, args.key_file)
                if args.retain is not None:
                    retain_backups(output, args.retain, result)
            print(f"备份完成且已校验：{result}")
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        # Do not disclose raw third-party errors or decrypted credential values.
        print(f"备份操作失败：{type(exc).__name__}（请检查目录权限、数据库和密钥）",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
