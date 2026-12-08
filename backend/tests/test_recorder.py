"""事件日志的写入口和「今天」的计算。时间都由假时钟给出,本地时区固定为 UTC+8,结果不依赖运行测试的机器。"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from fix_mate.clock import Clock, FakeClock
from fix_mate.domain.models import Accepted, Passed, Rejected
from fix_mate.services.recorder import Recorder
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository
from tests.conftest import NOW, make_defect

PLUS8 = timezone(timedelta(hours=8))


@pytest.fixture
def clock():
    return FakeClock(NOW, tz=PLUS8)  # NOW 是 UTC 08:00,本地 16:00


@pytest.fixture
def recorder(clock):
    return Recorder(Repository(open_database(":memory:")), clock)


class TestClock:
    def test_the_system_clock_is_aware_and_callable(self):
        clock = Clock()
        assert clock.now().tzinfo is not None and clock().tzinfo is not None

    def test_a_fake_clock_only_moves_when_advanced(self, clock):
        assert clock.now() == clock() == NOW
        clock.advance(hours=2, minutes=30)
        assert clock.now() == NOW + timedelta(hours=2, minutes=30)

    def test_day_start_is_local_midnight(self, clock):
        assert clock.day_start() == datetime(2026, 11, 18, 16, 0, tzinfo=UTC)  # 本地 11-19 00:00 就是 UTC 11-18 16:00
        assert clock.day_start().astimezone(PLUS8).hour == 0
        assert clock.day_start().astimezone(PLUS8).date() == NOW.astimezone(PLUS8).date()

    def test_the_day_changes_at_local_midnight_not_at_utc_midnight(self, clock):
        clock.advance(hours=7, minutes=59)  # 本地 23:59
        before = clock.day_start()
        clock.advance(minutes=1)  # 本地 00:00
        assert clock.day_start() - before == timedelta(days=1)

    def test_utc_midnight_is_not_a_boundary_in_utc_plus_8(self):
        """UTC 00:00 是本地 08:00:同一个本地日,不应该被当成新的一天。"""
        clock = FakeClock(NOW.replace(hour=23, minute=59), tz=PLUS8)  # 本地次日 07:59
        start = clock.day_start()
        clock.advance(minutes=2)  # UTC 零点已过,本地 08:01
        assert clock.day_start() == start


class TestRecorder:
    def test_it_writes_each_kind_with_the_time_of_the_clock(self, recorder, clock):
        recorder.arrived(make_defect("A"))
        clock.advance(minutes=1)
        recorder.assessed("A", fixable=True)
        recorder.ready("A")
        recorder.error("A")
        recorder.resumed("A")
        recorder.auto_started("A")
        recorder.cost("A", 0.25)
        events = recorder._repo.all_events()
        assert [e.kind for e in events] == ["arrived", "assessed", "ready", "error", "resumed", "auto_started", "cost"]
        assert events[0].at == NOW and events[1].at == NOW + timedelta(minutes=1)
        assert events[1].data == {"fixable": True} and events[-1].data == {"delta": 0.25}

    def test_resolved_carries_the_outcome_and_category(self, recorder):
        recorder.resolved("A", Accepted(ota="3.8.0.1", commit="abc"))
        recorder.resolved("B", Rejected(category="misread", keep_changes=True))
        recorder.resolved("C", Passed(auto=True, category="timeout", reason="x"))
        assert [e.data for e in recorder._repo.all_events()] == [
            {"outcome": "accepted"},
            {"outcome": "rejected", "category": "misread"},
            {"outcome": "passed", "category": "timeout"},
        ]

    def test_today_counts_only_automatic_starts_since_local_midnight(self, recorder, clock):
        recorder.auto_started("A")
        recorder.record("B", "ready")  # 别的种类不算
        clock.advance(hours=7, minutes=59)
        recorder.auto_started("B")  # 本地 23:59,仍是同一天
        assert recorder.auto_today() == 2
        clock.advance(minutes=1)  # 本地次日零点
        assert recorder.auto_today() == 0
        recorder.auto_started("C")
        assert recorder.auto_today() == 1

    def test_cost_today_sums_the_deltas_of_today_only(self, recorder, clock):
        recorder.cost("A", 0.1)
        recorder.cost("B", 0.25)
        assert recorder.cost_today() == pytest.approx(0.35)
        clock.advance(hours=24)
        assert recorder.cost_today() == 0
        recorder.cost("A", 1)
        assert recorder.cost_today() == 1
