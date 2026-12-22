"""接受前阶段:点「接受并发布」之后、七步流程开始之前,先拉最新 main,看这个方案还成不成立。

    取最新 main ─▶ main 没动 ─────────────────────────────────────────▶ 直接接受
                └▶ 动了,但没有改到方案的文件、也没碰方案用到的名字 ─▶ 直接接受(接受第 2 步 git 自己会发现冲突)
                └▶ 有相关改动 ─▶ 把修复分支变基到最新 main
                                  ├─ 冲突 ───▶ 变基停在冲突上,留在这个缺陷自己的工作目录里,交给用户解决
                                  └─ 不冲突 ─▶ AI 在最新代码上核对方案(需要就直接调整)
                                                ├─ 方案没变 ─▶ 用变基后的提交接受
                                                └─ 方案变了 ─▶ 不接受,请用户重新看一眼再接受

「相关改动」分两层,都不花钱:改过方案所改的文件(`commits_touching`);改动里出现了方案用到的标识符(`symbol_overlap`,
抓「位置不重叠、逻辑上相关」的情况)。
「方案变没变」看改动指纹(`patch_id`):变基后提交号会变、行号会挪,但增删的行没变,指纹就不变。

这一阶段在 7 步之前,不占七步的编号(进行中的接受记录升级后不会错位);没有任何不可撤销的动作。
接受重试时(七步已经开始过)不再运行,免得改动已经推送的提交。
"""

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fix_mate.adapters.git import ConflictError, GitError, GitWorkspace
from fix_mate.domain.models import CheckResult, CodeSegment, Defect, Fix, RichText
from fix_mate.engine.external import CodeChecker, CodeFixer, SessionStore, Workspace
from fix_mate.engine.fix_graph import Biller
from fix_mate.services.staleness import defect_of_subject
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)

#: 方案里最多取多少个标识符去 main 的改动里找
MAX_IDENTIFIERS = 40
#: 太常见、没有区分度的词(语法关键字和常见的内置名),不拿来判断相关性
_COMMON = frozenset(
    {
        "this",
        "that",
        "then",
        "else",
        "true",
        "false",
        "null",
        "undefined",
        "return",
        "class",
        "extends",
        "super",
        "new",
        "for",
        "while",
        "when",
        "unless",
        "require",
        "module",
        "exports",
        "function",
        "import",
        "from",
        "not",
        "and",
        "isnt",
        "yes",
        "off",
        "switch",
        "try",
        "catch",
        "finally",
        "throw",
        "break",
        "continue",
        "typeof",
        "instanceof",
        "delete",
        "constructor",
        "console",
        "length",
        "push",
        "each",
        "if",
        "elif",
        "default",
        "case",
        "what",
        "which",
        "where",
        "there",
        "string",
        "number",
        "object",
        "array",
        "value",
        "values",
        "index",
        "item",
        "items",
        "data",
        "result",
        "error",
        "message",
        "name",
        "type",
        "key",
        "keys",
    }
)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{4,}")


@dataclass
class PreAcceptResult:
    """接受前阶段的结果。proceed 继续七步;conflict 和最新 main 冲突(现场在审核目录);adjusted 方案被调整,要重新确认。"""

    kind: Literal["proceed", "conflict", "adjusted"]
    #: proceed / adjusted:要保存到缺陷上的方案(提交换成了变基后的)。None 表示没有变化
    fix: Fix | None = None
    #: 方案的新基线(变基后的 main)
    base: str | None = None
    #: conflict:冲突的文件
    files: list[str] = field(default_factory=list)
    #: 给用户看的说明
    message: str = ""


def identifiers(fix: Fix) -> list[str]:
    """方案改动里出现的、有区分度的标识符(函数名、变量名、事件名),拿去 main 的新改动里找同名的。

    只取有区分度的:驼峰(中间有大写字母)、带下划线或数字的,或者很长的(12 个字符以上)。
    `controller` 这类普通英文单词会让几乎每个提交都命中,不要。越靠前(先出现)的越优先。
    """
    seen: dict[str, None] = {}
    for f in fix.files:
        for line in f.lines:
            if line.kind not in ("add", "del"):
                continue
            for word in _IDENT.findall(line.text):
                if word.lower() in _COMMON or word in seen:
                    continue
                if (
                    any(c.isupper() for c in word[1:])
                    or "_" in word
                    or any(c.isdigit() for c in word)
                    or len(word) >= 12
                ):
                    seen[word] = None
    return list(seen)[:MAX_IDENTIFIERS]


