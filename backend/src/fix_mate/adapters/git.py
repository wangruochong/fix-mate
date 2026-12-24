"""真实的 git 实现。所有操作都发生在 FixMate 专用的仓库克隆里,不碰用户日常的工作区。

目录约定:
    repo/                      专用克隆,主工作区一直停在 main,接受流程在这里操作
    worktrees_dir/<缺陷编号>/   每个缺陷处理期间的临时工作目录,分支是 fixmate/<缺陷编号>

这里每个注意点都来自实际验证(见设计文档第 10 节的「已验证的技术结论」):
- 同一分支不能在两个目录检出;有未提交修改的目录不能直接删,所以删目录前先把修改存成临时提交。
- 一个缺陷最终只留一个提交,cherry-pick 才干净。
- 不可把冲突留在共享的主工作区;需要人工处理时,变基停在该缺陷自己的工作目录。
- 绝不强推。旧单仓库模式重试一次;绑定发布目标的恢复流程只推送核对过的固定提交。
"""

import asyncio
import hashlib
import os
import re
import shutil
import stat
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from fix_mate.adapters.git_locks import clear_stale_lock
from fix_mate.domain.models import FixFile
from fix_mate.domain.scratch import EXCLUDE_SCRATCH_PATHSPEC, SCRATCH_DIR, SCRATCH_PATHSPEC, is_scratch_path
from fix_mate.engine.diffs import parse_diff
from fix_mate.engine.external import FinishedBranch, PreparedBranch

#: 符号重叠最多看多少个命中的文件(热点名字可能出现在几百个文件里,全列出来没有意义)
MAX_SYMBOL_FILES = 15

#: 缺陷编号只允许字母、数字和连字符。它会被拼进分支名和目录名,必须严格校验,防止路径穿越或参数注入
_DEFECT_ID = re.compile(r"[A-Za-z]+-\d+")
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_PUBLISH_QUERY_TIMEOUT = 60.0
_TEST_DIRS = {"test", "tests", "__tests__"}
_TEST_SCRIPT_SUFFIXES = {".coffee", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".py"}
_TEST_MARKERS = {"__init__.py", "__main__.py", "conftest.py"}


def commit_message(defect_id: str, title: str, prefix: str = "") -> str:
    """接受时放进主分支的提交信息:`[前缀][缺陷编号]标题`,没有前缀就是 `[缺陷编号]标题`。

    前缀来自用户输入,会拼进 git 提交信息:压成一行、去掉方括号,免得有人注入多行内容或伪造格式。
    """
    prefix = " ".join(prefix.replace("[", " ").replace("]", " ").split())
    title = " ".join(title.split())
    return f"[{prefix}][{defect_id}]{title}" if prefix else f"[{defect_id}]{title}"


def fixmate_author(name: str) -> str:
    """FixMate 代用户提交时的作者名:`用户名-fixmate`。读不到用户名就只叫 FixMate。"""
    name = name.strip()
    return f"{name}-fixmate" if name else "FixMate"


def normalize_remote(url: str) -> str:
    return re.sub(r"(\.git)?/*$", "", url.strip())


def remote_key(url: str) -> str:
    # 目标绑定要求同一个实际地址;不要把可能真实存在的 repo 与 repo.git 当作同一远端。
    return hashlib.sha256(url.strip().encode()).hexdigest()


def main_refspec(remote: str, branch: str) -> str:
    """只取主分支的引用。FixMate 只用 <远端>/<主分支>:大项目有几十个分支和上千个标签,全取会很慢甚至超时。"""
    return f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"


class GitError(Exception):
    """git 命令失败。"""


class ConflictError(GitError):
    """cherry-pick 或变基遇到冲突。仓库已经恢复到干净状态。"""


class NothingChanged(GitError):
    """AI 处理完之后,工作目录里没有任何修改。"""


class PushNotSent(GitError):
    """明确没有发布,但原因不是 Git 判定的 non-fast-forward。"""


class PushTipMoved(PushNotSent):
    """发送推送前发现远端分支已不在本次审核的基线上。"""


class PushRejected(PushNotSent):
    """Git 明确以 non-fast-forward 或 fetch-first 拒绝了目标分支。"""


class PushRemoteUnavailable(GitError):
    """发布前的只读远端查询遇到瞬时故障。"""


class PushRetryable(PushNotSent):
    """这次还未执行 push,可按原发布目标再次尝试。"""


def _remote_failure(output: bytes) -> tuple[str, bool]:
    """只用 Git 输出识别原因,不把可能含远端凭据的原文写入接受错误。"""
    text = output.decode(errors="replace").lower()
    if any(
        s in text
        for s in (
            "authentication failed",
            "permission denied",
            "could not read username",
            "http 401",
            "http 403",
            "returned error: 401",
            "returned error: 403",
        )
    ):
        return "认证失败或没有访问权限,请检查 Git 凭据和仓库权限。", False
    if any(s in text for s in ("repository not found", "does not appear to be a git repository")):
        return "没有找到远端仓库,请检查仓库地址和权限。", False
    if any(s in text for s in ("couldn't find remote ref", "remote ref does not exist")):
        return "远端没有找到待发布的分支。", False
    if any(s in text for s in ("protected branch", "pre-receive hook declined", "hook declined")):
        return "远端分支保护或仓库钩子拒绝了推送,请检查发布权限和规则。", False
    if "could not resolve host" in text or "could not resolve hostname" in text:
        return "无法解析 Git 远端主机。", True
    if any(
        s in text
        for s in (
            "connection reset",
            "connection timed out",
            "operation timed out",
            "failed to connect to",
            "connection refused",
            "temporary failure in name resolution",
        )
    ):
        return "与 Git 远端连接失败或超时。", True
    if any(f"returned error: {code}" in text for code in (502, 503, 504)):
        return "Git 远端服务暂时不可用。", True
    return "", False


@dataclass(frozen=True)
class ReviewTarget:
    """审核时要看的一处:文件(相对仓库根)和第一处改动的行号(从 1 开始)。"""

    path: str
    line: int


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_review_targets(diff: str) -> list[ReviewTarget]:
    """从 `git diff -U0` 的输出里取出每个文件的路径和第一处改动的行号。纯函数,不碰 git。"""
    targets: list[ReviewTarget] = []
    path: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            path = name[2:] if name.startswith("b/") else None  # /dev/null(删除的文件)没有路径
        elif line.startswith("@@") and path is not None:
            m = _HUNK.match(line)
            if m:
                targets.append(ReviewTarget(path, max(int(m.group(1)), 1)))
                path = None  # 只要每个文件的第一处
    return targets


