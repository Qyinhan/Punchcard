"""可选 systemd 就绪/看门狗通知，非 systemd 环境无副作用。"""
import logging
import os
import socket

logger = logging.getLogger(__name__)


def _notify(message: str) -> None:
    address = os.getenv("NOTIFY_SOCKET")
    if not address or not hasattr(socket, "AF_UNIX"):
        return
    if not address.startswith(("/", "@")):
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.2)
            sock.sendto(message.encode("utf-8"), address)
    except OSError as exc:
        logger.warning("systemd 状态通知失败 type=%s", type(exc).__name__)


def notify_ready() -> None:
    _notify("READY=1")


def notify_watchdog() -> None:
    try:
        period = int(os.getenv("WATCHDOG_USEC", "0"))
        pid = int(os.getenv("WATCHDOG_PID", str(os.getpid())))
    except ValueError:
        return
    if period > 0 and pid == os.getpid():
        _notify("WATCHDOG=1")


def notify_stopping() -> None:
    _notify("STOPPING=1")
