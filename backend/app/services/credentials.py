"""凭证加解密辅助：读路径可降级，写路径必须失败关闭。

历史实现里 ``_decrypt_safe`` 在解密失败时返回 ``{}``，随后「合并更新」会把
空字典当作基线写回，等于把用户原有密文抹成空。这里把两种语义分开：

- 读（列表/详情展示）：允许降级，但额外返回 ``decryptable=False`` 让前端提示；
- 写（更新凭证、保存登录 Cookie）：不允许降级，拿不到既有凭证就拒绝写入，
  旧密文原样保留，由用户显式选择 ``replace_credentials`` 才能整体覆盖。
"""
import logging

from cryptography.fernet import InvalidToken

from app.core.security import decrypt_json

logger = logging.getLogger(__name__)


class CredentialsUnreadable(RuntimeError):
    """既有凭证密文无法用当前密钥解密（密钥变更或数据损坏）。"""


class CredentialPreparationError(RuntimeError):
    """插件准备/更新凭证失败；只传递安全文案与是否允许定时重试。"""

    def __init__(self, message: str, *, retryable: bool = True, uncertain: bool = False):
        super().__init__(message)
        self.public_message = message
        self.retryable = retryable
        self.status = "unknown" if uncertain else "failed"


def read_credentials(raw: str) -> tuple[dict, bool]:
    """解密凭证，返回 ``(内容, 是否可解密)``；失败时内容为空字典。

    Args:
        raw: 数据库中的密文字符串。

    Returns:
        ``(credentials, decryptable)``。空密文视为空凭证且可解密。
    """
    if not raw:
        return {}, True
    try:
        data = decrypt_json(raw)
    except (InvalidToken, ValueError, TypeError):
        return {}, False
    # 密文虽可解密，但 JSON 根节点不是对象也属于损坏的凭证格式。
    # 写路径必须拒绝合并，而不是把它当成空凭证覆盖。
    if not isinstance(data, dict):
        return {}, False
    return data, True


def require_credentials(raw: str) -> dict:
    """解密凭证用于写入合并；无法解密时抛出 :class:`CredentialsUnreadable`。

    Args:
        raw: 数据库中的密文字符串。

    Returns:
        解密后的凭证字典。

    Raises:
        CredentialsUnreadable: 密文存在但无法解密。
    """
    creds, ok = read_credentials(raw)
    if not ok:
        raise CredentialsUnreadable("已保存的凭证无法解密")
    return creds
