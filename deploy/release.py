#!/usr/bin/env python3
"""Prepare immutable code releases, verify migrations, and switch atomically."""

import argparse
import fcntl
import grp
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from backup import backup_lock, create_backup, database_path, fsync_dir, verify_db_key

DEFAULT_ROOT = Path("/opt/punchcard")
RELEASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
BUNDLED = {"douyin", "bilibili"}


def require_admin(root: Path) -> Path:
    if os.geteuid() != 0:
        raise PermissionError("部署操作需 root 执行")
    if root.is_symlink() or root.stat().st_uid != 0 or root.stat().st_mode & 0o022:
        raise PermissionError("安装根目录必须由 root 管理，组及其他用户不可写")
    return root.resolve()


@contextmanager
def release_lock(root: Path):
    with (root / ".release.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def release_path(root: Path, name: str) -> Path:
    if not RELEASE_NAME.fullmatch(name):
        raise ValueError("无效的版本目录名")
    return root / "releases" / name


def tree_hashes(root: Path) -> dict[str, str]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("发布源必须是实际目录")
    result = {}
    for item in root.rglob("*"):
        rel = item.relative_to(root)
        if "__pycache__" in rel.parts or item.suffix in {".pyc", ".pyo"}:
            continue
        if item.is_symlink():
            raise ValueError("发布源或插件内不允许符号链接")
        if item.is_file():
            with item.open("rb") as fp:
                result[rel.as_posix()] = hashlib.file_digest(fp, "sha256").hexdigest()
        elif not item.is_dir():
            raise ValueError("发布源或插件内有特殊文件")
    return result


def copy_tree(source: Path, target: Path) -> None:
    tree_hashes(source)
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    for path in [target, *target.rglob("*")]:
        path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)


def safe_file(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"缺少普通发布文件：{source.name}")
    shutil.copyfile(source, target)
    target.chmod(0o644)


def prepare(root: Path, name: str, source: Path, wheel_dir: Path | None) -> Path:
    """Build in its final path (venvs embed absolute paths). No live data touched."""
    target = release_path(root, name)
    target.parent.mkdir(mode=0o755, exist_ok=True)
    if target.parent.is_symlink() or target.parent.stat().st_uid != 0 \
            or target.parent.stat().st_mode & 0o022:
        raise PermissionError("releases 目录必须由 root 管理且不可被服务用户改写")
    # Releases contain code only; service user must be able to traverse/read
    # them, including pip/venv files created by subprocesses.
    previous_umask = os.umask(0o022)
    try:
        target.mkdir(mode=0o755)
    except BaseException:
        os.umask(previous_umask)
        raise
    target.parent.chmod(0o755)
    try:
        backend = target / "backend"
        backend.mkdir(mode=0o755)
        (target / "frontend").mkdir(mode=0o755)
        copy_tree(source / "backend" / "app", backend / "app")
        safe_file(source / "backend" / "run.py", backend / "run.py")
        safe_file(source / "backend" / "requirements-linux.lock", backend / "requirements-linux.lock")
        copy_tree(source / "frontend" / "dist", target / "frontend" / "dist")
        if not (target / "frontend" / "dist" / "index.html").is_file():
            raise ValueError("缺少前端构建产物，请先在开发机构建")
        (target / "bundled").mkdir(mode=0o755)
        for name in sorted(BUNDLED):
            src = source / "backend" / "data" / "plugins" / name
            if src.is_dir():
                copy_tree(src, target / "bundled" / name)
        subprocess.run([sys.executable, "-m", "venv", str(backend / ".venv")], check=True)
        python = backend / ".venv" / "bin" / "python"
        install = [str(python), "-m", "pip", "install", "--only-binary=:all:", "-r",
                   str(backend / "requirements-linux.lock")]
        if wheel_dir is not None:
            install += ["--no-index", "--find-links", str(wheel_dir)]
        subprocess.run(install, check=True)
        subprocess.run([str(python), "-m", "pip", "check"], check=True)
        (target / ".prepared").write_text("ok\n", encoding="utf-8")
        fsync_dir(target.parent)
        return target
    except BaseException:
        shutil.rmtree(target)
        raise
    finally:
        os.umask(previous_umask)


