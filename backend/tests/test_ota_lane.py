"""OTA 通道:每个 job 最多 1 个在打 + 1 个在等;等待的包开始时才取 main 的最新提交。"""

import asyncio

import pytest

from fix_mate.adapters.fakes import FakeFeishu, FakeJenkins
from fix_mate.domain.models import Fix
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.services.ota_lane import OtaLane
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository, RepositoryAcceptProgress
from tests.conftest import make_defect
from tests.git_helpers import Repos, run


class GatedJenkins:
    """每次打包都停在门口,测试手动放行(或让它失败),这样能精确控制「在打」「在等」。"""

    def __init__(self):
        self.builds: list[tuple[str | None, str]] = []
        self.gates: list[asyncio.Event] = []
        self.failing: set[int] = set()

    def check_project(self, project):
        pass

    async def build_ota(self, project, commit):
        n = len(self.builds)
        self.builds.append((project, commit))
        gate = asyncio.Event()
        self.gates.append(gate)
        await gate.wait()
        if n in self.failing:
            raise RuntimeError(f"第 {n + 1} 个包打失败了")
        return f"v{n + 1}"

    def finish(self, n: int) -> None:
        self.gates[n].set()


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


class Requests:
    """一组并发的 OTA 请求:记下每个请求收到的状态和结果。"""

    def __init__(self, lane: OtaLane):
        self.lane = lane
        self.states: dict[str, list[str]] = {}
        self.tasks: dict[str, asyncio.Task] = {}

    async def start(self, name: str, project: str | None = "ios") -> None:
        self.states[name] = []
        self.tasks[name] = asyncio.create_task(self.lane.build(project, self.states[name].append))
        await settle()

    async def result(self, name: str):
        return await self.tasks[name]


@pytest.fixture
def heads():
    return ["c1"]


@pytest.fixture
def jenkins():
    return GatedJenkins()


@pytest.fixture
async def lane(jenkins, heads):
    async def head() -> str:
        return heads[-1]

    lane = OtaLane(jenkins, head)
    yield lane
    await lane.close()


async def test_three_requests_make_only_two_builds_and_the_waiting_one_takes_the_latest_commit(lane, jenkins, heads):
    r = Requests(lane)
    await r.start("a")
    assert jenkins.builds == [("ios", "c1")]  # 没有在打:马上开始
    await r.start("b")
    heads.append("c2")  # 第一个包打的时候,又有提交合进了 main
    await r.start("c")
    assert len(jenkins.builds) == 1  # 在打的只有一个,后面两个不会另开

    jenkins.finish(0)
    assert await r.result("a") == "v1"
    await settle()
    assert jenkins.builds[1] == ("ios", "c2")  # 等待的包开始时才取 main 最新的提交
    jenkins.finish(1)
    assert await r.result("b") == await r.result("c") == "v2"  # 并入的和等待的是同一个包
    assert len(jenkins.builds) == 2
    assert r.states == {"a": ["building"], "b": ["waiting", "building"], "c": ["merged", "building"]}


async def test_a_request_after_the_previous_build_finished_starts_a_new_one(lane, jenkins, heads):
    r = Requests(lane)
    await r.start("a")
    jenkins.finish(0)
    await r.result("a")
    heads.append("c2")
    await r.start("b")  # 前一个已经结束,不会并入它
    assert jenkins.builds == [("ios", "c1"), ("ios", "c2")]
    jenkins.finish(1)
    assert await r.result("b") == "v2" and r.states["b"] == ["building"]


async def test_a_failed_build_fails_all_its_waiters_but_the_waiting_build_still_runs(lane, jenkins):
    r = Requests(lane)
    await r.start("a")
    await r.start("b")
    await r.start("c")
    jenkins.failing = {0}
    jenkins.finish(0)
    with pytest.raises(RuntimeError, match="第 1 个包"):
        await r.result("a")
    await settle()
    assert len(jenkins.builds) == 2  # 等待的包为它自己的等待者照常开始
    jenkins.finish(1)
    assert await r.result("b") == await r.result("c") == "v2"


