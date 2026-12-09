"""事件日志的写入口,以及从日志算出的「今天」的数字。

统计、每日额度都从日志算,不另存计数器:换一天不需要「重置」,时钟拨到明天,今天的数自然就清零了。
"""

from datetime import datetime

from fix_mate.clock import Clock
from fix_mate.domain import events_log as ev
from fix_mate.domain.models import Defect, Outcome
from fix_mate.store.repository import Repository


class Recorder:
    def __init__(self, repo: Repository, clock: Clock):
        self._repo = repo
        self._clock = clock

    def record(self, defect_id: str, kind: str, **data) -> None:
        self._repo.add_event(defect_id, self._clock.now(), kind, data)

    # ---------------------------------------------------------------- 写

    def arrived(self, defect: Defect) -> None:
        """记下类型和版本:统计只靠日志算,日志要自己说得清这个缺陷是什么。到达时间就是现在(用户看到它的时间)。"""
        self.record(defect.id, ev.ARRIVED, type=defect.type, version=defect.version)

    def assessed(self, defect_id: str, fixable: bool | None) -> None:
        """AI 判断完了。信息不足时没有「能不能修」的结论(fixable 为 None),事件里就不带这个字段。"""
        self.record(defect_id, ev.ASSESSED, **({} if fixable is None else {"fixable": fixable}))

    def ready(self, defect_id: str) -> None:
        self.record(defect_id, ev.READY)

    def resolved(self, defect_id: str, outcome: Outcome) -> None:
        """缺陷有了最终结果。接受没有原因类别,拒绝和跳过有。"""
        category = getattr(outcome, "category", None)
        self.record(defect_id, ev.RESOLVED, outcome=outcome.kind, **({"category": category} if category else {}))

    def reprocessed(self, defect_id: str) -> None:
        """用户点了「重新处理」:统计里这个缺陷重新开始一轮(到达时间和已花的钱保留)。"""
        self.record(defect_id, ev.REPROCESSED)

    def reopened(self, defect_id: str) -> None:
        """已接受的缺陷在飞书上被重新打开,自动开了新的一轮:统计里和重新处理一样,重新开始一轮。"""
        self.record(defect_id, ev.REOPENED)

    def asked(self, defect_id: str, mentions: int, *, nudge: bool = False) -> None:
        """AI 在评论区 @ 了创建人。mentions 是这个缺陷累计 @ 了几次;nudge 表示这次是「催一下」(统计不看它,
        用来限制 24 小时内只能催一次,事件日志重启后还在)。"""
        self.record(defect_id, ev.ASKED, mentions=mentions, **({"nudge": True} if nudge else {}))

    def last_nudge(self, defect_id: str, since: datetime) -> datetime | None:
        """这个缺陷在 since 之后最近一次催一下的时间。"""
        nudges = [
            e.at for e in self._repo.events_since(since, [ev.ASKED]) if e.defect_id == defect_id and e.data.get("nudge")
        ]
        return max(nudges, default=None)

    def replied(self, defect_id: str) -> None:
        self.record(defect_id, ev.REPLIED)

    def error(self, defect_id: str) -> None:
        self.record(defect_id, ev.ERROR)

    def resumed(self, defect_id: str) -> None:
        self.record(defect_id, ev.RESUMED)

    def auto_started(self, defect_id: str) -> None:
        self.record(defect_id, ev.AUTO_STARTED)

    def cost(self, defect_id: str, delta: float) -> None:
        self.record(defect_id, ev.COST, delta=delta)

    # ---------------------------------------------------------------- 今天(本地自然日)

    def auto_today(self) -> int:
        """今天已自动开始处理的缺陷数。"""
        return len(self._repo.events_since(self._clock.day_start(), [ev.AUTO_STARTED]))

    def cost_today(self) -> float:
        """今天花在 Claude 上的费用(美元),所有缺陷合计。"""
        events = self._repo.events_since(self._clock.day_start(), [ev.COST])
        return sum(float(e.data.get("delta", 0)) for e in events)
