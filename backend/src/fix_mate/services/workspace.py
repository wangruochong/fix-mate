"""FixMate 专用的工作仓库:位置由系统决定,并负责把它准备好。

用户只告诉我们两件事:项目根目录、主分支名。其余都在这里:

    ~/.fixmate/projects/<项目名>-<远端地址的短哈希>/
        repo/        专属仓库:一个完整的 git 仓库,停在主分支、保持干净。所有 fixmate/* 分支都存在它的 .git 里
        worktrees/   每个缺陷处理期间的临时工作目录(和 repo/ 并列,不嵌套)

为什么不直接用用户的项目目录:AI 的分支、临时提交、接受时的切 main 和 push,不能打扰用户手上的工作。
专属仓库是另一份克隆,和用户的目录互不影响;用户的项目只在准备时被**读取**(读出远端地址、作为本地克隆的来源)。

## 准备流程

1. 检查用户的项目:是 git 仓库,并且有名为 origin 的远端(否则不知道修复要推到哪里)。
2. 专属仓库不存在就从用户的项目 `git clone`(本地克隆很快,不会带上 node_modules 和没提交的文件),
   再把 origin 改回**真实的远端地址**——否则之后的 push 会推到用户的本地目录。
3. 取最新,然后整理成「在主分支、和远端一致、工作区干净」。整理是破坏性的(reset --hard、clean -ffdx),
   所以**只在专属仓库里做**,每次动手前都检查路径确实在 FixMate 的数据目录之内。
"""

import asyncio
import hashlib
import logging
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fix_mate.adapters.git import main_refspec, normalize_remote, remote_key
from fix_mate.adapters.git_locks import clear_stale_lock, lock_in_error
from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.domain.settings import WorkspaceState, WorkspaceStatus

log = logging.getLogger(__name__)

#: 克隆最长等多久
CLONE_TIMEOUT_SECONDS = 900
#: 取远端更新最长等多久
FETCH_TIMEOUT_SECONDS = 600
#: 整理仓库时的 git 命令(检出、重置、清理)最长等多久。这些要把整个工作区的文件写一遍,大仓库(几万个文件)
#: 在慢一点的机器上要几十秒到几分钟;原来用默认的 30 秒,超时就把 git 杀掉,留下 index.lock,
#: 之后每次都报「Unable to create … index.lock」,仓库一直「准备失败」(真实事故)
GIT_TIMEOUT_SECONDS = 900
#: 主分支最后一次提交超过这么多天,就提醒用户确认分支名(远端常有名字相近的老分支)
STALE_BRANCH_DAYS = 90


class WorkspaceError(Exception):
    """准备工作仓库失败。消息会直接展示给用户,要说清楚原因和怎么处理。"""


@dataclass(frozen=True)
class WorkspacePaths:
    root: Path
    repo: Path
    worktrees: Path
    #: 用户「去审核」时用的专门目录(一个独立的 worktree)。和 repo、worktrees 平级,不会被它们的清理碰到
    review: Path
    #: AI 判断缺陷时读代码用的目录:一个独立的 worktree,每次判断前停在远端主分支的最新提交上
    assess: Path


def project_key(project_name: str, origin_url: str) -> str:
    """一个项目一个目录的名字:项目名(只留安全字符)+ 远端地址的短哈希。

    同一个远端永远得到同一个目录,换到另一个项目得到另一个目录,换回来直接复用。
    """
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", project_name).strip("-.") or "project"
    digest = hashlib.sha256(normalize_remote(origin_url).encode()).hexdigest()[:8]
    return f"{slug}-{digest}"


def paths_for(
    data_dir: Path, project_name: str, origin_url: str, *, project_id: str | None = None, main_branch: str = "main"
) -> WorkspacePaths:
    if project_id is None:
        root = data_dir / "projects" / project_key(project_name, origin_url)  # 单仓库演示
    else:
        if not re.fullmatch(r"[0-9a-f]{32}", project_id):
            raise WorkspaceError("项目内部标识不合法。")
        # 换远端或分支建立新的专属副本,不覆盖旧工作区。项目名、源目录名称不参与定位。
        generation = hashlib.sha256(f"{remote_key(origin_url)}\0{main_branch}".encode()).hexdigest()[:16]
        root = data_dir / "projects" / project_id / generation
    return WorkspacePaths(
        root=root, repo=root / "repo", worktrees=root / "worktrees", review=root / "review", assess=root / "assess"
    )


