"""时钟:所有「现在几点」「今天」都从这里取,测试里换成可以拨动的假时钟。

`Clock` 的实例本身可以直接调用(`clock()` 等于 `clock.now()`),所以任何接受 `Callable[[], datetime]` 的地方都能传它。
「今天」按**本地自然日**算:每日额度(自动处理的个数、花费)在本地时间零点重置,和用户的感觉一致。
"""

from datetime import UTC, datetime, timedelta, tzinfo


class Clock:
    """系统时钟。`tz` 是「本地」时区,默认取系统的;只有测试需要指定它,让「今天」的边界不依赖运行机器的时区。"""

    def __init__(self, tz: tzinfo | None = None):
        self._tz = tz

    @property
    def tz(self) -> tzinfo | None:
        """「本地」时区。None 表示用机器的(统计里「一周从周一开始」也按它算)。"""
        return self._tz

    def now(self) -> datetime:
        return datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now()

    def day_start(self) -> datetime:
        """今天本地零点(带时区)。"""
        return self.now().astimezone(self._tz).replace(hour=0, minute=0, second=0, microsecond=0)


class OffsetClock(Clock):
    """开发模式用:系统时间加一个可以往后拨的偏移,用来在界面上「过一天」,体验每日额度重置。"""

    def __init__(self, tz: tzinfo | None = None):
        super().__init__(tz)
        self._offset = timedelta()

    def now(self) -> datetime:
        return datetime.now(UTC) + self._offset

    def advance_days(self, days: int) -> None:
        self._offset += timedelta(days=days)


class FakeClock(Clock):
    """测试用:时间停在 start,只有调用 `advance` 才会走。"""

    def __init__(self, start: datetime, tz: tzinfo | None = None):
        super().__init__(tz)
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        """往后拨动,参数同 `timedelta`,如 `advance(hours=5)`。"""
        self._now += timedelta(**delta)

    def advance_days(self, days: int) -> None:
        self.advance(days=days)
