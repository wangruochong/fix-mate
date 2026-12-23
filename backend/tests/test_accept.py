"""接受流程的测试:真实的 git + 假的 Jenkins 和飞书。重点是失败、重试和「不能做两次」的步骤。"""

import asyncio
import base64
from itertools import pairwise

import httpx
import pytest

from fix_mate.adapters.fakes import FakeFeishu, FakeJenkins
from fix_mate.adapters.jenkins import JenkinsClient
from fix_mate.domain.models import AcceptRecord
from fix_mate.domain.settings import AppSettings, JenkinsProject
from fix_mate.engine.accept_graph import ACCEPT_STEPS
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.engine.ports import AcceptFailed
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository, RepositoryAcceptProgress
from tests.conftest import make_defect
from tests.git_helpers import Repos, run


class Setup:
    def __init__(self, repos: Repos, repo: Repository):
        self.repos = repos
        self.jenkins = FakeJenkins()
        self.feishu = FakeFeishu()
        self.progress = RepositoryAcceptProgress(repo)
        self.accepter = GraphAccepter(
            workspace=repos.workspace, jenkins=self.jenkins, feishu=self.feishu, progress=self.progress
        )
        self.events: list[tuple[int, str | None]] = []
        self.defect = None

    def _on_progress(self, step: int, ota: str | None) -> None:
        self.events.append((step, ota))

    async def prepare_fix(self):
        """先让引擎产出一个待审核的修复(分支上有一个提交)。"""
        prepared = await self.repos.workspace.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        done = await self.repos.workspace.finish("BUG-1", "fix: BUG-1")
        from fix_mate.domain.models import Fix

        fix = Fix(
            confidence=90,
            branch="fixmate/BUG-1",
            commit=done.commit,
            judge="",
            summary=[],
            conclusion=[],
            files=[],
            conflicts=[],
        )
        self.defect = make_defect("BUG-1", "review", fix=fix)

    async def accept(self, prefix: str = ""):
        return await self.accepter.accept(self.defect, self._on_progress, prefix)


@pytest.fixture
async def acc(tmp_path):
    s = Setup(Repos(tmp_path), Repository(open_database(":memory:")))
    await s.prepare_fix()
    return s


async def test_a_successful_accept_runs_seven_steps_in_order(acc):
    result = await acc.accept()

    assert acc.repos.origin_file("a.txt") == "line1\nFIXED\nline3"  # 修复已在远端 main
    assert result.commit == acc.repos.origin_main() and result.ota == "3.8.0.2401"
    assert run(acc.repos.clone, "branch", "--list", "fixmate/BUG-1") == ""  # 临时分支已删除
    assert acc.jenkins.builds == [result.commit]  # 对最终推送的提交打包
    assert acc.feishu.resolved == ["BUG-1"] and acc.feishu.comments == [("BUG-1", "#3.8.0.2401")]
    assert [e[0] for e in acc.events] == [0, 1, 2, 3, 4, 5, 6, 7]  # 进度逐步汇报
    assert acc.events[-1][1] == "3.8.0.2401"


async def test_step_delay_pauses_after_each_step_but_not_after_the_last(acc):
    """演示模式:每一步之间停一会儿,界面才看得到步骤切换;最后一步完成后不用再等。"""
    stamps: list[float] = []
    acc.accepter._step_delay = 0.1
    acc.events.clear()
    loop_time = asyncio.get_running_loop().time
    acc._on_progress = lambda step, ota: stamps.append(loop_time())
    await acc.accepter.accept(acc.defect, acc._on_progress)
    gaps = [b - a for a, b in pairwise(stamps[1:])]  # 第 1 步到第 7 步完成之间的间隔
    assert len(stamps) == 8 and all(g >= 0.09 for g in gaps[:5])


async def test_the_defects_project_is_passed_to_jenkins(acc):
    acc.defect = acc.defect.model_copy(update={"project": "ios"})
    await acc.accept()
    assert acc.jenkins.projects == ["ios"]


