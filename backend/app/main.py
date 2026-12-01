"""FastAPI 入口、请求边界及服务生命周期。"""
import asyncio
import logging
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders

from app.api import account_details, accounts, auth, dashboard, jobs, logs, plugins
from app.core.auth import SESSION_COOKIE, cleanup_expired_sessions, get_user_from_token, request_scheme
from app.core.config import env_int, settings
from app.core.database import init_db
from app.core.errors import install_log_filters, redact
from app.core.jobs import reset_jobs
from app.core.maintenance import get_health, maintenance_tick
from app.core.scheduler import acquire_instance_lock, release_instance_lock, scheduler_service
from app.core.service_notify import notify_ready, notify_stopping, notify_watchdog
from app.plugins.registry import registry
from app.services.account_details import AVATAR_HOSTS
from app.services.login_sessions import login_sessions

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# HTTP 客户端 INFO 日志可能包含扫码 key、刷新路径等敏感查询参数。
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
install_log_filters()
logger = logging.getLogger(__name__)

DEV_MODE = os.getenv("PUNCHCARD_DEV_MODE") == "1"
DEV_ORIGINS = ["http://127.0.0.1:5173", "http://localhost:5173"]
MAX_BODY_BYTES = max(65536, min(8 * 1024 * 1024, env_int("PUNCHCARD_MAX_BODY_BYTES", 1024 * 1024)))
MAX_API_REQUESTS = max(4, min(64, env_int("PUNCHCARD_MAX_API_REQUESTS", 32)))
_REQUEST_SLOTS = threading.BoundedSemaphore(MAX_API_REQUESTS)
_BODY_READ_SECONDS = 15
_PUBLIC_API = {
    ("GET", "/api/auth/setup-state"),
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/health"),
}
# 主题初始化脚本的 SHA-256；与 frontend/index.html 同时更新。
_THEME_HASH = "'sha256-DPE+3JxzDngzsaeVEqx1t5slHYveP2y0HjbpY2PRa34='"
# B 站交互登录需要极验 SDK 及动态加载资源，除此之外不允许第三方脚本。
_GEETEST_ORIGINS = "https://*.geetest.com https://*.geevisit.com https://*.geetest.com.cn"
_AVATAR_ORIGINS = " ".join(f"https://{host}" for host in AVATAR_HOSTS) + (
    " https://*.douyinpic.com https://douyinpic.com https://*.douyincdn.com https://douyincdn.com"
    " https://*.byteimg.com https://byteimg.com"
)
_CSP = "; ".join((
    "default-src 'self'",
    f"script-src 'self' {_THEME_HASH} {_GEETEST_ORIGINS}",
    f"style-src 'self' 'unsafe-inline' {_GEETEST_ORIGINS}",
    f"img-src 'self' data: blob: {_GEETEST_ORIGINS} {_AVATAR_ORIGINS}",
    f"font-src 'self' data: {_GEETEST_ORIGINS}",
    f"connect-src 'self' {_GEETEST_ORIGINS}",
    f"media-src 'self' blob: data: {_GEETEST_ORIGINS}",
    f"frame-src {_GEETEST_ORIGINS}",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "form-action 'self'",
))


def _origin(value: str):
    """严格提取 HTTP(S) 源，拒绝异常的用户信息、端口等。"""
    try:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
            return None
        port = url.port or (443 if url.scheme == "https" else 80)
        return url.scheme, url.hostname.lower(), port
    except ValueError:
        return None


def _source_allowed(request: Request) -> bool:
    """拒绝浏览器跨站/跨源写操作；不限制无浏览器来源头的 CLI 客户端。"""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    source = request.headers.get("origin")
    if source is None:
        source = request.headers.get("referer")
    fetch_site = request.headers.get("sec-fetch-site", "")
    if source is None:
        return fetch_site not in ("cross-site", "same-site")
    origin = _origin(source)
    if origin is None:
        return False
    expected = _origin(f"{request_scheme(request)}://{request.url.netloc}")
    return origin == expected or (DEV_MODE and origin in {_origin(o) for o in DEV_ORIGINS})


