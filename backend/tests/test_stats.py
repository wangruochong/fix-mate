"""统计:事件日志折叠成记录、记录汇总成统计页的数据,以及和前端共用的用例。

`compute_stats` 的单元测试对应前端 `web/src/lib/stats.test.ts`;共用用例(`web/src/lib/stats-cases.json`)
保证两边口径一致:前端 vitest 读同一份文件。
"""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from fix_mate.domain.events_log import DefectEvent
from fix_mate.domain.stats import StatRecord
from fix_mate.services.stats import compute_stats, fold_events, median, week_start

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
PLUS8 = timezone(timedelta(hours=8))
#: 2026-12-09 周三 12:00(东八区)
NOW = int(datetime(2026, 12, 9, 12, 0, tzinfo=PLUS8).timestamp() * 1000)

CASES = Path(__file__).parents[2] / "web" / "src" / "lib" / "stats-cases.json"


# ---------------------------------------------------------------- 记录的造法


def rec(id: str, days_ago: float, **extra) -> StatRecord:
    base = dict(
        id=id, type="Bug", version="v3.8.0", arrived_at=int(NOW - days_ago * DAY), outcome="inProgress",
        cost=0, errors=0, asked=False, mentions=0, resumed=False,
    )  # fmt: skip
    return StatRecord(**{**base, **extra})


def done(id: str, days_ago: float, outcome: str, ready_min=20, wait_min=120, **extra) -> StatRecord:
    """一个走完全程的缺陷:到达后 ready_min 分钟出方案,再等 wait_min 分钟被审核。"""
    arrived = int(NOW - days_ago * DAY)
    return rec(
        id, days_ago, assessed_at=arrived + 5 * MIN, fixable=True, ready_at=arrived + ready_min * MIN,
        resolved_at=arrived + (ready_min + wait_min) * MIN, outcome=outcome, **extra,
    )  # fmt: skip


def stats(records, range="90d", version=None):
    return compute_stats(records, range=range, version=version, now=NOW, tz=PLUS8)


# ---------------------------------------------------------------- compute_stats(对应前端 stats.test.ts)


def test_median_and_week_start():
    assert median([]) is None
    assert median([5]) == 5
    assert median([1, 100, 3]) == 3  # 一个极端值不会带偏
    assert median([1, 2, 3, 4]) == 2.5
    monday = int(datetime(2026, 12, 7, tzinfo=PLUS8).timestamp() * 1000)
    assert week_start(NOW, PLUS8) == monday
    assert (
        week_start(int(datetime(2026, 12, 13, 23, 59, tzinfo=PLUS8).timestamp() * 1000), PLUS8) == monday
    )  # 周日还在这一周
    sunday_night_utc = int(datetime(2026, 12, 6, 23, 30, tzinfo=UTC).timestamp() * 1000)
    assert week_start(sunday_night_utc, UTC) == int(datetime(2026, 11, 30, tzinfo=UTC).timestamp() * 1000)
    assert week_start(sunday_night_utc, PLUS8) == monday  # 东八区已经是周一 07:30


class TestRangeAndVersion:
    records = [  # noqa: RUF012
        rec("a", 2, version="v3.8.0"), rec("b", 20, version="v3.7.2"), rec("c", 60, version="v3.7.1"),
        rec("d", 200, version="v3.7.1"),
    ]  # fmt: skip

    def test_range_is_by_arrival_time(self):
        assert [stats(self.records, r).totals.received for r in ("7d", "30d", "90d", "all")] == [1, 2, 3, 4]

    def test_version_filter_does_not_change_the_version_list_which_is_newest_first(self):
        s = stats(self.records, "all", "v3.7.1")
        assert s.totals.received == 2
        assert s.versions == ["v3.8.0", "v3.7.2", "v3.7.1"]
        assert s.version == "v3.7.1"

    def test_versions_sort_numerically(self):
        s = stats([rec("a", 1, version="v3.9.0"), rec("b", 1, version="v3.10.0"), rec("c", 1, version="v3.2.0")])
        assert s.versions == ["v3.10.0", "v3.9.0", "v3.2.0"]

    def test_no_data_is_zero_or_null_not_an_error(self):
        s = stats([])
        assert s.totals.received == 0
        assert (s.accept_rate.accepted, s.accept_rate.reviewed) == (0, 0)
        assert (s.cost.total, s.cost.per_accepted, s.cost.per_defect) == (0, None, None)
        assert s.durations.to_ready_median_min is s.durations.review_wait_median_min is None
        assert s.durations.to_accepted_median_min is None


