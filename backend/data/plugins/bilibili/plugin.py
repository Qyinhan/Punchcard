"""B 站登录、每日经验任务与账户资料插件。"""

from app.core.errors import KnownPublicError
from app.plugins.base import BasePlugin, CheckinResult, FieldSpec

from .credentials import (
    get_sessdata, merge_login_credentials, merge_manual_credentials, validate_credentials,
)
from .daily import DAILY_FIELDS, get_followings, run_daily, validate_daily_config
from .http_client import BiliError


class BilibiliPlugin(BasePlugin):
    platform = "bilibili"
    name = "哔哩哔哩"
    description = "每日登录、观看、站内分享、按目标投币及经验状态核验"
    accent_color = "#0b7fb8"
    credential_fields = [
        FieldSpec("phone", "登录手机号", required=False, sensitive=False,
                  placeholder="短信登录时填写，可留空"),
        FieldSpec("sessdata", "SESSDATA", type="password", required=False,
                  placeholder="仅登录可使用；其他任务请导入完整 Cookie"),
        FieldSpec("cookie_header", "完整 Cookie", type="textarea", required=False,
                  hint="支持 Cookie 请求头或本站 Cookie JSON 列表；提交后加密保存，不回显。"),
        FieldSpec("refresh_token", "刷新令牌", type="password", required=False,
                  hint="扫码/短信登录将自动保存平台返回的令牌；手工导入时选填对应刷新令牌。"),
    ]
    config_fields = DAILY_FIELDS
    login_supported = True
    login_mode = "qr"
    login_modes = ["qr", "geetest_sms"]
    profile_supported = True
    following_supported = True
    default_schedule_time = "08:00"

    def create_login_session(self, account_id: int, mode: str | None = None):
        if mode in (None, "qr"):
            from .qr_login import QRLoginSession
            return QRLoginSession(account_id)
        if mode == "geetest_sms":
            from .login_session import LoginSession
            return LoginSession(account_id)
        raise ValueError("不支持该登录方式")

    def validate(self, credentials: dict) -> None:
        super().validate(credentials)
        validate_credentials(credentials)

    def validate_config(self, config: dict) -> dict:
        return validate_daily_config(super().validate_config(config))

    merge_manual_credentials = staticmethod(merge_manual_credentials)
    merge_login_credentials = staticmethod(merge_login_credentials)
    _get_sessdata = staticmethod(get_sessdata)

    def prepare_credentials(self, credentials: dict, persist) -> dict:
        from .refresh import prepare_credentials
        return prepare_credentials(credentials, persist)

    def checkin(self, credentials: dict, extra: dict) -> CheckinResult:
        return run_daily(credentials, extra)

    def get_profile(self, credentials: dict, extra: dict) -> dict:
        from .profile import query_profile
        return query_profile(credentials, extra)

    def list_followings(self, credentials: dict) -> dict:
        try:
            return get_followings(credentials)
        except BiliError as exc:
            raise KnownPublicError(
                "platform_login_invalid" if exc.code == -101 else "platform_query_failed"
            ) from None


plugin = BilibiliPlugin()
