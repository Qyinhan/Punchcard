"""测试夹具：任何 import app 之前必须完成数据目录/密钥/数据库的隔离。

旧版 ``backend/smoke_test.py`` 会直接删改真实数据库里的 users/sessions 并安装
插件。这里把隔离做成**前置条件**而不是约定：

1. conftest 在模块级（早于任何 app 导入）把 ``PUNCHCARD_DATA_DIR`` 指向临时目录；
2. 数据库、Fernet 密钥、插件目录因此全部落在临时目录中；
3. ``assert_isolated`` 在每个用例前校验，路径若指向真实 ``backend/data`` 直接失败。
"""
import os
import sys
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

# 临时根目录放在仓库内：沙箱/受限环境下系统临时目录可能不可写，
# 而测试只需要一个「与真实 data 无关」的可写位置。
_PYTEST_TMP_ROOT = Path(__file__).resolve().parents[1] / ".pytest-tmp"
_PYTEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
# 不用 tempfile.mkdtemp：它会以私有模式建目录，在某些受限环境里创建后自身
# 都无法访问（WinError 5）。这里自己拼一个唯一目录名。
_TEST_ROOT = _PYTEST_TMP_ROOT / f"run-{os.getpid()}-{int(time.time() * 1000)}"
_TEST_ROOT.mkdir(parents=True, exist_ok=True)
_DATA_DIR = _TEST_ROOT / "data"
_PLUGINS_DIR = _DATA_DIR / "plugins"
_PLUGINS_DIR.mkdir(parents=True, exist_ok=True)

# ---- 必须在导入 app.* 之前完成（config/security 在导入时读取环境变量）----
os.environ["PUNCHCARD_DATA_DIR"] = str(_DATA_DIR)
os.environ["PUNCHCARD_DATABASE_URL"] = f"sqlite:///{(_DATA_DIR / 'test.db').as_posix()}"
os.environ["PUNCHCARD_SECRET_KEY"] = Fernet.generate_key().decode()
os.environ.pop("PUNCHCARD_TRUSTED_PROXY", None)
os.environ.pop("PUNCHCARD_COOKIE_SECURE", None)
# 让后台线程池与补执行窗口在测试中保持确定
os.environ.setdefault("PUNCHCARD_CATCH_UP_MINUTES", "360")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FAKE_PLUGIN_SOURCE = '''
"""测试用平台插件：所有外部行为由测试注入的 hook 决定，不访问任何网络。"""
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec


class FakePlugin(BasePlugin):
    platform = "fake"
    name = "测试平台"
    description = "仅用于自动化测试"
    credential_fields = [
        FieldSpec(key="username", label="用户名", required=True, sensitive=False),
        FieldSpec(key="token", label="令牌", required=True, sensitive=True),
    ]
    config_fields = [
        FieldSpec(key="note", label="备注", required=False, sensitive=False, default=""),
        FieldSpec(
            key="retries",
            label="重试次数",
            type="number",
            required=False,
            sensitive=False,
            default=1,
        ),
        FieldSpec(
            key="mode",
            label="执行模式",
            type="select",
            required=False,
            sensitive=False,
            default="default",
            options=[{"label": "默认", "value": "default"}, {"label": "快速", "value": "fast"}],
        ),
        FieldSpec(
            key="notify",
            label="失败通知",
            type="switch",
            required=False,
            sensitive=False,
            default=False,
        ),
        FieldSpec(
            key="channels",
            label="通知渠道",
            type="multiselect",
            required=False,
            sensitive=False,
            default=[],
            options=[{"label": "邮件", "value": "email"}, {"label": "Webhook", "value": "webhook"}],
        ),
    ]
    login_supported = True
    login_mode = "qr"
    friends_supported = True
    default_schedule_time = "08:00"

    # 测试在运行时替换这些属性来控制行为
    checkin_hook = None
    friends_hook = None
    session_factory = None

    def checkin(self, credentials, extra):
        if self.checkin_hook is not None:
            return self.checkin_hook(credentials, extra)
        return CheckinResult(True, "fake ok")

    def list_friends(self, credentials):
        if self.friends_hook is not None:
            return self.friends_hook(credentials)
        return ["好友A", "好友B"]

    def create_login_session(self, account_id):
        if self.session_factory is None:
            raise RuntimeError("测试未配置登录会话")
        return self.session_factory(account_id)


plugin = FakePlugin()
'''


