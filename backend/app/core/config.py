"""
应用全局配置模块。

负责加载环境变量、初始化基础目录结构及处理时区设定，为其他模块提供
单一事实来源的配置对象（``settings``）。
"""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# 项目根目录（backend/）；data 目录集中存放数据库、密钥与用户插件
BASE_DIR = Path(__file__).resolve().parent.parent.parent
# PUNCHCARD_DATA_DIR 只用于把数据（数据库/密钥/插件）指向别处，典型场景是测试隔离：
# 测试进程必须在 import 本模块之前把它设成临时目录，否则会读到真实密钥与数据库。
DATA_DIR = Path(os.getenv("PUNCHCARD_DATA_DIR") or (BASE_DIR / "data")).resolve()
DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
# 用户安装的插件目录（把插件文件夹放进来，重启或点"重新加载"即生效）
PLUGINS_DIR = DATA_DIR / "plugins"
PLUGINS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)

# 调度与统计统一使用的时区（Windows 需 tzdata 包提供 IANA 时区数据）
TIMEZONE = ZoneInfo(os.getenv("PUNCHCARD_TZ", "Asia/Shanghai"))


def now() -> datetime:
    """返回配置时区下的当前时间。

    返回值为 naive datetime（不带 tzinfo），与数据库中的 DateTime 列保持
    一致，避免时区感知/不感知混用引发比较异常。

    Returns:
        配置时区下的当前时间（naive datetime）。
    """
    return datetime.now(TIMEZONE).replace(tzinfo=None)


def env_int(name: str, default: int) -> int:
    """读取整数环境变量；缺失或非法时回退默认值。

    配置写错不应该让整个服务起不来：调度参数都有安全默认值，
    非法值按默认值处理即可（实际生效值会在调度状态接口里体现）。

    Args:
        name: 环境变量名。
        default: 缺失或非法时使用的默认值。

    Returns:
        解析出的整数。
    """
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class Settings:
    """配置管理类，集中存储系统运行所需的各类参数。

    所有配置均来自环境变量并带合理默认值，避免配置散落各处。
    """

    app_name: str = "PunchCard"
    # 默认仅监听本机回环；需局域网访问时通过 PUNCHCARD_HOST=0.0.0.0 显式开启
    host: str = os.getenv("PUNCHCARD_HOST", "127.0.0.1")
    port: int = env_int("PUNCHCARD_PORT", 8000)
    database_url: str = os.getenv(
        "PUNCHCARD_DATABASE_URL", f"sqlite:///{DATA_DIR / 'punchcard.db'}"
    )
    # 凭证加密用密钥；未设置时会在 data 目录生成并持久化一个随机密钥
    secret_key: str = os.getenv("PUNCHCARD_SECRET_KEY", "")
    data_dir: Path = DATA_DIR
    # 错过计划时间后的补执行窗口（分钟）。超过窗口只在当日记录一次跳过原因，
    # 不会在深夜把清晨的任务补发出去。
    catch_up_minutes: int = env_int("PUNCHCARD_CATCH_UP_MINUTES", 360)
    # 单次签到的租约时长（秒）：超过该时长仍未释放的 lock 视为执行者已崩溃
    run_lease_seconds: int = env_int("PUNCHCARD_RUN_LEASE_SECONDS", 900)
    # 同时执行的外部任务上限（Playwright/HTTP 都是资源密集型）
    max_concurrent_runs: int = env_int("PUNCHCARD_MAX_CONCURRENT_RUNS", 2)


settings = Settings()
