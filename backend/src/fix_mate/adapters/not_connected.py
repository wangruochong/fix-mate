"""还没有真实实现的外部系统。调用它们会明确报错,而不是悄悄什么都不做。

飞书和 Jenkins 的真实接入还没有完成(缺它们的接口细节)。在那之前,生产模式用这里的实现:
轮询器不会启动,点「接受」会在做任何事之前被拦下(见 GraphAccepter 的 unavailable_reason),不会出现
「已经 push 了,打包却失败」的半成品。
"""

from fix_mate.domain.models import Defect


class NotConnected(Exception):
    """这个外部系统还没有接入。"""


class NotConnectedFeishu:
    async def fetch_assigned(self) -> list[Defect]:
        raise NotConnected("飞书尚未接入")

    async def mark_resolved(self, defect_id: str) -> None:
        raise NotConnected("飞书尚未接入")

    async def comment(self, defect_id: str, text: str) -> None:
        raise NotConnected("飞书尚未接入")


class NotConnectedJenkins:
    async def build_ota(self, commit: str) -> str:
        raise NotConnected("Jenkins 尚未接入")


#: 接受流程被前置拦下时给用户的提示
ACCEPT_UNAVAILABLE = "Jenkins 和飞书还没有接入,暂时不能接受方案。你可以先审核 AI 的修复,接入之后再接受。"
