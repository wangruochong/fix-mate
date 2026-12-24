"""统计:把事件日志折叠成每个缺陷一条记录,再汇总成统计页的数据。

`compute_stats` 是前端 `web/src/lib/stats.ts` 里 `computeStats` 的 Python 版,**口径必须一致**:
`web/src/lib/stats-cases.json` 是两边共用的一组用例,前端 vitest 和后端 pytest 都按它检查,谁改了口径谁就会失败。
纯函数,不碰数据库和时钟(「现在」和时区都由调用方传入)。
"""

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, time, timedelta, tzinfo

from fix_mate.domain import events_log as ev
from fix_mate.domain.events_log import DefectEvent
from fix_mate.domain.models import USER_PASS_CATEGORY_LABEL
from fix_mate.domain.stats import (
    AcceptRate,
    BreakdownItem,
    FixableRate,
    FunnelStep,
    RejectReason,
    SkipReason,
    StatOutcome,
    StatRecord,
    Stats,
    StatsCost,
    StatsDurations,
    StatsRange,
    StatsTotals,
    TypeStat,
    WaitingStats,
    WeekBucket,
)

MIN = 60_000
DAY = 24 * 60 * MIN
RANGE_DAYS = {"7d": 7, "30d": 30, "90d": 90}

OUTCOME_LABEL: dict[StatOutcome, str] = {
    "accepted": "已接受",
    "rejected": "已拒绝",
    "passedByYou": "你跳过的",
    "passedByAi": "系统自动跳过(AI 判断不是代码问题,或飞书里已不在你手上)",
    "passedTimeout": "问了没等到回复,自动跳过",
    "inProgress": "还在处理中",
}


# ---------------------------------------------------------------- 事件日志 → 记录


def _ms(at: datetime) -> int:
    return round(at.timestamp() * 1000)


def _outcome_of(data: dict) -> tuple[StatOutcome, str | None, str | None]:
    """resolved 事件 → (统计用的结果, 拒绝类别, 跳过类别)。

    跳过分三种,由类别决定(系统自动跳过的类别和用户可选的互不相交):用户选的是「你跳过的」,
    ai_unfixable 是 AI 判断不是代码问题,其余(ask_exhausted、timeout)是问了没等到回复。
    gone(飞书里已不在你的待处理里)既不是你跳的、也不是等回复超时,归入系统自动跳过的 passedByAi,
    免得被算进「问了没等到回复」。
    """
    kind, category = data.get("outcome"), data.get("category")
    if kind == "accepted":
        return "accepted", None, None
    if kind == "rejected":
        return "rejected", category, None
    if category in ("ai_unfixable", "gone"):
        return "passedByAi", None, category
    if category is None or category in USER_PASS_CATEGORY_LABEL:
        return "passedByYou", None, category
    return "passedTimeout", None, category


class _Fold:
    """一个缺陷的折叠过程。重新处理会清掉处理结果、重新开始一轮,但到达时间和已经花掉的钱保留。"""

    def __init__(self, defect_id: str, data: dict, at: datetime):
        self.id = defect_id
        self.type = data["type"]
        self.version = data["version"]
        self.arrived_at = _ms(at)
        self.cost = 0.0
        self.reset()

    def reset(self) -> None:
        self.assessed_at: int | None = None
        self.fixable: bool | None = None
        self.ready_at: int | None = None
        self.resolved_at: int | None = None
        self.outcome: StatOutcome = "inProgress"
        self.reject_category: str | None = None
        self.pass_category: str | None = None
        self.errors = 0
        self.asked = False
        self.mentions = 0
        self.resumed = False

    def apply(self, event: DefectEvent) -> None:
        at, data = _ms(event.at), event.data
        match event.kind:
            case "assessed":
                if self.assessed_at is None:  # 等到回复后会再判断一次,以第一次为准
                    # 信息不足时没有「能不能修」的结论,事件里没有 fixable,统计里也就没有
                    self.assessed_at = at
                    self.fixable = bool(data["fixable"]) if "fixable" in data else None
            case "ready":
                if self.ready_at is None:
                    self.ready_at = at
            case "resolved":
                self.resolved_at = at
                self.outcome, self.reject_category, self.pass_category = _outcome_of(data)
            case "asked":
                self.asked = True
                self.mentions = max(self.mentions, int(data.get("mentions", 0)))
            case "replied":
                self.resumed = True
            case "resumed":
                # 用户点了「继续」:问过之后点的是「不等了」,算继续处理;其它情况(出错后继续)和等待无关
                self.resumed = self.resumed or self.asked
            case "error":
                self.errors += 1
            case "cost":
                self.cost += float(data.get("delta", 0))
            case "reprocessed" | "reopened":
                self.reset()

    def record(self) -> StatRecord:
        return StatRecord(
            id=self.id,
            type=self.type,
            version=self.version,
            arrived_at=self.arrived_at,
            assessed_at=self.assessed_at,
            fixable=self.fixable,
            ready_at=self.ready_at,
            resolved_at=self.resolved_at,
            outcome=self.outcome,
            reject_category=self.reject_category,  # type: ignore[arg-type]
            pass_category=self.pass_category,  # type: ignore[arg-type]
            cost=self.cost,
            errors=self.errors,
            asked=self.asked,
            mentions=self.mentions,
            resumed=self.resumed,
        )


