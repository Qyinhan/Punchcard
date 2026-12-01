"""平台插件管理 API 路由：列表、启停、重新扫描与加载诊断。

不提供 Web 上传安装 / 卸载：插件是会被执行的 Python 代码，应由有服务器文件
权限的管理员放到 ``backend/data/plugins/`` 下。接口只负责展示与启停。
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool
from sqlalchemy import func, select

from app.core.database import session_scope
from app.models import Account, Plugin
from app.plugins.registry import ReloadLimitError, registry

router = APIRouter(prefix="/api/plugins", tags=["plugins"])


class PluginEnabledPayload(BaseModel):
    """严格的启停参数，拒绝把字符串 ``'false'`` 误当成 True。"""

    enabled: StrictBool


def _require_platform(platform: str) -> None:
    """平台未注册时统一返回 404。"""
    if not registry.has(platform):
        raise HTTPException(404, f"平台不存在: {platform}")


def _orphans() -> list[dict]:
    """返回「数据库有记录、但当前没有加载到插件代码」的平台。

    这类平台不可执行，但账户、凭证与历史记录都保留；重新放回兼容插件并重新
    扫描后即可恢复。列表用于在平台页给出明确的恢复指引。
    """
    loaded = {plugin.platform for plugin in registry.all()}
    with session_scope() as db:
        rows = db.execute(select(Plugin)).scalars().all()
        counts = dict(
            db.execute(select(Account.platform, func.count()).group_by(Account.platform)).all()
        )
    return [
        {
            "platform": row.platform,
            "name": row.name,
            "enabled": bool(row.enabled),
            "account_count": int(counts.get(row.platform, 0)),
            "state": registry.availability(row.platform),
        }
        for row in rows
        if row.platform not in loaded
    ]


@router.get("")
def list_plugins() -> list[dict]:
    """返回所有已加载的平台插件及其字段定义、启用状态。"""
    return registry.describe_all()


@router.get("/diagnostics")
def plugin_diagnostics() -> dict:
    """返回插件目录、本次扫描的加载失败信息与残留平台记录（供管理页排障）。"""
    return {
        "plugins_dir": registry.plugin_dir(),
        "load_errors": registry.load_errors(),
        "orphans": _orphans(),
    }


@router.put("/{platform}")
def set_plugin_enabled(platform: str, payload: PluginEnabledPayload) -> dict:
    """启用 / 停用插件。

    停用后该平台不可新建账户，也不会再自动签到；已保存的配置与凭证保留。
    """
    _require_platform(platform)
    registry.set_enabled(platform, payload.enabled)
    return {"platform": platform, "enabled": payload.enabled}


@router.post("/reload")
def reload_plugins() -> dict:
    """重新扫描插件目录。

    扫描失败不会清空已加载的插件，也不会删除数据库中的启停记录。
    """
    try:
        registry.reload()
    except ReloadLimitError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"ok": True, "load_errors": registry.load_errors()}
