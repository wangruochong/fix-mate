"""多项目第 4 步:确认原目标、对账、必要时只重放本次修复。"""

import asyncio
from collections.abc import Awaitable, Callable

from fix_mate.adapters.git import (
    GitError,
    PushNotSent,
    PushRejected,
    PushRemoteUnavailable,
    PushRetryable,
    PushTipMoved,
)
from fix_mate.domain.models import AcceptError, AcceptRecord, Defect, PushReplay
from fix_mate.engine.ports import AcceptReviewRequired
from fix_mate.services.projects import ProjectRuntime
from fix_mate.store.repository import Repository

_MAX_ATTEMPTS = 3
_RETRY_DELAY = 0.25


class PushRecovery:
    def __init__(
        self,
        repo: Repository,
        project: ProjectRuntime,
        defect: Defect,
        *,
        note: Callable[[str], None],
        validate: Callable[[], Awaitable[None]],
        handoff: Callable[[PushReplay], Awaitable[None]],
    ):
        self._repo = repo
        self._git = project.workspace
        self._preaccept = project.preaccept
        self._defect = defect
        self._note = note
        self._validate = validate
        self._handoff = handoff

    def _save(self, record: AcceptRecord) -> None:
        self._repo.save_accept_record(self._defect.id, record)

    async def push(self, record: AcceptRecord) -> str:
        picked = record.picked_commit
        fix = self._defect.fix
        if not picked or fix is None:
            raise GitError("没有完整的已审核修复和合入记录,不会推送。")
        if record.push_sha:
            # 上次可能已经写到远端,不能退回到另一个 SHA 或再次发送。
            return await self._confirm_push(record, picked)

        rejected_tip: str | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                tip = await self._git.publish_tip()
            except PushRemoteUnavailable as e:
                reason = str(e)
            else:
                if await self._git.published_at(picked, tip):  # 兼容没有 push_sha 的旧记录
                    return picked
                if rejected_tip is not None and (
                    rejected_tip == tip or not await self._git.published_at(rejected_tip, tip)
                ):
                    raise GitError("推送被拒绝,但未确认远端分支正常前进。已保留现场,请核对分支历史。")
                rejected_tip = None
                commit = await self._candidate(record, picked, tip)
                try:
                    sha = await self._try_push(record, commit, tip)
                except (PushTipMoved, PushRejected) as e:
                    rejected_tip, reason = tip, str(e)
                except PushRetryable as e:
                    reason = str(e)
                except PushNotSent:
                    raise  # 明确未发布,但权限、配置等原因不应自动重试
                except GitError as e:
                    if not record.push_sha:
                        raise
                    return await self._confirm_push(record, picked, reason=str(e))
                else:
                    await self._settle_if_replayed(record, picked, sha)
                    return sha
            if attempt == _MAX_ATTEMPTS:
                raise GitError(f"已尝试 {attempt} 次。最后原因:{reason} 请处理后再重试接受。")
            self._note(f"{reason} 正在准备第 {attempt + 1}/{_MAX_ATTEMPTS} 次推送尝试…")
            await asyncio.sleep(_RETRY_DELAY * attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _candidate(self, record: AcceptRecord, picked: str, tip: str) -> str:
        fix = self._defect.fix
        assert fix is not None
        replay = record.push_replay
        if replay and replay.handoff:
            await self._return_to_review(picked, replay)
        checked_base = (
            record.reviewed_base or self._repo.get_fix_base(self._defect.id) or await self._git.parent(fix.commit)
        )
        if not await self._git.published_at(checked_base, tip):
            raise GitError("远端分支不再包含上次核对的基线,请先人工核对分支历史。")
        if replay and replay.tip == tip and replay.candidate:
            return replay.candidate
        if (
            replay is None
            and await self._git.parent(picked) == tip
            and checked_base == tip
            and await self._git.reviewed_patch(picked) == await self._git.reviewed_patch(fix.commit)
        ):
            return picked
        await self._git.check_push_replay(picked, tip)
        if replay and replay.candidate and not await self._git.published_at(replay.tip, tip):
            raise GitError("远端分支不再包含上次重放的基线,请先人工核对分支历史。")
        result = await self._preaccept.replay_for_push(
            self._defect, self._git, picked=picked, tip=tip,
            checked_base=replay.tip if replay and replay.candidate else checked_base,
            previous=replay.candidate if replay else None,
            message=await self._git.picked_message(picked), note=self._note,
        )  # fmt: skip
        replay = PushReplay(tip=tip, candidate=result.fix.commit if result.fix else None, fix=result.fix)
        if result.kind != "proceed":
            replay.handoff = AcceptError(step=3, message=result.message, kind=result.kind, files=result.files)
        record.push_replay = replay
        self._save(record)
        if replay.handoff:
            await self._return_to_review(picked, replay)
        if not replay.candidate:
            raise GitError("没有完成重新合入,不会推送。")
        return replay.candidate

    async def _confirm_push(self, record: AcceptRecord, picked: str, *, reason: str = "") -> str:
        assert record.push_sha
        sha = record.push_sha
        self._note("正在核对原远端是否收到这次推送…")
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                tip = await self._git.publish_tip()
                found = await self._git.published_at(sha, tip)
            except PushRemoteUnavailable as e:
                detail = str(e)
            except GitError as e:
                detail = str(e)
                break  # 配置、权限或本地仓库异常,继续查询也没有用
            else:
                if found:
                    await self._settle_if_replayed(record, picked, sha)
                    return sha
                detail = "原远端分支没有找到这次推送的确切提交。"
            if attempt < _MAX_ATTEMPTS:
                await asyncio.sleep(_RETRY_DELAY * attempt)
        prefix = f"{reason} " if reason else ""
        raise GitError(f"{prefix}推送结果仍不明确:{detail} 已保留现场,不会重复推送,请先人工核对。")

    async def _try_push(self, record: AcceptRecord, commit: str, tip: str) -> str:
        # 原合入仍在专属主分支;验证项目/归属以及 HEAD 与记录一致。候选在独立 worktree 生成。
        await self._validate()
        record.push_sha = commit
        self._save(record)
        try:
            return await self._git.push_reviewed(commit, tip)
        except PushNotSent:
            record.push_sha = None  # Git 明确拒绝,才可以尝试另一个提交
            self._save(record)
            raise

    async def _settle_if_replayed(self, record: AcceptRecord, picked: str, sha: str) -> None:
        replay = record.push_replay
        if replay and replay.candidate == sha:
            await self._git.settle_picked(self._defect.id, picked, replay.tip)

    async def _return_to_review(self, picked: str, replay: PushReplay) -> None:
        await self._git.settle_picked(self._defect.id, picked, replay.tip)
        await self._handoff(replay)
        raise AcceptReviewRequired()
