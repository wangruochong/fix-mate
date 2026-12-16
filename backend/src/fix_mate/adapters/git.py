"""真实的 git 实现。所有操作都发生在 FixMate 专用的仓库克隆里,不碰用户日常的工作区。

目录约定:
    repo/                      专用克隆,主工作区一直停在 main,接受流程在这里操作
    worktrees_dir/<缺陷编号>/   每个缺陷处理期间的临时工作目录,分支是 fixmate/<缺陷编号>

这里每个注意点都来自实际验证(见设计文档第 10 节的「已验证的技术结论」):
- 同一分支不能在两个目录检出;有未提交修改的目录不能直接删,所以删目录前先把修改存成临时提交。
- 一个缺陷最终只留一个提交,cherry-pick 才干净。
- cherry-pick 或变基冲突时必须 `--abort`,不能在仓库里留下半成品状态。
- 推送被拒绝时只重来一次,绝不强推。
"""

import asyncio
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from fix_mate.adapters.git_locks import clear_stale_lock
from fix_mate.domain.models import FixFile
from fix_mate.engine.diffs import parse_diff
from fix_mate.engine.external import FinishedBranch, PreparedBranch

#: 符号重叠最多看多少个命中的文件(热点名字可能出现在几百个文件里,全列出来没有意义)
MAX_SYMBOL_FILES = 15

#: 缺陷编号只允许字母、数字和连字符。它会被拼进分支名和目录名,必须严格校验,防止路径穿越或参数注入
_DEFECT_ID = re.compile(r"[A-Za-z]+-\d+")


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


def main_refspec(remote: str, branch: str) -> str:
    """只取主分支的引用。FixMate 只用 <远端>/<主分支>:大项目有几十个分支和上千个标签,全取会很慢甚至超时。"""
    return f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"


class GitError(Exception):
    """git 命令失败。"""


class ConflictError(GitError):
    """cherry-pick 或变基遇到冲突。仓库已经恢复到干净状态。"""


class NothingChanged(GitError):
    """AI 处理完之后,工作目录里没有任何修改。"""