class RequestLimitMiddleware:
    """在路由读取请求体前限制大小、读取时间及同时处理的 API 请求数。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        api_path = path == "/api" or path.startswith("/api/")

        async def safe_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "same-origin")
                headers.setdefault("X-Frame-Options", "DENY")
                if not DEV_MODE:
                    headers.setdefault("Content-Security-Policy", _CSP)
                if api_path:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        async def reject(status: int, detail: str):
            headers = {"Retry-After": "5"} if status == 503 else None
            await JSONResponse({"detail": detail}, status_code=status, headers=headers)(
                scope, receive, safe_send
            )

        if not api_path:
            await self.app(scope, receive, safe_send)
            return
        if not _REQUEST_SLOTS.acquire(blocking=False):
            await reject(503, "服务繁忙，请稍后再试")
            return
        try:
            headers = Headers(scope=scope)
            limit = min(MAX_BODY_BYTES, 16384) if path.startswith("/api/auth/") else MAX_BODY_BYTES
            if headers.get("content-length") is not None:
                try:
                    size = int(headers["content-length"])
                    if size < 0:
                        raise ValueError()
                except ValueError:
                    await reject(400, "请求体长度无效")
                    return
                if size > limit:
                    await reject(413, "请求体过大")
                    return

            async def read_body():
                data = bytearray()
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return None
                    chunk = message.get("body", b"")
                    if len(data) + len(chunk) > limit:
                        raise OverflowError()
                    data.extend(chunk)
                    if not message.get("more_body", False):
                        return bytes(data)

            try:
                body = await asyncio.wait_for(read_body(), timeout=_BODY_READ_SECONDS)
            except asyncio.TimeoutError:
                await reject(408, "读取请求超时")
                return
            except OverflowError:
                await reject(413, "请求体过大")
                return
            if body is None:
                return
            replayed = False

            async def replay():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            request = Request(scope)
            if not _source_allowed(request):
                await reject(403, "请求来源不受信任")
                return
            await self.app(scope, replay, safe_send)
        finally:
            _REQUEST_SLOTS.release()


async def _periodic_maintenance(stop: asyncio.Event) -> None:
    """定时清理登录会话、过期后台令牌及运行数据。停机时等待当前轮完成。"""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
            return
        except asyncio.TimeoutError:
            pass
        notify_watchdog()
        for task in (login_sessions.cleanup_expired, cleanup_expired_sessions, maintenance_tick):
            if stop.is_set():
                return
            try:
                await run_in_threadpool(task)
            except Exception:
                logger.exception("后台维护任务失败 task=%s", task.__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    acquire_instance_lock()
    stop = asyncio.Event()
    maintenance = None
    try:
        init_db()
        registry.discover()
        scheduler_service.start()
        maintenance = asyncio.create_task(_periodic_maintenance(stop))
        notify_ready()
        yield
    finally:
        notify_stopping()
        try:
            stop.set()
            if maintenance is not None:
                await maintenance
        finally:
            try:
                scheduler_service.shutdown()
            finally:
                try:
                    login_sessions.reset()
                finally:
                    try:
                        reset_jobs(wait=True)
                    finally:
                        release_instance_lock()


app = FastAPI(
    title=settings.app_name, lifespan=lifespan,
    docs_url="/docs" if DEV_MODE else None,
    redoc_url="/redoc" if DEV_MODE else None,
    openapi_url="/openapi.json" if DEV_MODE else None,
)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    """不回显请求值；自定义字段名/校验错误也需要脱敏。"""
    details = [
        {
            "loc": [
                redact(part, 100) if isinstance(part, str) else part
                for part in error.get("loc", ())
            ],
            "msg": redact(error.get("msg", "参数无效"), 200),
            "type": str(error.get("type", "value_error")),
        }
        for error in exc.errors()[:20]
    ]
    return JSONResponse(status_code=422, content={"detail": details})


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    """公开接口使用显式白名单，新增路由默认需要登录。"""
    path = request.url.path
    method = request.method
    if path.startswith("/api/") and (method, path) not in _PUBLIC_API and method != "OPTIONS":
        token = request.cookies.get(SESSION_COOKIE)
        user = await run_in_threadpool(get_user_from_token, token)
        if user is None:
            return JSONResponse({"detail": "未登录或登录已过期"}, status_code=401)
        request.state.user = user
    return await call_next(request)


if DEV_MODE:
    app.add_middleware(
        CORSMiddleware, allow_origins=DEV_ORIGINS,
        allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
    )
app.add_middleware(RequestLimitMiddleware)

app.include_router(auth.router)
app.include_router(plugins.router)
app.include_router(accounts.router)
app.include_router(account_details.router)
app.include_router(jobs.router)
app.include_router(logs.router)
app.include_router(dashboard.router)


@app.get("/api/health")
def health():
    body, status_code = get_health()
    return JSONResponse(body, status_code=status_code)


_frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _frontend_dist.exists():
    _index_html = _frontend_dist / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if full_path == "api" or full_path.startswith("api/") or full_path in {
            "docs", "docs/oauth2-redirect", "redoc", "openapi.json"
        }:
            raise HTTPException(404, "Not Found")
        file = (_frontend_dist / full_path).resolve()
        if full_path and file.is_file() and file.is_relative_to(_frontend_dist):
            return FileResponse(file)
        return FileResponse(_index_html)