def fold_events(events: Iterable[DefectEvent]) -> list[StatRecord]:
    """把事件日志折叠成每个缺陷一条统计记录(按到达的先后)。

    只看 `arrived` 记过类型和版本的缺陷:没有到达事件的(演示数据、日志之前的老缺陷)信息不全,不统计。
    """
    folds: dict[str, _Fold] = {}
    historical: list[StatRecord] = []
    for event in sorted(events, key=lambda e: (e.at, e.id)):
        if event.kind == ev.ARRIVED:
            if event.defect_id not in folds and "type" in event.data and "version" in event.data:
                folds[event.defect_id] = _Fold(event.defect_id, event.data, event.at)
        elif event.kind == ev.REOPENED and event.data.get("archived"):
            if (fold := folds.get(event.defect_id)) is not None:
                historical.append(fold.record())
            folds[event.defect_id] = _Fold(event.defect_id, event.data, event.at)
        elif (fold := folds.get(event.defect_id)) is not None:
            fold.apply(event)
    return [*historical, *(f.record() for f in folds.values())]


# ---------------------------------------------------------------- 记录 → 统计


def median(values: list[float]) -> float | None:
    """中位数。空列表返回 None。"""
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def week_start(ms: float, tz: tzinfo | None = None) -> int:
    """这一天所在那一周的周一零点(tz 的本地时间;不传就是机器的本地时区)。"""
    local = datetime.fromtimestamp(ms / 1000, tz)
    monday = datetime.combine(local.date() - timedelta(days=local.weekday()), time.min, tzinfo=local.tzinfo)
    return round(monday.timestamp() * 1000)


def _iso(ms: float) -> str:
    """和 JavaScript 的 `new Date(ms).toISOString()` 同一种格式:毫秒精度、以 Z 结尾。"""
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _version_key(version: str) -> list[tuple[int, int, str]]:
    """版本号的自然排序键(数字段按数值比,如 v3.10 大于 v3.9),对应前端的 `localeCompare(..., {numeric: true})`。"""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", version) if p]


def _ratio(n: float, d: float) -> float | None:
    return None if d == 0 else n / d


def _to_min(ms: float | None) -> float | None:
    return None if ms is None else ms / MIN


def _count_by(items: Iterable[str | None]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for k in items:
        if k:
            counts[k] = counts.get(k, 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])  # 稳定排序:个数相同的保持先出现的在前


def _total(values: Iterable[float]) -> float:
    total = 0.0
    for v in values:  # 逐个相加:内置 sum 对浮点数用了补偿求和,和前端的 reduce 结果会有细微差别
        total += v
    return total


