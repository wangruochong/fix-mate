"""统计的数据结构,和前端 `web/src/types/stats.ts` 一一对应(`tests/test_contract.py` 会检查没有跑偏)。

和其它对外模型不同:`Stats` 里的 null 是有意义的(「没有可算的数据」),要原样输出,不能像别处那样去掉 None 字段。
"""

from typing import Literal

from pydantic import Field

from fix_mate.domain.models import ApiModel, DefectType, PassCategory, RejectCategory

StatsRange = Literal["7d", "30d", "90d", "all"]
StatOutcome = Literal["accepted", "rejected", "passedByYou", "passedByAi", "passedTimeout", "inProgress"]


class StatRecord(ApiModel):
    """统计的原始记录,一个缺陷一条,从事件日志折叠出来(`services/stats.py` 的 `fold_events`)。时间都是毫秒时间戳。"""

    id: str
    type: DefectType
    version: str
    arrived_at: int
    assessed_at: int | None = None
    fixable: bool | None = None
    ready_at: int | None = None
    resolved_at: int | None = None
    outcome: StatOutcome
    reject_category: RejectCategory | None = None
    pass_category: PassCategory | None = None
    cost: float
    errors: int
    asked: bool
    mentions: int
    resumed: bool


class StatsTotals(ApiModel):
    received: int
    assessed: int
    fixable: int
    with_fix: int
    accepted: int
    rejected: int
    passed_by_you: int
    passed_by_ai: int
    passed_timeout: int
    in_progress: int
    errors: int


class AcceptRate(ApiModel):
    accepted: int
    reviewed: int


class FixableRate(ApiModel):
    fixable: int
    assessed: int


class StatsCost(ApiModel):
    total: float
    per_accepted: float | None
    per_defect: float | None


class StatsDurations(ApiModel):
    to_ready_median_min: float | None
    review_wait_median_min: float | None
    to_accepted_median_min: float | None


class FunnelStep(ApiModel):
    key: Literal["received", "fixable", "withFix", "accepted"]
    label: str
    count: int


class BreakdownItem(ApiModel):
    key: StatOutcome
    label: str
    count: int


class WeekBucket(ApiModel):
    week_start: str
    received: int
    accepted: int
    rejected: int
    skipped: int
    other: int


class TypeStat(ApiModel):
    type: DefectType
    received: int
    accepted: int
    reviewed: int
    avg_cost: float


class RejectReason(ApiModel):
    category: RejectCategory
    count: int


class SkipReason(ApiModel):
    category: PassCategory
    count: int


class WaitingStats(ApiModel):
    asked: int
    avg_mentions: float | None
    resumed: int
    timed_out: int


class Stats(ApiModel):
    range: StatsRange
    #: 范围起止(ISO 时间)
    from_: str = Field(alias="from")
    to: str
    #: 可以按它筛选的规划版本(不受当前筛选影响),新的在前
    versions: list[str]
    #: 当前筛选的版本,没有表示全部
    version: str | None = None
    totals: StatsTotals
    accept_rate: AcceptRate
    fixable_rate: FixableRate
    cost: StatsCost
    durations: StatsDurations
    funnel: list[FunnelStep]
    breakdown: list[BreakdownItem]
    weekly: list[WeekBucket]
    by_type: list[TypeStat]
    reject_reasons: list[RejectReason]
    skip_reasons: list[SkipReason]
    waiting: WaitingStats

    def to_json(self) -> dict:
        """camelCase;只去掉没有筛选版本时的 `version`,其它 null 照常输出(前端的类型里它们是 `number | null`)。"""
        data = self.model_dump(mode="json", by_alias=True)
        if self.version is None:
            del data["version"]
        return data
