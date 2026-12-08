"""事件日志的写入口,以及从日志算出的「今天」的数字。

统计、每日额度都从日志算,不另存计数器:换一天不需要「重置」,时钟拨到明天,今天的数自然就清零了。
"""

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
        self.record(defect.id, ev.ARRIVED)

    def assessed(self, defect_id: str, fixable: bool) -> None:
        self.record(defect_id, ev.ASSESSED, fixable=fixable)

    def ready(self, defect_id: str) -> None:
        self.record(defect_id, ev.READY)

    def resolved(self, defect_id: str, outcome: Outcome) -> None:
        """缺陷有了最终结果。接受没有原因类别,拒绝和跳过有。"""
        category = getattr(outcome, "category", None)
        self.record(defect_id, ev.RESOLVED, outcome=outcome.kind, **({"category": category} if category else {}))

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
