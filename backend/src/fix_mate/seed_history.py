"""开发模式的历史事件:约 90 天、两个「发版周」的突发,让统计页连着开发后端也有东西看。

和前端 `web/src/mock/stats-seed.ts` 是同一个生成方法(同样的伪随机数、同样的比例),区别只是这里产出的是**事件**:
这些缺陷处理完了、不在缺陷页里出现,只存在于事件日志里,所以 `arrived` 事件自己带着类型和版本。
固定种子:每次重置看到的历史都一样。
"""

from collections.abc import Callable
from datetime import datetime, timedelta

MIN = timedelta(minutes=1)
_MASK = 0xFFFFFFFF


def _imul(a: int, b: int) -> int:
    return (a * b) & _MASK


def rng(seed: int) -> Callable[[], float]:
    """mulberry32,和前端同一个,所以同一个种子产出同样的数列。"""
    state = seed & _MASK

    def next_float() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & _MASK
        t = _imul(state ^ (state >> 15), 1 | state)
        t = ((t + _imul(t ^ (t >> 7), 61 | t)) & _MASK) ^ t
        return ((t ^ (t >> 14)) & _MASK) / 4294967296

    return next_float


#: 发版周:到达集中在几天里,模拟突发的负载(平时很少,发版那一周几十个)。(版本, 起点几天前, 终点几天前, 个数)
_BURSTS = [
    ("v3.7.1", 68, 62, 22),
    ("v3.7.1", 56, 40, 4),
    ("v3.7.2", 30, 24, 30),
    ("v3.8.0", 12, 3, 6),
]
_TYPES = [("Bug", 70), ("历史遗留问题", 12), ("测试需求", 8), ("建议", 10)]
_REJECT = [("wrong_fix", 30), ("misread", 18), ("too_broad", 24), ("side_effect", 12), ("style", 10), ("other", 6)]
_PASS = [
    ("unclear_requirement", 30),
    ("cannot_reproduce", 25),
    ("not_code", 15),
    ("duplicate_or_fixed", 20),
    ("later", 10),
]

#: (缺陷编号, 时间, 事件种类, 数据),按时间先后
HistoryEvent = tuple[str, datetime, str, dict]


def _pick[T](r: Callable[[], float], table: list[tuple[T, int]]) -> T:
    x = r() * sum(w for _, w in table)
    for value, weight in table:
        x -= weight
        if x <= 0:
            return value
    return table[0][0]


def seed_history(now: datetime) -> list[HistoryEvent]:
    r = rng(20261209)
    events: list[HistoryEvent] = []
    n = 0
    for version, from_days, to_days, count in _BURSTS:
        for _ in range(count):
            type_ = _pick(r, _TYPES)
            arrived = now - timedelta(days=to_days + r() * (from_days - to_days))
            defect_id = f"{'SUG' if type_ == '建议' else 'BUG'}-{1000 + n}"
            n += 1
            errors = 1 if r() < 0.06 else 0
            asked_mentions = 0

            def add(at: datetime, kind: str, defect_id: str = defect_id, **data) -> None:
                events.append((defect_id, at, kind, data))

            add(arrived, "arrived", type=type_, version=version)
            assessed = arrived + (3 + r() * 6) * MIN
            # 建议类基本都是 AI 判断不是代码问题而自动跳过
            if type_ == "建议" and r() < 0.85:
                add(assessed, "assessed", fixable=False)
                add(assessed, "cost", delta=round(0.05 + r() * 0.08, 4))
                add(assessed, "resolved", outcome="passed", category="ai_unfixable")
                continue
            # 信息不足的:AI 去评论区 @ 创建人,有的等到了回复,有的超时
            if r() < 0.1:
                mentions = 1 + int(r() * 3)
                if r() < 0.45:
                    category = "timeout" if r() < 0.5 else "ask_exhausted"
                    add(assessed, "assessed")  # 没有可不可修复的结论:信息不足
                    add(assessed + MIN, "asked", mentions=3)
                    add(assessed, "cost", delta=round(0.08 + r() * 0.1, 4))
                    add(arrived + timedelta(days=3), "resolved", outcome="passed", category=category)
                    continue
                asked_mentions = mentions
            ready = assessed + (8 + r() * 40) * MIN
            # 发版周审核积压严重(几小时到一天),平时很快
            wait = (120 + r() * 900 if count > 10 else 15 + r() * 120) * MIN
            resolved = ready + wait
            cost = 0.2 + r() * 0.9
            roll = r()
            add(assessed, "assessed", fixable=True)
            if asked_mentions:
                add(assessed + MIN, "asked", mentions=asked_mentions)
                add(assessed + 4 * MIN, "replied")
            if errors:
                add(assessed + 2 * MIN, "error")
            add(assessed, "cost", delta=round(cost * 0.3, 4))  # 判断花得少,修复花得多
            add(ready, "cost", delta=round(cost * 0.7, 4))
            add(ready, "ready")
            if roll < 0.66:
                add(resolved, "resolved", outcome="accepted")
            elif roll < 0.86:
                add(resolved, "resolved", outcome="rejected", category=_pick(r, _REJECT))
            else:
                add(resolved, "resolved", outcome="passed", category=_pick(r, _PASS))
    events.sort(key=lambda e: e[1])
    return events