def _write_fake_plugin() -> None:
    """把测试插件写入隔离的插件目录（应用启动时会扫描到它）。"""
    target = _PLUGINS_DIR / "fake"
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.py").write_text(FAKE_PLUGIN_SOURCE, encoding="utf-8")


_write_fake_plugin()

from fastapi.testclient import TestClient  # noqa: E402

from app.core.scheduler import SchedulerService  # noqa: E402


def _start_without_background_tick(self) -> None:
    """启动执行器但不开启每分钟的后台扫描。

    测试需要一个确定的时钟：调度逻辑通过直接调用 ``_scan_once`` 驱动，
    否则后台 tick 会在用例之间引入难以复现的竞态。
    """
    from app.core.scheduler import _BoundedRunner

    self._runner = _BoundedRunner(2, 32)


# 必须在创建 TestClient（触发 lifespan）之前替换
SchedulerService.start = _start_without_background_tick


def _real_data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "backend" / "data"


@pytest.fixture(autouse=True)
def assert_isolated() -> None:
    """每个用例前确认测试进程没有指向真实数据目录。"""
    from app.core.config import DATA_DIR, PLUGINS_DIR, settings

    real = _real_data_dir().resolve()
    assert Path(DATA_DIR).resolve() != real, "测试不得使用真实数据目录"
    assert Path(PLUGINS_DIR).resolve() != real / "plugins", "测试不得使用真实插件目录"
    db_path = settings.database_url.removeprefix("sqlite:///")
    assert Path(db_path).resolve() != real / "punchcard.db", "测试不得使用真实数据库"


@pytest.fixture(autouse=True)
def clean_state(assert_isolated):
    """每个用例前重建表并清空进程内状态，保证用例之间互不影响。"""
    from app.core.database import Base, engine
    from app.core.jobs import reset_jobs
    from app.services.login_sessions import login_sessions

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    login_sessions.reset()
    reset_jobs()
    fake = _fake_plugin()
    if fake is not None:
        fake.checkin_hook = None
        fake.friends_hook = None
        fake.session_factory = None
    yield
    login_sessions.reset()
    reset_jobs()


def _fake_plugin():
    """返回已加载的测试插件；未加载时返回 None。"""
    from app.plugins.registry import registry

    try:
        return registry.get("fake")
    except ValueError:
        return None


@pytest.fixture()
def fake_plugin():
    """测试插件实例（可直接替换 hook）。"""
    plugin = _fake_plugin()
    assert plugin is not None, "测试插件未加载"
    return plugin


@pytest.fixture()
def client():
    """带 lifespan 的 TestClient（每个用例独立 Cookie 会话）。"""
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def admin_client(client):
    """已完成管理员初始化并登录的客户端。"""
    response = client.post(
        "/api/auth/setup", json={"username": "admin", "password": "test-password-123"}
    )
    assert response.status_code == 200, response.text
    return client


def create_account(client, **overrides) -> dict:
    """通过 API 建一个测试账户，返回响应体。"""
    payload = {
        "platform": "fake",
        "name": "测试账户",
        "credentials": {"username": "alice", "token": "secret-token"},
        "schedule_time": "08:00",
    }
    payload.update(overrides)
    response = client.post("/api/accounts", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture()
def make_account(admin_client):
    """返回一个「建账户」函数，便于单个用例创建多个账户。"""

    def _make(**overrides) -> dict:
        return create_account(admin_client, **overrides)

    return _make


@pytest.fixture()
def account(admin_client) -> dict:
    """管理员名下已存在的一个测试账户。"""
    return create_account(admin_client)