def _plain(text: RichText) -> str:
    return "".join(s if isinstance(s, str) else s.code if isinstance(s, CodeSegment) else s.bold for s in text)


class PreAccept:
    def __init__(
        self,
        *,
        repo: Repository,
        workspace: Workspace,
        fixer: CodeFixer,
        sessions: SessionStore,
        on_cost: Callable[[str, float], None],
        checker: CodeChecker | None = None,
        keep_main: bool = False,
    ):
        self._repo = repo
        self._ws = workspace
        self._fixer = fixer
        self._sessions = sessions
        self._on_cost = on_cost
        self._checker = checker
        self._keep_main = keep_main

    # ------------------------------------------------------------ 入口

    async def run(self, defect: Defect, note: Callable[[str], None]) -> PreAcceptResult:
        """跑接受前阶段。出错(git、AI)直接抛出,由调用方记成「接受前的检查没通过」,用户重试会再跑一遍。"""
        fix = defect.fix
        assert fix is not None
        note("正在取最新代码…")
        await self._ws.fetch_main()
        tip = await self._ws.main_tip()
        base = self._repo.get_fix_base(defect.id)
        if base is None:  # 旧数据没有基线:修复是压成一个提交的,它的父提交就是基线;取不到(提交不在仓库里)就没法判断
            try:
                base = await self._ws.parent(fix.commit)
            except GitError:
                log.warning("%s 的方案基线和提交都找不到,跳过接受前的核对", defect.id)
                return PreAcceptResult("proceed")
        if base == tip:
            return PreAcceptResult("proceed", base=tip)  # main 没动

        hits = await self._related(defect, base, fix)
        if not hits:
            return PreAcceptResult("proceed", base=tip)  # main 动了,但和这个方案没有关系

        old_patch = await self._ws.patch_id(fix.commit)  # 变基会换提交,先记下原来的指纹
        note("main 上有相关改动,正在把方案变基到最新代码…")
        try:
            prepared = await self._ws.prepare(defect.id)
        except ConflictError:
            files = await self.conflict_site(defect)
            return PreAcceptResult("conflict", files=files, message=conflict_message(files))
        try:
            return await self._verify(defect, fix, prepared.path, prepared.base_commit, hits, old_patch, note)
        except BaseException:
            await self._ws.save_progress(defect.id)  # 留着分支,删掉临时目录;下次重试从分支重建
            raise

    async def replay_for_push(
        self, defect: Defect, git: GitWorkspace, *, picked: str, tip: str, checked_base: str,
        previous: str | None, message: str, note: Callable[[str], None],
    ) -> PreAcceptResult:  # fmt: skip
        """只重放已合入的一个提交,在固定远端 tip 上复用原来按文件和符号的检查。"""
        fix = defect.fix
        assert fix is not None
        note("远端分支已更新,正在重新合入这次修复…")
        hits = await self._related(defect, checked_base, fix, tip=tip) if checked_base != tip else []
        checked_patch = await git.reviewed_patch(fix.commit)
        prepared, conflicts = await git.prepare_push_replay(defect.id, picked, tip, previous=previous)
        if conflicts:
            return PreAcceptResult("conflict", files=conflicts, message=conflict_message(conflicts))
        if hits:
            return await self._verify(defect, fix, prepared.path, tip, hits, checked_patch, note, replay=(git, message))
        finished = await git.finish_push_replay(defect.id, tip, message)
        changed = await git.reviewed_patch(finished.commit) != checked_patch
        updated = _updated(fix, {
            "commit": finished.commit, "files": await git.diff(tip, finished.commit), "conflicts": [],
            "adjusted": "同步远端之后,这次修复的改动发生了变化。" if changed else None,
        })  # fmt: skip
        return PreAcceptResult(
            "adjusted" if changed else "proceed", fix=updated, base=tip,
            message="修复合入到新版本后有变化,请重新看一下改动并确认。" if changed else "",
        )  # fmt: skip

    async def reset_main(self) -> None:
        """把专属仓库的本地 main 对齐回远端(丢掉没推送的提交)。"""
        await self._ws.reset_main()

    async def conflict_site(self, defect: Defect) -> list[str]:
        """准备冲突现场:变基停在冲突上,留在这个缺陷自己的工作目录里,返回冲突的文件。接受第 2 步偶发的冲突也走这里。"""
        files = await self._ws.prepare_conflict(defect.id)
        if not self._keep_main:
            await self._ws.reset_main()  # 单仓库演示沿用原清理逻辑
        # 多项目在推送前冲突时不动专属主分支;Git 已撤销这一次 cherry-pick。
        return files

    async def conflict_resolved(self, defect: Defect, note: Callable[[str], None]) -> PreAcceptResult:
        """用户解决了冲突(做完了 `git rebase --continue`):校验,跑语法检查,压成一个提交,更新方案。

        不替用户推送:结果回到待审核(kind 为 adjusted),请他重新看一眼解决后的改动再接受,接受仍走七步。
        校验没通过(变基还没结束、有未提交的改动、不在最新 main 之上、语法错误)抛出 GitError,原因写给用户。
        """
        fix = defect.fix
        assert fix is not None
        note("正在校验你解决后的代码…")
        workdir, tip = await self._ws.check_resolved(defect.id)
        checks = []
        if self._checker is not None:
            checks = await self._checker.check(workdir, tip)
            errors = [i for i in checks if i.status == "fail"]
            if errors:  # 用户解决冲突的结果不让 AI 改,拒绝并说明,他改好再点
                raise GitError("语法检查没通过:" + "；".join(f"{i.name}:{i.detail}" for i in errors))
        finished = await self._ws.finish(defect.id, f"fix: {defect.id} {defect.title}")
        update: dict = {
            "commit": finished.commit,
            "files": await self._ws.diff(finished.base_commit, finished.commit),
            "conflicts": [],
            "adjusted": "冲突已由你解决,这里是解决后的改动。",
        }
        if checks:
            update["checks"] = [CheckResult(name=i.name, status=i.status, detail=i.detail) for i in checks]  # type: ignore[arg-type]
        message = "冲突已解决,方案已更新。请重新看一下解决后的改动,没问题再点「接受并发布」。"
        return PreAcceptResult("adjusted", fix=_updated(fix, update), base=finished.base_commit, message=message)

    # ------------------------------------------------------------ 有没有相关改动

    async def _related(self, defect: Defect, base: str, fix: Fix, *, tip: str | None = None) -> list[tuple[str, str]]:
        """基线之后 main 上和这个方案相关的提交:(短提交号, 标题)。缺陷自己的提交不算。"""
        found: dict[str, str] = {}
        files = [f.name for f in fix.files]
        args = {} if tip is None else {"tip": tip}
        for short, subject, _file in await self._ws.commits_touching(base, files, **args):
            if defect_of_subject(subject) != defect.id:
                found.setdefault(short, subject)
        for short, subject in await self._ws.symbol_overlap(base, identifiers(fix), **args):
            if defect_of_subject(subject) != defect.id:
                found.setdefault(short, subject)
        return list(found.items())

    # ------------------------------------------------------------ AI 在最新代码上核对

    async def _verify(
        self,
        defect: Defect,
        fix: Fix,
        workdir: Path,
        tip: str,
        hits: list[tuple[str, str]],
        old_patch: str,
        note: Callable[[str], None],
        *,
        replay: tuple[GitWorkspace, str] | None = None,
    ) -> PreAcceptResult:
        biller = Biller(self._sessions, lambda usd: self._on_cost(defect.id, usd))
        key = defect.id

        async def ask(**kw):
            session_id = self._sessions.get(key)
            return await biller.run(
                self._fixer.fix(
                    defect,
                    workdir,
                    session_id=session_id,
                    on_session=lambda new_id: self._sessions.save(key, new_id),
                    interrupt=asyncio.Event(),  # 接受没有暂停机制:一个永远不会触发的信号
                    **kw,
                ),
                key,
                session_id is not None,
            )

        note("AI 正在最新代码上核对方案…")
        report = await ask(recheck=_recheck_prompt(fix, hits))

        checks = []
        if self._checker is not None:
            note("正在检查语法…")
            checks = await self._checker.check(workdir, tip)
            errors = [i for i in checks if i.status == "fail"]
            if errors:  # 和修复阶段一样:语法错误让 AI 修一次
                problems = "\n\n".join(f"【{i.name}】\n{i.detail}" for i in errors)
                report = await ask(problems=problems)
                checks = await self._checker.check(workdir, tip)

        if replay:
            git, message = replay
            finished = await git.finish_push_replay(defect.id, tip, message)
            new_patch = await git.reviewed_patch(finished.commit)
        else:
            finished = await self._ws.finish(defect.id, f"fix: {defect.id} {defect.title}")
            new_patch = await self._ws.patch_id(finished.commit)
        files = await self._ws.diff(finished.base_commit, finished.commit)
        update: dict = {
            "commit": finished.commit,
            "files": files,
            "conflicts": [],
            "adjusted": None,
        }
        if checks:
            update["checks"] = [CheckResult(name=i.name, status=i.status, detail=i.detail) for i in checks]  # type: ignore[arg-type]
        if new_patch == old_patch and not (replay and any(i.status == "fail" for i in checks)):
            return PreAcceptResult("proceed", fix=_updated(fix, update), base=finished.base_commit)

        update["adjusted"] = _plain(report.conclusion).strip() or "AI 根据最新代码调整了这个方案。"
        if report.summary:
            update["summary"] = report.summary
        if report.conclusion:
            update["conclusion"] = report.conclusion
        message = "方案已根据最新代码调整,请重新看一下改动,没问题再点「接受并发布」。"
        return PreAcceptResult("adjusted", fix=_updated(fix, update), base=finished.base_commit, message=message)


