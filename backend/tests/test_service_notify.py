"""在临时 Unix socket 上验证 systemd 通知格式，不连接实际系统服务。"""
import os
import socket

import pytest

from app.core.service_notify import notify_ready, notify_stopping, notify_watchdog


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX") or os.name == "nt", reason="Linux systemd only")
def test_systemd_notify(tmp_path, monkeypatch):
    # 使用短 socket 路径，避免 Unix socket 地址长度限制。
    name = f"\0pc-notify-test-{os.getpid()}"
    monkeypatch.setenv("NOTIFY_SOCKET", "@" + name[1:])
    monkeypatch.setenv("WATCHDOG_USEC", "180000000")
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    try:
        receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    except PermissionError:
        pytest.skip("当前隔离环境禁止 Unix socket；真实 systemd 通知需在 Linux 主机验证")
    with receiver:
        receiver.bind(name)
        receiver.settimeout(1)
        for notify, expected in (
            (notify_ready, b"READY=1"),
            (notify_watchdog, b"WATCHDOG=1"),
            (notify_stopping, b"STOPPING=1"),
        ):
            notify()
            assert receiver.recv(128) == expected


def test_notification_protocol(monkeypatch):
    """即使隔离环境禁用 AF_UNIX，也验证通知字节、地址和 PID 检查。"""
    from unittest.mock import MagicMock
    from app.core import service_notify

    factory = MagicMock()
    sock = factory.return_value.__enter__.return_value
    monkeypatch.setattr(service_notify.socket, "socket", factory)
    monkeypatch.setenv("NOTIFY_SOCKET", "@pc-notify")
    monkeypatch.setenv("WATCHDOG_USEC", "180000000")
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    for notify, expected in (
        (notify_ready, b"READY=1"),
        (notify_watchdog, b"WATCHDOG=1"),
        (notify_stopping, b"STOPPING=1"),
    ):
        notify()
        sock.sendto.assert_called_with(expected, "\0pc-notify")
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid() + 1))
    count = sock.sendto.call_count
    notify_watchdog()
    assert sock.sendto.call_count == count