def compute_stats(
    records: list[StatRecord],
    *,
    range: StatsRange,
    now: int,
    version: str | None = None,
    tz: tzinfo | None = None,
) -> Stats:
    """从原始记录汇总出统计页的数据。范围按缺陷**到达**的时间;版本筛选只影响数字,不影响可选的版本列表。

    now 是毫秒时间戳;tz 决定「一周从周一开始」按哪个时区算,不传就是机器的本地时区。
    """
    earliest = min([now, *(r.arrived_at for r in records)])
    from_ = earliest if range == "all" else now - RANGE_DAYS[range] * DAY
    versions = sorted({r.version for r in records}, key=_version_key, reverse=True)
    rs = [r for r in records if from_ <= r.arrived_at <= now and (not version or r.version == version)]

    def count(test: Callable[[StatRecord], bool]) -> int:
        return sum(1 for r in rs if test(r))

    def by(outcome: StatOutcome) -> int:
        return count(lambda r: r.outcome == outcome)

    totals = StatsTotals(
        received=len(rs),
        assessed=count(lambda r: r.assessed_at is not None),
        fixable=count(lambda r: r.fixable is True),
        with_fix=count(lambda r: r.ready_at is not None),
        accepted=by("accepted"),
        rejected=by("rejected"),
        passed_by_you=by("passedByYou"),
        passed_by_ai=by("passedByAi"),
        passed_timeout=by("passedTimeout"),
        in_progress=by("inProgress"),
        errors=sum(r.errors for r in rs),
    )

    def reviewed(r: StatRecord) -> bool:
        """已审核的方案:接受 + 拒绝 + 你跳过的方案(跳过时已经有方案了)。AI 自动跳过的没有方案,不算。"""
        return r.outcome in ("accepted", "rejected") or (r.outcome == "passedByYou" and r.ready_at is not None)

    total = _total(r.cost for r in rs)

    by_type: dict[str, list[StatRecord]] = {}
    for r in rs:
        by_type.setdefault(r.type, []).append(r)

    # 按周分桶:从范围起点所在周到现在所在周,没有缺陷的周也要有一根空柱子,忙闲才看得出来
    weekly: list[WeekBucket] = []
    w, last = week_start(from_, tz), week_start(now, tz)
    while w <= last:
        in_week = [r for r in rs if week_start(r.arrived_at, tz) == w]

        def n(outcomes: tuple[str, ...], in_week: list[StatRecord] = in_week) -> int:
            return sum(1 for r in in_week if r.outcome in outcomes)

        weekly.append(
            WeekBucket(
                week_start=_iso(w),
                received=len(in_week),
                accepted=n(("accepted",)),
                rejected=n(("rejected",)),
                skipped=n(("passedByYou", "passedByAi", "passedTimeout")),
                other=n(("inProgress",)),
            )
        )
        w = week_start(w + 8 * DAY, tz)

    asked = [r for r in rs if r.asked]
    mentions = [r.mentions for r in asked]

    return Stats(
        range=range,
        from_=_iso(from_),
        to=_iso(now),
        versions=versions,
        version=version or None,
        totals=totals,
        accept_rate=AcceptRate(accepted=totals.accepted, reviewed=count(reviewed)),
        fixable_rate=FixableRate(fixable=totals.fixable, assessed=totals.assessed),
        cost=StatsCost(total=total, per_accepted=_ratio(total, totals.accepted), per_defect=_ratio(total, len(rs))),
        durations=StatsDurations(
            to_ready_median_min=_to_min(median([r.ready_at - r.arrived_at for r in rs if r.ready_at is not None])),
            review_wait_median_min=_to_min(
                median(
                    [
                        r.resolved_at - r.ready_at
                        for r in rs
                        if reviewed(r) and r.ready_at is not None and r.resolved_at is not None
                    ]
                )
            ),
            to_accepted_median_min=_to_min(
                median(
                    [r.resolved_at - r.arrived_at for r in rs if r.outcome == "accepted" and r.resolved_at is not None]
                )
            ),
        ),
        funnel=[
            FunnelStep(key="received", label="收到", count=totals.received),
            FunnelStep(key="fixable", label="AI 判断可修复", count=totals.fixable),
            FunnelStep(key="withFix", label="出了方案", count=totals.with_fix),
            FunnelStep(key="accepted", label="被接受", count=totals.accepted),
        ],
        breakdown=[
            BreakdownItem(key=key, label=OUTCOME_LABEL[key], count=by(key))
            for key in ("accepted", "rejected", "passedByYou", "passedByAi", "passedTimeout", "inProgress")
        ],
        weekly=weekly,
        by_type=[
            TypeStat(
                type=type_,  # type: ignore[arg-type]
                received=len(group),
                accepted=sum(1 for r in group if r.outcome == "accepted"),
                reviewed=sum(1 for r in group if reviewed(r)),
                avg_cost=_total(r.cost for r in group) / len(group),
            )
            for type_, group in by_type.items()
        ],
        reject_reasons=[RejectReason(category=c, count=k) for c, k in _count_by(r.reject_category for r in rs)],  # type: ignore[arg-type]
        skip_reasons=[SkipReason(category=c, count=k) for c, k in _count_by(r.pass_category for r in rs)],  # type: ignore[arg-type]
        waiting=WaitingStats(
            asked=len(asked),
            avg_mentions=sum(mentions) / len(mentions) if mentions else None,
            resumed=sum(1 for r in asked if r.resumed),
            timed_out=sum(1 for r in asked if r.outcome == "passedTimeout"),
        ),
    )
