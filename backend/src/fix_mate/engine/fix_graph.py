"""修复图:AI 修复一个缺陷的完整流程。

    START ─▶ assess ──可修复──▶ prepare_workspace ─▶ write_code ─▶ check_code ─▶ collect_result ─▶ END
      │         │                       ▲
      │         ├──信息不足──▶ END       │   (信息不足:交给调度去 @ 创建人等回复)
      │         └──不可修复──▶ END       │
      └───已经判断过可修复(恢复时)───────┘

五个节点,每个只做一件事:

    assess             AI 只读地看代码,判断能修、信息不足还是不可修复,并推断复现路径  (界面第 1 步)
    prepare_workspace  创建这个缺陷专用的 git 工作目录和分支                       (界面第 2 步)
    write_code         Claude Code 在工作目录里改代码                              (界面第 3 步)
    check_code         对改动的文件做轻量检查(coffee 语法、项目自带检查);有错误就让 AI 修一次  (界面第 3 步)
    collect_result     把所有改动整理成一个提交,删除工作目录,只留分支            (界面第 3 步)

## 暂停和恢复

LangGraph 只能在节点之间保存进度。我们的做法(已用小实验验证,见设计文档第 10 节):

- 要暂停时,`pause` 信号被设置。节点开头检查它,设了就抛出 `PauseRequested`;
  长时间运行的 `write_code` 还会把信号交给 AI,让它在安全的地方自己停下来。
  暂停后运行器会把没提交的修改存成临时提交、**删除工作目录**(只留分支)。
- **恢复就是用同一个 thread_id 再运行一次。** 图的入口有一条条件边:已经判断过「可修复」的,
  直接从 `prepare_workspace` 开始(重新建出工作目录、同步最新 main),不用再让 AI 判断一次。
  状态里已有的判断结果会保留。

所以有一条铁律:**每个节点必须能安全地重跑**(重跑时不能出错,也不能丢掉已有的成果)。
下面每个节点的注释里都写了「重跑时会怎样」。

`collect_result` 是个例外:它很快,而且做到一半停下会留下难以收拾的状态,所以它不响应暂停,总是做完。

## 状态里放什么

检查点只放 JSON 能表示的、很小的东西(编号、路径、提交号、判断结论)。
不放 diff,也不放聊天记录;AI 的会话号放在业务库里(`SessionStore`),因为改代码被打断时节点不算完成,状态不会保存。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import TypeAdapter

from fix_mate.adapters.git import GitError
from fix_mate.domain.models import Defect, DefectComment, RichSegment, RichText, SourceMediaInfo
from fix_mate.engine.external import (
    Assessment,
    AssessmentHandoff,
    CheckItem,
    CodeChecker,
    CodeFixer,
    CodeFixerError,
    FixReport,
    NoteView,
    SessionStore,
    SourceMedia,
    Workspace,
    assess_session_key,
)

log = logging.getLogger(__name__)

#: 每个节点在界面上对应第几步(从 0 开始)。collect_result 在界面上仍算「改代码」这一步。
STEP_OF_NODE = {"assess": 0, "prepare_workspace": 1, "write_code": 2, "check_code": 2, "collect_result": 2}

# RichText 存进检查点时转成纯 JSON,读出来再还原
_RICH = TypeAdapter(RichText)
_RICH_LIST = TypeAdapter(list[RichText])


def rich_to_json(text: RichText) -> list:
    return _RICH.dump_python(text, mode="json")


def rich_list_to_json(items: list[RichText]) -> list:
    return _RICH_LIST.dump_python(items, mode="json")


def rich_from_json(data: list) -> list[RichSegment]:
    return _RICH.validate_python(data)


def rich_list_from_json(data: list) -> list[RichText]:
    return _RICH_LIST.validate_python(data)


class PauseRequested(Exception):
    """节点发现有人要求暂停。它让图停在当前节点之前,等待之后恢复。"""


class FixState(TypedDict, total=False):
    defect_id: str
    # assess 的结论
    verdict: str  # fixable | needs_info | unfixable
    confidence: int
    judge: str
    #: 判断阶段的理由原文(不含「注意」之类的附注),修复时交给改代码的 AI 参考
    reason: str
    #: 信息不足时要问的问题;复现路径(Repro 的 JSON,没有就是 None)
    questions: list
    repro: dict | None
    handoff: AssessmentHandoff | None
    # prepare_workspace 的产出
    workdir: str
    branch: str
    base_commit: str
    rebased: bool
    # write_code 的产出
    summary: list
    conclusion: list
    # check_code 的产出:自动检查的结果(CheckItem 转成的 JSON 列表),AI 修过一次错误之后的最终结果
    checks: list
    # collect_result 的产出
    commit: str


class Biller:
    """AI 调用的记账:等一次调用结束,立刻汇报它的花费。修复图和接受前的核对共用。"""

    def __init__(self, sessions: SessionStore, on_cost: Callable[[float], None]):
        self._sessions = sessions
        self._on_cost = on_cost

    async def run[T: Assessment | FixReport](self, call: Awaitable[T], key: str, resumed: bool) -> T:
        """等一次 AI 调用结束,并立刻汇报它的花费。失败的调用也花了钱,同样汇报后再抛出。

        Claude 返回的 `total_cost_usd` 是**会话的累计费用**:接着旧会话(resume)时,它包含以前所有调用的钱
        (用真实 Claude 验证过:同一个会话连续调用三次,返回 0.025、0.051、0.086)。所以这次花了多少,
        要减去上次记下的累计值;累计值存在会话旁边(键加 `#cost`),新会话从 0 算。
        """
        try:
            result = await call
        except CodeFixerError as e:
            self._report(self._delta(key, e.cost, resumed))
            raise
        self._report(self._delta(key, result.cost, resumed))
        return result

    def _delta(self, key: str, total: float, resumed: bool) -> float:
        cost_key = f"{key}#cost"
        previous = float(self._sessions.get(cost_key) or 0) if resumed else 0.0
        if total > 0:
            self._sessions.save(cost_key, repr(total))
        return max(total - previous, 0.0)

    def _report(self, usd: float) -> None:
        if usd > 0:
            self._on_cost(usd)


class FixNodes:
    """图里的四个节点。依赖(改代码、git、数据库)都从构造函数传入,节点本身不碰任何外部系统的细节。"""

    def __init__(
        self,
        *,
        fixer: CodeFixer,
        workspace: Workspace,
        sessions: SessionStore,
        load_defect: Callable[[str], Defect],
        repo_dir: Path,
        pause: asyncio.Event,
        fetch_comments: Callable[[str], Awaitable[list[DefectComment]]] | None = None,
        on_cost: Callable[[float], None] | None = None,
        note_views: Callable[[Defect], list[NoteView]] | None = None,
        mark_notes_used: Callable[[str, list[str]], None] | None = None,
        source_media: Callable[[Defect], Awaitable[SourceMedia]] | None = None,
        on_source_media: Callable[[str, SourceMediaInfo], None] | None = None,
        checker: CodeChecker | None = None,
    ):
        #: 改完代码后的轻量检查。没有就不检查
        self._checker = checker
        #: 取飞书缺陷里的图片和视频(图片已下载到本机)。没有就不带;取到之后汇报摘要,界面据此显示一行说明
        self._source_media = source_media
        self._on_source_media = on_source_media or (lambda _id, _info: None)
        #: 缺陷上的补充信息 → 交给 AI 的样子;交给 AI 之后回调,让界面标出「已参考」。都没有就不带补充
        self._note_views = note_views or (lambda _: [])
        self._mark_notes_used = mark_notes_used or (lambda _id, _ids: None)
        #: 每次调用 AI 之后汇报花了多少钱(失败和被打断的调用也汇报)
        self._biller = Biller(sessions, on_cost or (lambda _: None))
        #: 实时读取缺陷在飞书上的评论。没有(早期演示、开发)就不读
        self._fetch_comments = fetch_comments
        self._fixer = fixer
        self._workspace = workspace
        self._sessions = sessions
        self._load_defect = load_defect
        self._repo_dir = repo_dir  # 取不到最新代码时的后备:主工作区
        self._pause = pause

    async def _comments(self, defect_id: str) -> tuple[list[DefectComment], str | None]:
        """AI 处理缺陷之前,实时读取飞书上的评论。返回(评论, 读取失败时的提示)。

        评论里常有补充的重现步骤、已定位的原因和团队的最新结论,AI 一定要看到。但它是补充信息:
        读不到(网络、授权)不该让整个修复失败,所以失败时继续处理,把原因带回去提示用户,
        而不是让 AI 在不知情的情况下只依据标题和描述下判断。
        """
        if self._fetch_comments is None:
            return [], None
        try:
            return await self._fetch_comments(defect_id), None
        except Exception as e:  # 任何原因都不能挡住修复
            log.warning("读取 %s 的飞书评论失败:%s", defect_id, e)
            return [], f"飞书评论没能读取({e}),这次判断只依据标题和描述"

    async def _media(self, defect: Defect) -> tuple[SourceMedia | None, str | None]:
        """AI 处理缺陷之前,取飞书里的图片(下载到本机)和视频名。返回(图片和视频, 读取失败时的提示)。

        和评论一样是补充信息:读不到(没登录、网络)不挡住处理,失败时继续、把原因带回去提示用户,
        免得 AI 在不知情的情况下漏看了截图。单张图片下载失败不算整体失败,只记在摘要的「失败」张数里。
        """
        if self._source_media is None:
            return None, None
        try:
            media = await self._source_media(defect)
        except Exception as e:  # 任何原因都不能挡住修复
            log.warning("读取 %s 的飞书图片失败:%s", defect.id, e)
            return None, f"飞书里的图片没能读取({e}),这次判断没有参考其中的图片和视频"
        self._on_source_media(defect.id, media.info())
        return media, None

    async def _billed[T: Assessment | FixReport](self, call: Awaitable[T], key: str, resumed: bool) -> T:
        return await self._biller.run(call, key, resumed)

    def _report_notes_used(self, defect: Defect, notes: list[NoteView]) -> None:
        """补充已经交给 AI 了(出错、被打断的调用也算:提示词已经发出去了)。note_views 给的是缺陷上的全部补充。"""
        if notes:
            self._mark_notes_used(defect.id, [n.id for n in defect.notes])

    def _notes(self, defect: Defect) -> list[NoteView]:
        """最新的补充信息(每次都从库里取:AI 运行期间用户可能又加了)。"""
        return self._note_views(defect)

    def _stop_if_pause_requested(self) -> None:
        if self._pause.is_set():
            raise PauseRequested

    # ------------------------------------------------------------ 节点

    async def assess(self, state: FixState) -> FixState:
        """判断缺陷能不能靠改代码解决。只读,不修改任何东西。

        重跑(被打断后恢复、重新处理):接着上次的判断会话,AI 记得读过的代码,只需要告诉它有什么新信息。
        判断完成后会话也**不清掉**,之后重新处理时还要用。被打断时抛出 PauseRequested。
        """
        self._stop_if_pause_requested()
        defect = self._load_defect(state["defect_id"])
        notes = self._notes(defect)
        comments, warning = await self._comments(defect.id)
        media, media_warning = await self._media(defect)
        materials_complete = warning is None and media_warning is None
        if media_warning:
            warning = f"{warning};{media_warning}" if warning else media_warning
        repo_dir = self._repo_dir
        try:
            repo_dir = await self._workspace.checkout_for_assess()  # 在最新的主分支代码上判断
        except GitError as e:  # 取不到最新(比如断网):用上次同步的代码,并说清楚,不能悄悄用旧的
            stale = f"没能取到远端最新代码({e}),这次是基于上次同步的代码判断的"
            warning = f"{warning};{stale}" if warning else stale
        self._stop_if_pause_requested()  # 上面取评论、图片、代码都可能很慢,期间收到的暂停在这里响应,不再启动 AI
        key = assess_session_key(defect.id)
        session_id = self._sessions.get(key)
        try:
            verdict = await self._billed(
                self._fixer.assess(
                    defect,
                    repo_dir,
                    comments,
                    notes,
                    media=media,
                    interrupt=self._pause,
                    session_id=session_id,
                    on_session=lambda new_id: self._sessions.save(key, new_id),
                    materials_complete=materials_complete,
                ),
                key,
                session_id is not None,
            )
        finally:
            self._report_notes_used(defect, notes)
        if verdict.interrupted:
            raise PauseRequested
        judge = f"{verdict.reason}\n\n(注意:{warning}。)" if warning else verdict.reason
        return {
            "verdict": verdict.verdict,
            "confidence": verdict.confidence,
            "judge": judge,
            "reason": verdict.reason,
            "questions": list(verdict.questions),
            "repro": verdict.repro.model_dump(mode="json") if verdict.repro else None,
            "handoff": verdict.handoff,
        }

    async def prepare_workspace(self, state: FixState) -> FixState:
        """创建工作目录和分支。重跑:目录或分支已存在就沿用,不会重复创建,已有的改动不丢。"""
        self._stop_if_pause_requested()
        prepared = await self._workspace.prepare(state["defect_id"])
        return {
            "workdir": str(prepared.path),
            "branch": prepared.branch,
            "base_commit": prepared.base_commit,
            "rebased": prepared.rebased,
        }

    async def write_code(self, state: FixState) -> FixState:
        """让 Claude Code 改代码。

        重跑:接着上次的 AI 会话继续,目录里已有的改动都还在,AI 不会从头来过。
        被打断时(AI 在安全的地方停下),抛出 PauseRequested,图停在本节点之前。
        """
        self._stop_if_pause_requested()
        defect = self._load_defect(state["defect_id"])
        notes = self._notes(defect)
        comments, comment_warning = await self._comments(defect.id)
        media, media_warning = await self._media(defect)  # 图片已缓存,这次不会重复下载
        self._stop_if_pause_requested()  # 同上:取评论和图片期间收到的暂停,不要再去启动 AI
        session_id = self._sessions.get(defect.id)
        try:
            report = await self._billed(
                self._fixer.fix(
                    defect,
                    Path(state["workdir"]),
                    session_id=session_id,
                    on_session=lambda new_id: self._sessions.save(defect.id, new_id),
                    interrupt=self._pause,
                    comments=comments,
                    notes=notes,
                    media=media,
                    assessment=state.get("reason", ""),
                    handoff=state.get("handoff"),
                    materials_complete=comment_warning is None and media_warning is None,
                ),
                defect.id,
                session_id is not None,
            )
        finally:
            self._report_notes_used(defect, notes)
        if report.interrupted:
            raise PauseRequested
        return {"summary": rich_list_to_json(report.summary), "conclusion": rich_to_json(report.conclusion)}

    async def check_code(self, state: FixState) -> FixState:
        """AI 改完后做轻量检查。有**错误**(语法编译不过)就让 AI 接着上次的会话修一次,再检查一遍;
        还有就留着,让用户在方案上看到。**警告**只提示,不拦截。

        检查本身出问题只会得到「没有检查」,不会让修复失败。重跑:重新检查一遍,有错误还会让 AI 修(最多一次)。
        """
        if self._checker is None:
            return {"checks": []}
        self._stop_if_pause_requested()
        defect = self._load_defect(state["defect_id"])
        workdir, base = Path(state["workdir"]), state["base_commit"]
        items = await self._checker.check(workdir, base)
        errors = [i for i in items if i.status == "fail"]
        if errors:
            log.info("%s 的修复没通过检查,让 AI 修一次:%s", defect.id, "; ".join(i.detail for i in errors)[:300])
            problems = "\n\n".join(f"【{i.name}】\n{i.detail}" for i in errors)
            notes = self._notes(defect)
            comments, _ = await self._comments(defect.id)
            media, _ = await self._media(defect)
            self._stop_if_pause_requested()
            session_id = self._sessions.get(defect.id)
            try:
                report = await self._billed(
                    self._fixer.fix(
                        defect,
                        workdir,
                        session_id=session_id,
                        on_session=lambda new_id: self._sessions.save(defect.id, new_id),
                        interrupt=self._pause,
                        comments=comments,
                        notes=notes,
                        media=media,
                        assessment=state.get("reason", ""),
                        problems=problems,
                    ),
                    defect.id,
                    session_id is not None,
                )
            except CodeFixerError as e:  # 让 AI 修检查发现的问题失败,不该连累已经做好的修复:带着错误让用户看
                log.warning("%s 让 AI 修检查发现的问题时失败:%s", defect.id, e)
                return {"checks": _checks_to_json(items)}
            if report.interrupted:
                raise PauseRequested
            items = await self._checker.check(workdir, base)
            items = [
                CheckItem(i.name, i.status, i.detail + "\n(AI 已根据第一次检查的错误修改过一次)")
                if i.status == "ok" and i.name in {e.name for e in errors}
                else i
                for i in items
            ]
        return {"checks": _checks_to_json(items)}

    async def collect_result(self, state: FixState) -> FixState:
        """把所有改动压成一个提交,删除工作目录。

        不检查暂停信号(见文件开头的说明)。重跑:从 prepare_workspace 重新走到这里,
        压缩是「软重置到基线再整体提交」,重复做得到同样的结果。
        """
        defect = self._load_defect(state["defect_id"])
        finished = await self._workspace.finish(defect.id, f"fix: {defect.id} {defect.title}", drop_empty_tests=True)
        return {"commit": finished.commit, "base_commit": finished.base_commit}


def _checks_to_json(items: list[CheckItem]) -> list:
    return [{"name": i.name, "status": i.status, "detail": i.detail} for i in items]


def route_at_start(state: FixState) -> str:
    """入口:判断过「可修复」的(恢复时)直接准备工作目录,否则从判断开始。
    信息不足、不可修复的缺陷再次进来(对方回复后重新处理)也要重新判断,所以只认「可修复」。"""
    return "prepare_workspace" if state.get("verdict") == "fixable" else "assess"


def route_after_assess(state: FixState) -> str:
    """只有可修复的才往下建工作目录。信息不足和不可修复都到此为止,结果由运行器翻译给调度。"""
    return "prepare_workspace" if state["verdict"] == "fixable" else END


def build_fix_graph(nodes: FixNodes, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    graph = StateGraph(FixState)
    graph.add_node("assess", nodes.assess)
    graph.add_node("prepare_workspace", nodes.prepare_workspace)
    graph.add_node("write_code", nodes.write_code)
    graph.add_node("check_code", nodes.check_code)
    graph.add_node("collect_result", nodes.collect_result)

    graph.add_conditional_edges(START, route_at_start, ["assess", "prepare_workspace"])
    graph.add_conditional_edges("assess", route_after_assess, ["prepare_workspace", END])
    graph.add_edge("prepare_workspace", "write_code")
    graph.add_edge("write_code", "check_code")
    graph.add_edge("check_code", "collect_result")
    graph.add_edge("collect_result", END)
    return graph.compile(checkpointer=checkpointer)