async def test_the_waiting_build_failing_fails_everyone_in_it_and_a_retry_joins_the_lane_again(lane, jenkins):
    r = Requests(lane)
    await r.start("a")
    await r.start("b")
    await r.start("c")
    jenkins.failing = {1}
    jenkins.finish(0)
    await r.result("a")
    await settle()
    jenkins.finish(1)
    for name in ("b", "c"):
        with pytest.raises(RuntimeError, match="第 2 个包"):
            await r.result(name)
    await r.start("b2")  # 用户重试:通道已经空了,重新开始
    assert r.states["b2"] == ["building"] and len(jenkins.builds) == 3
    jenkins.finish(2)
    assert await r.result("b2") == "v3"


async def test_a_cancelled_waiter_does_not_stop_the_build_or_the_others(lane, jenkins):
    r = Requests(lane)
    await r.start("a")
    await r.start("b")
    await r.start("c")
    r.tasks["b"].cancel()
    await settle()
    jenkins.finish(0)
    assert await r.result("a") == "v1"
    await settle()
    jenkins.finish(1)
    assert await r.result("c") == "v2"  # 并入的 c 不受 b 取消的影响


async def test_different_projects_have_their_own_lanes(lane, jenkins):
    r = Requests(lane)
    await r.start("a", "ios")
    await r.start("b", "android")
    assert [p for p, _ in jenkins.builds] == ["ios", "android"]  # 各打各的,不互相排队
    assert r.states == {"a": ["building"], "b": ["building"]}


async def test_closing_the_lane_mid_build_fails_everyone_and_does_not_get_stuck(lane, jenkins):
    r = Requests(lane)
    await r.start("a")
    await r.start("b")
    await lane.close()
    for name in ("a", "b"):
        with pytest.raises(RuntimeError, match="中断"):
            await r.result(name)
    await r.start("again")  # 通道还能继续用
    assert r.states["again"] == ["building"]


async def test_cancelling_the_driver_at_shutdown_leaves_no_stuck_lane(jenkins, heads):
    """打包请求挂着(Jenkins 一直不返回)时退出,close 也要能结束。"""

    async def head() -> str:
        return heads[-1]

    lane = OtaLane(jenkins, head)
    r = Requests(lane)
    await r.start("a")
    await asyncio.wait_for(lane.close(), 1)
    with pytest.raises(RuntimeError):
        await r.result("a")


# ---------------------------------------------------------------- 通过接受流程(真实 git)


class Accepting:
    def __init__(self, repos: Repos, repo: Repository):
        self.repos = repos
        self.jenkins = GatedJenkins()
        self.accepter = GraphAccepter(
            workspace=repos.workspace,
            jenkins=self.jenkins,
            feishu=FakeFeishu(),
            progress=RepositoryAcceptProgress(repo),
        )
        self.events: dict[str, list[tuple[int, str | None, str | None]]] = {}

    async def fix(self, defect_id: str, file: str):
        prepared = await self.repos.workspace.prepare(defect_id)
        (prepared.path / file).write_text(f"{defect_id}\n")
        done = await self.repos.workspace.finish(defect_id, f"fix: {defect_id}")
        fix = Fix(
            confidence=90, branch=f"fixmate/{defect_id}", commit=done.commit, judge="", summary=[], conclusion=[],
            files=[], conflicts=[],
        )  # fmt: skip
        return make_defect(defect_id, "review", fix=fix)

    def accept(self, defect) -> asyncio.Task:
        events = self.events.setdefault(defect.id, [])
        return asyncio.create_task(
            self.accepter.accept(defect, lambda step, ota, state=None: events.append((step, ota, state)))
        )

    async def until(self, predicate) -> None:
        for _ in range(500):
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("等待超时")


