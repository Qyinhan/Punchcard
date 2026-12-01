"""通过站内公开视频播放器实际观看；不伪造历史记录、心跳或播放进度。"""

import os
import re
import sys
import time
from urllib.parse import urlsplit

from app.core.plugin_resources import browser_guard

from .credentials import get_cookies
from .http_client import BiliError

_PLAYER_STATE = """video => ({
    current: video.currentTime,
    duration: Number.isFinite(video.duration) ? video.duration : null,
    rate: video.playbackRate,
    paused: video.paused,
    ended: video.ended,
    seeking: video.seeking
})"""


def _elapsed_playback(page, video, deadline):
    """测量连续实际播放，拒绝快进或播放速率异常导致的虚假增长。"""
    started = time.monotonic()
    previous = video.evaluate(_PLAYER_STATE, timeout=3000)
    played = 0.0
    while time.monotonic() - started < 30 and time.monotonic() + 1 < deadline:
        before = time.monotonic()
        page.wait_for_timeout(1000)
        current = video.evaluate(_PLAYER_STATE, timeout=3000)
        elapsed = time.monotonic() - before
        delta = current["current"] - previous["current"]
        if (0 < delta <= elapsed * 1.3 + 0.3 and not current["seeking"] and
                0.75 <= current["rate"] <= 1.25):
            played += delta
        if played >= 20 or (current["ended"] and played >= 1 and
                            current["duration"] is not None and
                            current["current"] >= current["duration"] - 0.5):
            return True
        previous = current
    return False


def play_video(credentials: dict, bvid: str, *, deadline: float) -> None:
    """仅打开指定 BV 的普通公开站内视频，实际播放后由调用方核验任务。"""
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
        raise BiliError("视频 BV 号无效")
    if deadline - time.monotonic() < 35:
        raise BiliError("本次任务剩余时间不足，不启动播放器")
    if not browser_guard.acquire(blocking=False):
        raise BiliError("浏览器正在执行其他任务，本次未启动播放器")
    visited = False

    def timeout(maximum: int) -> int:
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            raise BiliError("已达到观看任务时间上限", unknown=visited)
        return min(maximum, remaining)

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, timeout=timeout(30_000),
                chromium_sandbox=sys.platform.startswith("linux") and
                os.getenv("PUNCHCARD_CHROME_NO_SANDBOX") != "1",
            )
            try:
                context = browser.new_context()
                # 保留凭证原 Cookie 作用域，不扩大到其他网站或子域。
                cookies = [
                    {**cookie, "secure": True} for cookie in get_cookies(credentials)
                ]
                if cookies:
                    context.add_cookies(cookies)
                page = context.new_page()
                page.set_default_timeout(timeout(10_000))
                visited = True
                response = page.goto(
                    f"https://www.bilibili.com/video/{bvid}",
                    wait_until="domcontentloaded", timeout=timeout(20_000),
                )
                final = urlsplit(page.url)
                if (final.scheme != "https" or final.hostname != "www.bilibili.com"
                        or final.path.rstrip("/") != f"/video/{bvid}"
                        or response is None or response.status >= 400):
                    raise BiliError("视频页面不可用或触发平台限制", unknown=True)
                video = page.locator("video").first
                video.wait_for(state="visible", timeout=timeout(12_000))
                state = video.evaluate(_PLAYER_STATE, timeout=timeout(3000))
                if state["paused"]:
                    video.click(timeout=timeout(5000))
                if not _elapsed_playback(page, video, deadline):
                    raise BiliError("未确认连续实际播放", unknown=True)
            finally:
                browser.close()
    except BiliError:
        raise
    except Exception:
        raise BiliError(
            "播放器无法完成实际观看" if visited else "无法启动浏览器，请检查部署环境",
            unknown=visited,
        ) from None
    finally:
        browser_guard.release()
