"""开发调试用的操作(仅开发模式):和前端假后端 `web/src/mock/handlers.ts` 里的 `/api/dev/*` 一一对应。

它们都是「假装外面发生了什么」:AI 出错了、AI 判断信息不足、创建人在飞书回复了、等了 3 天。
做法尽量走和真实情况同一条路(注入假飞书的回复、再让轮询检查去发现它),不绕过业务规则。
"""

import uuid
from datetime import timedelta

from fix_mate.adapters.fakes import ENOUGH_REPLY, INSUFFICIENT_REPLY, FakeCodeFixer, FakeFeishu
from fix_mate.clock import Clock
from fix_mate.domain.models import Defect, DefectState
from fix_mate.engine.external import Workspace
from fix_mate.engine.ports import Skipped
from fix_mate.services.asker import Asker
from fix_mate.services.errors import DomainError, NotFound
from fix_mate.services.scheduler import Scheduler
from fix_mate.store.repository import Repository

#: AI 向创建人提问时用的假问题,第几轮问第几组(和前端假后端一致)
ASK_POOL = [
    ["是在 Android 还是 iOS 上出现的?什么机型和系统版本?", "能稳定复现吗?具体的操作步骤是什么?"],
    ["谢谢,还差一点:出问题时界面上有报错提示或截图吗?", "是从哪个入口进入的这个页面?"],
    ["最后确认一下:这个问题是最近哪个版本开始出现的?"],
]

NO_WORKING = "现在没有正在处理的缺陷"
NO_WAITING = "现在没有等待补充的缺陷"


