"""真实的飞书项目:通过官方命令行 `meegle`(npm 包 @lark-project/meegle)读取和回写缺陷。

为什么用命令行而不是直接调接口:登录(浏览器 OAuth)、令牌存系统钥匙串、过期自动刷新,都由 meegle 负责。
FixMate 既不保存也不接触令牌,用户只需要在终端里登录一次(`meegle auth login`)。

三件事:
    fetch_assigned   拉取「分配给我、还没处理完」的缺陷。条件和用户日常的「待处理」视图一致:
                     经办人包含我,状态属于 OPEN、需要更新资源、REOPENED、已修改未提交,不含已终止。
    mark_resolved    流转到 RESOLVED。这个流转有必填项「Resolve 状态」,接受后填「已解决」。
    comment          在缺陷下评论(接受后写 #版本号)。

**不猜字段**:官方资料明确要求,字段 key、状态名和选项值都要先用 `workitem meta-fields` 查出来再用。
所以这里只写「要找什么」(字段的显示名),真实的 key 在第一次使用时从飞书读出来并缓存。

飞书缺陷的编号是纯数字,FixMate 里叫 `BUG-<数字>`(分支名和目录名要求「字母-数字」,见 adapters/git.py)。
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.domain.models import Defect
from fix_mate.domain.settings import CheckResult

log = logging.getLogger(__name__)

ID_PREFIX = "BUG-"

#: 缺陷在飞书项目里的工作项类型。系统自带的缺陷类型是 issue
WORK_ITEM_TYPE = "issue"

#: 要导入的状态:和用户日常的「待处理」视图一致。用显示名,真实的选项值从飞书读
ACTIVE_STATUSES = ("OPEN", "需要更新资源", "REOPENED", "已修改未提交")
#: 「分配给我」指的是这个角色(系统默认的角色名,和「待处理」视图里的筛选字段一致)
ASSIGNEE_ROLE = "经办人"
RESOLVED_STATUS = "RESOLVED"
#: 流转到 RESOLVED 时必填的「Resolve 状态」,接受后填这个
RESOLVE_REASON = "已解决"

#: 要用到的字段,按显示名查 key。值是(用途,是否必需)
_FIELD_NAMES = {
    "name": "缺陷名称",
    "description": "缺陷描述",
    "type": "缺陷类型",
    "priority": "优先级",
    "requirement": "关联需求",
    "requirement_project": "关联需求的所属项目",
    "planned_version": "关联需求的规划版本",
    "version_no": "版本号",
    "reporter": "报告人",
    "resolve_reason": "Resolve状态",
}

_DEFECT_TYPES: set[str] = {"Bug", "建议", "测试需求", "历史遗留问题"}
_PRIORITIES: set[str] = {"Blocker", "Critical", "Major", "Minor"}

#: 一次 meegle 调用最多等多久(秒)。网络慢或飞书卡住时不要一直等
CALL_TIMEOUT = 60.0


class FeishuError(Exception):
    """消息会直接展示给用户,要说清楚原因和怎么处理。"""


#: 执行命令的函数,测试里换成返回固定输出的假实现
Runner = Callable[[list[str], float], Awaitable[CommandResult]]


async def _run_meegle(args: list[str], timeout: float) -> CommandResult:
    return await run(["meegle", *args], timeout=timeout)


class FeishuProject:
    def __init__(self, *, space: Callable[[], str], runner: Runner = _run_meegle, page_pause: float = 0.0):
        #: 空间名或 key,每次读取最新的设置
        self._space = space
        self._run = runner
        self._page_pause = page_pause
        self._fields: dict[str, str] | None = None  # 字段用途 -> 飞书里的真实 key
        self._project: tuple[str, str] | None = None  # (设置里写的空间名, 查到的 project_key)
        self._assignee_column: str | None = None  # 「经办人」角色在查询里的列名
        self._me: str | None = None

    # ------------------------------------------------------------ 调用 meegle

    async def _call(self, args: list[str], *, timeout: float = CALL_TIMEOUT) -> Any:
        """运行一条 meegle 命令,返回解析后的 JSON。失败时抛出说明原因的 FeishuError。"""
        try:
            result = await self._run([*args, "--format", "json"], timeout)
        except CommandNotFound as e:
            raise FeishuError(
                "没有找到 meegle 命令。请先安装 Node.js,然后在终端运行:npx @lark-project/meegle@latest install"
            ) from e
        except CommandTimeout as e:
            raise FeishuError(f"飞书没有及时响应(超过 {int(timeout)} 秒)。请检查网络后重试。") from e
        text = result.out.strip()
        if not result.ok:
            raise FeishuError(_explain_failure(result))
        try:
            return json.loads(text) if text else {}
        except json.JSONDecodeError as e:
            raise FeishuError(
                "飞书返回的内容无法解析。请确认 meegle 是最新版本(npx @lark-project/meegle@latest)。"
            ) from e

    # ------------------------------------------------------------ 登录和空间

    async def check(self) -> CheckResult:
        """设置页的检查:meegle 已安装、已登录、找得到空间。只读。"""
        try:
            status = await self._call(["auth", "status"], timeout=20)
        except FeishuError as e:
            return CheckResult(status="failed", detail=str(e))
        if not status.get("authenticated"):
            reason = status.get("reason") or ""
            hint = "令牌已失效" if "rejected" in reason else "还没有登录"
            return CheckResult(
                status="failed", detail=f"meegle {hint}。请在终端运行:meegle auth login --host project.feishu.cn"
            )
        try:
            await self._resolve_space()
        except FeishuError as e:
            return CheckResult(status="failed", detail=str(e))
        return CheckResult(status="ok", detail=f"已登录,空间「{self._space()}」可访问")

    async def _resolve_space(self) -> str:
        """空间名 -> project_key。找不到、或者名称不唯一都要明确报错,不能猜。"""
        space = self._space().strip()
        if not space:
            raise FeishuError("还没有设置飞书空间。请在设置里填写空间名称。")
        if self._project and self._project[0] == space:
            return self._project[1]
        data = await self._call(["project", "search", "--project-key", space, "--page-num", "1"])
        projects = _items(data)
        exact = [p for p in projects if space in (p.get("name"), p.get("project_key"), p.get("simple_name"))]
        found = exact or projects
        if not found:
            raise FeishuError(f"找不到飞书空间「{space}」。请确认名称,以及你的账号有这个空间的权限。")
        if len(found) > 1:
            names = "、".join(str(p.get("name") or p.get("project_key")) for p in found[:5])
            raise FeishuError(f"飞书空间「{space}」匹配到多个:{names}。请改用更准确的名称或空间 key。")
        key = found[0].get("project_key") or found[0].get("key")
        if not key:
            raise FeishuError("飞书没有返回空间 key。请确认 meegle 是最新版本。")
        self._project = (space, str(key))
        return self._project[1]

    async def _current_user(self) -> str:
        if self._me is None:
            data = await self._call(["user", "me"])
            key = data.get("user_key") or (data.get("user") or {}).get("user_key")
            if not key:
                raise FeishuError("无法确定当前登录的飞书用户。请重新登录:meegle auth login")
            self._me = str(key)
        return self._me

    # ------------------------------------------------------------ 字段元数据

    async def _field_keys(self, project: str) -> dict[str, str]:
        """按显示名查出用到的字段在飞书里的真实 key。查不到的必需字段明确报错。"""
        if self._fields is not None:
            return self._fields
        data = await self._call(
            ["workitem", "meta-fields", "--page-num", "1", "--project-key", project, "--work-item-type", WORK_ITEM_TYPE]
        )
        by_name: dict[str, str] = {}
        for f in _items(data):
            name, key = f.get("field_name") or f.get("name"), f.get("field_key") or f.get("key")
            if name and key:
                by_name.setdefault(str(name), str(key))
        found = {use: by_name[label] for use, label in _FIELD_NAMES.items() if label in by_name}
        required = ("name", "type", "priority", "reporter")
        missing = [_FIELD_NAMES[u] for u in required if u not in found]
        if missing:
            raise FeishuError(f"在飞书缺陷里找不到这些字段:{'、'.join(missing)}。请确认空间和缺陷类型是否正确。")
        self._fields = found
        return found

    async def _assignee(self, project: str) -> str:
        """「经办人」角色在 MQL 里的列名 `__<角色名>`。角色名取自 meta-roles,不是 role_id。"""
        if self._assignee_column is None:
            data = await self._call(
                [
                    "workitem",
                    "meta-roles",
                    "--page-num",
                    "1",
                    "--project-key",
                    project,
                    "--work-item-type",
                    WORK_ITEM_TYPE,
                ]
            )
            names = [str(r.get("role_name") or r.get("name")) for r in _items(data)]
            if ASSIGNEE_ROLE not in names:
                raise FeishuError(f"在飞书缺陷里找不到角色「{ASSIGNEE_ROLE}」。请确认空间和缺陷类型是否正确。")
            self._assignee_column = f"__{ASSIGNEE_ROLE}"
        return self._assignee_column

    # ------------------------------------------------------------ 拉取缺陷

    async def fetch_assigned(self) -> list[Defect]:
        project = await self._resolve_space()
        fields = await self._field_keys(project)
        me = await self._current_user()
        mql = _build_query(project, fields, await self._assignee(project), me)

        rows: list[dict] = []
        first = await self._call(["workitem", "query", "--project-key", project, "--mql", mql])
        rows.extend(_rows(first))
        session, total, group = _paging(first)
        pages = -(-total // 50) if total else 1
        for page in range(2, pages + 1):
            if not session:
                break
            await asyncio.sleep(self._page_pause)
            data = await self._call(
                [
                    "workitem", "query", "--project-key", project, "--session-id", session,
                    "--group-pagination-list", json.dumps([{"group_id": group, "page_num": page}]),
                ]
            )  # fmt: skip
            rows.extend(_rows(data))

        defects, skipped = [], []
        for row in rows:
            try:
                defects.append(_to_defect(row, fields))
            except ValueError as e:
                skipped.append(str(e))
        if skipped:
            log.warning("有 %d 条飞书缺陷无法导入:%s", len(skipped), "; ".join(skipped[:5]))
        return defects

    # ------------------------------------------------------------ 回写

    async def check_writable(self, defect_id: str) -> None:
        """接受之前的只读预检:已登录、找得到这个缺陷、从它当前状态能流转到已解决。

        接受包含 push,不能 push 完才发现回写不了,所以这里把 mark_resolved 会遇到的问题提前查一遍。
        """
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        current = await self._work_item_status(project, work_item)
        if current == RESOLVED_STATUS:
            return  # 已经是已解决,回写这一步会直接跳过
        if await self._resolve_transition(project, work_item) is None:
            raise FeishuError(_cannot_resolve(current))

    async def mark_resolved(self, defect_id: str) -> None:
        work_item = _feishu_id(defect_id)  # 先校验:不是飞书导入的缺陷,不发起任何调用
        project = await self._resolve_space()
        fields = await self._field_keys(project)

        current = await self._work_item_status(project, work_item)
        if current == RESOLVED_STATUS:
            return  # 已经是已解决:接受流程这一步可以安全重做
        transition = await self._resolve_transition(project, work_item)
        if transition is None:
            raise FeishuError(_cannot_resolve(current))

        args = ["workflow", "transition-state", "--project-key", project, "--work-item-id", work_item]
        args += ["--transition-id", str(transition)]
        reason_key = fields.get("resolve_reason")  # 流转到 RESOLVED 的必填项,接受后填「已解决」
        if reason_key:
            reason = [{"field_key": reason_key, "field_value": RESOLVE_REASON}]
            args += ["--fields", json.dumps(reason, ensure_ascii=False)]
        await self._call(args)

    async def _work_item_status(self, project: str, work_item: str) -> str | None:
        args = ["workitem", "get", "--work-item-id", work_item, "--project-key", project]
        detail = await self._call([*args, "--fields", '["work_item_status"]'])
        return _status_label(detail)

    async def _resolve_transition(self, project: str, work_item: str) -> Any:
        """从当前状态流转到已解决的 transition_id;不能流转就是 None。"""
        me = await self._current_user()
        args = ["workflow", "list-state-transitions", "--project-key", project, "--work-item-id", work_item]
        transitions = await self._call([*args, "--work-item-type", WORK_ITEM_TYPE, "--user-key", me])
        return _find_transition(transitions, RESOLVED_STATUS)

    async def comment(self, defect_id: str, text: str) -> None:
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        await self._call(["comment", "add", "--project-key", project, "--work-item-id", work_item, "--content", text])


# ---------------------------------------------------------------- 编号


def _feishu_id(defect_id: str) -> str:
    if not defect_id.startswith(ID_PREFIX) or not defect_id[len(ID_PREFIX) :].isdigit():
        raise FeishuError(f"缺陷编号 {defect_id} 不是从飞书导入的,无法回写飞书。")
    return defect_id[len(ID_PREFIX) :]


# ---------------------------------------------------------------- 查询


def _build_query(project: str, fields: dict[str, str], assignee_column: str, me: str) -> str:
    """和「待处理」视图一致:经办人包含我,状态在四个选项里。已终止的默认就不会返回。

    人员值用 <id:userkey>,状态用显示名(官方资料:枚举值优先用 label,先经 meta-fields 确认存在)。
    """
    statuses = ", ".join(f"'{s}'" for s in ACTIVE_STATUSES)
    select = ", ".join(f"`{k}`" for k in ["work_item_id", "created_at", *fields.values()])
    return (
        f"SELECT {select} FROM `{project}`.`{WORK_ITEM_TYPE}` "
        f"WHERE array_contains(`{assignee_column}`, '<id:{me}>') AND `work_item_status` IN ({statuses})"
    )


def _items(data: Any) -> list[dict]:
    """列表型响应:可能直接是数组,也可能包在 list / data / items 里。"""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("list", "data", "items", "fields", "projects"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
    return []


def _rows(data: Any) -> list[dict]:
    return _items(data)


def _paging(first: Any) -> tuple[str | None, int, str]:
    """首查返回的翻页信息:session_id、总数、分组 id(无分组时是 "1")。"""
    if not isinstance(first, dict):
        return None, 0, "1"
    groups = first.get("list") if isinstance(first.get("list"), list) else []
    head = groups[0] if groups and isinstance(groups[0], dict) else {}
    infos = head.get("group_infos") or []
    group = str(infos[0].get("group_id")) if infos and isinstance(infos[0], dict) else "1"
    return first.get("session_id"), int(head.get("count") or 0), group


# ---------------------------------------------------------------- 映射


def _value(row: dict, key: str | None) -> Any:
    """一行里取某个字段的值。字段值可能直接是值,也可能是 {label/value/name} 这样的结构。"""
    if not key:
        return None
    raw = row.get(key)
    if raw is None and isinstance(row.get("fields"), list):
        for f in row["fields"]:
            if isinstance(f, dict) and f.get("field_key") == key:
                raw = f.get("field_value")
                break
    return _plain(raw)


def _plain(raw: Any) -> Any:
    if isinstance(raw, dict):
        for key in ("label", "name", "name_cn", "value"):
            if raw.get(key) not in (None, ""):
                return _plain(raw[key])
        return None
    if isinstance(raw, list):
        parts = [p for p in (_plain(x) for x in raw) if p not in (None, "")]
        return parts[0] if len(parts) == 1 else (", ".join(map(str, parts)) if parts else None)
    return raw


def _text(row: dict, key: str | None, default: str = "") -> str:
    value = _value(row, key)
    return str(value).strip() if value not in (None, "") else default


def _to_defect(row: dict, fields: dict[str, str]) -> Defect:
    raw_id = row.get("work_item_id") or row.get("id")
    if not raw_id:
        raise ValueError("缺少缺陷编号")
    defect_id = f"{ID_PREFIX}{raw_id}"
    kind, priority = _text(row, fields.get("type")), _text(row, fields.get("priority"))
    if kind not in _DEFECT_TYPES:
        raise ValueError(f"{defect_id} 的缺陷类型「{kind}」不在支持的范围内")
    if priority not in _PRIORITIES:
        raise ValueError(f"{defect_id} 的优先级「{priority}」不在支持的范围内")
    project = _text(row, fields.get("requirement_project")) or None
    return Defect(
        id=defect_id,
        title=_text(row, fields.get("name"), default=defect_id),
        type=kind,  # type: ignore[arg-type]
        priority=priority,  # type: ignore[arg-type]
        requirement=_text(row, fields.get("requirement")),
        version=_text(row, fields.get("planned_version")) or _text(row, fields.get("version_no")),
        reporter=_text(row, fields.get("reporter"), default="未知"),
        created_at=_created_at(row),
        description=_text(row, fields.get("description")),
        state="queued",
        project=project,
    )


def _created_at(row: dict) -> datetime:
    raw = row.get("created_at") or row.get("create_time")
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


# ---------------------------------------------------------------- 流转


def _status_label(detail: Any) -> str | None:
    """从 workitem get 的返回里取当前状态的显示名。"""
    if not isinstance(detail, dict):
        return None
    status = detail.get("work_item_status") or (detail.get("work_item_attribute") or {}).get("work_item_status")
    if isinstance(status, dict):
        return status.get("label") or status.get("name") or status.get("state_key")
    for f in detail.get("fields") or detail.get("work_item_fields") or []:
        if isinstance(f, dict) and f.get("field_key") == "work_item_status":
            return _plain(f.get("field_value"))
    return status if isinstance(status, str) else None


def _find_transition(data: Any, target: str) -> Any:
    """可流转的方向里,找到目标状态对应的 transition_id。"""
    for c in _items(data) or (data.get("connections", []) if isinstance(data, dict) else []):
        names = {str(c.get("target_state_key")), str(c.get("target_state_name")), str(c.get("target_name"))}
        if target in names or target.lower() in {n.lower() for n in names}:
            return c.get("transition_id")
    return None


def _cannot_resolve(current: str | None) -> str:
    where = f"(当前状态:{current})" if current else ""
    return f"这个缺陷现在不能流转到 {RESOLVED_STATUS}{where}。可能状态不对,或使用了不同的流程模板。请到飞书确认。"


def _explain_failure(result: CommandResult) -> str:
    text = (result.err or result.out).strip()
    lower = text.lower()
    if "no local token" in lower or "not logged in" in lower:
        return "meegle 还没有登录。请在终端运行:meegle auth login --host project.feishu.cn"
    if "rejected" in lower or "expired" in lower or "401" in lower:
        return "meegle 的登录已失效。请在终端重新运行:meegle auth login --host project.feishu.cn"
    if "unreachable" in lower or "timeout" in lower:
        return "连不上飞书。请检查网络后重试。"
    return f"飞书操作失败:{text[:300] or f'退出码 {result.code}'}"