def current_release(root: Path) -> Path | None:
    link = root / "current"
    if not link.is_symlink():
        if link.exists():
            raise ValueError("current 已存在且不是版本符号链接")
        return None
    existing = link.resolve(strict=True)
    if existing.parent != root / "releases":
        raise ValueError("current 指向了版本目录之外")
    return existing


def switch_current(root: Path, target: Path) -> None:
    """One atomic rename; legacy paths and user data stay untouched."""
    previous = current_release(root)
    if target.is_symlink() or target.parent != root / "releases" or not target.is_dir():
        raise ValueError("目标必须是 releases 下的实际目录")
    if not (target / ".prepared").is_file():
        raise ValueError("目标版本尚未完成 prepare")
    tmp = root / f".current-{os.getpid()}"
    try:
        tmp.symlink_to(target, target_is_directory=True)
        os.replace(tmp, root / "current")
        try:
            fsync_dir(root)
        except OSError:
            if previous is None:
                (root / "current").unlink()
            else:
                tmp.symlink_to(previous, target_is_directory=True)
                os.replace(tmp, root / "current")
            raise
    finally:
        if tmp.is_symlink():
            tmp.unlink()


def service_stopped(service: str) -> bool:
    if not service.endswith(".service") or not re.fullmatch(r"[\w@.-]+\.service", service):
        raise ValueError("无效的 systemd 服务名")
    process = subprocess.run(
        ["systemctl", "show", "--property=ActiveState", "--property=MainPID", service],
        capture_output=True, text=True, check=True
    )
    fields = dict(line.split("=", 1) for line in process.stdout.splitlines() if "=" in line)
    return fields.get("ActiveState") in {"inactive", "failed"} and fields.get("MainPID") == "0"