async def test_an_unknown_project_fails_before_anything_is_pushed(acc):
    """push 不可撤销:找不到打包的 job 时,必须在第一步之前就报错,而不是 push 完才发现。"""

    def refuse(project):
        raise RuntimeError(f"项目「{project}」还没有配置 Jenkins 打包的 job。")

    acc.jenkins.check_project = refuse
    acc.defect = acc.defect.model_copy(update={"project": "web"})
    origin_before = acc.repos.origin_main()
    with pytest.raises(AcceptFailed, match="项目「web」还没有配置") as failed:
        await acc.accept()
    assert failed.value.step == -1 and acc.repos.origin_main() == origin_before


def target_accepter(acc, jenkins, *, strict=True):
    return GraphAccepter(
        workspace=acc.repos.workspace,
        jenkins=jenkins,
        feishu=acc.feishu,
        progress=acc.progress,
        strict_target=strict,
    )


@pytest.mark.parametrize("status", [200, 302, 401, 404])  # 登录页可能返回 200,但没有 job JSON
async def test_named_project_checks_jenkins_job_before_any_accept_step(acc, status):
    requests = []

    def respond(request):
        requests.append((request.method, request.url.path))
        assert acc.repos.origin_main() == origin_before
        return httpx.Response(status)

    settings = AppSettings(
        jenkins_url="https://ci.example.com", jenkins_projects=[JenkinsProject(key="android", job="folder/ota")]
    )
    acc.defect.project = "android"
    origin_before = acc.repos.origin_main()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        jenkins = JenkinsClient(settings=lambda: settings, token=lambda: None, client=client)
        acc.accepter = target_accepter(acc, jenkins)
        with pytest.raises(AcceptFailed) as failed:
            await acc.accept()

    assert failed.value.step == -1
    assert requests == [("GET", "/job/folder/job/ota/api/json")]
    assert acc.progress.get("BUG-1") == AcceptRecord()
    assert acc.repos.origin_main() == origin_before
    assert run(acc.repos.clone, "branch", "--list", "fixmate/BUG-1") == "fixmate/BUG-1"


@pytest.mark.parametrize("project,expected_job", [(None, None), ("ios", None), ("android", "old-job")])
async def test_strict_accept_requires_the_confirmed_named_job_and_never_falls_back(acc, project, expected_job):
    def refuse_network(request):
        pytest.fail(f"不应请求 Jenkins:{request.url}")

    settings = AppSettings(
        jenkins_url="https://ci.example.com", jenkins_projects=[JenkinsProject(key="android", job="ota")]
    )
    acc.defect.project = project
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse_network)) as client:
        jenkins = JenkinsClient(settings=lambda: settings, token=lambda: None, client=client)
        accepter = target_accepter(acc, jenkins)
        with pytest.raises(AcceptFailed, match=r"项目|job 已变更") as failed:
            await accepter.accept(acc.defect, acc._on_progress, expected_job=expected_job)
    assert failed.value.step == -1
    assert acc.progress.get("BUG-1") == AcceptRecord()


@pytest.mark.parametrize(
    "record", [AcceptRecord(running=0), AcceptRecord(done=3), AcceptRecord(done=4, running=4, pushed_commit="abc")]
)
async def test_strict_accept_refuses_started_legacy_record_without_target(acc, record):
    acc.defect.project = "android"
    acc.progress.save("BUG-1", record)
    acc.accepter = target_accepter(acc, acc.jenkins)
    with pytest.raises(AcceptFailed, match="旧的接受进度没有记录 Jenkins 打包目标") as failed:
        await acc.accept()
    assert failed.value.step == record.done
    assert acc.progress.get("BUG-1") == record
    assert acc.jenkins.builds == []


