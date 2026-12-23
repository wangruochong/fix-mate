"""调度规则:纯函数,不碰数据库、不碰 AI、不碰 git。

规则来自设计文档第 3 节:

- 同一时间只有一个 AI 执行者。
- 处理顺序只有一条队列:正在处理的第一,其次是置顶列表(按置顶的先后),其余按到达顺序。清单不参与调度。
- 能不能开始:用户明确要处理的(置顶、点「继续」)不受限制;其余要自动处理开着,且今天的个数、花费额度都没用完。
- 置顶的缺陷可以打断正在处理的非置顶缺陷(让位,进度保存,稍后自动恢复)。

这里只回答「现在该做什么」,真正去暂停、去启动由 `services/scheduler.py` 执行。
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from fix_mate.domain.models import Defect, PauseCause

DefectsById = dict[str, Defect]


@dataclass(frozen=True)
class ScheduleContext:
    """能不能开始处理要看的设置和今天的用量。"""

    auto_process: bool = True
    #: 每天最多自动开始几个,0 表示不限制
    auto_daily_limit: int = 0
    #: 每天最多花费(美元),0 表示不限制
    auto_daily_budget: float = 20
    auto_today: int = 0
    cost_today: float = 0
    #: 用户点了「继续」、对方回复后要处理的缺陷:不受总开关和额度限制
    forced: frozenset[str] = field(default_factory=frozenset)
    manual_starts: frozenset[str] = field(default_factory=frozenset)


#: 优先级从高到低。数字小的先处理
PRIORITY_RANK = {"Blocker": 0, "Critical": 1, "Major": 2, "Minor": 3}


def priority_rank(defect: Defect) -> int:
    return PRIORITY_RANK.get(defect.priority, 2)


def queue_order(defects: DefectsById, pins: Sequence[str]) -> list[Defect]:
    """没处理完的缺陷的处理顺序:正在处理的第一,其次是置顶列表(只要还没处理完的),
    其余按优先级(Blocker > Critical > Major > Minor),同一优先级里按到达顺序(早到的在前)。

    已处理完的缺陷不在其中。同一时间到达的保持传入时的先后(稳定排序)。
    """
    undone = [d for d in defects.values() if d.is_undone]
    out: list[Defect] = []
    seen: set[str] = set()

    def add(d: Defect | None) -> None:
        if d is not None and d.is_undone and d.id not in seen:
            seen.add(d.id)
            out.append(d)

    for d in undone:
        if d.state == "analyzing":
            add(d)
    for defect_id in pins:
        add(defects.get(defect_id))
    for d in sorted(undone, key=lambda x: (priority_rank(x), x.created_at)):
        add(d)
    return out


def can_start(defect: Defect, ctx: ScheduleContext, pinned: bool) -> bool:
    """这个缺陷现在能不能开始(或恢复)处理。

    - 暂停的:只有被中断的会自动恢复(给别的缺陷让位的,还要自动处理开着或被强制);
      转给用户的(出错、信息不足)要等用户点「继续」,调度不能自作主张重试,
      否则出错的缺陷会无限重试。
    - 排队中的:置顶或被强制的随时可以;其余要自动处理开着,且个数、花费都没到上限。
    - 其余状态(等待补充、待审核……)都不是 AI 现在能做的。
    """
    if defect.state == "paused":
        if defect.pause is None or defect.pause.cause != "preempted":
            return False
        # 给别的缺陷让位的:自动处理关着就不自动恢复(置顶也不行),要用户点「继续处理」或「立即处理」(强制)。
        # 每日个数和花费的上限不管它:恢复不占新名额,它的钱也早算过了
        return not defect.pause.yielded or defect.id in ctx.forced or ctx.auto_process
    if defect.state != "queued":
        return False
    if pinned or defect.id in ctx.forced or defect.id in ctx.manual_starts:
        return True
    return can_start_automatically(ctx)


def can_start_automatically(ctx: ScheduleContext) -> bool:
    return (
        ctx.auto_process
        and (ctx.auto_daily_limit == 0 or ctx.auto_today < ctx.auto_daily_limit)
        and (ctx.auto_daily_budget == 0 or ctx.cost_today < ctx.auto_daily_budget)
    )


# ------------------------------------------------------------------ 调度决策


@dataclass(frozen=True)
class Pause:
    """要暂停一个正在处理的缺陷。by 是让位给谁(用于通知)。"""

    defect_id: str
    cause: PauseCause
    by: str | None = None


@dataclass(frozen=True)
class Start:
    """要开始处理一个缺陷。resume 为 True 表示从已有进度继续,否则从头开始。"""

    defect_id: str
    resume: bool


@dataclass(frozen=True)
class Decision:
    """一次调度的结论。pauses 和 start 不会同时出现:

    暂停需要时间(要等当前步骤停下),必须先确认旧缺陷停了,才能启动新的,
    否则会同时有两个执行者。所以有人要暂停时只返回 pauses,等暂停完成后再决定一次。
    """

    pauses: tuple[Pause, ...] = ()
    start: Start | None = None


def first_after_enabling(defects: DefectsById, pins: Sequence[str], ctx: ScheduleContext, current: Defect) -> Defect:
    """开启自动时临时拿掉当前任务的运行中优先标记;正在跑的可以继续,不另外占用额度。"""
    waiting = {**defects, current.id: current.model_copy(update={"state": "queued"})}
    pinned = set(pins)
    return next(d for d in queue_order(waiting, pins) if d.id == current.id or can_start(d, ctx, d.id in pinned))


def decide(defects: DefectsById, pins: Sequence[str], ctx: ScheduleContext) -> Decision:
    """根据当前所有缺陷、置顶列表和今天的用量,决定现在该暂停谁、或该开始处理谁。

    每次状态可能变化之后都要重新调用:用户操作、缺陷处理完成、暂停完成、收到新缺陷。
    """
    pinned = set(pins)
    current = next((d for d in defects.values() if d.state == "analyzing"), None)
    # 「开始处理」本身不抢占。自动开启后如果它本来就能自动开始,仍按原 Blocker 规则处理。
    nxt = next((
        d for d in queue_order(defects, pins) if d is not current and can_start(d, ctx, d.id in pinned)
        and (current is None or d.id not in ctx.manual_starts or d.id in pinned or d.id in ctx.forced
             or can_start_automatically(ctx))
    ), None)  # fmt: skip
    if nxt is None:
        return Decision()
    if current is None:
        # 暂停的、或者暂停过又被用户点了「继续」的(进度还在),接着做;否则从头开始
        return Decision(start=Start(nxt.id, resume=nxt.state == "paused" or nxt.step is not None))
    if nxt.id in pinned and current.id not in pinned:
        return Decision(pauses=(Pause(current.id, "preempted", by=nxt.id),))
    # Blocker 自动让位:正在处理的不是 Blocker、也没置顶(置顶的不被打断),就先让位给它,处理完自动恢复
    if nxt.priority == "Blocker" and current.priority != "Blocker" and current.id not in pinned:
        return Decision(pauses=(Pause(current.id, "preempted", by=nxt.id),))
    return Decision()