class GitWorkspace:
    def __init__(
        self,
        repo: Path,
        worktrees_dir: Path,
        *,
        main_branch: str = "main",
        remote: str = "origin",
        env: dict[str, str] | None = None,
        author: str | None = None,
        review_dir: Path | None = None,
        assess_dir: Path | None = None,
        expected_remote: str | None = None,
    ):
        #: AI 判断缺陷时读代码的目录(独立的 worktree)。不给就直接读主工作区(测试用)
        self._assess_dir = assess_dir
        #: 给用户「去审核」用的专门目录:一个独立的 worktree,和 repo、worktrees 平级。不给就不能去审核
        self._review_dir = review_dir
        #: 接受时提交的作者名(同时是提交者)。邮箱沿用 git 配置里用户自己的,所以提交仍归在用户账号名下
        self._author = author
        self._repo = repo
        self._worktrees_dir = worktrees_dir
        self._worktrees_parent = worktrees_dir.parent.resolve()
        self._main = main_branch
        self._remote = remote
        self._expected_remote = expected_remote
        self._env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
        # 对同一个仓库的 git 操作排队执行,避免两个操作同时抢 .git 里的锁文件
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- 修复阶段

    async def prepare(self, defect_id: str) -> PreparedBranch:
        branch, path = self._names(defect_id)
        async with self._lock:
            await self._fetch_main()
            await self._git("worktree", "prune")  # 清掉上次异常退出留下的失效记录
            origin_main = await self._rev(f"{self._remote}/{self._main}")
            if path.exists():
                # 上一次已经建好了目录,只是还没来得及记录就中断了。沿用它,不要重复创建
                return PreparedBranch(path=path, branch=branch, base_commit=origin_main, rebased=False)
            if not await self._branch_exists(branch):
                await self._git("worktree", "add", "-b", branch, str(path), origin_main)
                return PreparedBranch(path=path, branch=branch, base_commit=origin_main, rebased=False)

            # 暂停后恢复:分支还在,从它重建目录
            await self._git("worktree", "add", str(path), branch)
            try:
                rebased = await self._rebase_if_main_moved(path, origin_main)
            except ConflictError:
                # 变基已经撤销,但目录还占着分支:一并删掉,只保留分支,否则下次无法再准备这个缺陷
                await self._git("worktree", "remove", "--force", str(path))
                raise
            return PreparedBranch(path=path, branch=branch, base_commit=origin_main, rebased=rebased)

    async def save_progress(self, defect_id: str) -> None:
        _, path = self._names(defect_id)
        async with self._lock:
            if not path.exists():
                return
            if await self._rebase_in_progress(path):  # 冲突现场(变基停在冲突上):撤销它,否则会把冲突标记提交成临时提交
                await self._git("rebase", "--abort", cwd=path, check=False)
            await self._commit_everything(defect_id, path)
            await self._git("worktree", "remove", str(path))

    async def finish(self, defect_id: str, message: str, *, drop_empty_tests: bool = False) -> FinishedBranch:
        _, path = self._names(defect_id)
        async with self._lock:
            finished = await self._finish(defect_id, path, message, drop_empty_tests=drop_empty_tests)
            await self._git("worktree", "remove", str(path))
            return finished

    async def _finish(
        self, defect_id: str, path: Path, message: str, *, base: str | None = None, drop_empty_tests: bool = False
    ) -> FinishedBranch:
        if base is not None and not await self._is_ancestor(base, "HEAD", cwd=path):
            raise GitError("修复工作目录没有建立在本次核对的基线上,不会整理提交。")
        if base is None:
            base = (await self._git("merge-base", "HEAD", self._tracking_ref, cwd=path)).strip()
        await self._stage_fix(defect_id, path)
        if drop_empty_tests:
            await self._drop_empty_test_additions(defect_id, path, base)
        await self._commit_staged(path, f"wip: {defect_id}")
        if await self._rev(f"{base}^{{tree}}", cwd=path) == await self._rev("HEAD^{tree}", cwd=path):
            raise NothingChanged("没有产生任何代码修改,没有可审核的内容。")
        # 把期间所有的临时提交压成一个:软重置回基线,再整体提交一次
        await self._git("reset", "--soft", base, cwd=path)
        await self._git(*self._commit_args(message), cwd=path, env=self._author_env())
        return FinishedBranch(commit=await self._rev("HEAD", cwd=path), base_commit=base)

    async def diff(self, base_commit: str, commit: str) -> list[FixFile]:
        return parse_diff(await self._git("diff", f"{base_commit}..{commit}"))

    async def discard(self, defect_id: str, *, safe: bool = False) -> None:
        branch, path = self._names(defect_id)
        async with self._lock:
            if safe:
                self._check_replay_path(path)
            if path.exists():
                if safe:
                    ref = f"refs/heads/{branch}"
                    await self._replay_marker(path, ref)
                    await self._require_idle(path, clean=True)
                    if await self._head_ref(path) != ref:
                        raise GitError("工作树不在本缺陷的分支上,不会清理。")
                    await self._git("worktree", "remove", str(path))
                else:
                    await self._git("worktree", "remove", "--force", str(path))
            if not safe:
                await self._git("worktree", "prune")
            if await self._branch_exists(branch):
                await self._git("branch", "-D", branch)

    async def preserve_rejected_branch(self, defect_id: str, completion_id: int) -> None:
        """重开前备份用户明确保留的分支;未提交改动不擅自丢弃。"""
        branch, path = self._names(defect_id)
        ref = f"refs/heads/{branch}"
        async with self._lock:
            self._check_replay_path(path)
            if path.exists():
                await self._replay_marker(path, ref)
                await self._require_idle(path, clean=True)
                if await self._head_ref(path) != ref:
                    raise GitError("工作树不在本缺陷的分支上,不会清理。")
            if oid := await self._ref_oid(ref):
                await self._preserve_ref(f"refs/fixmate/archived/{defect_id}/{completion_id}", oid)

    async def has_branch(self, defect_id: str) -> bool:
        branch, _ = self._names(defect_id)
        async with self._lock:
            return await self._branch_exists(branch)

    async def checkout_for_review(self, defect_id: str) -> Path:
        """让专门的审核目录停在这个缺陷修复分支的最新提交上,供用户用外部 git 客户端查看。返回这个目录。

        审核目录是一个独立的**共享克隆**(借用专属仓库的对象,不复制),里面只有这一个修复分支的历史:
        git 客户端(Fork)打开仓库时默认选中所有分支里最新的那个提交,如果审核目录和专属仓库共用引用,
        选中的就是别的分支(比如同事刚推的 beta)上更新的提交,而不是这个修复。只留这一条线,修复提交就是最上面那个。
        它用**游离 HEAD**停在提交上,不检出分支(分支删除、再检出都不受影响);用户在里面留下的改动会被强制丢掉。
        不碰主工作区(接受流程在那里操作),也不碰每个缺陷处理时的目录。

        例外:这个缺陷正处在**冲突现场**(接受时和 main 冲突,变基停在冲突上等用户解决)时,现场在它自己的工作目录里,
        就返回那个目录:用户要在那里解决冲突,而审核目录是所有缺陷共用的、每次打开都会被覆盖。
        """
        if self._review_dir is None:
            raise GitError("没有配置审核目录,不能去审核。")
        branch, path = self._names(defect_id)
        async with self._lock:
            if not await self._branch_exists(branch):
                raise GitError(f"修复分支不存在:{branch}。可能已经被接受或丢弃了。")
            if path.exists():  # 待审核的缺陷平时没有自己的工作目录;有,就是冲突现场
                return path
            commit = await self._rev(branch)
            await self._refresh_review_clone(branch, commit)
            return self._review_dir

    async def _refresh_review_clone(self, branch: str, commit: str) -> None:
        """审核目录是只含 branch 这一条线的共享克隆,停在 commit(游离 HEAD)。没有就建,有就换。"""
        review = self._review_dir
        assert review is not None
        if (review / ".git").is_file():  # 旧版本留下的链接 worktree:换成独立的共享克隆
            await self._git("worktree", "remove", "--force", str(review))
        await self._git("worktree", "prune")  # 目录被手动删掉过时,清掉残留记录
        if not (review / ".git").is_dir():
            if review.exists():
                shutil.rmtree(review)
            review.parent.mkdir(parents=True, exist_ok=True)
            await self._git(
                "clone", "--shared", "--no-checkout", "--no-tags", "--single-branch", "-b", branch,
                str(self._repo), str(review), cwd=review.parent,
            )  # fmt: skip
        else:
            await self._git("checkout", "-f", "--detach", commit, cwd=review)  # 先脱离分支,才能删它
            refs = await self._git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes", cwd=review)
            for ref in refs.split():
                await self._git("update-ref", "-d", ref, cwd=review)
            # 不用 fetch:共享克隆能直接读专属仓库的对象,建一个引用就行(fetch 要重新协商整段历史,实测 15 秒以上)
            await self._git("update-ref", f"refs/heads/{branch}", commit, cwd=review)
        await self._git("checkout", "-f", "--detach", commit, cwd=review)
        await self._git("clean", "-fdq", cwd=review)  # 上次冲突现场留下的新文件也清掉

    # ---------------------------------------------------------------- 接受前:冲突现场、核对

    async def prepare_conflict(self, defect_id: str) -> list[str]:
        """接受时和最新 main 冲突:把冲突现场放在**这个缺陷自己的工作目录**里,返回冲突的文件。

        用分支重建工作目录(`worktrees/<缺陷编号>`,分支在那里检出),再 `git rebase origin/main`,**遇到冲突就停下,
        不撤销**:变基停在冲突上,冲突标记留在文件里,这是 git 最自然的冲突状态。用户在里面解决、`git add`、
        `git rebase --continue`(Fork、VS Code 里都能做),再回来告诉 FixMate(`check_resolved`)。
        每个缺陷一个目录,互不覆盖;不放在审核目录(所有缺陷共用,每次打开都会被覆盖),
        也不放在专属仓库的主工作区(接受流程所有缺陷共用,留着冲突会让别的接受都失败)。
        注意:同一分支不能在两个目录检出,所以 main 本身不能在这里检出,变基基于 origin/main。
        """
        branch, path = self._names(defect_id)
        async with self._lock:
            await self._git("worktree", "prune")
            if path.exists():  # 上次的现场:重新来,用户没解决完的也丢掉(是他再次点接受才走到这里)
                await self._git("worktree", "remove", "--force", str(path))
            await self._git("worktree", "add", str(path), branch)
            await self._git("rebase", f"{self._remote}/{self._main}", cwd=path, check=False)
            out = await self._git("diff", "--name-only", "--diff-filter=U", cwd=path)
            return [line.strip() for line in out.splitlines() if line.strip()]

    async def reset_main(self) -> None:
        """把专属仓库的本地 main 对齐到远端(丢掉还没推送的提交)。冲突之后清理现场用。"""
        async with self._lock:
            await self._fetch_main()
            await self._git("checkout", self._main)
            await self._git("reset", "--hard", f"{self._remote}/{self._main}")

    async def check_resolved(self, defect_id: str) -> tuple[Path, str]:
        """用户说冲突解决了:校验现场,返回(工作目录, 最新 main 的提交)。没通过就抛出带原因的 GitError。

        校验:现场还在、变基已经结束(没有进行中的 rebase,用户做完了 `--continue`)、工作区没有未提交的改动、
        提交建立在最新的 origin/main 之上(用户中途 `--abort` 了,或者 main 又前进了,都不满足)。
        之后由调用方跑语法检查,再 `finish` 压成一个提交。
        """
        _, path = self._names(defect_id)
        async with self._lock:
            if not path.exists():
                raise GitError("冲突现场不见了(工作目录被删掉了)。请重新点「接受并发布」,会重新准备现场。")
            if await self._rebase_in_progress(path):
                raise GitError(
                    "变基还没有结束:请先解决全部冲突、`git add`,再执行 `git rebase --continue`(Fork 里点「继续变基」)。"
                )
            if (await self._git("status", "--porcelain", cwd=path)).strip():
                raise GitError("工作目录里还有没提交的改动。请先 `git add` 并提交(或 `git rebase --continue`)。")
            await self._fetch_main()
            tip = await self._rev(f"{self._remote}/{self._main}")
            if not await self._succeeded_in(path, "merge-base", "--is-ancestor", tip, "HEAD"):
                raise GitError(
                    "修复还不在最新 main 之上:变基被中止了,或者 main 在你解决期间又有了新提交。请重新点「接受并发布」。"
                )
            return path, tip

    async def _rebase_in_progress(self, path: Path) -> bool:
        """这个工作目录里是不是有一个停在冲突上的变基。"""
        for name in ("rebase-merge", "rebase-apply"):
            marker = (await self._git("rev-parse", "--git-path", name, cwd=path)).strip()
            if (path / marker).exists():
                return True
        return False

    async def _succeeded_in(self, cwd: Path, *args: str) -> bool:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=cwd, env=self._env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        return await proc.wait() == 0

    async def parent(self, commit: str) -> str:
        """一个提交的父提交(修复是压成一个提交、放在基线上的,它的父提交就是基线)。"""
        async with self._lock:
            return await self._rev(f"{commit}^")

    async def patch_id(self, commit: str) -> str:
        """这个提交的改动指纹(`git patch-id --stable`,不带上下文):只看增删的行,不看行号和上下文。
        变基之后提交号会变、行号和旁边的行可能变,但改动本身没变的话指纹不变,用它判断「方案有没有变」。"""
        async with self._lock:
            # -U0:不带上下文行。patch-id 默认连上下文一起算,变基后上下文常常变了(别人改了旁边的行),指纹就不一样了
            diff = await self._git("diff-tree", "-p", "-U0", "--no-color", "--no-ext-diff", commit)
            proc = await asyncio.create_subprocess_exec(
                "git", "patch-id", "--stable", cwd=self._repo, env=self._env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )  # fmt: skip
            out, _ = await proc.communicate(diff.encode())
            return out.decode().split()[0] if out.strip() else ""

    async def reviewed_patch(self, commit: str) -> str:
        """发布核对用的补丁指纹:不因行号变化而变,保留空格和二进制内容。"""
        self._check_oid(commit)
        async with self._lock:
            parent = await self._single_parent(commit)
            args = (
                "--no-replace-objects", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
                "--no-renames", "--binary", "--full-index", parent, commit, "--",
            )  # fmt: skip
            code, diff, err = await self._git_result(*args)
            if code:
                raise GitError(f"git diff 失败:{err.decode(errors='replace').strip()}")
            out = await self._git("patch-id", "--verbatim", input_data=diff)
            return out.split()[0] if out.strip() else ""

    async def symbol_overlap(
        self, base: str, identifiers: list[str], *, tip: str | None = None
    ) -> list[tuple[str, str]]:
        """基线之后 origin/main 上,改动里出现了这些标识符的提交,返回(短提交号, 标题),新的在前。

        用来发现「改动位置不重叠、但逻辑上相关」的情况:别人动了这个修复用到的函数或事件名。
        做法:取基线到 main 最新的**一份合并的 diff**(只有增删的行),在里面找这些名字,再查改到这些文件的提交。
        不用 `git log -G`:它对每个提交各算一次 diff,在 7 万个文件的真实仓库上 156 个提交要 27 秒,
        而一份合并的 diff 只要 0.3 秒。代价是标出的提交是「改过含这些名字的文件」的提交,不一定每个都改到了这个名字。
        """
        names = [i for i in identifiers if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", i)][:40]
        if not names:
            return []
        pattern = re.compile("(?:^|[^A-Za-z0-9_])(?:" + "|".join(names) + ")(?:[^A-Za-z0-9_]|$)")
        target = self._tracking_ref if tip is None else self._check_oid(tip)
        async with self._lock:
            diff = await self._git(
                "-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
                base, target, check=tip is not None,
            )  # fmt: skip
            files: list[str] = []
            current = ""
            for line in diff.splitlines():
                if line.startswith("+++ "):
                    current = line[4:].removeprefix("b/") if line != "+++ /dev/null" else ""
                elif current and line[:1] in "+-" and not line.startswith("---") and pattern.search(line[1:]):
                    if current not in files:
                        files.append(current)
                    current = ""  # 这个文件已经命中,不用再往下看它的其它行
                    if len(files) >= MAX_SYMBOL_FILES:
                        break
            found: dict[str, str] = {}
            for name in files:
                out = await self._git(
                    "-c", "core.quotepath=false", "--literal-pathspecs", "log", "--no-merges", "-n", "3",
                    "--format=%h%x09%s", f"{base}..{target}", "--", name, check=tip is not None,
                )  # fmt: skip
                for entry in out.splitlines():
                    short, _, subject = entry.partition("\t")
                    if short:
                        found.setdefault(short, subject)
                if tip is not None and not out:
                    found.setdefault(tip[:7], "冻结基线含符号相关改动（可能来自合并提交）")
        return list(found.items())

    async def review_targets(self, defect_id: str, *, limit: int = 20) -> list["ReviewTarget"]:
        """这个缺陷的修复改了哪些文件(不含只删除的文件),以及每个文件里第一处改动在第几行,按 diff 里的顺序。

        审核时用:在编辑器里直接打开这些文件并跳到改动处,在 git 客户端里直接看这个文件的历史(最上面就是修复提交)。
        修复是压成一个提交、放在基线上的,所以和它的父提交比就是整个修复。
        """
        branch, _ = self._names(defect_id)
        async with self._lock:
            if not await self._branch_exists(branch):
                return []
            out = await self._git(
                "diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=AMR", f"{branch}^", branch, check=False
            )
        return parse_review_targets(out)[:limit]

    async def checkout_for_assess(self) -> Path:
        """让判断用的目录停在远端主分支的最新提交上(先取最新),返回这个目录。

        为什么不直接读主工作区:它只在「准备仓库」和接受时才前进,判断时往往已经落后远端好几个提交,
        AI 会在过期的代码上判断;而接受流程可能正在那里操作(放进 main、还没推送),不能为了追最新去重置它。
        用独立的 worktree + 游离 HEAD,和审核目录同理,不占分支、不碰别的目录。没有配置时读主工作区。
        """
        if self._assess_dir is None:
            return self._repo
        async with self._lock:
            await self._fetch_main()
            commit = await self._rev(f"{self._remote}/{self._main}")
            if (self._assess_dir / ".git").exists():
                await self._git("checkout", "-f", "--detach", commit, cwd=self._assess_dir)
            else:
                await self._git("worktree", "prune")
                self._assess_dir.parent.mkdir(parents=True, exist_ok=True)
                await self._git("worktree", "add", "--detach", "--force", str(self._assess_dir), commit)
            return self._assess_dir

    # ---------------------------------------------------------------- 接受阶段(在专用克隆的主工作区)

    async def sync_main(self) -> None:
        async with self._lock:
            await self._fetch_main()
            await self._git("checkout", self._main)
            await self._git("merge", "--ff-only", f"{self._remote}/{self._main}")
            if self._expected_remote and await self._rev("HEAD") != await self._rev(f"{self._remote}/{self._main}"):
                raise GitError("专属主分支还有未推送的提交,不会混入这次发布。")

    async def cherry_pick(self, commit: str, message: str | None = None) -> str:
        async with self._lock:
            return await self._cherry_pick(commit, message)

    async def push_main(self, commit: str, message: str | None = None) -> str:
        async with self._lock:
            if self._expected_remote:
                if (await self._git("symbolic-ref", "-q", "HEAD", check=False)).strip() != f"refs/heads/{self._main}":
                    raise GitError("专属工作区没有在审核时确认的主分支上,已停止推送。")
                if (await self._git("status", "--porcelain")).strip():
                    raise GitError("专属主工作区有未提交的改动,已停止推送。")
            # 推送前再确认修复确实在 main 里。专属仓库可能在两步之间被整理过(重置到远端),
            # 此时之前「已放进 main」的记录就不成立了,推送一个没有修复的 main 会让后面的打包白做
            if not await self._already_applied(commit):
                if self._expected_remote:
                    raise GitError("专属主分支缺少已确认的修复,不会重新合入并推送。")
                await self._cherry_pick(commit, message)
            try:
                await self._push()
                return await self._rev("HEAD")
            except PushRejected:
                if self._expected_remote:
                    # 多项目在已确认目标上保留现场,不在发布失败后强制重置共享的主工作区。
                    raise GitError("原远端分支在接受期间有更新。已保留本次合入,需要先核对这次发布。") from None
                # 单仓库模式:远端在这期间有了新提交。把本地 main 对齐到远端,再把我们的提交放一次,重试一次。
                # 不强推:强推会覆盖别人的提交。
                await self._fetch_main()
                await self._git("reset", "--hard", f"{self._remote}/{self._main}")
                await self._cherry_pick(commit, message)
                await self._push()
                return await self._rev("HEAD")

    async def verify_picked_commit(self, commit: str) -> None:
        """接受途中本地主分支不能换成另一个提交,即使改动碰巧相同。"""
        async with self._lock:
            branch = (await self._git("symbolic-ref", "-q", "HEAD", check=False)).strip()
            if branch != f"refs/heads/{self._main}" or await self._rev("HEAD") != commit:
                raise GitError("待推送的提交和本次合入记录不一致,已停止推送。")
            await self._verify_push_url()

    async def publish_tip(self) -> str:
        """校验发布目标,取回并冻结本次核对使用的远端提交。"""
        async with self._lock:
            await self._verify_push_url()
            await self._verify_fetch_url()
            await self._publish_query("fetch", "--no-tags", self._remote, main_refspec(self._remote, self._main))
            return await self._rev(f"{self._tracking_ref}^{{commit}}")

    async def _publish_query(self, *args: str) -> str:
        """查询只更新本地跟踪引用,失败时可以按已知瞬态原因分类。"""
        try:
            async with asyncio.timeout(_PUBLISH_QUERY_TIMEOUT):
                code, out, err = await self._git_result(*args, env={"LC_ALL": "C"})
        except TimeoutError:
            raise PushRemoteUnavailable("查询 Git 远端超时。") from None
        if code:
            reason, transient = _remote_failure(err or out)
            failure = PushRemoteUnavailable if transient else GitError
            raise failure(f"查询 Git 远端失败:{reason or f'git {args[0]} 退出码 {code}。请检查远端和工作仓库。'}")
        return out.decode(errors="replace")

    async def published_at(self, commit: str, tip: str) -> bool:
        """只认提交本身,不以补丁等价推断发布已经发生。"""
        self._check_oid(commit)
        self._check_oid(tip)
        async with self._lock:
            return await self._is_ancestor(commit, tip)

    async def picked_message(self, commit: str) -> str:
        self._check_oid(commit)
        async with self._lock:
            return await self._commit_message(commit)

    async def check_push_replay(self, picked: str, tip: str) -> None:
        """只允许把本地主分支上记录的那一个合入提交重放到同一段历史。"""
        async with self._lock:
            await self._check_push_replay(picked, tip)

    async def _check_push_replay(self, picked: str, tip: str) -> str:
        self._check_oid(picked)
        self._check_oid(tip)
        await self._require_idle(self._repo, clean=True)
        if await self._head_ref(self._repo) != self._main_ref or await self._rev("HEAD") != picked:
            raise GitError("专属主工作区不是本次记录的合入提交,不会重放。")
        parent = await self._single_parent(picked)
        if not await self._is_ancestor(parent, tip):
            raise GitError("远端已不包含原基线,可能改写过历史,不会自动重放。")
        return parent

    async def prepare_push_replay(
        self, defect_id: str, picked: str, tip: str, *, previous: str | None = None
    ) -> tuple[PreparedBranch, list[str]]:
        """在缺陷分支里只重放 picked 这一个提交,真正冲突则停在现场。

        只接着处理带本轮标记的工作目录。创建目录后、写标记前中断的目录无法证明归属,
        会保留并报错,需先人工确认和移走;不会用 --force 重建。
        """
        branch, path = self._names(defect_id)
        ref = f"refs/heads/{branch}"
        async with self._lock:
            parent = await self._check_push_replay(picked, tip)
            self._check_replay_path(path)
            if previous is not None:
                self._check_oid(previous)
            prepared = PreparedBranch(path=path, branch=branch, base_commit=tip, rebased=parent != tip)
            if path.exists():
                marker = await self._replay_marker(path, ref)
                if not marker.is_file() or marker.read_text().splitlines() != [picked, tip]:
                    raise GitError("缺陷工作目录不是本次恢复留下的现场,不会覆盖。")
                if await self._rebase_in_progress(path):
                    await self._require_replay_rebase(path, ref, picked, tip)
                    conflicts = await self._unmerged_files(path)
                    if conflicts:
                        return prepared, conflicts
                    raise GitError("恢复变基尚未完成,请在缺陷工作目录检查后继续变基。")
                await self._require_idle(path, clean=True)
                if await self._head_ref(path) != ref:
                    raise GitError("缺陷工作目录没有检出本缺陷分支,不会覆盖。")
                head = await self._rev("HEAD", cwd=path)
                if head == tip or await self._single_parent(head) == tip:
                    return prepared, []
                if head != picked:
                    raise GitError("缺陷分支不是本次恢复的提交,不会覆盖。")
            else:
                if await self._worktree_uses(path, ref):
                    raise GitError("缺陷目录或分支已被 Git 注册使用,请先检查遗留的工作树。")
                old = await self._ref_oid(ref)
                expected = picked
                if old is None:
                    await self._git("worktree", "add", "-b", branch, str(path), picked)
                else:
                    if old != picked:
                        if old == await self._ref_oid(self._finished_replay_ref(defect_id, tip, old, picked)):
                            # 已整理完成但应用没记进度,重挂供检查。
                            if await self._single_parent(old) != tip:
                                raise GitError("缺陷分支不是冻结基线上的修复,不会重用。")
                            expected = old
                        elif old == previous:
                            await self._preserve_replay_commit(defect_id, old)
                            await self._git("update-ref", ref, picked, old)
                        else:
                            raise GitError("缺陷分支上有未确认的提交,不会覆盖。")
                    await self._git("worktree", "add", str(path), branch)
                marker = await self._replay_marker(path, ref)
                with marker.open("x") as file:
                    file.write(f"{picked}\n{tip}\n")
                await self._require_idle(path, clean=True)
                if await self._head_ref(path) != ref or await self._rev("HEAD", cwd=path) != expected:
                    raise GitError("新建的缺陷工作目录没有停在记录的提交,不会重放。")
                if expected != picked:
                    return prepared, []
            if parent != tip:
                try:
                    await self._git(
                        "rebase", "--merge", "--no-autostash", "--no-update-refs", "--no-rebase-merges",
                        "--no-fork-point", "--reapply-cherry-picks", "--onto", tip, f"{picked}^", cwd=path,
                    )  # fmt: skip
                except GitError:
                    if await self._rebase_in_progress(path):
                        await self._require_replay_rebase(path, ref, picked, tip)
                        conflicts = await self._unmerged_files(path)
                        if conflicts:
                            return prepared, conflicts
                    raise
                if await self._head_ref(path) != ref:
                    raise GitError("重放结束后未检出本缺陷分支,已保留现场。")
                head = await self._rev("HEAD", cwd=path)
                if head != tip and await self._single_parent(head) != tip:
                    raise GitError("重放结果不是冻结基线上的单个提交,已保留现场。")
            return prepared, []

    async def finish_push_replay(self, defect_id: str, tip: str, message: str) -> FinishedBranch:
        """按冻结的基线整理单个提交,移除目录但保留分支以便恢复。"""
        self._check_oid(tip)
        branch, path = self._names(defect_id)
        ref = f"refs/heads/{branch}"
        async with self._lock:
            self._check_replay_path(path)
            if not path.exists():
                # 上次已整理完、删除了目录,但进度尚未来得及保存。
                head = await self._ref_oid(ref)
                if (
                    head is None
                    or await self._worktree_uses(path, ref)
                    or not await self._has_finished_replay(defect_id, tip, head)
                    or await self._single_parent(head) != tip
                    or await self._commit_message(head) != message
                ):
                    raise GitError("缺陷工作目录已不存在,分支也不是本次已整理的修复。")
                return FinishedBranch(commit=head, base_commit=tip)
            marker = await self._replay_marker(path, ref)
            picked, _, recorded_tip = marker.read_text().strip().partition("\n") if marker.is_file() else ("", "", "")
            if not _OID.fullmatch(picked) or recorded_tip != tip:
                raise GitError("缺陷工作目录不是本次恢复留下的现场,不会整理提交。")
            await self._require_idle(path, clean=False)
            if await self._head_ref(path) != ref:
                raise GitError("缺陷工作目录没有检出本缺陷分支,不会整理提交。")
            await self._clear_scratch(defect_id, path)
            head = await self._rev("HEAD", cwd=path)
            if (
                head != tip
                and await self._single_parent(head) == tip
                and await self._commit_message(head) == message
                and not await self._status(path)
            ):
                finished = FinishedBranch(commit=head, base_commit=tip)
            else:
                finished = await self._finish(defect_id, path, message, base=tip)
            await self._preserve_ref(
                self._finished_replay_ref(defect_id, tip, finished.commit, picked), finished.commit
            )
            await self._git("worktree", "remove", str(path))
            return finished

    async def push_reviewed(self, commit: str, tip: str) -> str:
        """只普通推送审核过的那一个不可变提交,不以本地 HEAD 或跟踪分支作推送源。"""
        async with self._lock:
            try:
                self._check_oid(commit)
                self._check_oid(tip)
                if await self._single_parent(commit) != tip:
                    raise GitError("待发布提交不是本次审核基线上的单个提交。")
                await self._verify_push_url()
                await self._verify_fetch_url()
                live = await self._publish_query("ls-remote", "--refs", "--", self._remote, self._main_ref)
            except PushRemoteUnavailable as e:
                raise PushRetryable(str(e)) from e
            except GitError as e:
                raise PushNotSent(str(e)) from e
            if not live.strip():
                raise PushNotSent("远端没有找到待发布的分支,尚未发送推送。")
            if live.splitlines() != [f"{tip}\t{self._main_ref}"]:
                raise PushTipMoved("远端分支已不在本次审核的基线上,尚未发送推送。")
            # 此后并发的正常远端更新仍由 Git 的普通推送规则处理,不能用强推掩盖竞争。
            await self._push_ref(commit, "--no-follow-tags", "--recurse-submodules=no")
            return commit

    async def _push_ref(self, source: str, *options: str) -> None:
        args = ("push", "--porcelain", *options, "--", self._remote, f"{source}:{self._main_ref}")
        code, out, err = await self._git_result(*args, env={"LC_ALL": "C"}, retry_lock=False)
        if not code:
            return
        reason, _ = _remote_failure(err + b"\n" + out)
        for line in out.decode(errors="replace").splitlines():
            flag, _, rest = line.partition("\t")
            source_dest, _, status = rest.partition("\t")
            if flag != "!" or not source_dest.endswith(f":{self._main_ref}"):
                continue
            if status in {"[rejected] (non-fast-forward)", "[rejected] (fetch first)"}:
                raise PushRejected(f"Git 拒绝推送,远端分支已有新提交{status.removeprefix('[rejected] ')}。")
            if status.startswith(("[remote rejected] ", "[rejected] ")):
                raise PushNotSent(reason or "远端明确拒绝了目标分支的推送,请检查分支保护和仓库规则。")
        # 写入命令没有明确的回执,即使看起来是网络故障也只能对账,不能再发送。
        raise GitError(reason or f"git push 退出码 {code},没有收到目标分支的明确推送结果。")

    async def settle_picked(self, defect_id: str, picked: str, tip: str) -> None:
        """将专属主工作区从已记录的 picked 对齐到冻结基线,保留原合入,不强制检出。"""
        self._names(defect_id)
        self._check_oid(picked)
        self._check_oid(tip)
        async with self._lock:
            await self._require_idle(self._repo, clean=True)
            branch = await self._head_ref(self._repo)
            head = await self._rev("HEAD")
            current = await self._ref_oid(self._main_ref)
            if branch == self._main_ref and head == current == tip:
                return
            if (
                branch not in (self._main_ref, None)
                or head != picked
                or current not in (picked, tip)
                or (branch is None and await self._ref_oid(self._replay_backup(defect_id, picked)) != picked)
            ):
                raise GitError("专属主工作区已不是本次合入或恢复留下的状态,不会整理。")
            if not await self._is_ancestor(await self._single_parent(picked), tip):
                raise GitError("目标已不包含原基线,不会整理本地主分支。")
            await self._preserve_replay_commit(defect_id, picked)
            if branch is not None:
                await self._git("switch", "--no-overwrite-ignore", "--detach", picked)
            await self._require_idle(self._repo, clean=True)
            if await self._head_ref(self._repo) is not None or await self._rev("HEAD") != picked:
                raise GitError("专属主工作区未能脱离到原提交,不会移动分支。")
            if current == picked:
                await self._git("update-ref", self._main_ref, tip, picked)
            if await self._ref_oid(self._main_ref) != tip:
                raise GitError("本地主分支已改变,不会切回。")
            await self._git("switch", "--no-guess", "--no-overwrite-ignore", self._main)
            if await self._head_ref(self._repo) != self._main_ref or await self._rev("HEAD") != tip:
                raise GitError("切回专属主分支时分支已改变。")

    async def remote_contains(self, commit: str) -> bool:
        """推送结果不明时,只在已经确认原提交在原远端分支时才认定为已推送。"""
        async with self._lock:
            await self._fetch_main()
            return await self._succeeded("merge-base", "--is-ancestor", commit, f"{self._remote}/{self._main}")

    async def delete_branch(self, defect_id: str) -> None:
        """接受完成后删除该缺陷的临时分支。分支已不存在时忽略。"""
        branch, _ = self._names(defect_id)
        async with self._lock:
            if await self._branch_exists(branch):
                await self._git("branch", "-D", branch)

    # ---------------------------------------------------------------- 方案是否过期(只读)

    async def fetch_main(self) -> None:
        """取远端主分支的最新提交(只更新 origin/main)。"""
        async with self._lock:
            await self._fetch_main()

    async def main_tip(self) -> str:
        """远端主分支(origin/main,最近一次取到的)的提交。新方案的基线、复核后的新基线都是它。"""
        async with self._lock:
            return await self._rev(f"{self._remote}/{self._main}")

    async def commits_touching(
        self, base: str, files: list[str], *, tip: str | None = None
    ) -> list[tuple[str, str, str]]:
        """基线之后 origin/main 上改过这些文件的提交,返回(短提交号, 标题, 文件名),新的在前。

        不论是 FixMate 接受的还是用户自己推的都算。--literal-pathspecs:文件名按字面匹配,不当作通配符。
        """
        if not files:
            return []
        target = self._tracking_ref if tip is None else self._check_oid(tip)
        async with self._lock:
            out = await self._git(
                "-c", "core.quotepath=false", "--literal-pathspecs", "log", "--no-merges", "--name-only",
                "--format=%x00%h%x09%s", f"{base}..{target}", "--", *files,
            )  # fmt: skip
            wanted = set(files)
            result: list[tuple[str, str, str]] = []
            for block in out.split("\x00")[1:]:
                head, *names = block.splitlines()
                short, _, subject = head.partition("\t")
                result.extend((short, subject, name) for name in names if name in wanted)
            if tip is not None and (missing := wanted - {name for _, _, name in result}):
                # 只出现在合并提交上的改动也要核对,不能被上面的 --no-merges 漏掉。
                changed = await self._git(
                    "--literal-pathspecs", "diff", "--name-only", "--no-renames", "-z",
                    base, tip, "--", *sorted(missing),
                )  # fmt: skip
                result.extend(
                    (tip[:7], "冻结基线含相关文件改动（可能来自合并提交）", name)
                    for name in changed.split("\0")
                    if name in missing
                )
            return result

    # ---------------------------------------------------------------- 内部:git 小操作

    @property
    def _main_ref(self) -> str:
        return f"refs/heads/{self._main}"

    @property
    def _tracking_ref(self) -> str:
        return f"refs/remotes/{self._remote}/{self._main}"

    @staticmethod
    def _check_oid(oid: str) -> str:
        if not _OID.fullmatch(oid):
            raise GitError("恢复发布只接受完整的提交号。")
        return oid

    async def _single_parent(self, commit: str) -> str:
        out = await self._git("--no-replace-objects", "rev-list", "--parents", "-n", "1", f"{commit}^{{commit}}")
        fields = out.split()
        if len(fields) != 2 or fields[0] != commit:
            raise GitError("原合入或待发布提交必须有且只有一个父提交。")
        return fields[1]

    async def _commit_message(self, commit: str) -> str:
        return (await self._git("--no-replace-objects", "show", "-s", "--format=%B", commit, "--")).rstrip("\n")

    async def _is_ancestor(self, commit: str, tip: str, *, cwd: Path | None = None) -> bool:
        args = ("--no-replace-objects", "merge-base", "--is-ancestor", f"{commit}^{{commit}}", f"{tip}^{{commit}}")
        code, _, err = await self._git_result(*args, cwd=cwd)
        if code not in (0, 1) or err.strip():
            raise GitError(f"git merge-base --is-ancestor 失败:{err.decode(errors='replace').strip()}")
        return code == 0

    async def _verify_push_url(self) -> None:
        urls = await self._git("remote", "get-url", "--push", "--all", self._remote)
        if [remote_key(url) for url in urls.splitlines()] != [self._expected_remote]:
            raise GitError("专属仓库的推送地址与审核时的项目不一致,已停止发布。")

    async def _verify_fetch_url(self) -> None:
        if self._expected_remote:
            url = await self._git("remote", "get-url", self._remote)
            if remote_key(url) != self._expected_remote:
                raise GitError("专属仓库的拉取地址与这轮处理所绑定的项目不一致。")

    async def _head_ref(self, path: Path) -> str | None:
        code, out, err = await self._git_result("symbolic-ref", "-q", "HEAD", cwd=path)
        if code == 0:
            return out.decode(errors="replace").strip()
        if code == 1 and not err.strip():
            return None
        raise GitError(f"无法确认工作目录当前分支:{err.decode(errors='replace').strip()}")

    async def _ref_oid(self, ref: str) -> str | None:
        code, out, err = await self._git_result("rev-parse", "--verify", "--quiet", ref)
        if code == 0:
            return self._check_oid(out.decode(errors="replace").strip())
        if code == 1 and not err.strip():
            return None
        raise GitError(f"无法确认 Git 引用 {ref}:{err.decode(errors='replace').strip()}")

    async def _status(self, path: Path) -> str:
        return await self._git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", cwd=path)

    async def _require_idle(self, path: Path, *, clean: bool) -> None:
        names = (
            "rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD",
            "REVERT_HEAD", "sequencer", "BISECT_START",
        )  # fmt: skip
        args = [arg for name in names for arg in ("--git-path", name)]
        markers = await self._git("rev-parse", "--path-format=absolute", *args, cwd=path)
        if any(Path(marker).exists() for marker in markers.splitlines()):
            raise GitError("工作目录还有未完成的 Git 操作,请先处理,不会覆盖。")
        if clean and await self._status(path):
            raise GitError("工作目录有未提交的改动,不会覆盖。")

    def _check_replay_path(self, path: Path) -> None:
        # 允许系统路径本身的别名(例如 macOS 的 /var),但拒绝工作树根或缺陷目录被换成链接。
        expected = self._worktrees_parent / self._worktrees_dir.name / path.name
        if path.resolve() != expected or path.is_symlink() or self._worktrees_dir.is_symlink():
            raise GitError("缺陷工作目录位置已改变,不会操作。")

    async def _worktree_uses(self, path: Path, ref: str) -> bool:
        out = await self._git("worktree", "list", "--porcelain", "-z")
        return any(
            entry == f"branch {ref}" or (entry.startswith("worktree ") and Path(entry[9:]).resolve() == path.resolve())
            for entry in out.split("\0")
        )

    async def _git_path(self, path: Path, name: str) -> Path:
        return Path((await self._git("rev-parse", "--path-format=absolute", "--git-path", name, cwd=path)).strip())

    async def _replay_marker(self, path: Path, ref: str) -> Path:
        if not (path / ".git").is_file() or (path / ".git").is_symlink():
            raise GitError("缺陷工作目录不是本专属仓库的链接工作树,不会操作。")
        top, git_dir, common = (
            await self._git(
                "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir", cwd=path
            )
        ).splitlines()
        repo_common = Path((await self._git("rev-parse", "--path-format=absolute", "--git-common-dir")).strip())
        admin = Path(git_dir).resolve()
        if (
            Path(top).resolve() != path.resolve()
            or Path(common).resolve() != repo_common.resolve()
            or admin.parent != repo_common.resolve() / "worktrees"
            or not (admin / "gitdir").is_file()
            or Path((admin / "gitdir").read_text().strip()).resolve() != path.resolve() / ".git"
        ):
            raise GitError("缺陷工作目录和专属仓库的注册不一致,不会操作。")
        registered = await self._git("worktree", "list", "--porcelain", "-z")
        for block in registered.split("\0\0"):
            record = block.split("\0")
            if f"branch {ref}" in record and Path(record[0].removeprefix("worktree ")).resolve() != path.resolve():
                raise GitError("缺陷分支在另一个工作目录使用中,不会操作。")
        marker = admin / "fixmate-push-replay"
        if marker.is_symlink():
            raise GitError("恢复标记位置已改变,不会操作。")
        return marker

    async def _require_replay_rebase(self, path: Path, ref: str, picked: str, tip: str) -> None:
        state = await self._git_path(path, "rebase-merge")
        expected = {"head-name": ref, "orig-head": picked, "onto": tip}
        if not all(
            (state / name).is_file() and (state / name).read_text().strip() == value for name, value in expected.items()
        ):
            raise GitError("正在进行的变基不属于本次发布恢复,已保留现场。")

    async def _unmerged_files(self, path: Path) -> list[str]:
        out = await self._git("diff", "--name-only", "--diff-filter=U", "-z", "--", cwd=path)
        return [name for name in out.split("\0") if name]

    @staticmethod
    def _replay_backup(defect_id: str, oid: str) -> str:
        return f"refs/fixmate/push-replay/{defect_id}/{oid}"

    @staticmethod
    def _finished_replay_ref(defect_id: str, tip: str, commit: str, picked: str) -> str:
        return f"refs/fixmate/push-replay-finished/{defect_id}/{tip}/{commit}/{picked}"

    async def _has_finished_replay(self, defect_id: str, tip: str, commit: str) -> bool:
        prefix = self._finished_replay_ref(defect_id, tip, commit, "")
        refs = await self._git("for-each-ref", "--format=%(objectname) %(refname)", prefix)
        return any(
            line.startswith(f"{commit} {prefix}") and _OID.fullmatch(line.removeprefix(f"{commit} {prefix}"))
            for line in refs.splitlines()
        )

    async def _preserve_replay_commit(self, defect_id: str, oid: str) -> None:
        await self._preserve_ref(self._replay_backup(defect_id, oid), oid)

    async def _preserve_ref(self, ref: str, oid: str) -> None:
        current = await self._ref_oid(ref)
        if current is None:
            await self._git("update-ref", ref, oid, "0" * len(oid))
        elif current != oid:
            raise GitError("恢复备份引用已被修改,不会覆盖。")

    async def _already_applied(self, commit: str) -> bool:
        """main 里是不是已经有这个修复了。有两种情况:原提交本身就在 main 的历史里,
        或者 main 里有内容等价的提交(git cherry 把等价的标成 "-",还没放进去的标成 "+")。"""
        if await self._succeeded("merge-base", "--is-ancestor", commit, "HEAD"):
            return True
        marks = await self._git("cherry", "HEAD", commit, f"{commit}~1")
        return any(line.startswith("- ") for line in marks.splitlines())

    async def _cherry_pick(self, commit: str, message: str | None = None) -> str:
        if await self._already_applied(commit):
            return await self._rev("HEAD")
        if self._expected_remote and (await self._git("status", "--porcelain")).strip():
            raise GitError("专属主工作区有未提交的改动,不会将它们混入这次发布。")
        try:
            if message is None:
                await self._git("cherry-pick", commit)
            else:
                # 不能直接 cherry-pick:那样会沿用原提交的信息和作者。先只放改动,再用接受时的信息和作者提交。
                # 原提交(用户审核过的那个)和它所在的分支都不动。
                await self._git("cherry-pick", "-n", commit)
                await self._git(*self._commit_args(message), env=self._author_env())
        except GitError as e:
            # 无论如何回到干净状态。cherry-pick -n 冲突时不会留下进行中的 cherry-pick,--abort 清不掉,
            # 所以再用 reset --hard 兜底(主工作区只有这次放进来的改动,没有别的未提交内容)
            await self._git("cherry-pick", "--abort", check=False)
            await self._git("reset", "--hard", "HEAD", check=False)
            raise ConflictError(f"提交 {commit[:7]} 与 {self._main} 上的最新代码冲突:{e}") from e
        return await self._rev("HEAD")

    async def _push(self) -> None:
        try:
            if self._expected_remote:
                await self._verify_push_url()
                tip = f"{self._remote}/{self._main}"
                if not await self._succeeded("merge-base", "--is-ancestor", tip, "HEAD"):
                    raise PushRejected("远端主分支已更新,需要重新同步。")
                if int(await self._git("rev-list", "--count", f"{tip}..HEAD")) > 1:
                    raise GitError("专属主分支有其他未推送提交,不会混入这次发布。")
                await self._git("push", "--no-follow-tags", self._remote, f"HEAD:refs/heads/{self._main}")
            else:
                await self._git("push", self._remote, self._main)
        except GitError as e:
            if "rejected" in str(e) or "non-fast-forward" in str(e):
                raise PushRejected(str(e)) from e
            raise

    async def _rebase_if_main_moved(self, path: Path, origin_main: str) -> bool:
        """分支基于的 main 已经过时,就变基到最新 main。冲突时撤销,交给调用方处理。"""
        base = (await self._git("merge-base", "HEAD", origin_main, cwd=path)).strip()
        if base == origin_main:
            return False
        try:
            await self._git("rebase", origin_main, cwd=path)
        except GitError as e:
            await self._git("rebase", "--abort", cwd=path, check=False)
            raise ConflictError(f"同步最新 {self._main} 时冲突:{e}") from e
        return True

    async def _clear_scratch(self, defect_id: str, path: Path) -> None:
        """只清理本缺陷工作树里没有被 Git 跟踪的保留目录。"""
        entries = [entry for entry in path.iterdir() if is_scratch_path(entry.name)]
        # HEAD 和 index 分别查,防止漏掉已经暂存的新增或删除。整棵树由 Git 列出,避免跟随工作区链接。
        tracked = await self._git("ls-tree", "-z", "--name-only", "HEAD", cwd=path)
        staged = await self._git("ls-files", "-z", "--cached", "--", SCRATCH_PATHSPEC, cwd=path)
        if staged or any(is_scratch_path(name) for name in tracked.split("\0")):
            raise GitError(f"保留路径 {SCRATCH_DIR}/ 已被 Git 跟踪或暂存,已保留现场,不会整理提交。")
        if not entries:
            return
        self._check_replay_path(path)
        branch, _ = self._names(defect_id)
        ref = f"refs/heads/{branch}"
        await self._replay_marker(path, ref)  # 同一套链接工作树身份校验,不创建恢复标记
        if await self._head_ref(path) != ref or any(entry.is_symlink() or not entry.is_dir() for entry in entries):
            raise GitError(f"无法确认 {SCRATCH_DIR}/ 是本缺陷的临时目录,已保留现场。")
        for entry in entries:
            # 一个 -f 不会删除嵌套 Git 仓库;路径以顶层字面量传入,不会匹配其它目录。
            await self._git("clean", "-fdx", "--", f":(top,literal){entry.name}", cwd=path)
            if entry.exists() or entry.is_symlink():
                raise GitError(f"临时目录 {SCRATCH_DIR}/ 有不能自动清理的内容,已保留现场。")

    async def _drop_empty_test_additions(self, defect_id: str, path: Path, base: str) -> None:
        """对比基线而非 HEAD:旧方案里已提交的空脚本仍可能是本次新增。"""
        code, raw, _ = await self._git_result(
            "--no-replace-objects", "diff", "--cached", "--raw", "-z", "--no-abbrev", "--find-renames",
            "--rename-empty", "--diff-filter=A", base, "--", cwd=path,
        )  # fmt: skip
        if code:
            raise GitError("无法核对新增测试文件,不会整理提交。")
        if not raw:
            return
        changes = raw.removesuffix(b"\0").split(b"\0")
        drops = []
        for header, name in zip(changes[::2], changes[1::2], strict=True):
            _, mode, _, oid, action = header.split()
            file = PurePosixPath(os.fsdecode(name))
            if (
                action == b"A"
                and mode == b"100644"
                and file.suffix in _TEST_SCRIPT_SUFFIXES
                and file.name not in _TEST_MARKERS
                and not file.name.startswith(".")
                and (
                    _TEST_DIRS.intersection(file.parts[:-1])
                    or (file.parts[0] == "tools" and len(file.parts) > 1 and file.stem.startswith("test_"))
                )
                and await self._git("--no-replace-objects", "cat-file", "-s", oid.decode("ascii"), cwd=path) == "0\n"
            ):
                drops.append(file)
        if not drops:
            return
        self._check_replay_path(path)
        branch, _ = self._names(defect_id)
        ref = f"refs/heads/{branch}"
        await self._replay_marker(path, ref)
        if await self._head_ref(path) != ref:
            raise GitError("缺陷工作目录没有检出本缺陷分支,不会清理空测试文件。")
        root = path.resolve()
        for file in drops:
            target = root / file
            info = target.lstat()
            if target.resolve() != target or not stat.S_ISREG(info.st_mode) or info.st_size or info.st_mode & 0o111:
                raise GitError("新增空测试文件在整理期间发生变化,已保留现场。")
        # 这些路径在基线中不存在,从基线恢复会同时撤回暂存和工作目录里的新增。
        await self._git(
            "--literal-pathspecs", "restore", f"--source={base}", "--staged", "--worktree", "--",
            *(str(file) for file in drops), cwd=path,
        )  # fmt: skip

    async def _commit_everything(self, defect_id: str, path: Path) -> None:
        """暂停时保存未完成的交付改动,不带临时验证文件。"""
        await self._stage_fix(defect_id, path)
        await self._commit_staged(path, f"wip: {defect_id}")

    async def _stage_fix(self, defect_id: str, path: Path) -> None:
        await self._clear_scratch(defect_id, path)
        await self._git("add", "-A", "--", EXCLUDE_SCRATCH_PATHSPEC, cwd=path)

    async def _commit_staged(self, path: Path, message: str) -> None:
        if await self._git("diff", "--cached", "--name-only", "-z", cwd=path):
            await self._git(*self._commit_args(message), cwd=path, env=self._author_env())

    def _author_env(self) -> dict[str, str]:
        """FixMate 自己产生的每个提交(修复阶段分支上的、暂停时的临时提交、接受时放进主分支的)都用这个作者:
        `用户名-fixmate`,邮箱沿用用户自己的。审核时用户最先看到的是修复分支上的提交,它要一眼看出是 FixMate 做的。"""
        if not self._author:
            return {}
        return {
            "GIT_AUTHOR_NAME": self._author,
            "GIT_COMMITTER_NAME": self._author,
        }

    @staticmethod
    def _commit_args(message: str) -> list[str]:
        # --no-verify:这些是 AI 的中间提交和整理后的提交,用户审核的是最终 diff;
        # 专用克隆里通常也没有项目的 hook 所需环境。不关闭签名,避免弹出密码输入而卡住。
        return ["-c", "commit.gpgsign=false", "commit", "--no-verify", "-m", message]

    async def _branch_exists(self, branch: str) -> bool:
        out = await self._git("branch", "--list", branch)
        return bool(out.strip())

    async def _fetch_main(self) -> None:
        await self._verify_fetch_url()
        await self._git("fetch", "--no-tags", self._remote, main_refspec(self._remote, self._main))

    async def _rev(self, ref: str, cwd: Path | None = None) -> str:
        return (await self._git("rev-parse", ref, cwd=cwd)).strip()

    def _names(self, defect_id: str) -> tuple[str, Path]:
        if not _DEFECT_ID.fullmatch(defect_id):
            raise ValueError(f"不合法的缺陷编号:{defect_id!r}")
        return f"fixmate/{defect_id}", self._worktrees_dir / defect_id

    async def _succeeded(self, *args: str) -> bool:
        """命令是否成功(退出码为 0),用于「是或否」的判断。"""
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self._repo, env=self._env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        return await proc.wait() == 0

    async def _git(
        self,
        *args: str,
        cwd: Path | None = None,
        check: bool = True,
        env: dict[str, str] | None = None,
        input_data: bytes | None = None,
    ) -> str:
        """运行一条 git 命令,返回标准输出。失败时抛出带原因的 GitError。"""
        code, out, err = await self._git_result(*args, cwd=cwd, env=env, input_data=input_data)
        if code and check:
            raise GitError(f"git {' '.join(args)} 失败:{err.decode(errors='replace').strip()}")
        return out.decode(errors="replace")

    async def _git_result(
        self,
        *args: str,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        input_data: bytes | None = None,
        retry_lock: bool = True,
    ) -> tuple[int, bytes, bytes]:
        """返回状态与原始输出。遇到残留锁通常重试一次,但有远端副作用的操作不自动重试。"""
        for attempt in (1, 2):
            proc = await asyncio.create_subprocess_exec(
                "git",
                *args,
                cwd=cwd or self._repo,
                env={**self._env, **env} if env else self._env,
                stdin=asyncio.subprocess.DEVNULL if input_data is None else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await proc.communicate(input_data)
                code = await proc.wait()
            except asyncio.CancelledError:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.communicate()
                raise
            if not (
                code
                and attempt == 1
                and retry_lock
                and clear_stale_lock(err.decode(errors="replace").strip(), [self._repo.parent])
            ):
                break
        return code, out, err
