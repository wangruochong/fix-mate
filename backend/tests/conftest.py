from datetime import UTC, datetime, timedelta, timezone

from fix_mate.domain.models import Defect, DefectState, ListRecord

NOW = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)


def make_defect(id: str, state: DefectState = "queued", **kw) -> Defect:
    base = dict(
        id=id, title=id, type="Bug", priority="Major", requirement="r", version="v",
        reporter="x", created_at=NOW, description="", state=state,
    )  # fmt: skip
    return Defect(**{**base, **kw})


def make_list(id: str, defect_ids: list[str]) -> ListRecord:
    return ListRecord(id=id, name=id, created_at=NOW, defect_ids=defect_ids)


def by_id(*defects: Defect) -> dict[str, Defect]:
    return {d.id: d for d in defects}


# ---------------------------------------------------------------- 服务层的测试装配

import asyncio  # noqa: E402
import random  # noqa: E402
import tempfile  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from fix_mate.adapters.fakes import FakeFeishu  # noqa: E402
from fix_mate.clock import FakeClock  # noqa: E402
from fix_mate.domain.models import ServerEvent  # noqa: E402
from fix_mate.domain.settings import AppSettings  # noqa: E402
from fix_mate.engine.stub import StubExecutor  # noqa: E402
from fix_mate.seed import seed_defects, seed_lists, seed_pins  # noqa: E402
from fix_mate.services.asker import Asker  # noqa: E402
from fix_mate.services.attachments import AttachmentStore  # noqa: E402
from fix_mate.services.commands import Commands  # noqa: E402
from fix_mate.services.events import EventBus  # noqa: E402
from fix_mate.services.notifier import Notifier  # noqa: E402
from fix_mate.services.recorder import Recorder  # noqa: E402
from fix_mate.services.scheduler import Scheduler  # noqa: E402
from fix_mate.store.db import open_database  # noqa: E402
from fix_mate.store.repository import Repository  # noqa: E402


class MemorySessions:
    """内存里的 AI 会话号存储(`SessionStore`),不接数据库的测试用。"""

    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, key):
        return self.data.get(key)

    def save(self, key, session_id):
        self.data[key] = session_id

    def delete(self, key):
        self.data.pop(key, None)


@dataclass
class World:
    """一套完整的后端(内存数据库 + 手动节奏的模拟执行器),测试直接驱动它。"""

    repo: Repository
    executor: StubExecutor
    scheduler: Scheduler
    commands: Commands
    bus: EventBus
    events: list[ServerEvent]
    #: 可以拨动的时钟,和可以直接改的设置(调度每次决策时现读)
    clock: FakeClock
    settings: AppSettings
    #: 接了假飞书的测试才有:信息不足时 @ 创建人并等待的服务,和它用的假飞书
    asker: Asker | None = None
    feishu: FakeFeishu | None = None

    async def advance(self, steps: int = 1) -> None:
        """让 AI 前进 steps 步,并等所有后续处理完成。"""
        for _ in range(steps):
            self.executor.advance()
            await self.settle()

    async def settle(self) -> None:
        """等命令的后台任务(比如补充信息引起的打断)、执行器的回调和调度都处理完。"""
        await asyncio.gather(*list(self.commands._tasks))
        for _ in range(4):
            for _ in range(10):
                await asyncio.sleep(0)
            await self.scheduler.drain()

    async def wait_until(self, predicate, timeout: float = 3.0) -> None:
        """等后台任务(接受、复核)完成。"""
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            assert asyncio.get_running_loop().time() < deadline, "等待超时"
            await asyncio.sleep(0.005)
        await self.settle()

    def defect(self, defect_id: str):
        d = self.repo.get_defect(defect_id)
        assert d is not None
        return d

    def pins(self) -> list[str]:
        return self.repo.pin_ids()

    def order(self) -> list[str]:
        """没处理完的缺陷的处理顺序(和缺陷页上的顺序一致)。"""
        return [d.id for d in self.commands.defects() if d.is_undone]

    def notifications(self):
        return self.repo.notifications()


async def build_world(
    *,
    seed: bool,
    runner: StubExecutor | None = None,
    feishu: FakeFeishu | None = None,
    attachments_dir=None,
    commands_feishu: bool = False,
):
    repo = Repository(open_database(":memory:"))
    if seed:
        with repo.transaction():
            for d in seed_defects():
                repo.save_defect(d)
            for r in seed_lists():
                repo.save_list(r)
            for defect_id in seed_pins():
                repo.add_pin(defect_id)
    bus = EventBus(coalesce_seconds=0)
    events: list[ServerEvent] = []
    queue = bus.subscribe()
    executor = runner or StubExecutor(interval=None, speed=1000, seed=1)
    clock = FakeClock(NOW, tz=timezone(timedelta(hours=8)))
    settings = AppSettings()
    notifier = Notifier(repo, bus, clock)
    scheduler = Scheduler(
        repo,
        executor,
        bus,
        notifier,
        clock,
        rng=random.Random(1),
        recorder=Recorder(repo, clock),
        settings=lambda: settings,
        tick_seconds=None,  # 定时醒来在测试里手动触发(`scheduler.tick()`),不要在后台悄悄跑
    )
    asker = Asker(repo, scheduler, feishu, notifier, bus, clock) if feishu else None
    store = AttachmentStore(attachments_dir or Path(tempfile.mkdtemp(prefix="fixmate-att-")))
    commands = Commands(
        repo,
        scheduler,
        executor,
        executor,
        bus,
        notifier,
        clock,
        feishu if commands_feishu else None,  # 接了飞书:重新处理会重读飞书,轮询会处理飞书上的变化
        asker=asker,
        attachments=store,
    )
    w = World(repo, executor, scheduler, commands, bus, events, clock, settings, asker, feishu)
    await scheduler.start()
    await w.settle()
    yield w
    while not queue.empty():
        events.append(queue.get_nowait())
    await commands.shutdown()
    await scheduler.stop()


@pytest.fixture
async def world():
    """带演示数据的后端:BUG-2476 正在处理,置顶列表是 [BUG-2476, BUG-2469]。"""
    async for w in build_world(seed=True):
        yield w


@pytest.fixture
async def empty_world():
    """空的后端:没有缺陷、没有置顶。用 `three()` 之类的辅助函数造出想要的场景。"""
    async for w in build_world(seed=False):
        yield w


async def arrive(w: World, *ids: str, types: dict[str, str] | None = None) -> None:
    """按顺序「到达」一批排队中的缺陷:到达时间依次晚一分钟,保证按给出的先后处理。types 指定某些缺陷的类型。"""
    base = len(w.repo.all_defects())
    defects = [
        make_defect(i, created_at=NOW + timedelta(minutes=base + n), type=(types or {}).get(i, "Bug"))
        for n, i in enumerate(ids)
    ]
    await w.commands.add_defects(defects)
    await w.settle()


@pytest.fixture(autouse=True)
def _never_touch_the_real_system(monkeypatch, tmp_path_factory):
    """任何测试都不能碰真实的系统:launchctl 一调用就报错,服务配置的家目录指向临时目录。

    曾经有一条测试没有注入假的 launchctl 和端口检查,真的在用户的 Mac 上装了一个后台服务并启动了。
    """
    from fix_mate import service

    def refuse(args):
        raise AssertionError(f"测试里不能真的调用 launchctl:{args}(要注入假的)")

    monkeypatch.setattr(service, "run_launchctl", refuse)
    monkeypatch.setattr(service, "default_home", lambda: tmp_path_factory.mktemp("home"))