@pytest.mark.parametrize("strict", [False, True])
async def test_restart_uses_the_frozen_jenkins_target_with_current_auth(acc, strict):
    settings = AppSettings(
        jenkins_url="https://old.example.com/ci/",
        jenkins_user="old-bot",
        jenkins_projects=[JenkinsProject(key="android", job="folder/ota", commit_param="OLD_COMMIT")],
    )
    token = "first-secret"
    requests = []
    origin_before = acc.repos.origin_main()
    acc.defect.project = "android"

    def respond(request):
        requests.append(request)
        path = request.url.path
        if request.method == "POST":
            return httpx.Response(201, headers={"Location": "https://internal/queue/item/7/"})
        if path.endswith("/queue/item/7/api/json"):
            return httpx.Response(200, json={"executable": {"number": 12}})
        if path.endswith("/12/api/json"):
            return httpx.Response(200, json={"building": False, "result": "SUCCESS", "displayName": "#42"})
        return httpx.Response(200, json={"name": "ota"})

    async def fail_sync():
        assert acc.progress.get("BUG-1").model_dump()["jenkins_target"] == {
            "base_url": "https://old.example.com/ci",
            "job": "folder/ota",
            "commit_param": "OLD_COMMIT",
        }
        raise RuntimeError("停止在第一个 Git 操作")

    original_sync = acc.repos.workspace.sync_main
    acc.repos.workspace.sync_main = fail_sync

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        jenkins = JenkinsClient(settings=lambda: settings, token=lambda: token, client=client, poll_interval=0)
        acc.accepter = target_accepter(acc, jenkins, strict=strict)
        with pytest.raises(AcceptFailed, match="停止在第一个 Git 操作"):
            await acc.accept("第一次")
        assert acc.repos.origin_main() == origin_before
        assert [r.method for r in requests] == (["GET"] if strict else [])
        requests.clear()
        assert "first-secret" not in acc.progress.get("BUG-1").model_dump_json()
        assert "old-bot" not in acc.progress.get("BUG-1").model_dump_json()

        settings = AppSettings(
            jenkins_url="https://new.example.com",
            jenkins_user="new-bot",
            jenkins_projects=[JenkinsProject(key="other", job="different", commit_param="NEW_COMMIT")],
        )
        token = "new-secret"
        acc.defect.project = "other"
        acc.repos.workspace.sync_main = original_sync
        acc.accepter = target_accepter(acc, jenkins, strict=strict)  # 新引擎,通过进度存储读回快照
        with pytest.raises(AcceptFailed, match="恢复原 Jenkins 地址"):
            await acc.accept("第二次")
        assert requests == [] and acc.repos.origin_main() == origin_before

        settings.jenkins_url = "https://OLD.example.com:443/ci/"
        result = await acc.accepter.accept(acc.defect, acc._on_progress, "第二次", expected_job="different")

    assert result.ota == "42" and result.commit == acc.repos.origin_main()
    precheck = [("GET", "/ci/job/folder/job/ota/api/json")] if strict else []
    assert [(r.method, r.url.path) for r in requests] == [
        *precheck,
        ("POST", "/ci/job/folder/job/ota/buildWithParameters"),
        ("GET", "/ci/queue/item/7/api/json"),
        ("GET", "/ci/job/folder/job/ota/12/api/json"),
    ]
    assert all(r.url.host == "old.example.com" for r in requests)
    trigger = next(r for r in requests if r.method == "POST")
    assert trigger.content == f"OLD_COMMIT={result.commit}".encode()
    assert all(
        r.headers["Authorization"] == "Basic " + base64.b64encode(b"new-bot:new-secret").decode() for r in requests
    )
    assert run(acc.repos.clone, "log", "origin/main", "-1", "--format=%s") == "[第一次][BUG-1]BUG-1"


async def test_push_guard_runs_before_marking_push_as_started_and_not_after_success(acc):
    attempts = []
    origin_before = acc.repos.origin_main()

    async def guard(defect_id):
        attempts.append(defect_id)
        assert acc.progress.get(defect_id).done == 3
        assert acc.progress.get(defect_id).running is None
        if len(attempts) == 1:
            raise RuntimeError("当前发布目标不一致")

    acc.accepter = GraphAccepter(
        workspace=acc.repos.workspace, jenkins=acc.jenkins, feishu=acc.feishu, progress=acc.progress, before_push=guard
    )
    with pytest.raises(AcceptFailed, match="当前发布目标不一致") as failed:
        await acc.accept()
    assert failed.value.step == 3 and acc.repos.origin_main() == origin_before
    assert acc.progress.get("BUG-1").running is None
    await acc.accept()
    await acc.accept()  # 进度尚未清除,所有步骤都已完成
    assert attempts == ["BUG-1", "BUG-1"]