class DevTools:
    def __init__(
        self,
        repo: Repository,
        scheduler: Scheduler,
        asker: Asker,
        feishu: FakeFeishu,
        clock: Clock,
        fixer: FakeCodeFixer | None = None,
        workspace: Workspace | None = None,
    ):
        self._workspace = workspace
        self._repo = repo
        self._scheduler = scheduler
        self._asker = asker
        self._feishu = feishu
        self._clock = clock
        #: 假的改代码。没有(用的是模拟执行器或真实 Claude)时,出错直接由调度器让它暂停
        self._fixer = fixer

    async def materialize_demo_fixes(self) -> int:
        """演示数据里的待审核缺陷,修复提交号是编造的(7 位),沙盒仓库里并没有这个提交,接受时 cherry-pick 会失败。
        这里给它们在沙盒仓库里各补一个真实的分支和提交(一个演示文件),并把缺陷里的提交号换成真的,
        这样演示数据也能完整走通接受流程。真实提交的哈希是 40 位,已经换过的不会再动。返回处理了几个。"""
        if self._workspace is None:
            return 0
        done = 0
        for defect in self._repo.all_defects():
            fix = defect.fix
            if defect.state != "review" or fix is None or len(fix.commit) >= 40:
                continue
            await self._workspace.discard(defect.id)  # 上一次留下的同名分支(重置前的)不能挡路
            prepared = await self._workspace.prepare(defect.id)
            folder = prepared.path / "fixmate-demo"
            folder.mkdir(exist_ok=True)
            # 带上随机串:这个演示文件之前接受过的话,main 上已经有同名同内容的文件,
            # 写一样的就「没有任何修改」,引擎启动会失败
            stamp = uuid.uuid4().hex[:8]
            (folder / f"{defect.id}.md").write_text(f"# {defect.id} {defect.title}\n\n演示用的修复提交({stamp})。\n")
            finished = await self._workspace.finish(defect.id, f"fix: {defect.id} {defect.title}")
            self._repo.save_fix_base(defect.id, finished.base_commit)
            self._repo.save_defect(
                defect.model_copy(
                    update={"fix": fix.model_copy(update={"commit": finished.commit, "branch": prepared.branch})}
                )
            )
            done += 1
        return done

    def _pick(self, defect_id: str | None, state: DefectState, none_message: str, wrong_message: str) -> Defect:
        """要操作的缺陷:指定了就用它(状态不对报错),没指定就取第一个处于这个状态的。"""
        if defect_id:
            defect = self._repo.get_defect(defect_id)
            if defect is None:
                raise NotFound("缺陷不存在")
            if defect.state != state:
                raise DomainError(wrong_message)
            return defect
        found = next((d for d in self._repo.all_defects() if d.state == state), None)
        if found is None:
            raise DomainError(none_message)
        return found

    def _waiting(self, defect_id: str | None) -> Defect:
        return self._pick(defect_id, "waiting_reply", NO_WAITING, f"{defect_id} 不在等待补充")

    async def fail(self, defect_id: str | None = None) -> None:
        """让正在处理的缺陷出错:转给你(暂停,原因 error)。"""
        async with self._scheduler.lock:
            defect = self._pick(defect_id, "analyzing", NO_WORKING, "只有正在处理的缺陷会出错")
            if self._fixer is not None:
                self._fixer.fail_next(defect.id)  # 它的下一次 AI 调用会失败,走和真实出错一样的路
            else:
                await self._scheduler.fail_now(defect, "模拟的故障:AI 处理失败")

    async def not_code(self, defect_id: str | None = None) -> None:
        """让 AI 判断正在处理的缺陷不是改代码能解决的:转给你确认(暂停,原因 not_code,带 AI 的理由)。"""
        async with self._scheduler.lock:
            defect = self._pick(defect_id, "analyzing", NO_WORKING, "只有正在处理的缺陷会被判断为不是代码问题")
            await self._scheduler.pause_now(defect, "preempted")
            fresh = self._repo.get_defect(defect.id)
            if fresh is not None and fresh.state == "paused":  # 恰好处理完了的,结果已经按结果处理
                await self._scheduler._apply_result(
                    fresh, Skipped("模拟:这是一条产品体验建议,没有确定的代码修改目标。")
                )
                await self._scheduler.reconcile()

    async def needs_info(self, defect_id: str | None = None) -> None:
        """让 AI 判断这个缺陷信息不足:停下手上的处理,@ 创建人提问(或转给你)。"""
        async with self._scheduler.lock:
            if defect_id:
                defect = self._repo.get_defect(defect_id)
                if defect is None:
                    raise NotFound("缺陷不存在")
            else:
                defect = self._pick(None, "analyzing", NO_WORKING, "")
            if defect.state not in ("analyzing", "queued"):
                raise DomainError("只有处理中或排队中的缺陷会信息不足")
            if defect.state == "analyzing":
                await self._scheduler.pause_now(defect, "preempted")
                defect = self._repo.get_defect(defect.id) or defect
                if defect.state != "paused":
                    raise DomainError(f"{defect.id} 刚刚已经处理完了")
                await self._scheduler.discard_progress(defect.id)  # 做到一半的进度作废:对方回复后从判断重新开始
            round_ = defect.wait.round + 1 if defect.wait else 1
            await self._asker.on_needs_info(defect, list(ASK_POOL[min(round_ - 1, len(ASK_POOL) - 1)]))
            await self._scheduler.reconcile()

    async def reply(self, enough: bool, defect_id: str | None = None) -> None:
        """假装创建人在评论区回复了,然后立刻检查回复。enough 为假表示回复了但信息仍然不够。"""
        async with self._scheduler.lock:
            defect = self._waiting(defect_id)
            wait = defect.wait
            assert wait is not None
            last_ai = max((m.at for m in wait.thread if m.who == "ai"), default=wait.asked_at)
            at = max(self._clock.now(), last_ai.replace(microsecond=0) + timedelta(seconds=1))  # 评论时间只到秒
            self._feishu.add_reply(
                defect.id,
                defect.creator_key or "u-dev",
                wait.asked_name,
                ENOUGH_REPLY if enough else INSUFFICIENT_REPLY,
                at,
            )
        await self._asker.check_waiting()

    async def timeout(self, defect_id: str | None = None) -> None:
        """假装等满了 3 天:把截止时间拨到过去,然后立刻检查。"""
        async with self._scheduler.lock:
            defect = self._waiting(defect_id)
            assert defect.wait is not None
            defect.wait.deadline_at = self._clock.now() - timedelta(seconds=1)
            self._repo.save_defect(defect)
        await self._asker.check_waiting()