async def test_two_accepts_through_the_graph_share_the_lane_and_the_second_build_uses_the_latest_commit(tmp_path):
    a = Accepting(Repos(tmp_path), Repository(open_database(":memory:")))
    one, two = await a.fix("BUG-1", "one.txt"), await a.fix("BUG-2", "two.txt")

    first = a.accept(one)
    await a.until(lambda: len(a.jenkins.builds) == 1)  # BUG-1 的包在打
    second = a.accept(two)
    await a.until(lambda: any(s == "waiting" for _, _, s in a.events["BUG-2"]))
    assert len(a.jenkins.builds) == 1

    a.jenkins.finish(0)
    assert (await first).ota == "v1"
    await a.until(lambda: len(a.jenkins.builds) == 2)
    head = run(a.repos.clone, "rev-parse", "main")
    assert a.jenkins.builds[1][1] == head == a.repos.origin_main()  # 等待的包用开始时 main 的最新提交(含 BUG-2)
    assert a.jenkins.builds[0][1] != head
    a.jenkins.finish(1)
    assert (await second).ota == "v2"

    # 等待期间步骤数保持 4(前 4 步已完成),没有版本号;轮到它开始时再通知一次 building
    waiting = [e for e in a.events["BUG-2"] if e[2]]
    assert waiting == [(4, None, "waiting"), (4, None, "building")]
    assert [e[2] for e in a.events["BUG-1"] if e[2]] == ["building"]


async def test_a_failed_build_fails_the_accept_at_step_4_and_the_retry_needs_confirmation(tmp_path):
    from fix_mate.engine.ports import AcceptFailed

    a = Accepting(Repos(tmp_path), Repository(open_database(":memory:")))
    one = await a.fix("BUG-1", "one.txt")
    a.jenkins.failing = {0}
    task = a.accept(one)
    await a.until(lambda: len(a.jenkins.builds) == 1)
    a.jenkins.finish(0)
    with pytest.raises(AcceptFailed) as failed:
        await task
    assert failed.value.step == 4 and "第 1 个包" in failed.value.message
    await a.accepter.close()


async def test_shutdown_during_a_build_makes_the_accept_fail_instead_of_hanging(tmp_path):
    from fix_mate.engine.ports import AcceptFailed

    a = Accepting(Repos(tmp_path), Repository(open_database(":memory:")))
    one = await a.fix("BUG-1", "one.txt")
    task = a.accept(one)
    await a.until(lambda: len(a.jenkins.builds) == 1)
    await asyncio.wait_for(a.accepter.close(), 2)
    with pytest.raises(AcceptFailed, match="中断"):
        await asyncio.wait_for(task, 2)


async def test_three_concurrent_accepts_with_a_slow_fake_jenkins_build_only_twice(tmp_path):
    """三个缺陷同时接受(联调时 FakeJenkins 带延迟的形态):只打两个包,先到的单独一个,后两个共用第二个包。"""
    repos = Repos(tmp_path)
    repo = Repository(open_database(":memory:"))
    jenkins = FakeJenkins(delay=1.5)  # 比三个接受走完前 4 步的时间长,保证它们都赶上第一个包还没打完
    accepter = GraphAccepter(
        workspace=repos.workspace, jenkins=jenkins, feishu=FakeFeishu(), progress=RepositoryAcceptProgress(repo)
    )
    helper = Accepting(repos, repo)
    defects = [await helper.fix(f"BUG-{i}", f"f{i}.txt") for i in (1, 2, 3)]
    states: dict[str, list[str]] = {d.id: [] for d in defects}

    def progress(defect_id):
        return lambda step, ota, state=None: state and states[defect_id].append(state)

    results = await asyncio.gather(*(accepter.accept(d, progress(d.id)) for d in defects))

    assert len(jenkins.builds) == 2  # 三个缺陷只打了两个包
    versions = sorted(r.ota for r in results)
    assert versions == ["3.8.0.2401", "3.8.0.2402", "3.8.0.2402"]
    assert sorted(map(tuple, states.values())) == [("building",), ("merged", "building"), ("waiting", "building")]
    assert jenkins.builds[1] == run(repos.clone, "rev-parse", "main")  # 第二个包包含三个缺陷
    await accepter.close()