async def test_restart_after_build_skips_jenkins_even_without_a_frozen_target(acc):
    def refuse(project):
        pytest.fail("OTA 打包已经完成,不应预检 Jenkins")

    acc.jenkins.check_project = refuse
    acc.accepter = target_accepter(acc, acc.jenkins)
    acc.progress.save("BUG-1", AcceptRecord(done=5, pushed_commit="abc", ota="42"))
    result = await acc.accept()

    assert (result.commit, result.ota) == ("abc", "42")
    assert acc.jenkins.builds == []
    assert acc.feishu.resolved == ["BUG-1"] and acc.feishu.comments == [("BUG-1", "#42")]


@pytest.mark.parametrize("failing", ["fetch", "push", "build_ota", "mark_resolved", "comment"])
async def test_a_failure_reports_the_step_and_a_retry_continues_without_redoing_finished_steps(acc, failing):
    """每个会失败的外部步骤:失败后说明卡在哪一步,重试只做剩下的,不重复 push 和打包。"""
    boom = RuntimeError(f"{failing} 出错了")
    target = {
        "fetch": (acc.repos.workspace, "sync_main"),  # 第 1 步
        "push": (acc.repos.workspace, "push_main"),  # 第 4 步
        "build_ota": (acc.jenkins, None),  # 第 5 步
        "mark_resolved": (acc.feishu, None),  # 第 6 步
        "comment": (acc.feishu, None),  # 第 7 步
    }[failing]
    expected_step = {"fetch": 0, "push": 3, "build_ota": 4, "mark_resolved": 5, "comment": 6}[failing]
    restore = None
    if target[1]:  # git 的方法:临时换成会失败的
        original = getattr(target[0], target[1])

        async def fail(*a, **k):
            raise boom

        setattr(target[0], target[1], fail)
        restore = lambda: setattr(target[0], target[1], original)  # noqa: E731
    else:
        target[0].failures[
            {"build_ota": "build_ota", "mark_resolved": "mark_resolved", "comment": "comment"}[failing]
        ] = boom

    with pytest.raises(AcceptFailed) as e:
        await acc.accept()
    assert e.value.step == expected_step
    assert failing in e.value.message or ACCEPT_STEPS[expected_step] in e.value.message
    assert acc.progress.get("BUG-1").done == expected_step  # 之前的步骤都已落盘

    # 故障排除后重试
    if restore:
        restore()
    else:
        target[0].failures.clear()
    if failing in ("build_ota", "comment"):  # 这两步不能安全重做:第一次重试会被拦下,要用户确认
        with pytest.raises(AcceptFailed, match="无法确认"):
            await acc.accept()
    result = await acc.accept()

    assert result.ota and acc.jenkins.builds == [result.commit]  # 无论哪一步失败,只打了一次包
    assert acc.feishu.resolved == ["BUG-1"]
    assert acc.repos.origin_file("a.txt") == "line1\nFIXED\nline3"
    # push 之后失败的,重试没有再放一遍修复(main 上只有一个修复提交)
    assert run(acc.repos.clone, "log", "origin/main", "--format=%s").splitlines().count("[BUG-1]BUG-1") == 1


async def test_a_step_that_must_not_be_repeated_needs_confirmation_after_an_interruption(acc):
    """打 OTA 包到一半中断(比如进程崩溃),不知道 Jenkins 有没有收到请求。不能自动重试,以免打两个包。"""
    acc.progress.save("BUG-1", AcceptRecord(done=4, running=4, pushed_commit="abc1234"))  # 模拟崩溃留下的现场

    with pytest.raises(AcceptFailed, match="请先到 Jenkins 确认") as first:
        await acc.accept()
    assert first.value.step == 4 and acc.jenkins.builds == []  # 没有打包

    result = await acc.accept()  # 用户确认后再点一次:才继续
    assert acc.jenkins.builds == ["abc1234"] and result.ota == "3.8.0.2401"


