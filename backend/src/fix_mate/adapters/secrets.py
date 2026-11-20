"""密钥存储。API Token 这类密钥放在系统钥匙串里(macOS 的「钥匙串访问」),不写进业务库,也不出现在任何接口返回里。

只写不读:界面只能「设置」和「删除」一个密钥,查询只能知道「有没有」,拿不到内容。
首次访问钥匙串时,系统可能弹出授权框,这是正常现象。
"""

from typing import Protocol

import keyring
import keyring.errors

SERVICE = "FixMate"

#: 密钥的名字
JENKINS_TOKEN = "jenkins_token"


class SecretsUnavailable(Exception):
    """系统钥匙串用不了。消息会直接展示给用户。"""


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...

    def has(self, name: str) -> bool: ...


class KeychainSecrets:
    """用系统钥匙串保存。"""

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(SERVICE, name)
        except keyring.errors.KeyringError as e:
            raise SecretsUnavailable(f"无法读取系统钥匙串:{e}") from e

    def set(self, name: str, value: str) -> None:
        try:
            keyring.set_password(SERVICE, name, value)
        except keyring.errors.KeyringError as e:
            raise SecretsUnavailable(f"无法写入系统钥匙串:{e}") from e

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(SERVICE, name)
        except keyring.errors.PasswordDeleteError:
            pass  # 本来就没有
        except keyring.errors.KeyringError as e:
            raise SecretsUnavailable(f"无法修改系统钥匙串:{e}") from e

    def has(self, name: str) -> bool:
        return bool(self.get(name))


class MemorySecrets:
    """只存在内存里。测试用,也用于开发模式(不想弹钥匙串授权框时)。"""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self._data.get(name)

    def set(self, name: str, value: str) -> None:
        self._data[name] = value

    def delete(self, name: str) -> None:
        self._data.pop(name, None)

    def has(self, name: str) -> bool:
        return name in self._data