class PushRejected(GitError):
    """远端有新提交,推送被拒绝。"""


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
    ):
        #: AI 判断缺陷时读代码的目录(独立的 worktree)。不给就直接读主工作区(测试用)
        self._assess_dir = assess_dir
        #: 给用户「去审核」用的专门目录:一个独立的 worktree,和 repo、worktrees 平级。不给就不能去审核
        self._review_dir = review_dir
        #: 接受时提交的作者名(同时是提交者)。邮箱沿用 git 配置里用户自己的,所以提交仍归在用户账号名下
        self._author = author
        self._repo = repo
        self._worktrees_dir = worktrees_dir
        self._main = main_branch
        self._remote = remote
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
            await self._commit_everything(path, f"wip: {defect_id}")
            await self._git("worktree", "remove", str(path))

    async def finish(self, defect_id: str, message: str) -> FinishedBranch:
        _, path = self._names(defect_id)
        async with self._lock:
            await self._commit_everything(path, f"wip: {defect_id}")
            base = (await self._git("merge-base", "HEAD", f"{self._remote}/{self._main}", cwd=path)).strip()
            if base == await self._rev("HEAD", cwd=path):
                # 相对 main 一个提交都没有:AI 什么都没改。提示清楚,不要让用户去看 git 的内部报错
                raise NothingChanged("AI 处理完了,但没有产生任何代码修改,没有可审核的内容。")
            # 把期间所有的临时提交压成一个:软重置回基线,再整体提交一次
            await self._git("reset", "--soft", base, cwd=path)
            await self._git(*self._commit_args(message), cwd=path, env=self._author_env())
            commit = await self._rev("HEAD", cwd=path)
            await self._git("worktree", "remove", str(path))
            return FinishedBranch(commit=commit, base_commit=base)

    async def diff(self, base_commit: str, commit: str) -> list[FixFile]:
        return parse_diff(await self._git("diff", f"{base_commit}..{commit}"))

    async def discard(self, defect_id: str) -> None:
        branch, path = self._names(defect_id)
        async with self._lock:
            if path.exists():
                await self._git("worktree", "remove", "--force", str(path))
            await self._git("worktree", "prune")
            if await self._branch_exists(branch):
                await self._git("branch", "-D", branch)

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

        例外:这个缺陷正处在**冲突现场**(接受时和 main 冲突,现场就放在审核目录里等用户解决)且方案没变,
        就原样返回,不能把用户解决到一半的内容覆盖掉。
        """
        if self._review_dir is None:
            raise GitError("没有配置审核目录,不能去审核。")
        branch, _ = self._names(defect_id)
        async with self._lock:
            if not await self._branch_exists(branch):
                raise GitError(f"修复分支不存在:{branch}。可能已经被接受或丢弃了。")
            commit = await self._rev(branch)
            if self._conflict_site(defect_id) == commit:
                return self._review_dir
            await self._refresh_review_clone(branch, commit)
            self._clear_conflict_site()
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

    def _conflict_marker(self) -> Path | None:
        return self._review_dir / ".git" / "fixmate-conflict" if self._review_dir is not None else None

    def _conflict_site(self, defect_id: str) -> str | None:
        """审核目录里是不是正放着这个缺陷的冲突现场;是就返回当时的修复提交,不是返回 None。"""
        marker = self._conflict_marker()
        if marker is None or not marker.is_file():
            return None
        who, _, commit = marker.read_text().partition("\n")
        return commit.strip() if who == defect_id else None

    def _clear_conflict_site(self) -> None:
        marker = self._conflict_marker()
        if marker is not None:
            marker.unlink(missing_ok=True)

    async def prepare_conflict_site(self, defect_id: str, message: str) -> list[str]:
        """接受时和最新 main 冲突:在审核目录里重现冲突现场,返回冲突的文件。

        审核目录检出最新的 origin/main,再 `cherry-pick -n` 这个缺陷的修复提交,**冲突标记原样留在文件里,不提交**,
        用户用编辑器或 git 客户端解决后自己提交。提交信息模板预先写好(`[前缀][缺陷编号]标题`)。
        现场放在审核目录而不是专属仓库的主工作区:接受流程所有缺陷共用主工作区,留着冲突会让别的接受都失败。
        """
        if self._review_dir is None:
            raise GitError("没有配置审核目录,没法准备冲突现场。")
        branch, _ = self._names(defect_id)
        review = self._review_dir
        async with self._lock:
            commit = await self._rev(branch)
            tip = await self._rev(f"{self._remote}/{self._main}")
            await self._refresh_review_clone(branch, commit)
            await self._git("update-ref", "refs/heads/main-latest", tip, cwd=review)
            await self._git("checkout", "-f", "--detach", tip, cwd=review)
            await self._git("cherry-pick", "-n", commit, cwd=review, check=False)
            template = review / ".git" / "fixmate-commit-message"
            template.write_text(message + "\n")
            await self._git("config", "commit.template", str(template), cwd=review)
            out = await self._git("diff", "--name-only", "--diff-filter=U", cwd=review)
            files = [line.strip() for line in out.splitlines() if line.strip()]
            self._conflict_marker().write_text(f"{defect_id}\n{commit}\n")  # type: ignore[union-attr]
            return files

    async def reset_main(self) -> None:
        """把专属仓库的本地 main 对齐到远端(丢掉还没推送的提交)。冲突之后清理现场用。"""
        async with self._lock:
            await self._fetch_main()
            await self._git("checkout", self._main)
            await self._git("reset", "--hard", f"{self._remote}/{self._main}")

    async def publish_resolved(self, defect_id: str) -> str:
        """用户在审核目录解决冲突并提交之后:校验,把这个提交推到远端 main,返回它的提交号。

        审核目录的 origin 是专属仓库,不是公司的远端,用户没法自己推,所以由 FixMate 来推。校验:现场还是这个缺陷的、
        工作区没有未提交的改动、提交建立在最新的 origin/main 之上(main 又前进了就要重新来)、提交信息带着缺陷编号。
        只做快进推送,被拒绝就报错,不强推、也不替用户重放(重放会丢掉他解决冲突的结果)。
        """
        if self._review_dir is None:
            raise GitError("没有配置审核目录。")
        review = self._review_dir
        branch, _ = self._names(defect_id)
        async with self._lock:
            if self._conflict_site(defect_id) is None:
                raise GitError("审核目录里没有这个缺陷的冲突现场了(可能被别的缺陷的审核覆盖)。请重新点「接受并发布」。")
            if (await self._git("status", "--porcelain", cwd=review)).strip():
                raise GitError("审核目录里还有没提交的改动。请先解决全部冲突并提交(git add、git commit)。")
            head = await self._rev("HEAD", cwd=review)
            await self._fetch_main()
            tip = await self._rev(f"{self._remote}/{self._main}")
            if head == tip:
                raise GitError("审核目录里还没有新的提交。请解决冲突后提交,再点「我已解决并提交」。")
            if not await self._succeeded_in(review, "merge-base", "--is-ancestor", tip, head):
                raise GitError("main 在你解决冲突期间又有了新提交,你的提交不在最新 main 之上。请重新点「接受并发布」。")
            subject = (await self._git("log", "-1", "--format=%s%n%b", head, cwd=review)).strip()
            if f"[{defect_id}]" not in subject:
                raise GitError(
                    f"提交信息里需要带上缺陷编号 [{defect_id}](提交信息已按模板预填好),用 git commit --amend 改一下。"
                )
            await self._git("fetch", "--no-tags", str(review), head)
            await self._git("checkout", self._main)
            await self._git("merge", "--ff-only", head)
            try:
                await self._push()
            except PushRejected as e:
                await self._git("reset", "--hard", f"{self._remote}/{self._main}")
                raise GitError(f"推送被拒绝:远端 main 又有了新提交。请重新点「接受并发布」。({e})") from e
            if await self._branch_exists(branch):
                await self._git("branch", "-D", branch)
            self._clear_conflict_site()
            return head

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

    async def symbol_overlap(self, base: str, identifiers: list[str]) -> list[tuple[str, str]]:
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
        tip = f"{self._remote}/{self._main}"
        async with self._lock:
            diff = await self._git(
                "-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", base, tip,
                check=False,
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
                    "--format=%h%x09%s", f"{base}..{tip}", "--", name, check=False,
                )  # fmt: skip
                for entry in out.splitlines():
                    short, _, subject = entry.partition("\t")
                    if short:
                        found.setdefault(short, subject)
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

    async def cherry_pick(self, commit: str, message: str | None = None) -> str:
        async with self._lock:
            return await self._cherry_pick(commit, message)

    async def push_main(self, commit: str, message: str | None = None) -> str:
        async with self._lock:
            # 推送前再确认修复确实在 main 里。专属仓库可能在两步之间被整理过(重置到远端),
            # 此时之前「已放进 main」的记录就不成立了,推送一个没有修复的 main 会让后面的打包白做
            if not await self._already_applied(commit):
                await self._cherry_pick(commit, message)
            try:
                await self._push()
                return await self._rev("HEAD")
            except PushRejected:
                # 远端在这期间有了新提交。把本地 main 对齐到远端,再把我们的提交放一次,重试一次。
                # 不强推:强推会覆盖别人的提交。
                await self._fetch_main()
                await self._git("reset", "--hard", f"{self._remote}/{self._main}")
                await self._cherry_pick(commit, message)
                await self._push()
                return await self._rev("HEAD")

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

    async def commits_touching(self, base: str, files: list[str]) -> list[tuple[str, str, str]]:
        """基线之后 origin/main 上改过这些文件的提交,返回(短提交号, 标题, 文件名),新的在前。

        不论是 FixMate 接受的还是用户自己推的都算。--literal-pathspecs:文件名按字面匹配,不当作通配符。
        """
        if not files:
            return []
        async with self._lock:
            out = await self._git(
                "-c", "core.quotepath=false", "--literal-pathspecs", "log", "--no-merges", "--name-only",
                "--format=%x00%h%x09%s", f"{base}..{self._remote}/{self._main}", "--", *files,
            )  # fmt: skip
        wanted = set(files)
        result: list[tuple[str, str, str]] = []
        for block in out.split("\x00")[1:]:
            head, *names = block.splitlines()
            short, _, subject = head.partition("\t")
            result.extend((short, subject, name) for name in names if name in wanted)
        return result

    # ---------------------------------------------------------------- 内部:git 小操作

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

    async def _commit_everything(self, path: Path, message: str) -> None:
        """把工作目录里所有修改(包括新文件)提交;没有修改就什么都不做。"""
        await self._git("add", "-A", cwd=path)
        if (await self._git("status", "--porcelain", cwd=path)).strip():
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
        self, *args: str, cwd: Path | None = None, check: bool = True, env: dict[str, str] | None = None
    ) -> str:
        """运行一条 git 命令,返回标准输出。失败时抛出带原因的 GitError。env 是在基础环境上额外加的变量。

        失败是因为上一次 git 操作被中断留下的锁文件(index.lock 等)时,删掉它再重试一次(见 git_locks.py)。"""
        for attempt in (1, 2):
            proc = await asyncio.create_subprocess_exec(
                "git",
                *args,
                cwd=cwd or self._repo,
                env={**self._env, **env} if env else self._env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            if proc.returncode == 0:
                break
            text = err.decode(errors="replace").strip()
            if attempt == 1 and clear_stale_lock(text, [self._repo.parent]):
                continue
            if check:
                raise GitError(f"git {' '.join(args)} 失败:{text}")
            break
        return out.decode(errors="replace")
