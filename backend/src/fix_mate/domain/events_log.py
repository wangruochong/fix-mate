"""事件日志:每个缺陷每次重要的状态变化记一条。

统计、每日额度(自动处理的个数、花费)都从它算,不再单独存计数器,也就不需要「每天重置」。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

#: 缺陷到达(从飞书拉到、或开发模式里模拟),data: {type, version}。事件时间是 FixMate 看到它的时间
ARRIVED = "arrived"
#: AI 判断完了,data: {fixable: bool}
ASSESSED = "assessed"
#: 方案出来了,进入待审核
READY = "ready"
#: 缺陷有了最终结果,data: {outcome: accepted|rejected|passed, category?: 拒绝或跳过的原因类别}
RESOLVED = "resolved"
#: 用户点了「重新处理」,缺陷重新开始一轮(统计据此把它当成新的一轮,不是两个缺陷)
REPROCESSED = "reprocessed"
#: 已接受的缺陷在飞书上被重新打开,FixMate 自动重新开始一轮(处理方式同 reprocessed:到达时间和已花的钱保留)
REOPENED = "reopened"
#: AI 在飞书评论里 @ 了创建人,data: {mentions: 这个缺陷累计 @ 了几次}
ASKED = "asked"
#: 对方回复了,继续处理
REPLIED = "replied"
#: 用户点了「继续」,缺陷重新排队
RESUMED = "resumed"
#: 处理出错,转给用户
ERROR = "error"
#: 花了一笔 Claude 费用,data: {delta: 美元}
COST = "cost"
#: 自动开始处理(不含置顶和手动继续的),用来数「今天自动处理了几个」
AUTO_STARTED = "auto_started"

EventKind = Literal[
    "arrived",
    "assessed",
    "ready",
    "resolved",
    "asked",
    "replied",
    "resumed",
    "error",
    "cost",
    "auto_started",
    "reprocessed",
    "reopened",
]


class DefectEvent(BaseModel):
    id: int
    defect_id: str
    at: datetime
    kind: EventKind
    data: dict = {}