def test_accept_rate_denominator_is_reviewed_plans_only():
    s = stats([
        done("1", 1, "accepted"), done("2", 1, "accepted"), done("3", 1, "rejected"), done("4", 1, "passedByYou"),
        rec("5", 1, outcome="passedByAi", assessed_at=NOW, fixable=False), rec("6", 1),
    ])  # fmt: skip
    assert (s.accept_rate.accepted, s.accept_rate.reviewed) == (2, 4)  # AI 自动跳过的和还在处理的不算


def test_fixable_rate_counts_only_assessed():
    s = stats(
        [done("1", 1, "accepted"), rec("2", 1, outcome="passedByAi", assessed_at=NOW, fixable=False), rec("3", 1)]
    )
    assert (s.fixable_rate.fixable, s.fixable_rate.assessed) == (1, 2)


def test_cost_per_accepted_includes_the_money_spent_on_rejected_ones():
    s = stats([done("1", 1, "accepted", cost=0.4), done("2", 1, "rejected", cost=0.8), rec("3", 1, cost=0.2)])
    assert s.cost.total == pytest.approx(1.4)
    assert s.cost.per_accepted == pytest.approx(1.4)
    assert s.cost.per_defect == pytest.approx(1.4 / 3)
    assert stats([rec("1", 1, cost=1)]).cost.per_accepted is None  # 没有被接受的,不除以 0


def test_median_durations():
    s = stats([
        done("1", 1, "accepted", 10, 60), done("2", 1, "accepted", 30, 180), done("3", 1, "rejected", 20, 120),
        rec("4", 1),  # 还没出方案,不参与
    ])  # fmt: skip
    assert s.durations.to_ready_median_min == 20
    assert s.durations.review_wait_median_min == 120  # 60、180、120 的中位数
    assert s.durations.to_accepted_median_min == 140  # 只看被接受的:70 和 210 分钟


def test_funnel_and_breakdown():
    s = stats([
        done("1", 1, "accepted"), done("2", 1, "rejected"), done("3", 1, "passedByYou"),
        rec("4", 1, outcome="passedByAi", assessed_at=NOW, fixable=False),
        rec("5", 1, outcome="passedTimeout", asked=True, mentions=3), rec("6", 1),
    ])  # fmt: skip
    assert [f.count for f in s.funnel] == [6, 3, 3, 1]
    assert sum(b.count for b in s.breakdown) == 6
    assert {b.key: b.count for b in s.breakdown} == dict.fromkeys(
        ("accepted", "rejected", "passedByYou", "passedByAi", "passedTimeout", "inProgress"), 1
    )


def test_weekly_buckets_start_on_monday_and_include_empty_weeks():
    s = stats([done("1", 0, "accepted"), done("2", 0, "rejected"), done("3", 15, "accepted")], "30d")
    assert len(s.weekly) >= 5
    assert (s.weekly[-1].received, s.weekly[-1].accepted, s.weekly[-1].rejected) == (2, 1, 1)
    assert sum(w.received for w in s.weekly) == 3
    assert any(w.received == 0 for w in s.weekly)
    assert all(datetime.fromisoformat(w.week_start).astimezone(PLUS8).weekday() == 0 for w in s.weekly)
    assert s.weekly[0].week_start.endswith(".000Z")  # 和 JavaScript 的 toISOString 同一种格式


def test_reasons_and_waiting():
    s = stats([
        done("1", 1, "rejected", reject_category="too_broad"), done("2", 1, "rejected", reject_category="too_broad"),
        done("3", 1, "rejected", reject_category="wrong_fix"), done("4", 1, "passedByYou", pass_category="later"),
        rec("5", 1, outcome="passedByAi", pass_category="ai_unfixable"),
    ])  # fmt: skip
    assert [(r.category, r.count) for r in s.reject_reasons] == [("too_broad", 2), ("wrong_fix", 1)]
    assert sorted(r.category for r in s.skip_reasons) == ["ai_unfixable", "later"]
    w = stats([
        rec("1", 1, asked=True, mentions=1, resumed=True, outcome="accepted"),
        rec("2", 1, asked=True, mentions=3, outcome="passedTimeout"),
        rec("3", 1, asked=True, mentions=2, resumed=True), rec("4", 1),
    ]).waiting  # fmt: skip
    assert (w.asked, w.avg_mentions, w.resumed, w.timed_out) == (3, 2, 2, 1)


def test_nulls_are_kept_in_json_but_an_unset_version_filter_is_dropped():
    data = stats([]).to_json()
    assert data["cost"] == {"total": 0, "perAccepted": None, "perDefect": None}
    assert "version" not in data and data["from"] < data["to"]
    assert stats([rec("a", 1)], version="v3.8.0").to_json()["version"] == "v3.8.0"


