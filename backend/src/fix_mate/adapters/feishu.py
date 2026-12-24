"""真实的飞书项目:通过官方命令行 `meegle`(npm 包 @lark-project/meegle)读取和回写缺陷。

为什么用命令行而不是直接调接口:登录(浏览器 OAuth)、令牌存系统钥匙串、过期自动刷新,都由 meegle 负责。
FixMate 既不保存也不接触令牌,用户只需要在终端里登录一次(`meegle auth login`)。

三件事:
    fetch_assigned   拉取「分配给我、还没处理完」的缺陷。条件和用户日常的「待处理」视图一致:
                     经办人包含我,状态属于 OPEN、需要更新资源、REOPENED、已修改未提交,不含已终止。
    mark_resolved    流转到 RESOLVED。这个流转要求「Resolve 状态」已填,接受后填「已解决」。
    comment          在缺陷下评论(接受后写 #版本号)。
    comment_mentioning / fetch_thread / creator  信息不足时 @ 创建人、读回对方的回复。
                     **这一块未经真实飞书验证**(@ 的写法、创建人字段、评论时间的时区),
                     相关函数的文档里都有标注,最后集成时要在真实飞书上核对。

**不猜字段**:字段的真实 key、角色的名字、选项的 id 都先用 meta 命令从飞书读出来再用,代码里只写显示名。
这里的数据结构来自对真实空间的只读查询(见设计文档第 14 节),不是推测。

飞书缺陷的编号是纯数字,FixMate 里叫 `BUG-<数字>`(分支名和目录名要求「字母-数字」,见 adapters/git.py)。
"""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from weakref import WeakValueDictionary

from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.domain.models import Defect, DefectComment
from fix_mate.domain.settings import CheckResult
from fix_mate.engine.external import FeishuStatus, MediaImage, SourceMedia, ThreadComment
from fix_mate.services import media

log = logging.getLogger(__name__)

ID_PREFIX = "BUG-"

#: 缺陷和需求在飞书项目里的工作项类型(系统自带的 key)
WORK_ITEM_TYPE = "issue"
STORY_TYPE = "story"

#: 要导入的状态:和用户日常的「待处理」视图一致。用显示名,查询时飞书按名字匹配
ACTIVE_STATUSES = ("OPEN", "需要更新资源", "REOPENED", "已修改未提交")
RESOLVED_STATUS = "RESOLVED"
#: 「分配给我」指的是「经办人」这个角色;报告人同理。角色在查询里是一列,列名是 `__<角色名>`
ASSIGNEE_ROLE = "经办人"
REPORTER_ROLE = "报告人"
#: 经办人这个角色在 `workitem get` 的 role_members 里的 key(列名用显示名,详情里用 key)
ASSIGNEE_ROLE_KEY = "operator"
#: 流转到 RESOLVED 要求已填的「Resolve 状态」,接受后填这个选项
RESOLVE_REASON = "已解决"

#: 缺陷里要用到的字段:用途 -> 飞书里的显示名。真实的 key 从 meta-fields 读
_FIELD_NAMES = {
    "name": "名称",
    "description": "任务描述",
    "type": "缺陷类型",
    "priority": "优先级",
    "requirement": "关联需求",
    "version": "规划版本",
    "created": "提出时间",
    "own_project": "所属项目",
    "resolve_reason": "Resolve状态",
    #: 可选:只用来读附件里的图片和视频(multi-file 字段)。空间里没有这个字段不影响别的
    "attachments": "多个附件",
}
_REQUIRED_FIELDS = ("name", "type", "priority", "requirement")
#: 需求里标明所属项目的字段(显示名)
_STORY_PROJECT_FIELD = "所属项目"
_STORY_VERSION_FIELD = "规划版本"

_PRIORITIES = {"Blocker", "Critical", "Major", "Minor"}
_TYPES = {"Bug", "建议", "测试需求"}
#: 飞书里这个类型叫「历史遗留问题/老功能线上问题」,FixMate 里叫「历史遗留问题」
_LEGACY_TYPE_PREFIX = "历史遗留问题"

#: 一次 meegle 调用最多等多久(秒)。网络慢或飞书卡住时不要一直等
CALL_TIMEOUT = 60.0
#: 查询每页最多返回多少条(飞书的限制)
PAGE_SIZE = 50
#: 评论最多读几页(每页 20 条)。再多的评论对 AI 没有帮助,只会变贵
MAX_COMMENT_PAGES = 3
#: FixMate 自己发的评论的开头(见 comment)。读评论时跳过它们
OWN_COMMENT_MARK = "【FixMate】"
#: 查不到作者姓名时给 AI 看的称呼。userkey 不交给 AI
UNKNOWN_AUTHOR = "某位同事"


class FeishuError(Exception):
    """消息会直接展示给用户,要说清楚原因和怎么处理。"""


#: 执行命令的函数,测试里换成返回固定输出的假实现
Runner = Callable[[list[str], float], Awaitable[CommandResult]]


async def _run_meegle(args: list[str], timeout: float) -> CommandResult:
    return await run(["meegle", *args], timeout=timeout)


@dataclass
class _Meta:
    """从飞书读出来的、这个空间里缺陷和需求的配置。按空间缓存。"""

    project: str
    #: 用途 -> 缺陷字段 key
    fields: dict[str, str]
    #: 角色显示名 -> role_id(报告人列的名字要用它拼)
    roles: dict[str, str]
    #: 「Resolve 状态」里「已解决」的选项 id。没有这个字段或这个选项时为空
    resolve_option: str | None
    #: 需求里「所属项目」字段的 key。需求没有这个字段时为空
    story_project_field: str | None
    #: 需求里「规划版本」字段的 key。缺陷页上显示的「关联需求的规划版本」就是它;没有这个字段时为空
    story_version_field: str | None = None