async def test_a_step_that_is_safe_to_repeat_continues_without_asking(acc):
    acc.progress.save("BUG-1", AcceptRecord(done=0, running=0))  # 第 1 步(切 main)中断过
    result = await acc.accept()
    assert result.ota


async def test_finished_steps_are_skipped_on_retry(acc):
    """上次已经推送成功,只是后面失败了:重试不能再 push、不能再放一遍修复。"""
    acc.jenkins.failures["build_ota"] = RuntimeError("Jenkins 不可用")
    with pytest.raises(AcceptFailed):
        await acc.accept()
    pushed_before = acc.repos.origin_main()
    acc.jenkins.failures.clear()
    with pytest.raises(AcceptFailed, match="无法确认"):
        await acc.accept()
    await acc.accept()
    assert acc.repos.origin_main() == pushed_before  # 远端 main 没有因为重试再多出提交


async def test_retry_starts_progress_from_the_finished_steps(acc):
    acc.jenkins.failures["build_ota"] = RuntimeError("x")
    with pytest.raises(AcceptFailed):
        await acc.accept()
    acc.events.clear()
    acc.jenkins.failures.clear()
    with pytest.raises(AcceptFailed):  # 第一次重试被拦下
        await acc.accept()
    assert acc.events[0][0] == 4  # 显示从第 5 步开始,而不是从头


async def test_unfinished_accepts_are_listed_for_recovery_and_forgotten_when_done(acc):
    acc.progress.save("BUG-1", AcceptRecord(done=3, running=4))
    assert acc.accepter.unfinished() == {"BUG-1": 4}
    acc.progress.save("BUG-1", AcceptRecord(done=2))
    assert acc.accepter.unfinished() == {"BUG-1": 2}
    await acc.accepter.forget("BUG-1")
    assert acc.accepter.unfinished() == {}


class TestCommitMessage:
    """放进主分支的提交信息是 `[前缀][缺陷编号]标题`,没有前缀就是 `[缺陷编号]标题`。"""

    @staticmethod
    def subject(acc, ref="origin/main"):
        return run(acc.repos.clone, "log", "-1", "--format=%s", ref)

    async def test_without_a_prefix(self, acc):
        acc.defect = acc.defect.model_copy(update={"title": "活动入口不显示红点"})
        await acc.accept()
        assert self.subject(acc) == "[BUG-1]活动入口不显示红点"

    async def test_with_a_prefix(self, acc):
        acc.defect = acc.defect.model_copy(update={"title": "活动入口不显示红点"})
        await acc.accept("pepper_path")
        assert self.subject(acc) == "[pepper_path][BUG-1]活动入口不显示红点"

    async def test_the_reviewed_fix_commit_is_left_untouched(self, acc):
        """用户审核的是分支上那个提交;接受时只是在主分支另提交一个,不改它。"""
        original = run(acc.repos.clone, "log", "-1", "--format=%H|%s", acc.defect.fix.commit)
        await acc.accept("pepper_path")
        assert run(acc.repos.clone, "log", "-1", "--format=%H|%s", acc.defect.fix.commit) == original

    async def test_a_retry_keeps_the_prefix_from_the_first_attempt(self, acc):
        """重试时不能因为这次填了别的前缀,而出现两个不同信息的提交。"""
        acc.feishu.failures["check_writable"] = RuntimeError("先失败一次")
        with pytest.raises(AcceptFailed):
            await acc.accept("第一次")
        del acc.feishu.failures["check_writable"]
        acc.jenkins.failures["build_ota"] = RuntimeError("打包失败")
        with pytest.raises(AcceptFailed):
            await acc.accept("第一次")  # 已经 push 了,信息已定
        del acc.jenkins.failures["build_ota"]
        with pytest.raises(AcceptFailed, match="无法确认"):
            await acc.accept("第二次")  # 打包中断过,第一次重试会被拦下让用户确认
        await acc.accept("第二次")  # 用户确认后再点一次;换了前缀,不应该生效
        assert self.subject(acc) == "[第一次][BUG-1]BUG-1"
        assert run(acc.repos.clone, "log", "origin/main", "--format=%s").count("[BUG-1]") == 1  # 只有一个提交