def _updated(fix: Fix, update: dict) -> Fix:
    return fix.model_copy(update=update)


def _recheck_prompt(fix: Fix, hits: list[tuple[str, str]]) -> str:
    """交给 AI 的核对指令。AI 没有命令行,看不到 git:方案摘要和相关提交都写在这里,具体代码让它自己读。"""
    summary = "\n".join(f"- {_plain(item)}" for item in fix.summary) or "(没有摘要)"
    files = "、".join(f.name for f in fix.files) or "(无)"
    commits = "\n".join(f"- {short} {subject}" for short, subject in hits) or "(没有发现具体的相关提交,这次是例行核对)"
    return (
        "这个缺陷的修复你已经做好,也已经审核通过,现在准备合入 main 并发布。但 main 在你修复之后有了新的提交,"
        "当前工作目录里的代码已经同步到最新的 main,你的修复就在它之上。\n\n"
        f"你之前的修复方案:\n{summary}\n涉及的文件:{files}\n\n"
        f"main 上你修复之后、可能相关的提交:\n{commits}\n\n"
        "请核对这个修复在最新代码上是否仍然正确、完整:别人有没有改了你调用的函数、用到的事件名或常量,"
        "有没有别人已经修了同一个问题,你的修改有没有被破坏。\n"
        "- 先阅读上面涉及的文件在最新代码里现在的样子,以及你的修改依赖的地方,再下结论。\n"
        "- 仍然正确:**不要修改任何文件**,在总结里说明核对了什么、结论是没有问题。\n"
        "- 需要调整:只做必要的最小修改,遵循项目已有的写法;在总结里写清楚改了什么、为什么。\n"
        "不要凭记忆下结论,以读到的最新代码为准。"
    )


def conflict_message(files: list[str]) -> str:
    shown = "、".join(files[:5]) + ("等" if len(files) > 5 else "")
    return (
        f"和 main 上的最新代码冲突{f'(冲突的文件:{shown})' if files else ''}。冲突现场已经准备在这个缺陷自己的"
        "工作目录里(变基停在冲突上):用「在编辑器中打开」或「去审核」打开,解决冲突后 `git add`、`git rebase --continue`"
        "(Fork 里点「继续变基」),再点「我已解决冲突」。"
    )