class FeishuProject:
    def __init__(
        self,
        *,
        space: Callable[[], str],
        projects: Callable[[], list[str]] = list,
        runner: Runner = _run_meegle,
        page_pause: float = 0.0,
        media_dir: Path | None = None,
    ):
        #: 飞书里的图片下载到这里(`<目录>/<缺陷编号>/…`)。没有就不下载图片(只记名字和张数)
        self._media_dir = media_dir
        self._media_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
        self._media_downloads = asyncio.Semaphore(3)
        #: 空间名或 key,每次读取最新的设置
        self._space = space
        #: 已配置的项目名(Jenkins 项目的标识)。需求名称里出现其中之一,就认为缺陷属于它
        self._projects = projects
        self._run = runner
        self._page_pause = page_pause
        self._project: tuple[str, str] | None = None  # (设置里写的空间名, 查到的 project_key)
        self._simple_name: str | None = None  # 空间的简称(网址里用的),和 _project 一起更新
        self._host: str | None = None  # 已登录的飞书项目域名,如 project.feishu.cn
        self._meta: dict[str, _Meta] = {}
        self._me: str | None = None
        #: 缺陷 -> (创建人 userkey, 姓名)。创建人不会变,查到一次就不再查
        self._creators: dict[str, tuple[str, str | None]] = {}
        self._created: dict[str, datetime] = {}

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
        if not result.ok:
            raise FeishuError(_explain_failure(result))
        text = result.out.strip()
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
            hint = "令牌已失效" if "rejected" in (status.get("reason") or "") else "还没有登录"
            return CheckResult(
                status="failed", detail=f"meegle {hint}。请在终端运行:meegle auth login --host project.feishu.cn"
            )
        self._host = str(status.get("host") or "") or None
        try:
            await self._resolve_space()
        except FeishuError as e:
            return CheckResult(status="failed", detail=str(e))
        return CheckResult(status="ok", detail=f"已登录,空间「{self._space()}」可访问")

    def web_base(self) -> str | None:
        """飞书项目空间的网址前缀,如 `https://project.feishu.cn/tp000`。还没查到域名或空间简称时是 None。

        域名取自已登录的 meegle,空间简称取自空间查询,所以链接始终和用户实际登录的飞书、设置里的空间一致。
        空间设置改了,缓存的简称就失效(见 _resolve_space 按空间名缓存),这里同样返回 None 直到重新检查。
        """
        if not (self._host and self._simple_name and self._project and self._project[0] == self._space().strip()):
            return None
        return f"https://{self._host}/{quote(self._simple_name, safe='')}"

    async def _resolve_space(self) -> str:
        """空间名 -> project_key。找不到、或者名称不唯一都要明确报错,不能猜。"""
        space = self._space().strip()
        if not space:
            raise FeishuError("还没有设置飞书空间。请在设置里填写空间名称。")
        if self._project and self._project[0] == space:
            return self._project[1]
        data = await self._call(["project", "search", "--project-key", space, "--page-num", "1"])
        found = _items(data)
        exact = [p for p in found if space in (p.get("name"), p.get("project_key"), p.get("simple_name"))]
        found = exact or found
        if not found:
            raise FeishuError(f"找不到飞书空间「{space}」。请确认名称,以及你的账号有这个空间的权限。")
        if len(found) > 1:
            names = "、".join(str(p.get("name") or p.get("project_key")) for p in found[:5])
            raise FeishuError(f"飞书空间「{space}」匹配到多个:{names}。请改用更准确的名称或空间 key。")
        key = found[0].get("project_key")
        if not key:
            raise FeishuError("飞书没有返回空间 key。请确认 meegle 是最新版本。")
        self._project = (space, str(key))
        self._simple_name = str(found[0].get("simple_name") or "") or None
        return self._project[1]

    async def _current_user(self) -> str:
        if self._me is None:
            key = (await self._call(["user", "me"])).get("user_key")
            if not key:
                raise FeishuError("无法确定当前登录的飞书用户。请重新登录:meegle auth login")
            self._me = str(key)
        return self._me

    # ------------------------------------------------------------ 配置(字段、角色、选项)

    async def _meta_for(self, project: str) -> _Meta:
        """读出这个空间里缺陷和需求的配置。查不到必需的字段就明确报错,不用猜的 key。"""
        if project in self._meta:
            return self._meta[project]
        by_name = {f["field_name"]: f for f in await self._all_fields(project, WORK_ITEM_TYPE) if f.get("field_name")}
        fields = {use: by_name[label]["field_key"] for use, label in _FIELD_NAMES.items() if label in by_name}
        missing = [_FIELD_NAMES[use] for use in _REQUIRED_FIELDS if use not in fields]
        if missing:
            raise FeishuError(f"在飞书缺陷里找不到这些字段:{'、'.join(missing)}。请确认空间和缺陷类型是否正确。")

        roles_data = await self._call(
            ["workitem", "meta-roles", "--page-num", "1", "--project-key", project, "--work-item-type", WORK_ITEM_TYPE]
        )
        roles = {str(r["role_name"]): str(r["role_id"]) for r in _items(roles_data) if r.get("role_name")}
        if ASSIGNEE_ROLE not in roles:
            raise FeishuError(f"在飞书缺陷里找不到角色「{ASSIGNEE_ROLE}」。请确认空间和缺陷类型是否正确。")

        options = (by_name.get(_FIELD_NAMES["resolve_reason"]) or {}).get("option") or []
        resolve_option = next((o["option_id"] for o in options if o.get("option_name") == RESOLVE_REASON), None)

        story_fields = await self._all_fields(project, STORY_TYPE, query=_STORY_PROJECT_FIELD)
        story_project = next(
            (f["field_key"] for f in story_fields if f.get("field_name") == _STORY_PROJECT_FIELD), None
        )

        version_fields = await self._all_fields(project, STORY_TYPE, query=_STORY_VERSION_FIELD)
        story_version = next(
            (f["field_key"] for f in version_fields if f.get("field_name") == _STORY_VERSION_FIELD), None
        )

        meta = _Meta(project, fields, roles, resolve_option, story_project, story_version)
        self._meta[project] = meta
        return meta

    async def _all_fields(self, project: str, work_item_type: str, *, query: str | None = None) -> list[dict]:
        """一个工作项类型的字段配置,分页取全。"""
        found: list[dict] = []
        page = 1
        while True:
            args = ["workitem", "meta-fields", "--page-num", str(page), "--project-key", project]
            args += ["--work-item-type", work_item_type]
            if query:
                args += ["--field-query", query]
            data = await self._call(args)
            found.extend(_items(data))
            if not (isinstance(data, dict) and (data.get("pagination") or {}).get("has_more")):
                return found
            page += 1

    # ------------------------------------------------------------ 拉取缺陷

    async def fetch_assigned(self) -> list[Defect]:
        project = await self._resolve_space()
        meta = await self._meta_for(project)
        rows = await self._query_all(project, _build_query(project, meta, await self._current_user()))
        return await self._to_defects(project, meta, rows)

    async def fetch_one(self, defect_id: str) -> Defect | None:
        """重新读取这一条缺陷的最新内容。飞书里它已经不在「待处理」里(被改派、关闭、终止等)时返回 None。"""
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        meta = await self._meta_for(project)
        query = _build_query(project, meta, await self._current_user(), work_item)
        found = await self._to_defects(project, meta, await self._query_all(project, query))
        return found[0] if found else None

    async def fetch_status(self, defect_id: str) -> FeishuStatus:
        """这一条缺陷此刻的状态和经办人(`workitem get` 的默认字段,不带 --fields)。

        用来确认「待处理列表里没有它」是真的:状态在待处理的几种之内、并且经办人里有我,才算 active。
        角色在 `work_item_attribute.role_members[]`(经办人的 key 是 operator),状态在
        `work_item_attribute.work_item_status`。**未经真实飞书整体验证**:返回的结构来自一次真实调用。
        """
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        return await self._fetch_status(project, work_item, await self._current_user())

    async def fetch_archive_status(self, defect_id: str) -> FeishuStatus:
        # 清理比普通同步严格,不能沿用换登录账号前缓存的用户 ID。
        work_item = _feishu_id(defect_id)
        _, project, account = await self.description_image_scope()
        return await self._fetch_status(project, work_item, account)

    async def _fetch_status(self, project: str, work_item: str, me: str) -> FeishuStatus:
        detail = await self._call(["workitem", "get", "--work-item-id", work_item, "--project-key", project])
        attribute = detail.get("work_item_attribute") if isinstance(detail, dict) else None
        if not isinstance(attribute, dict):
            raise FeishuError("飞书没有返回这个缺陷的详情,无法确认它的状态。")
        status = attribute.get("work_item_status") or {}
        names = {str(v) for v in (status.get("name"), status.get("key")) if v}
        label = str(status.get("name") or status.get("key") or "")
        members: list[dict[str, Any]] = []
        for role in attribute.get("role_members") or []:
            if isinstance(role, dict) and role.get("key") == ASSIGNEE_ROLE_KEY:
                members = [m for m in role.get("members") or [] if isinstance(m, dict)]
        mine = any(str(m.get("key")) == me for m in members)
        active = mine and bool(names & set(ACTIVE_STATUSES))
        assignees = tuple(str(m.get("name") or m.get("key")) for m in members if m.get("name") or m.get("key"))
        return FeishuStatus(
            active=active, status=label, assignees=assignees, mine=mine, key=str(status.get("key") or "")
        )

    async def _to_defects(self, project: str, meta: _Meta, rows: list[dict[str, Any]]) -> list[Defect]:
        known = self._projects()
        stories: dict[str, tuple[str | None, str]] = {}  # 同一个需求下常有好几个缺陷,只查一次
        defects, skipped = [], []
        for row in rows:
            try:
                story = row.get(meta.fields["requirement"]) or {}
                story_project, story_version = await self._story_info(project, meta, story.get("key"), stories)
                defects.append(_to_defect(row, meta, known, story_project, story_version))
            except ValueError as e:
                skipped.append(str(e))
        if skipped:
            log.warning("有 %d 条飞书缺陷无法导入:%s", len(skipped), "; ".join(skipped[:5]))
        await self._fill_creators(project, defects)
        return defects

    async def _fill_creators(self, project: str, defects: list[Defect]) -> None:
        """补上每个缺陷的创建人(userkey 和姓名)。创建人取自 `workitem get` 返回的
        `work_item_attribute.create_by`(真实返回是 `{"key": userkey, "name": 姓名}`,姓名也在里面)。
        查询结果里没有这一列,所以每个缺陷要多查一次;创建人不会变,查到的缓存起来。

        创建人只用来「@ 他」,拿不到不是错误:缺陷照常导入(创建人留空),信息不足时会转给用户处理。
        """
        for defect in defects:
            if defect.id not in self._creators:
                try:
                    found = await self._creator(project, _feishu_id(defect.id))
                except FeishuError as e:
                    log.warning("读取 %s 的创建人失败:%s", defect.id, e)
                    continue
                if found:
                    self._creators[defect.id] = found[:2]
                    if found[2]:
                        self._created[defect.id] = found[2]
        missing = {c[0] for c in self._creators.values() if c[1] is None}
        names = await self._user_names(missing) if missing else {}
        for defect_id, (key, name) in list(self._creators.items()):
            if name is None and key in names:
                self._creators[defect_id] = (key, names[key])
        for defect in defects:
            if found := self._creators.get(defect.id):
                defect.creator_key, defect.creator_name = found[0], found[1]
            if created := self._created.get(defect.id):
                defect.created_at = created  # 「提出时间」只到天,显示成「10 小时前」不准;用精确的创建时间

    async def _creator(self, project: str, work_item: str) -> tuple[str, str | None, datetime | None] | None:
        """创建人的 (userkey, 姓名, 精确的创建时间)。真实飞书的 `create_by` 是 `{"key": ..., "name": ...}`;
        也兼容直接是 userkey 字符串的情况(姓名之后用 user search 补)。"""
        args = ["workitem", "get", "--work-item-id", work_item, "--project-key", project]
        detail = await self._call([*args, "--fields", '["create_by"]'])
        attribute = detail.get("work_item_attribute") if isinstance(detail, dict) else None
        raw = attribute.get("create_by") if isinstance(attribute, dict) else None
        created = _created_time(attribute.get("create_time") if isinstance(attribute, dict) else None)
        if isinstance(raw, dict):
            key, name = raw.get("key"), raw.get("name")
            return (str(key), str(name) if name else None, created) if key else None
        return (str(raw), None, created) if raw else None

    async def _query_all(self, project: str, mql: str) -> list[dict[str, Any]]:
        """执行查询并分页取全。首查带总数和 session_id,翻页只传 session_id 和页码(官方用法)。"""
        first = await self._call(["workitem", "query", "--project-key", project, "--mql", mql])
        rows = _query_rows(first)
        session, total, group = _paging(first)
        pages = -(-total // PAGE_SIZE) if total else 1
        for page in range(2, pages + 1):
            if not session:
                break
            await asyncio.sleep(self._page_pause)
            paging = json.dumps([{"group_id": group, "page_num": page}])
            args = ["workitem", "query", "--project-key", project, "--session-id", session]
            rows += _query_rows(await self._call([*args, "--group-pagination-list", paging]))
        return rows

    async def _story_info(
        self, project: str, meta: _Meta, story_id: Any, cache: dict[str, tuple[str | None, str]]
    ) -> tuple[str | None, str]:
        """需求的「所属项目」和「规划版本」,一次查完。

        所属项目:需求没有这个字段、没填,或者填了多个(无法确定)都是 None。
        规划版本:就是缺陷页上显示的「关联需求的规划版本」。缺陷自己的「规划版本」常常是空的(有关联需求时),
        这周的版本(如 12.14-12.18 发版计划)只在需求上,所以要从需求里取。需求没有或没填就是空字符串。
        """
        wanted = [k for k in (meta.story_project_field, meta.story_version_field) if k]
        if not story_id or not wanted:
            return None, ""
        story_id = str(story_id)
        if story_id not in cache:
            args = ["workitem", "get", "--work-item-id", story_id, "--project-key", project]
            detail = await self._call([*args, "--fields", json.dumps(wanted)])
            values = {f.get("key"): f.get("value") for f in detail.get("work_item_fields", []) if isinstance(f, dict)}
            raw_project = values.get(meta.story_project_field) if meta.story_project_field else None
            story_project = (
                None if isinstance(raw_project, list) and len(raw_project) > 1 else (_label(raw_project) or None)
            )
            version = _label(values.get(meta.story_version_field)) if meta.story_version_field else ""
            cache[story_id] = (story_project, version)
        return cache[story_id]

    # ------------------------------------------------------------ 评论(给 AI 参考)

    async def fetch_comments(self, defect_id: str) -> list[DefectComment]:
        """缺陷下的评论,按时间从早到晚。AI 处理缺陷时调用,每次都是实时读取,不存起来。

        QA 常常只写标题,补充的重现步骤、同事定位到的原因、「暂时不改」这类结论都在评论里。
        跳过 FixMate 自己发的评论(流程产物)和空评论;作者换成姓名,不把 userkey 交给 AI。
        不是从飞书导入的缺陷没有评论,返回空。读取失败时抛出说明原因的 FeishuError,由调用方决定怎么处理。
        """
        if not defect_id.startswith(ID_PREFIX) or not defect_id[len(ID_PREFIX) :].isdigit():
            return []
        wanted = _useful_comments_by_time(await self._raw_comments(defect_id))
        names = await self._user_names({str(c.get("creator")) for c in wanted if c.get("creator")})
        texts, _ = _render_comment_images(wanted)  # 截图的链接换成「[截图:评论图 N]」,图片本身由 fetch_media 交给 AI
        return [
            DefectComment(
                author=names.get(str(c.get("creator")), UNKNOWN_AUTHOR),
                created_at=str(c.get("created_at") or ""),
                content=text,
            )
            for c, text in zip(wanted, texts, strict=True)
        ]

    async def _raw_comments(self, defect_id: str) -> list[dict[str, Any]]:
        """评论区的原始评论(最多 MAX_COMMENT_PAGES 页)。"""
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        raw: list[dict[str, Any]] = []
        for page in range(1, MAX_COMMENT_PAGES + 1):
            args = ["comment", "list", "--project-key", project, "--work-item-id", work_item, "--page-num", str(page)]
            data = await self._call(args)
            raw += [c for c in (data.get("comments") or []) if isinstance(c, dict)] if isinstance(data, dict) else []
            pages = ((data.get("pagination") or {}).get("total_pages") or 0) if isinstance(data, dict) else 0
            if page >= pages:
                break
        return raw

    async def fetch_thread(self, defect_id: str) -> list[ThreadComment]:
        """评论区的全部评论(含 FixMate 自己的),带评论 id、作者 userkey 和姓名、时间,按时间从早到晚。

        用来发现对方有没有回复。评论时间飞书只给到秒、没有时区(如 2026-08-03 15:28:05),
        这里按本机时区理解 —— **未经真实飞书验证**。
        """
        raw = [c for c in await self._raw_comments(defect_id) if str(c.get("content") or "").strip()]
        names = await self._user_names({str(c.get("creator")) for c in raw if c.get("creator")})
        found = [
            ThreadComment(
                id=str(c.get("comment_id") or ""),
                author_key=str(c.get("creator") or ""),
                author_name=names.get(str(c.get("creator")), UNKNOWN_AUTHOR),
                created_at=_comment_time(c.get("created_at")),
                content=str(c.get("content") or "").strip(),
                is_own=str(c.get("content") or "").strip().startswith(OWN_COMMENT_MARK),
            )
            for c in raw
        ]
        return sorted(found, key=lambda c: (c.created_at or datetime.min.replace(tzinfo=UTC), c.id))

    async def _user_infos(self, user_keys: set[str]) -> dict[str, dict[str, Any]]:
        """userkey -> `user search` 返回的那条用户记录(姓名、邮箱、lark_user_id 等)。查不到或失败时少几条而已。"""
        infos: dict[str, dict[str, Any]] = {}
        keys = sorted(user_keys)
        for start in range(0, len(keys), 20):  # 飞书一次最多查 20 个
            try:
                # 多个 key 要用逗号连成一个参数:分开写成多个参数时,真实的 meegle 只查第一个(用真实环境验证过)
                data = await self._call(["user", "search", "--user-keys", ",".join(keys[start : start + 20])])
            except FeishuError:
                continue
            for u in data if isinstance(data, list) else _items(data):
                if isinstance(u, dict) and u.get("user_key"):
                    infos[str(u["user_key"])] = u
        return infos

    async def _user_names(self, user_keys: set[str]) -> dict[str, str]:
        """userkey -> 姓名。查不到或失败时少几个名字而已,评论比作者名重要,不能因此丢掉评论。"""
        return {
            key: str(u.get("name_cn") or u.get("name_en"))
            for key, u in (await self._user_infos(user_keys)).items()
            if u.get("name_cn") or u.get("name_en")
        }

    # ------------------------------------------------------------ 图片和视频(给 AI 参考)

    async def fetch_media(self, defect_id: str) -> SourceMedia:
        """缺陷里的图片和视频。来源三处:

        - 描述:查询返回的描述是纯文本、图片没了,要用 `workitem get --fields '["description"]'` 取 markdown,
          从里面找 `![](https://project.feishu.cn/…)`;
        - 「多个附件」字段:查询的值是 `key_label_value_list: [{key: 下载链接, label: 文件名}]`,
          按文件名的扩展名分图片、视频、其它,不用先下载;
        - **评论里的截图**:评论内容是 markdown,`![](链接)`(和描述一样,真实飞书验证过能下载),标签「评论图 N」,
          编号和读评论时正文里的「[截图:评论图 N]」对得上(见 `_render_comment_images`)。

        图片下载到本机缓存(见 services/media.py 的规则),视频和其它只记名字。单张图片失败只计数,不抛出;
        整体读不到(没登录、网络)才抛出。评论里的 `file_url` 附件(不透明、没有文件名)和「缺陷附件」复合字段暂不读。
        **未经真实飞书整体验证**:描述 markdown、附件字段的结构和下载命令各自验证过,合起来的流程没有。
        """
        if not defect_id.startswith(ID_PREFIX) or not defect_id[len(ID_PREFIX) :].isdigit():
            return SourceMedia()
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        meta = await self._meta_for(project)

        candidates: list[tuple[str, str, str]] = []  # (标签, 下载链接, 种类),描述里的在前;种类见 _render_comment_images
        for n, url in enumerate(media.description_image_urls(await self._description(project, work_item, meta)), 1):
            candidates.append((f"描述图 {n}", url, "image"))
        videos: list[str] = []
        others: list[str] = []
        for url, name in await self._attachments(project, work_item, meta):
            match media.classify(name):
                case "image":
                    if all(url != u for _, u, _ in candidates):
                        candidates.append((name, url, "image"))
                case "video":
                    videos.append(name)
                case _:
                    others.append(name)

        # 评论里的截图,排在描述图后面;评论读不到不影响描述和附件里的图片(评论本身由 fetch_comments 读,失败时它会提示)
        incomplete = False
        try:
            _, comment_images = _render_comment_images(_useful_comments_by_time(await self._raw_comments(defect_id)))
        except Exception as e:
            log.warning("读取 %s 评论里的截图失败:%s", defect_id, e)
            comment_images = []
            incomplete = True
        for label, url, kind in comment_images:
            if all(url != u for _, u, _ in candidates):
                candidates.append((label, url, kind))

        wanted, skipped = candidates[: media.MAX_IMAGES], max(len(candidates) - media.MAX_IMAGES, 0)
        images: list[MediaImage] = []
        failed = 0
        for label, url, kind in wanted:
            if kind == "attachment":  # 不知道是什么:下载后按文件头和文件名分
                found = await self._download_attachment(project, work_item, defect_id, url)
                if found is None:
                    failed += 1
                elif isinstance(found, Path):
                    images.append(MediaImage(label, found))
                else:
                    (videos if found[0] == "video" else others).append(f"{label}({found[1]})")
                continue
            path = await self._download_image(project, work_item, defect_id, url)
            if path is None:
                failed += 1
            else:
                images.append(MediaImage(label, path))
        return SourceMedia(tuple(images), tuple(videos), tuple(others), failed, skipped, incomplete=incomplete)

    async def description_image_scope(self) -> tuple[str, str, str]:
        """预览绑定当前空间和真实登录身份,不使用轮询缓存的用户。"""
        space = self._space().strip()
        project = await self._resolve_space()
        account = await self._call(["user", "me"], timeout=15)
        key = account.get("user_key") if isinstance(account, dict) else None
        if not isinstance(key, str) or not key or self._space().strip() != space:
            raise FeishuError("无法确认当前飞书登录身份或空间。")
        return space, project, key

    async def description_for_preview(self, scope: tuple[str, str, str], defect_id: str) -> str:
        _, project, _ = scope
        work_item = _feishu_id(defect_id)
        # 描述字段查询同时确认当前账号能访问工单;不读评论、不跑模型。
        return await self._description(project, work_item, await self._meta_for(project))

    async def read_description_image(self, scope: tuple[str, str, str], defect_id: str, url: str) -> Path | None:
        if not media.description_download_url(url):
            return None
        path = await self._download_image(scope[1], _feishu_id(defect_id), defect_id, url)
        return path if self._space().strip() == scope[0] else None

    async def _description(self, project: str, work_item: str, meta: _Meta) -> str:
        """描述的 markdown 原文。取不到(字段没有、空)就是空字符串。"""
        key = meta.fields.get("description", "description")
        args = ["workitem", "get", "--work-item-id", work_item, "--project-key", project]
        detail = await self._call([*args, "--fields", json.dumps([key])])
        fields = detail.get("work_item_fields") if isinstance(detail, dict) else None
        for f in fields if isinstance(fields, list) else []:
            if isinstance(f, dict) and f.get("key") == key and isinstance(f.get("value"), str):
                return f["value"]
        return ""

    async def _attachments(self, project: str, work_item: str, meta: _Meta) -> list[tuple[str, str]]:
        """「多个附件」字段里的 (下载链接, 文件名)。空间里没有这个字段就是没有附件。"""
        key = meta.fields.get("attachments")
        if not key:
            return []
        table = f"`{project}`.`{WORK_ITEM_TYPE}`"
        mql = f"SELECT `work_item_id`, `{key}` FROM {table} WHERE `work_item_id` = {int(work_item)}"
        rows = await self._query_all(project, mql)
        value = rows[0].get(key) if rows else None
        if isinstance(value, dict):  # 兼容没有被展平的原始形态 {"key_label_value_list": [...]}
            value = value.get("key_label_value_list")
        found = []
        for item in value if isinstance(value, list) else []:
            if isinstance(item, dict) and item.get("key") and item.get("label"):
                found.append((str(item["key"]), str(item["label"])))
        return found

    def _media_folder(self, defect_id: str) -> Path | None:
        if self._media_dir is None or not re.fullmatch(r"BUG-[0-9]+", defect_id):
            return None
        folder = self._media_dir / defect_id
        if self._media_dir.is_symlink() or folder.is_symlink():
            return None
        return folder

    async def _download_image(self, project: str, work_item: str, defect_id: str, url: str) -> Path | None:
        """下载一张图片到缓存,返回路径;失败(下载出错、不是合格图片、太大)返回 None,不抛出。"""
        if not media.allowed_url(url) or (folder := self._media_folder(defect_id)) is None:
            return None
        key = media.url_key(url)
        lock = self._media_locks.setdefault((defect_id, key), asyncio.Lock())
        async with lock:
            return await self._cache_image(project, work_item, folder, key, url)

    async def _cache_image(self, project: str, work_item: str, folder: Path, key: str, url: str) -> Path | None:
        tmp = media.temp_path(folder, key)
        try:
            if (hit := media.cached_image(folder, key)) is not None:
                return hit
            folder.mkdir(parents=True, exist_ok=True)
            tmp.unlink(missing_ok=True)
            args = ["attachment", "+download", url, "--project-key", project, "--work-item-id", work_item]
            async with self._media_downloads:
                await self._call([*args, "--output", str(tmp)], timeout=media.DOWNLOAD_TIMEOUT)
            if (path := media.finish_download(folder, key)) is None:
                log.warning("%s 的一张飞书图片不是合格的图片(类型不对或超过大小上限),已丢弃", folder.name)
            return path
        except (FeishuError, OSError):
            log.warning("下载 %s 的飞书图片失败", folder.name)
            return None
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    async def _download_attachment(
        self, project: str, work_item: str, defect_id: str, url: str
    ) -> Path | tuple[str, str] | None:
        """下载评论里以附件形式发的文件(不知道是图片还是视频)。

        返回:图片 → 缓存路径;视频或其它 → (video 或 other, 文件名),文件不留(太大,AI 也看不了),
        但记一个小标记文件,下次不用再下载一遍;失败(下载出错、命令不可用)→ None。
        """
        if not media.allowed_url(url) or (folder := self._media_folder(defect_id)) is None:
            return None
        key = media.url_key(url)
        lock = self._media_locks.setdefault((defect_id, key), asyncio.Lock())
        async with lock:
            return await self._cache_attachment(project, work_item, folder, key, url)

    async def _cache_attachment(
        self, project: str, work_item: str, folder: Path, key: str, url: str
    ) -> Path | tuple[str, str] | None:
        tmp = media.temp_path(folder, key)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if (hit := media.cached_image(folder, key)) is not None:
                return hit
            if (known := media.read_marker(folder, key)) is not None:
                return known
            tmp.unlink(missing_ok=True)
            args = ["attachment", "+download", url, "--project-key", project, "--work-item-id", work_item]
            async with self._media_downloads:
                result = await self._call([*args, "--output", str(tmp)], timeout=media.DOWNLOAD_TIMEOUT)
            name = str(result.get("name") or "") if isinstance(result, dict) else ""
            if (path := media.finish_download(folder, key)) is not None:
                return path
            kind = media.classify(name)
            if kind == "image":  # 名字说是图片,但文件头不对或太大:当失败算,不当成视频
                log.warning("%s 的一个评论附件不是合格的图片(类型不对或超过大小上限),已丢弃", folder.name)
                return None
            media.write_marker(folder, key, kind, name or "未知文件")
            return (kind, name or "未知文件")
        except (FeishuError, OSError):
            log.warning("下载 %s 的评论附件失败", folder.name)
            return None
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    # ------------------------------------------------------------ 回写

    async def check_writable(self, defect_id: str) -> None:
        """接受之前的只读预检:已登录、找得到这个缺陷、从它当前状态能流转到已解决。

        接受包含 push,不能 push 完才发现回写不了,所以这里把 mark_resolved 会遇到的问题提前查一遍。
        """
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        meta = await self._meta_for(project)
        current = await self._work_item_status(project, work_item)
        if current == RESOLVED_STATUS:
            return  # 已经是已解决,回写这一步会直接跳过
        _resolve_option(meta)
        if await self._resolve_transition(project, work_item) is None:
            raise FeishuError(_cannot_resolve(current))

    async def mark_resolved(self, defect_id: str) -> None:
        work_item = _feishu_id(defect_id)  # 先校验:不是飞书导入的缺陷,不发起任何调用
        project = await self._resolve_space()
        meta = await self._meta_for(project)

        current = await self._work_item_status(project, work_item)
        if current == RESOLVED_STATUS:
            return  # 已经是已解决:接受流程这一步可以安全重做
        transition = await self._resolve_transition(project, work_item)
        if transition is None:
            raise FeishuError(_cannot_resolve(current))

        # 流转到 RESOLVED 要求「Resolve 状态」已填。命令行的流转命令不带表单,所以先写这个字段,再流转
        reason_key = meta.fields.get("resolve_reason")
        if reason_key:
            fields = [{"field_key": reason_key, "field_value": _resolve_option(meta)}]
            args = ["workitem", "update", "--work-item-id", work_item, "--project-key", project]
            await self._call([*args, "--fields", json.dumps(fields)])
        args = ["workflow", "transition-state", "--project-key", project, "--work-item-id", work_item]
        await self._call([*args, "--transition-id", str(transition)])
        log.info("已把飞书缺陷 %s 流转到 %s", defect_id, RESOLVED_STATUS)

    async def _work_item_status(self, project: str, work_item: str) -> str | None:
        args = ["workitem", "get", "--work-item-id", work_item, "--project-key", project]
        detail = await self._call([*args, "--fields", '["work_item_status"]'])
        return _status_name(detail)

    async def _resolve_transition(self, project: str, work_item: str) -> Any:
        """从当前状态流转到已解决的 transition id;不能流转就是 None。"""
        me = await self._current_user()
        args = ["workflow", "list-state-transitions", "--project-key", project, "--work-item-id", work_item]
        transitions = await self._call([*args, "--work-item-type", WORK_ITEM_TYPE, "--user-key", me])
        return _find_transition(transitions, RESOLVED_STATUS)

    async def comment(self, defect_id: str, text: str) -> None:
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        content = f"{OWN_COMMENT_MARK}\n\n{text}"
        await self._call(
            ["comment", "add", "--project-key", project, "--work-item-id", work_item, "--content", content]
        )
        log.info("已在飞书 %s 评论:%s", defect_id, text[:80])

    async def current_user_key(self) -> str:
        return await self._current_user()

    async def comment_mentioning(self, defect_id: str, text: str, user_key: str) -> str:
        """发一条 @ 了 user_key 的评论,返回评论 id(命令行没给就是空字符串)。**未经真实飞书验证**。

        内容是 `【FixMate】\\n@名字<!-- mention:{...} --> 正文`(见 `_mention_comment`),用 `user search` 查出
        @ 需要的 lark_user_id、中英文名和邮箱。查不到这个人就报错,不发一条 @ 不到人的评论。
        """
        work_item = _feishu_id(defect_id)
        project = await self._resolve_space()
        user = (await self._user_infos({user_key})).get(user_key)
        if user is None:
            raise FeishuError("在飞书里查不到要 @ 的人(创建人),没有发出评论。")
        content = _mention_comment(user, text)
        args = ["comment", "add", "--project-key", project, "--work-item-id", work_item, "--content", content]
        result = await self._call(args)
        found = (result.get("comment_id") or result.get("id")) if isinstance(result, dict) else None
        log.info("已在飞书 %s 发出 @ %s 的评论", defect_id, user.get("name_cn") or user_key)
        return str(found) if found else ""


# ---------------------------------------------------------------- 编号


#: 评论里的截图:内容是 markdown,`![](链接)<!-- 编号 -->`,和描述里的一样(真实飞书验证过,能用 attachment +download 下载)
_COMMENT_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(https?://[^)\s]+)\s*\)(?:[ \t]*<!--.*?-->)?", re.S)


def _useful_comments_by_time(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """交给 AI 看的评论,按时间从早到晚(时间格式是 YYYY-MM-DD HH:MM:SS,按文字排就是按时间排)。"""
    return sorted((c for c in raw if _is_useful_comment(c)), key=lambda c: str(c.get("created_at") or ""))


def _render_comment_images(comments: list[dict[str, Any]]) -> tuple[list[str], list[tuple[str, str, str]]]:
    """每条评论的正文,以及按出现顺序编号的要下载的 (标签, 下载链接, 种类)。

    - 内嵌的截图(markdown `![](链接)`):换成「[截图:评论图 N]」,种类 image,一定是图片;
    - 以附件形式发的(`file_url`,常常是 content 为空的单独一条):正文里写「[附件:评论附件 N]」,种类 attachment,
      没有文件名、不知道是图片还是视频,要下载后才知道。

    评论读取和下载两处都用它,编号才对得上:传入的评论必须是同一批、同样的顺序。不是飞书域名的链接不下载,正文里写明。
    """
    labels: dict[str, str] = {}
    items: list[tuple[str, str, str]] = []

    def label_for(url: str, prefix: str, kind: str) -> str:
        if url not in labels:
            labels[url] = f"{prefix} {sum(1 for _, _, k in items if k == kind) + 1}"
            items.append((labels[url], url, kind))
        return labels[url]

    def replace(match: re.Match[str]) -> str:
        url = match.group(1)
        if not media.allowed_url(url):
            return "[图片:不是飞书里的链接,未读取]"
        return f"[截图:{label_for(url, '评论图', 'image')}]"

    texts = []
    for c in comments:
        text = _COMMENT_IMAGE.sub(replace, str(c.get("content") or "")).strip()
        if file_url := str(c.get("file_url") or ""):
            note = (
                f"[附件:{label_for(file_url, '评论附件', 'attachment')}]"
                if media.allowed_url(file_url)
                else "[附件:不是飞书里的链接,未读取]"
            )
            text = f"{text}\n{note}" if text else note
        texts.append(text)
    return texts, items


def _is_useful_comment(comment: dict[str, Any]) -> bool:
    """交给 AI 看的评论:有内容或有附件(带附件发的评论,飞书会拆成两条:一条文字、一条 content 为空只有 file_url),
    且不是 FixMate 自己发的。"""
    content = str(comment.get("content") or "").strip()
    return bool(content or comment.get("file_url")) and not content.startswith(OWN_COMMENT_MARK)


def _comment_time(value: Any) -> datetime | None:
    """评论时间(如 2026-08-03 15:28:05,没有时区)。按本机时区理解(未经真实飞书验证);解析不了就是 None。"""
    try:
        return datetime.fromisoformat(str(value)).astimezone()
    except (TypeError, ValueError):
        return None


def _markup_safe(text: str) -> str:
    """去掉会打乱评论格式的 HTML 注释标记。@ 的元数据就写在注释里,数据里混进 `-->` 就能提前结束它、伪造别的内容。"""
    return str(text).replace("<!--", "").replace("-->", "")


def _mention_comment(user: dict[str, Any], text: str) -> str:
    """带 @ 的评论内容。格式取自 meegle 技能文档里的富文本 markdown 语法(id 要带 `lark_user_id_` 前缀,见下):
    `@名字<!-- mention:{"id":"lark_user_id_<数字>","cn_name":..,"en_name":..,"email":..,"blockType":..} -->`,
    名字和注释之间不能有空格。没有 lark_user_id 就退化成普通的 `@名字`(文档说纯 @ 名字也可接受)。
    """
    cn = _markup_safe(str(user.get("name_cn") or user.get("name_en") or "")).strip()
    en = _markup_safe(str(user.get("name_en") or cn)).strip()
    body = _markup_safe(text).strip()
    lark_id = user.get("lark_user_id")
    if not lark_id:
        return f"{OWN_COMMENT_MARK}\n@{cn} {body}"
    # `user search` 返回的 lark_user_id 是纯数字,而文档示例里 @ 用的 id 带 `lark_user_id_` 前缀;
    # 真实环境里直接用纯数字会被飞书拒绝(ErrCrossTenant: userKey cross tenant)
    raw_id = str(lark_id)
    mention_id = raw_id if raw_id.startswith("lark_user_id_") else f"lark_user_id_{raw_id}"
    meta = {
        "id": _markup_safe(mention_id),
        "cn_name": cn,
        "en_name": en,
        "email": _markup_safe(str(user.get("email") or "")),
        "blockType": "AT_USER_BLOCK",
    }
    packed = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    return f"{OWN_COMMENT_MARK}\n@{cn}<!-- mention:{packed} --> {body}"


def _feishu_id(defect_id: str) -> str:
    if not defect_id.startswith(ID_PREFIX) or not defect_id[len(ID_PREFIX) :].isdigit():
        raise FeishuError(f"缺陷编号 {defect_id} 不是从飞书导入的,无法回写飞书。")
    return defect_id[len(ID_PREFIX) :]


# ---------------------------------------------------------------- 查询


def _role_column(role: str) -> str:
    return f"__{role}"


def _build_query(project: str, meta: _Meta, me: str, work_item_id: str | None = None) -> str:
    """和「待处理」视图一致:经办人包含我,状态在四个选项里。已终止的默认就不会返回。

    人员值用 <id:userkey>,状态用显示名。work_item_id 有值时只查这一条(重新处理时刷新用,条件不变)。
    """
    wanted = ("name", "description", "type", "priority", "requirement", "version", "created", "own_project")
    columns = ["work_item_id", *(meta.fields[u] for u in wanted if u in meta.fields)]
    if REPORTER_ROLE in meta.roles:
        columns.append(_role_column(REPORTER_ROLE))
    statuses = ", ".join(f"'{s}'" for s in ACTIVE_STATUSES)
    select = ", ".join(f"`{c}`" for c in columns)
    only = f" AND `work_item_id` = {int(work_item_id)}" if work_item_id else ""
    return (
        f"SELECT {select} FROM `{project}`.`{WORK_ITEM_TYPE}` "
        f"WHERE array_contains(`{_role_column(ASSIGNEE_ROLE)}`, '<id:{me}>') AND `work_item_status` IN ({statuses})"
        f"{only}"
    )


def _items(data: Any) -> list[dict]:
    """列表型响应:可能直接是数组,也可能包在 list / projects 里。"""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("list", "projects"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
    return []


def _paging(first: Any) -> tuple[str | None, int, str]:
    """首查返回的翻页信息:session_id、总数、分组 id(无分组时是 "1")。"""
    if not isinstance(first, dict):
        return None, 0, "1"
    head = (first.get("list") or [{}])[0]
    infos = head.get("group_infos") or [{}]
    return first.get("session_id"), int(head.get("count") or 0), str(infos[0].get("group_id") or "1")


def _query_rows(data: Any) -> list[dict[str, Any]]:
    """查询结果:data 按分组放着一行行 `moql_field_list`。每行转成 {字段 key: 值}。"""
    groups = (data or {}).get("data") or {}
    return [
        {f["key"]: _decode(f) for f in row.get("moql_field_list", []) if f.get("key")}
        for rows in groups.values()
        for row in rows
    ]


def _decode(f: dict) -> Any:
    """一个字段的值。选项和关联项变成 {key, label},人员变成 {key, label=姓名},文本和数字原样。"""
    value = f.get("value") or {}
    match f.get("value_type"):
        case "string_value" | "long_value" as kind:
            return value.get(kind)
        case "key_label_value":
            return _pair(value.get("key_label_value"))
        case "key_label_value_list":
            return [_pair(v) for v in value.get("key_label_value_list", [])]
        case "user_value":
            return _person(value.get("user_value"))
        case "user_value_list":
            return [_person(u) for u in value.get("user_value_list", [])]
        case _:
            return None


def _pair(v: dict | None) -> dict:
    v = v or {}
    return {"key": v.get("key"), "label": v.get("label")}


def _person(u: dict | None) -> dict:
    u = u or {}
    return {"key": u.get("user_key"), "label": u.get("name_cn")}


def _label(value: Any) -> str:
    """值的显示文字:选项、关联项、人员取名字,列表用顿号连起来。"""
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("label") or value.get("name") or "").strip()
    if isinstance(value, list):
        return "、".join(filter(None, (_label(v) for v in value)))
    return str(value).strip()


# ---------------------------------------------------------------- 映射


def _to_defect(
    row: dict[str, Any], meta: _Meta, known: list[str], story_project: str | None, story_version: str = ""
) -> Defect:
    """一行查询结果 -> 缺陷。认不出的类型或优先级抛 ValueError(这条缺陷不导入,其余照常)。"""
    f = meta.fields
    raw_id = row.get("work_item_id")
    if not raw_id:
        raise ValueError("缺少缺陷编号")
    defect_id = f"{ID_PREFIX}{raw_id}"

    raw_type = _label(row.get(f["type"]))
    kind, priority = _defect_type(raw_type), _label(row.get(f["priority"]))
    if kind is None:
        raise ValueError(f"{defect_id} 的缺陷类型「{raw_type}」不在支持的范围内")
    if priority not in _PRIORITIES:
        raise ValueError(f"{defect_id} 的优先级「{priority}」不在支持的范围内")

    requirement = _label(row.get(f["requirement"]))
    own_project = _single(row.get(f.get("own_project", "")))
    project, skip_reason = decide_project(story_project, requirement, own_project, known)
    reporter_role = meta.roles.get(REPORTER_ROLE)
    reporter = row.get(f"__role_{meta.project}_{WORK_ITEM_TYPE}_{reporter_role}") if reporter_role else None
    return Defect(
        id=defect_id,
        title=_label(row.get(f["name"])) or defect_id,
        type=kind,  # type: ignore[arg-type]
        priority=priority,  # type: ignore[arg-type]
        requirement=requirement,
        version=_label(row.get(f.get("version", ""))) or story_version,  # 自己的规划版本优先,没有就用关联需求的
        reporter=_label(reporter) or "未知",
        created_at=_date(row.get(f.get("created", ""))),
        description=_label(row.get(f.get("description", ""))),
        state="queued",
        project=project,
        skip_reason=skip_reason,
    )


def _defect_type(label: str) -> str | None:
    if label in _TYPES:
        return label
    return _LEGACY_TYPE_PREFIX if label.startswith(_LEGACY_TYPE_PREFIX) else None


def _single(value: Any) -> str | None:
    """多选字段里只选了一个才算数。没选,或者选了多个(无法确定)都是 None。"""
    labels = [_label(v) for v in value] if isinstance(value, list) else [_label(value)]
    labels = [x for x in labels if x]
    return labels[0] if len(labels) == 1 else None


def _created_time(value: Any) -> datetime | None:
    """`work_item_attribute.create_time`(如 2026-12-09T18:13:21+08:00,带时区)。解析不了就没有。"""
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def _date(value: Any) -> datetime:
    """「提出时间」只精确到天(如 2026-07-30)。取不到就用现在。"""
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def decide_project(
    story_project: str | None, requirement: str, own_project: str | None, known: list[str]
) -> tuple[str | None, str | None]:
    """缺陷属于哪个项目。返回(项目, 无法处理的原因),两者只会有一个有值。

    规则(用户定的),按顺序:
      1. 关联需求的「所属项目」
      2. 否则,需求名称里出现了已配置的项目名(如「【TP1】赛季29…」里的 TP1)
      3. 否则,缺陷自己的「所属项目」字段(没有关联需求的缺陷常常只填了这个)
      4. 都没有,就是缺少所属项目信息,处理到它时自动跳过并说明原因

    不同项目对应 Jenkins 上不同的 job,猜错了会打错包,所以宁可跳过也不猜。
    """
    if story_project:
        return story_project, None

    hits = [k for k in known if k and k.casefold() in requirement.casefold()]
    hits = [k for k in hits if not any(k != other and k in other for other in hits)]  # TP1 和 TP10 同时命中,取更长的
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return (
            None,
            f"无法确定所属项目:需求名称里同时出现了多个项目名({'、'.join(hits)})。请在飞书里补全后点「重新处理」。",
        )

    if own_project:
        return own_project, None

    why = "关联需求没有标明所属项目" if requirement else "没有关联需求"
    configured = f"已配置的项目:{'、'.join(known)}" if known else "还没有配置任何项目"
    return None, (
        f"缺少所属项目信息:{why},需求名称里没有已配置的项目名({configured}),缺陷自己的「所属项目」也没有填。"
        "无法确定用哪个 Jenkins job 打包。请在飞书里补全后点「重新处理」,或者跳过。"
    )


# ---------------------------------------------------------------- 流转


def _status_name(detail: Any) -> str | None:
    """从 workitem get 的返回里取当前状态。"""
    status = ((detail or {}).get("work_item_attribute") or {}).get("work_item_status") or {}
    return status.get("name") or status.get("key")


def _find_transition(data: Any, target: str) -> Any:
    """可流转的方向里,找到目标状态对应的 transition id。"""
    for t in (data or {}).get("transition") or []:
        if target in (t.get("state_key"), t.get("state_name")):
            return t.get("id")
    return None


def _resolve_option(meta: _Meta) -> str:
    if not meta.resolve_option:
        raise FeishuError(f"「Resolve状态」里找不到选项「{RESOLVE_REASON}」。请确认飞书缺陷的配置。")
    return meta.resolve_option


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
    return f"飞书操作失败:{_error_message(text) or text[:300] or f'退出码 {result.code}'}"


def _error_message(text: str) -> str:
    """meegle 失败时输出 `{"error": {"code", "message"}}`:只取里面的说明,别把整段 JSON(含 logid)给用户看。"""
    try:
        error = json.loads(text).get("error")
    except (ValueError, AttributeError):
        return ""
    if not isinstance(error, dict):
        return ""
    return str(error.get("message") or error.get("code") or "")[:300]