def migrate_copy(target: Path, snapshot: Path) -> tuple[int, int]:
    """Test the new migration against a temporary backup, with no platform I/O."""
    with tempfile.TemporaryDirectory(prefix="punchcard-migration-") as directory:
        data = Path(directory)
        db = data / "punchcard.db"
        shutil.copyfile(snapshot / "punchcard.db", db)
        shutil.copyfile(snapshot / "secret.key", data / "secret.key")
        (data / "plugins").mkdir()
        with closing(sqlite3.connect(db)) as conn:
            before = conn.execute("PRAGMA user_version").fetchone()[0]
        env = {**os.environ, "PUNCHCARD_DATA_DIR": str(data),
               "PUNCHCARD_DATABASE_URL": f"sqlite:///{db}",
               "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("PUNCHCARD_SECRET_KEY", "PYTHONPATH", "PYTHONHOME"):
            env.pop(name, None)
        env["PYTHONNOUSERSITE"] = "1"
        # App database module only. Do not import/start main or scheduler.
        subprocess.run(
            [str(target / "backend" / ".venv" / "bin" / "python"), "-c",
             "from app.core.database import init_db; init_db()"],
            cwd=target / "backend", env=env, check=True,
            timeout=300,
        )
        with closing(sqlite3.connect(db)) as conn:
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("迁移模拟后数据库完整性检查失败")
            after = conn.execute("PRAGMA user_version").fetchone()[0]
        if after < before:
            raise ValueError("不支持自动降级数据库")
        verify_db_key(db, (snapshot / "secret.key").read_bytes())
        return before, after


def planned_plugins(data: Path, target: Path, previous: Path | None) -> list[tuple[Path, Path]]:
    """Never overwrite user-edited plugins or unrelated platform directories."""
    baseline = json.loads(
        Path(__file__).with_name("bundled-baseline.json").read_text(encoding="utf-8")
    )
    changes = []
    for platform in sorted(BUNDLED):
        new = target / "bundled" / platform
        if not new.is_dir():
            continue
        old = data / "plugins" / platform
        if not old.exists() and not old.is_symlink():
            changes.append((old, new))
            continue
        actual = tree_hashes(old)
        new_hash = tree_hashes(new)
        if actual == new_hash:
            continue
        known = baseline.get(platform, [])
        # 原地安装可能来自最初版或已加固版。只允许与已知发行版的完整文件哈希匹配。
        accepted = known if isinstance(known, list) else [known]
        if previous is not None and (previous / "bundled" / platform).is_dir():
            accepted = [tree_hashes(previous / "bundled" / platform)]
        if actual not in accepted:
            raise ValueError(f"平台 {platform} 已被用户修改；先审查并合并，未覆盖任何插件")
        changes.append((old, new))
    return changes


def install_bundled(changes: list[tuple[Path, Path]], group: str) -> None:
    if not changes:
        return
    gid = grp.getgrnam(group).gr_gid
    parent = changes[0][0].parent
    with tempfile.TemporaryDirectory(prefix=".upgrade-", dir=parent) as directory:
        stage = Path(directory)
        applied = []
        try:
            for old, new in changes:
                incoming = stage / (old.name + ".new")
                copy_tree(new, incoming)
                for path in [incoming, *incoming.rglob("*")]:
                    os.chown(path, 0, gid)
                    path.chmod(0o750 if path.is_dir() or path.stat().st_mode & 0o111 else 0o640)
            for old, _new in changes:
                backup = stage / (old.name + ".old")
                if old.exists():
                    old.rename(backup)
                applied.append((old, backup))
                (stage / (old.name + ".new")).rename(old)
            fsync_dir(parent)
        except BaseException:
            for old, backup in reversed(applied):
                if old.exists():
                    shutil.rmtree(old)
                if backup.exists():
                    backup.rename(old)
            raise


def activate(
    root: Path, name: str, data: Path, backups: Path, service: str,
    update_plugins: bool, group: str
) -> tuple[Path, int, int]:
    """Operator stops the service before switching; startup/rollback deliberate."""
    if not service_stopped(service):
        raise ValueError("请先停止服务；不会向正在运行的进程切换版本")
    target = release_path(root, name)
    if target.is_symlink() or target.stat().st_uid != 0 or target.stat().st_mode & 0o022:
        raise ValueError("目标发布目录必须是 root 管理的实际目录")
    if not (target / ".prepared").is_file():
        raise ValueError("目标版本尚未完成 prepare")
    previous = current_release(root)
    changes = planned_plugins(data, target, previous) if update_plugins else []
    with backup_lock(backups) as output:
        snapshot = create_backup(data, output)
        before, after = migrate_copy(target, snapshot)
        # A stopped service and fully verified backup precede any plugin/data touch.
        install_bundled(changes, group)
        try:
            switch_current(root, target)
        except BaseException:
            # Recover only the built-ins touched by this operation, never other
            # platform directories or the database.
            reverse = []
            for old, _ in changes:
                saved = snapshot / "plugins" / old.name
                if saved.exists():
                    reverse.append((old, saved))
                else:
                    shutil.rmtree(old)
            install_bundled(reverse, group)
            raise
    return snapshot, before, after


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("source", type=Path)
    prep.add_argument("--name", required=True)
    prep.add_argument("--wheel-dir", type=Path, help="offline wheel repository")
    switch = commands.add_parser("activate")
    switch.add_argument("name")
    switch.add_argument("--service", default="punchcard.service")
    switch.add_argument("--data-dir", type=Path)
    switch.add_argument("--backup-root", type=Path, default=Path("/var/backups/punchcard"))
    switch.add_argument("--update-bundled", action="store_true")
    switch.add_argument("--group", default="punchcard")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        root = require_admin(args.root)
        with release_lock(root):
            if args.command == "prepare":
                result = prepare(root, args.name, args.source.resolve(), args.wheel_dir)
                print(f"版本准备完成（未激活）：{result}")
            else:
                data = args.data_dir or Path(os.getenv("PUNCHCARD_DATA_DIR") or root / "backend/data")
                # Never guess the actual production database or overwrite it.
                database_path(data, None)
                snapshot, before, after = activate(
                    root, args.name, data, args.backup_root, args.service,
                    args.update_bundled, args.group,
                )
                print(f"版本已切换，服务仍停止；备份：{snapshot}")
                print(f"临时数据库迁移验证：schema {before} -> {after}；真实 DB 尚未迁移")
                if not args.update_bundled:
                    print("平台插件保持原状；请确认其版本兼容。")
                print("请确认 systemd release drop-in 后再启动服务。")
        return 0
    except (ValueError, OSError, subprocess.SubprocessError, sqlite3.Error, KeyError) as exc:
        print(f"版本操作失败：{type(exc).__name__}；真实数据库不做自动降级或覆盖。",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