# ---------------------------------------------------------------- 和前端共用的用例


def _close(actual, expected, path="") -> None:
    """递归比较 JSON:浮点数允许极小的误差,其余必须完全相等。"""
    if isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys(), path
        for k in expected:
            _close(actual[k], expected[k], f"{path}.{k}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), path
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            _close(a, e, f"{path}[{i}]")
    elif isinstance(expected, float) or isinstance(actual, float):
        assert actual == pytest.approx(expected, abs=1e-9), path
    else:
        assert actual == expected, path


_CASES = json.loads(CASES.read_text())


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_matches_the_frontend_on_the_shared_cases(case):
    opts = case["opts"]
    result = compute_stats(
        [StatRecord.model_validate(r) for r in case["records"]],
        range=opts["range"],
        version=opts.get("version"),
        now=opts["now"],
        tz=timezone(timedelta(minutes=opts["tzOffsetMinutes"])),
    )
    _close(result.to_json(), case["expected"])


def test_the_shared_cases_cover_what_they_are_meant_to():
    assert len(_CASES) >= 15
    assert {c["opts"]["tzOffsetMinutes"] for c in _CASES} >= {480, 0, -300}
    assert {c["opts"]["range"] for c in _CASES} == {"7d", "30d", "90d", "all"}


# ---------------------------------------------------------------- fold_events


def ev(id: int, defect_id: str, at: datetime, kind: str, **data) -> DefectEvent:
    return DefectEvent(id=id, defect_id=defect_id, at=at, kind=kind, data=data)  # type: ignore[arg-type]


T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def log(*items: tuple) -> list[DefectEvent]:
    """(分钟偏移, 缺陷, 种类, 数据) → 事件。事件 id 按给出的顺序。"""
    return [ev(i, d, T0 + timedelta(minutes=m), kind, **data) for i, (m, d, kind, data) in enumerate(items, 1)]


ARRIVE = (0, "A", "arrived", {"type": "Bug", "version": "v3.8.0"})


def ms(minutes: float) -> int:
    return int((T0 + timedelta(minutes=minutes)).timestamp() * 1000)


class TestFoldEvents:
    def test_a_full_accepted_cycle(self):
        [r] = fold_events(log(
            ARRIVE, (5, "A", "assessed", {"fixable": True}), (6, "A", "cost", {"delta": 0.1}), (20, "A", "ready", {}),
            (20, "A", "cost", {"delta": 0.3}), (90, "A", "resolved", {"outcome": "accepted"}),
        ))  # fmt: skip
        assert (r.id, r.type, r.version, r.arrived_at) == ("A", "Bug", "v3.8.0", ms(0))
        assert (r.assessed_at, r.fixable, r.ready_at, r.resolved_at) == (ms(5), True, ms(20), ms(90))
        assert r.outcome == "accepted" and r.cost == pytest.approx(0.4)
        assert (r.errors, r.asked, r.mentions, r.resumed) == (0, False, 0, False)

    @pytest.mark.parametrize(
        ("data", "outcome", "reject", "passed"),
        [
            ({"outcome": "accepted"}, "accepted", None, None),
            ({"outcome": "rejected", "category": "style"}, "rejected", "style", None),
            ({"outcome": "passed", "category": "later"}, "passedByYou", None, "later"),
            ({"outcome": "passed", "category": "other"}, "passedByYou", None, "other"),
            ({"outcome": "passed", "category": "ai_unfixable"}, "passedByAi", None, "ai_unfixable"),
            ({"outcome": "passed", "category": "timeout"}, "passedTimeout", None, "timeout"),
            ({"outcome": "passed", "category": "ask_exhausted"}, "passedTimeout", None, "ask_exhausted"),
            ({"outcome": "passed", "category": "gone"}, "passedByAi", None, "gone"),  # 飞书里已不在:系统自动跳过
        ],
    )
    def test_resolved_maps_to_the_six_stat_outcomes(self, data, outcome, reject, passed):
        [r] = fold_events(log(ARRIVE, (30, "A", "resolved", data)))
        assert (r.outcome, r.reject_category, r.pass_category) == (outcome, reject, passed)

    def test_nothing_resolved_means_in_progress(self):
        [r] = fold_events(log(ARRIVE, (5, "A", "assessed", {"fixable": True})))
        assert r.outcome == "inProgress" and r.resolved_at is None

    def test_asked_replied_and_errors(self):
        [r] = fold_events(log(
            ARRIVE, (5, "A", "assessed", {}), (6, "A", "asked", {"mentions": 1}), (7, "A", "error", {}),
            (60, "A", "asked", {"mentions": 2}), (90, "A", "replied", {}),
        ))  # fmt: skip
        assert (r.asked, r.mentions, r.resumed, r.errors) == (True, 2, True, 1)
        assert r.fixable is None and r.assessed_at == ms(5)  # 信息不足:判断过了,但没有「能不能修」的结论

    def test_clicking_continue_counts_as_resumed_only_after_asking(self):
        [after_error] = fold_events(log(ARRIVE, (5, "A", "error", {}), (9, "A", "resumed", {})))
        assert after_error.resumed is False
        [after_ask] = fold_events(log(ARRIVE, (5, "A", "asked", {"mentions": 1}), (9, "A", "resumed", {})))
        assert after_ask.resumed is True

    def test_the_first_assessment_and_ready_time_win(self):
        [r] = fold_events(log(
            ARRIVE, (5, "A", "assessed", {"fixable": True}), (50, "A", "assessed", {"fixable": False}),
            (20, "A", "ready", {}), (80, "A", "ready", {}),
        ))  # fmt: skip
        assert (r.assessed_at, r.fixable, r.ready_at) == (ms(5), True, ms(20))

    def test_reopened_restarts_the_round_like_reprocessed(self):
        """已接受的缺陷在飞书上被重新打开:和重新处理一样,到达时间和费用保留,处理结果清掉重新开始。"""
        [r] = fold_events(log(
            ARRIVE, (5, "A", "assessed", {"fixable": True}), (5, "A", "cost", {"delta": 0.2}), (20, "A", "ready", {}),
            (30, "A", "resolved", {"outcome": "accepted"}),
            (100, "A", "reopened", {}), (105, "A", "assessed", {"fixable": False}), (105, "A", "cost", {"delta": 0.3}),
        ))  # fmt: skip
        assert r.arrived_at == ms(0) and r.cost == pytest.approx(0.5)
        assert (r.assessed_at, r.fixable, r.ready_at) == (ms(105), False, None)
        assert (r.outcome, r.resolved_at) == ("inProgress", None)

    def test_reprocessed_starts_a_fresh_cycle_but_keeps_arrival_and_cost(self):
        [r] = fold_events(log(
            ARRIVE, (5, "A", "assessed", {"fixable": False}), (5, "A", "cost", {"delta": 0.2}), (6, "A", "error", {}),
            (6, "A", "asked", {"mentions": 1}), (7, "A", "resolved", {"outcome": "passed", "category": "ai_unfixable"}),
            (100, "A", "reprocessed", {}), (105, "A", "assessed", {"fixable": True}), (105, "A", "cost", {"delta": 0.3}),
            (120, "A", "ready", {}),
        ))  # fmt: skip
        assert r.arrived_at == ms(0) and r.cost == pytest.approx(0.5)
        assert (r.assessed_at, r.fixable, r.ready_at) == (ms(105), True, ms(120))
        assert (r.outcome, r.resolved_at, r.pass_category) == ("inProgress", None, None)
        assert (r.errors, r.asked, r.mentions, r.resumed) == (0, False, 0, False)

    def test_each_defect_gets_one_record_in_arrival_order_and_events_are_sorted_by_time(self):
        records = fold_events([
            ev(3, "B", T0 + timedelta(minutes=10), "arrived", type="建议", version="v3.7.2"),
            ev(2, "A", T0, "resolved", outcome="accepted"),  # 日志顺序不重要,按时间折叠
            ev(1, "A", T0 - timedelta(minutes=1), "arrived", type="Bug", version="v3.8.0"),
        ])  # fmt: skip
        assert [(r.id, r.type, r.outcome) for r in records] == [("A", "Bug", "accepted"), ("B", "建议", "inProgress")]

    def test_events_of_defects_without_an_arrival_are_ignored(self):
        assert fold_events(log((5, "X", "assessed", {"fixable": True}), (6, "X", "cost", {"delta": 1}))) == []
        assert fold_events(log((0, "X", "arrived", {}))) == []  # 到达事件不全(没有类型和版本)也没法统计

    def test_a_second_arrival_does_not_reset_the_defect(self):
        [r] = fold_events(
            log(ARRIVE, (5, "A", "cost", {"delta": 0.2}), (9, "A", "arrived", {"type": "Bug", "version": "v9"}))
        )
        assert r.arrived_at == ms(0) and r.version == "v3.8.0" and r.cost == pytest.approx(0.2)

    def test_auto_started_is_ignored(self):
        [r] = fold_events(log(ARRIVE, (1, "A", "auto_started", {})))
        assert r.outcome == "inProgress"
