"""仅用于抖音扫码登录的 Chromium 配置及 Cookie 格式校验。"""

import os
import re
import sys
from urllib.parse import urlsplit

from app.core.plugin_resources import browser_guard

# Cookie name 合法字符集（RFC 6265）
_COOKIE_NAME_INVALID = re.compile(r'[\x00-\x1f\x7f\s()<>@,;:\\"\/\[\]?={}]')
_COOKIE_MAX_NAME_LEN = 256
_COOKIE_MAX_VALUE_LEN = 4096


def _launch_kwargs() -> dict:
    """Linux 默认开启 Chromium 沙箱；仅显式设置兼容开关才关闭。"""
    no_sandbox = os.getenv("PUNCHCARD_CHROME_NO_SANDBOX") == "1"
    kwargs: dict = {
        "headless": True,
        "chromium_sandbox": sys.platform.startswith("linux") and not no_sandbox,
        "timeout": 30_000,
        "args": ["--disable-blink-features=AutomationControlled"],
    }
    if no_sandbox:
        kwargs["args"] += ["--no-sandbox", "--disable-dev-shm-usage"]
    return kwargs


# 伪装成真实 Chrome，降低被识别为自动化浏览器的概率
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {} };
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
Object.defineProperty(navigator, 'plugins', { get: () => [
  { name: 'Chrome PDF Plugin' }, { name: 'Chrome PDF Viewer' }, { name: 'Native Client' }
] });
Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 0 });
"""


def _new_context(browser):
    """创建带反检测伪装的新上下文（真实 UA + 隐藏自动化特征）。"""
    ctx = browser.new_context(
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1400, "height": 900},
        user_agent=CHROME_UA,
    )
    ctx.add_init_script(_STEALTH_JS)
    return ctx


def _douyin_host(host: str) -> bool:
    host = host.lower().lstrip(".")
    return host == "douyin.com" or host.endswith(".douyin.com")


def validate_cookie_list(cookies: list[dict]) -> list[dict]:
    """只允许格式正常且属于抖音域的 Cookie，不复制其他站点凭证。"""
    valid = []
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        if not isinstance(name, str) or not isinstance(value, str) or not name:
            continue
        if _COOKIE_NAME_INVALID.search(name) or len(name) > _COOKIE_MAX_NAME_LEN:
            continue
        if len(value) > _COOKIE_MAX_VALUE_LEN or any(ord(c) < 32 or ord(c) == 127 for c in value):
            continue

        clean = {"name": name, "value": value}
        domain = cookie.get("domain")
        if isinstance(domain, str) and _douyin_host(domain):
            path = cookie.get("path", "/")
            if not isinstance(path, str) or not path.startswith("/"):
                continue
            clean.update(domain=domain, path=path)
        elif not domain and isinstance(cookie.get("url"), str):
            try:
                url = urlsplit(cookie["url"])
                if (
                    url.scheme != "https" or not url.hostname or not _douyin_host(url.hostname)
                    or url.username or url.password
                ):
                    continue
            except ValueError:
                continue
            clean["url"] = cookie["url"]
        else:
            continue

        # Playwright 仅接受以下属性；忽略浏览器导出的其他元数据。
        for key in ("httpOnly", "secure"):
            if isinstance(cookie.get(key), bool):
                clean[key] = cookie[key]
        expires = cookie.get("expires")
        if isinstance(expires, (float, int)) and not isinstance(expires, bool):
            if -1 <= expires <= 253402300799:
                clean["expires"] = expires
        if cookie.get("sameSite") in ("Strict", "Lax", "None"):
            clean["sameSite"] = cookie["sameSite"]
        valid.append(clean)
    return valid


def sanitize_cookies(cookies: list[dict]) -> list[dict]:
    """兼容登录会话的 Cookie 保存接口。"""
    return validate_cookie_list(cookies)