class WorkspaceManager:
    def __init__(
        self,
        data_dir: Path,
        *,
        on_change: Callable[[], None] = lambda: None,
        project_id: str | None = None,
    ):
        """on_change:状态变化时调用(用来通知前端刷新)。"""
        self._data_dir = data_dir
        self._project_id = project_id
        self.remote_key: str | None = None
        self._on_change = on_change
        self._lock = asyncio.Lock()
        self._paths: WorkspacePaths | None = None
        self._state = WorkspaceState(status="uninitialized", detail="还没有设置项目根目录。")

    # ------------------------------------------------------------ 查询

    def state(self) -> WorkspaceState:
        return self._state

    def paths(self) -> WorkspacePaths | None:
        """准备成功过之后才有。引擎用它们创建 git 工作区。"""
        return self._paths if self._state.status == "ready" else None

    # ------------------------------------------------------------ 准备

    async def prepare(
        self,
        project_dir: str | Path | None,
        main_branch: str,
        *,
        allow_reset: bool = True,
        local_identity: tuple[str, str] | None = None,
        check_target: Callable[[str], None] = lambda _key: None,
        require_existing: bool = False,
    ) -> WorkspaceState:
        """准备专属仓库,返回最终状态。过程中状态是「准备中」,结束后是「已就绪」或「失败」。

        allow_reset 为假时只取最新和校验,不整理:用于有没做完的接受流程时,避免丢掉已经放进 main、
        还没推送的修复。
        local_identity:开发沙盒里给专属仓库写一个本地 Git 身份,这样没有全局身份的机器也能提交。
        """
        async with self._lock:
            if project_dir is None or not str(project_dir).strip():
                self._paths = None
                self._set("uninitialized", "还没有设置项目根目录。")
                return self._state
            self._set("initializing", "正在检查项目…")
            try:
                paths, detail, warning = await self._prepare(
                    Path(str(project_dir)).expanduser(),
                    main_branch,
                    allow_reset,
                    local_identity,
                    check_target=check_target,
                    require_existing=require_existing,
                )
            except WorkspaceError as e:
                self._set("failed", str(e))
            except CommandTimeout as e:
                self._set("failed", f"操作超时({e}),可能是网络或仓库太大。请检查后重新准备。")
            except CommandNotFound:
                self._set("failed", "没有找到 git。请先安装 git。")
            else:
                self._paths = paths
                self._set("ready", detail, warning)
            return self._state

    def preparing(self) -> None:
        self._set("initializing", "正在等待准备专属仓库…")

    def failed(self, detail: str) -> None:
        self._set("failed", detail)

    def _set(self, status: WorkspaceStatus, detail: str, warning: str = "") -> None:
        paths = self._paths
        self._state = WorkspaceState(
            status=status,
            detail=detail,
            repo_path=str(paths.repo) if paths else "",
            worktrees_path=str(paths.worktrees) if paths else "",
            warning=warning,
        )
        self._on_change()

    async def _prepare(
        self,
        project_dir: Path,
        main_branch: str,
        allow_reset: bool,
        local_identity: tuple[str, str] | None,
        *,
        check_target: Callable[[str], None],
        require_existing: bool,
    ) -> tuple[WorkspacePaths, str, str]:
        source, origin_url = await self._inspect_project(project_dir)
        key = remote_key(origin_url)
        if self._project_id:
            push = await run(["git", "remote", "get-url", "--push", "--all", "origin"], cwd=source)
            push_urls = push.out.strip().splitlines() if push.ok else []
            if len(push_urls) == 1 and ":" not in push_urls[0] and not Path(push_urls[0]).is_absolute():
                push_urls = [str((source / push_urls[0]).resolve())]
            if [remote_key(url) for url in push_urls] != [key]:
                raise WorkspaceError("用户仓库的 origin 拉取地址与推送地址不同,请检查后配置,FixMate 不会猜发布目标。")
        check_target(key)
        paths = paths_for(self._data_dir, source.name, origin_url, project_id=self._project_id, main_branch=main_branch)
        if self._project_id:
            self._assert_managed(paths.root)
            if paths.root.resolve() != self._data_dir.resolve() / paths.root.relative_to(self._data_dir):
                raise WorkspaceError("专属工作目录不能是指向其他位置的链接。")
            if paths.repo.resolve() != paths.root.resolve() / "repo" or paths.repo.resolve() == source.resolve():
                raise WorkspaceError("专属仓库位置无效,不会整理用户的工作区。")
            for path in (paths.repo / ".git", paths.assess, paths.review, paths.worktrees):
                if path.is_symlink():
                    raise WorkspaceError("专属工作目录含有链接,请检查后重新准备。")
        self.remote_key = key
        self._paths = paths  # 失败时界面也能显示它会用的位置
        self._set("initializing", "正在准备专属仓库…")
        paths.root.mkdir(parents=True, exist_ok=True)

        created = not await self._is_git_repo(paths.repo)
        if created:
            if require_existing:
                raise WorkspaceError("还有缺陷绑定到这个专属仓库,但原仓库已找不到。为保留现场,不会重新克隆。")
            if self._project_id:
                if paths.repo.exists():
                    raise WorkspaceError("专属仓库位置已存在但不是有效的仓库,不会覆盖原目录。")
                # 克隆前先确认目标存在,避免常见的填错分支留下尚未检出的半成品。
                ref = f"refs/heads/{main_branch}"
                exists = await run(
                    ["git", "ls-remote", "--exit-code", "--heads", "--", origin_url, ref],
                    cwd=source,
                    timeout=FETCH_TIMEOUT_SECONDS,
                )
                if exists.code == 2:
                    raise WorkspaceError(f"远端没有分支「{main_branch}」。请检查主分支名。")
                if not exists.ok or not exists.out.strip():
                    raise WorkspaceError("无法确认远端主分支。请检查网络和 Git 凭据。")
            await self._clone(source, origin_url, paths.repo)
        else:
            if self._project_id:
                top = await self._git(paths.repo, "rev-parse", "--show-toplevel")
                common = await self._git(paths.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
                if (
                    Path(top.out.strip()).resolve() != paths.repo.resolve()
                    or Path(common.out.strip()).resolve() != paths.repo.resolve() / ".git"
                    or not (paths.repo / ".git").is_dir()
                ):
                    raise WorkspaceError("专属仓库不是独立克隆,不会整理它。")
            current = await self._origin_url(paths.repo)
            matches = (
                remote_key(current) == key
                if self._project_id
                else normalize_remote(current) == normalize_remote(origin_url)
            )
            if not matches:
                raise WorkspaceError(
                    f"专属仓库的远端({current})和项目的远端({origin_url})不一致。请先清理 {paths.root} 再重新准备。"
                )
        await self._git(paths.repo, "remote", "set-url", "origin", origin_url)  # 始终指向真实的远端
        if local_identity:
            name, email = local_identity
            await self._git(paths.repo, "config", "user.name", name)
            await self._git(paths.repo, "config", "user.email", email)
            await self._git(paths.repo, "config", "commit.gpgsign", "false")

        await self._fetch(paths.repo, main_branch)
        if not (await run(["git", "rev-parse", "--verify", f"origin/{main_branch}"], cwd=paths.repo)).ok:
            raise WorkspaceError(f"远端没有分支「{main_branch}」。请检查主分支名。")
        last_commit, warning = await self._describe_branch(paths.repo, main_branch)
        if self._project_id:
            if not require_existing:
                await self._checkout_clean(paths.repo, main_branch, created=created)
            return paths, f"{source.name} · {main_branch} · 工作仓库已就绪 · {last_commit}", warning
        if allow_reset:
            await self._normalize(paths.repo, main_branch)
            return paths, f"{source.name} · {main_branch} · 已是最新 · 工作区干净 · {last_commit}", warning
        return paths, f"{source.name} · {main_branch} · 已取最新(有没做完的接受流程,暂不整理) · {last_commit}", warning

    async def _checkout_clean(self, repo: Path, branch: str, *, created: bool) -> None:
        """多项目准备只做普通检出和快进,不清理未知修改或未推送提交。新克隆尚未检出,其空工作区不查 status。"""
        if created:
            # 这里只在本次新建、从未检出过的目录初始化工作区。
            ref = f"refs/remotes/origin/{branch}"
            await self._git(repo, "switch", "--no-overwrite-ignore", "--detach", ref)
            await self._git(repo, "switch", "--no-overwrite-ignore", "-C", branch, ref)
        else:
            status = await self._git(repo, "status", "--porcelain")
            if status.out.strip() or any(
                (repo / ".git" / name).exists()
                for name in (
                    "rebase-merge",
                    "rebase-apply",
                    "MERGE_HEAD",
                    "CHERRY_PICK_HEAD",
                    "REVERT_HEAD",
                    "sequencer",
                )
            ):
                raise WorkspaceError("专属仓库有未提交的改动或未完成的 Git 操作,不会覆盖,请先检查。")
        await self._git(repo, "checkout", "--no-overwrite-ignore", branch)
        await self._git(repo, "merge", "--ff-only", f"origin/{branch}")
        head = (await self._git(repo, "rev-parse", "HEAD")).out.strip()
        tip = (await self._git(repo, "rev-parse", f"origin/{branch}")).out.strip()
        if head != tip:
            raise WorkspaceError("专属仓库主分支有未推送的提交,不会覆盖。请先确认原有工作。")

    async def _describe_branch(self, repo: Path, branch: str) -> tuple[str, str]:
        """主分支的最后一次提交(日期、作者),以及它是不是太久没动了。
        填错分支名而没报错的情形:远端有 beta 和 tripeaks/beta 两个分支,前者是几年前的老分支。"""
        result = await run(["git", "log", "-1", "--format=%cs%x00%an", f"origin/{branch}"], cwd=repo)
        date_text, _, author = result.out.strip().partition("\0")
        try:
            age = (datetime.now(UTC).date() - datetime.strptime(date_text, "%Y-%m-%d").date()).days
        except ValueError:
            return "最后提交时间未知", ""
        description = f"最后提交 {date_text}({author})"
        if age <= STALE_BRANCH_DAYS:
            return description, ""
        similar = await self._similar_branches(repo, branch)
        hint = f"远端还有名字相近的分支:{'、'.join(similar)}。" if similar else ""
        return description, (
            f"分支「{branch}」最后一次提交是 {date_text},已经 {age} 天没有更新,"
            f"AI 会在这份旧代码上判断和修复。请确认主分支名没有填错。{hint}"
        )

    async def _similar_branches(self, repo: Path, branch: str) -> list[str]:
        """远端上以「/分支名」结尾的其它分支(如 beta → tripeaks/beta),最多 5 个。只在提醒时才问一次远端。"""
        try:
            result = await run(["git", "ls-remote", "--heads", "origin"], cwd=repo, timeout=60)
        except CommandTimeout:
            return []  # 只是个提示,问不到就不提相近的分支
        if not result.ok:
            return []
        names = [line.split("\trefs/heads/", 1)[1] for line in result.out.splitlines() if "\trefs/heads/" in line]
        return [n for n in names if n.endswith(f"/{branch}")][:5]

    # ------------------------------------------------------------ 第 1 步:检查用户的项目(只读)

    async def _inspect_project(self, project_dir: Path) -> tuple[Path, str]:
        """返回(项目的真实根目录, 它的 origin 地址)。不修改用户的项目。"""
        if not project_dir.is_dir():
            raise WorkspaceError(f"目录 {project_dir} 不存在。")
        top = await run(["git", "rev-parse", "--show-toplevel"], cwd=project_dir)
        if not top.ok:
            raise WorkspaceError(f"{project_dir} 不是 git 仓库。请填写项目的根目录(里面有 .git 的那一层)。")
        origin = await run(["git", "remote", "get-url", "origin"], cwd=project_dir)
        if not origin.ok or not origin.out.strip():
            raise WorkspaceError(
                "这个项目没有名为 origin 的远端,FixMate 不知道要把修复推到哪里。"
                "请先在项目里添加:git remote add origin <远端地址>。"
            )
        root = Path(top.out.strip())
        url = origin.out.strip()
        # 本地远端的相对路径是相对源仓库的,不能照搬给专属克隆。
        if ":" not in url and not Path(url).is_absolute():
            url = str((root / url).resolve())
        return root, url

    # ------------------------------------------------------------ 第 2 步:克隆

    async def _clone(self, source: Path, origin_url: str, target: Path) -> None:
        """专属仓库不存在(或是上次崩溃留下的半成品)时,克隆一份。"""
        if target.exists():
            self._assert_managed(target)
            shutil.rmtree(target)  # 半成品,只可能是 FixMate 自己留下的
        self._set("initializing", "正在复制项目…(大仓库可能要几分钟)")
        # --no-checkout:不展开用户当前分支的文件,稍后统一切到主分支
        local = await run(
            ["git", "clone", "--no-checkout", "--", str(source), str(target)], timeout=CLONE_TIMEOUT_SECONDS
        )
        if local.ok:
            return
        self._remove_partial(target)
        log.info("从本地项目克隆失败,改为直接从远端克隆:%s", local.err.strip())
        remote = await run(
            ["git", "clone", "--no-checkout", "--", origin_url, str(target)], timeout=CLONE_TIMEOUT_SECONDS
        )
        if not remote.ok:
            self._remove_partial(target)
            raise WorkspaceError(
                f"复制项目失败:{remote.err.strip()[:300]}。请检查网络和 Git 凭据(SSH 密钥或凭据助手)。"
            )

    def _remove_partial(self, target: Path) -> None:
        if target.exists():
            self._assert_managed(target)
            shutil.rmtree(target, ignore_errors=True)

    # ------------------------------------------------------------ 第 3 步:取最新并整理

    async def _fetch(self, repo: Path, main_branch: str) -> None:
        """只取主分支(见 main_refspec)。远端没有这个分支时,git 会报找不到引用,转成更明确的提示。"""
        self._set("initializing", "正在取最新…")
        args = ["git", "fetch", "--no-tags", "origin", main_refspec("origin", main_branch)]
        result = await self._run_git(args, repo, FETCH_TIMEOUT_SECONDS)
        if not result.ok and "couldn't find remote ref" in result.err:
            raise WorkspaceError(f"远端没有分支「{main_branch}」。请检查主分支名。")
        if not result.ok:
            raise WorkspaceError(
                f"无法从远端获取更新:{result.err.strip()[:200]}。请检查网络和 Git 凭据(SSH 密钥或凭据助手)。"
            )

    async def _normalize(self, repo: Path, main_branch: str) -> None:
        """整理成「在主分支、和远端一致、工作区干净」。破坏性操作,只允许在 FixMate 自己的专属仓库里做。"""
        self._assert_managed(repo)
        self._set("initializing", "正在整理专属仓库…")
        await run(["git", "worktree", "prune"], cwd=repo)  # 清掉失效的工作目录记录
        for operation in ("merge", "cherry-pick", "rebase", "revert"):  # 撤销没做完的操作,忽略「没有在进行」的报错
            await run(["git", operation, "--abort"], cwd=repo)
        await self._git(repo, "checkout", "-f", "-B", main_branch, f"origin/{main_branch}")
        await self._git(repo, "reset", "--hard", f"origin/{main_branch}")
        await self._git(repo, "clean", "-ffdx")  # 连被忽略的文件也清掉,保证是干净的

    def _assert_managed(self, path: Path) -> None:
        """破坏性操作之前必须确认路径在 FixMate 的数据目录之内。

        resolve() 会展开符号链接:如果专属仓库被换成指向别处(比如用户项目)的链接,这里会拒绝。
        """
        if not path.resolve().is_relative_to(self._data_dir.resolve()):
            raise WorkspaceError(f"{path} 不在 FixMate 的数据目录之内,为了安全拒绝整理它。")

    # ------------------------------------------------------------ git 小工具

    async def _is_git_repo(self, path: Path) -> bool:
        return path.is_dir() and (await run(["git", "rev-parse", "--git-dir"], cwd=path)).ok

    async def _origin_url(self, repo: Path) -> str:
        return (await run(["git", "remote", "get-url", "origin"], cwd=repo)).out.strip()

    async def _run_git(self, args: list[str], repo: Path, timeout: float | None = None) -> CommandResult:
        """运行 git。因为上一次操作被中断留下的锁文件(index.lock 等)失败时,删掉它重试一次(见 git_locks.py)。"""
        kwargs = {} if timeout is None else {"timeout": timeout}
        result = await run(args, cwd=repo, **kwargs)
        if not result.ok and clear_stale_lock(result.err, [self._data_dir]):
            result = await run(args, cwd=repo, **kwargs)
        return result

    async def _git(self, repo: Path, *args: str) -> CommandResult:
        result = await self._run_git(["git", *args], repo, GIT_TIMEOUT_SECONDS)
        if not result.ok:
            hint = ""
            if (lock := lock_in_error(result.err)) is not None:  # 锁还很新(可能是 git 还在跑),没有自动删
                hint = (
                    "。可能是 git 还在运行,等两分钟再点「重新准备」;"
                    f"如果一直这样,说明是上次被中断留下的,删掉 {lock} 再试"
                )
            raise WorkspaceError(f"git {' '.join(args[:2])} 失败:{result.err.strip()[:300]}{hint}")
        return result
