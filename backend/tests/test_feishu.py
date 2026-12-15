"""飞书适配器的测试:用假的 meegle 命令输出,不联网、不需要安装 meegle。

假输出的结构来自对真实空间(TP项目管理)的只读查询,不是推测:字段的 key 和名称、查询结果的
`data.<分组>[].moql_field_list[]`、流转命令的 `transition[]`、元数据里的 `option[]` 都是真实的样子。
内容(标题、人名)做了精简。
"""

import json
from pathlib import Path

import pytest

from fix_mate.adapters.feishu import FeishuError, FeishuProject, _build_query, _mention_comment, decide_project
from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout
from tests.png_samples import JPEG, PNG

SPACE = "658a7b2fd64ac0c13e4b6cf8"
ME = "7316742282626039812"
PROJECT = {"name": "TP项目管理", "project_key": SPACE, "simple_name": "tp000"}

#: 缺陷的字段(真实的 key 和显示名)
ISSUE_FIELDS = [
    {"field_key": "name", "field_name": "名称", "field_type": "text"},
    {"field_key": "description", "field_name": "任务描述", "field_type": "multi_text"},
    {"field_key": "template", "field_name": "缺陷类型", "field_type": "_work_item_template"},
    {"field_key": "priority", "field_name": "优先级", "field_type": "select"},
    {"field_key": "_field_linked_story", "field_name": "关联需求", "field_type": "workitem_related_select"},
    {"field_key": "planning_version", "field_name": "规划版本", "field_type": "workitem_related_select"},
    {"field_key": "start_time", "field_name": "提出时间", "field_type": "date"},
    {"field_key": "field_554c7b", "field_name": "所属项目", "field_type": "workitem_related_multi_select"},
    {"field_key": "field_554c7b", "field_name": "所属项目", "field_type": "workitem_related_multi_select"},
    {"field_key": "multi_attachment", "field_name": "多个附件", "field_type": "multi_file"},
    {
        "field_key": "field_42747f",
        "field_name": "Resolve状态",
        "field_type": "select",
        "option": [
            {"option_id": "9c15rd_pn", "option_name": "已解决"},
            {"option_id": "5_cd20i45", "option_name": "不是问题"},
            {"option_id": "ip36c3ibt", "option_name": "下个版本修复"},
        ],
    },
]
ROLES = [
    {"role_id": "reporter", "role_name": "报告人"},
    {"role_id": "operator", "role_name": "经办人"},
    {"role_id": "role_9daf93", "role_name": "处理人"},
]
STORY_PROJECT_FIELD = {"field_key": "field_b1035c", "field_name": "所属项目", "field_type": "workitem_related_select"}
REPORTER_COLUMN = f"__role_{SPACE}_issue_reporter"


def ok(data) -> CommandResult:
    return CommandResult(0, json.dumps(data, ensure_ascii=False), "")


# ---- 构造查询结果的一行(真实结构:moql_field_list,每项带 value_type)


def text(key, value):
    return {"key": key, "value": {"string_value": value}, "value_type": "string_value"}


def pair(key, label, option_key="k"):
    return {
        "key": key,
        "value": {"key_label_value": {"key": option_key, "label": label}},
        "value_type": "key_label_value",
    }


def status(label):
    return {
        "key": "work_item_status",
        "value": {"key_label_value_list": [{"key": label, "label": label}]},
        "value_type": "key_label_value_list",
    }


def reporter(name):
    return {
        "key": REPORTER_COLUMN,
        "value": {"user_value_list": [{"user_key": "u9", "name_cn": name, "email": ""}]},
        "value_type": "user_value_list",
    }


def row(
    work_item_id=7062131562,
    *,
    name="【前妻】连续合成两个最高级物品",
    kind="Bug",
    priority="Major",
    story=None,
    version=None,
    own_project=None,
):
    fields = [
        {"key": "work_item_id", "value": {"long_value": work_item_id}, "value_type": "long_value"},
        text("name", name),
        text("description", "【现象】剧情和砸冰块同时出现"),
        pair("template", kind),
        pair("priority", priority),
        text("start_time", "2026-07-30"),
        status("OPEN"),
        reporter("张德宁"),
    ]
    if story:
        fields.append(pair("_field_linked_story", story[1], str(story[0])))
    if version:
        fields.append(pair("planning_version", version))
    if own_project:
        labels = [own_project] if isinstance(own_project, str) else own_project
        fields.append(
            {
                "key": "field_554c7b",
                "value": {"key_label_value_list": [{"key": str(i), "label": x} for i, x in enumerate(labels)]},
                "value_type": "key_label_value_list",
            }
        )
    return {"moql_field_list": fields}


def result(*rows, count=None, session="sess", group="1"):
    return {
        "data": {group: list(rows)},
        "list": [{"count": count if count is not None else len(rows), "group_infos": [{"group_id": group}]}],
        "session_id": session,
    }


def story_detail(project_names):
    value = (
        [{"id": i, "name": n} for i, n in enumerate(project_names)]
        if len(project_names) > 1
        else ({"id": 1, "name": project_names[0]} if project_names else None)
    )
    return {"work_item_fields": [{"key": "field_b1035c", "name": "所属项目", "value": value}]}


class FakeMeegle:
    """按命令的前两个词返回预设的输出,并记录每次调用。"""

    def __init__(self, **responses):
        self.calls: list[list[str]] = []
        #: 每次调用传入的超时(秒),和 calls 一一对应
        self.timeouts: list[float] = []
        self.responses: dict[str, object] = {
            "project search": ok({"projects": [PROJECT], "pagination": {"has_more": False}}),
            "user me": ok({"user_key": ME, "name_cn": "王若冲"}),
            "workitem meta-fields": self._meta_fields,
            "workitem meta-roles": ok({"list": ROLES}),
            "workitem query": ok(result(row())),
            "workitem get": lambda args: ok(story_detail(["TP1"])),
            **responses,
        }

    @staticmethod
    def _meta_fields(args):
        if "story" in args:
            return ok({"list": [STORY_PROJECT_FIELD], "pagination": {"has_more": False}})
        return ok({"list": ISSUE_FIELDS, "pagination": {"has_more": False}})

    async def __call__(self, args: list[str], timeout: float) -> CommandResult:
        self.calls.append(args)
        self.timeouts.append(timeout)
        response = self.responses.get(" ".join(args[:2]), CommandResult(1, "", f"unexpected: {args}"))
        if isinstance(response, Exception):
            raise response
        return response(args) if callable(response) else response  # type: ignore[return-value]

    def commands(self) -> list[str]:
        return [" ".join(c[:2]) for c in self.calls]

    def args_of(self, command: str) -> list[list[str]]:
        return [c for c in self.calls if " ".join(c[:2]) == command]


def option(call: list[str], flag: str) -> str:
    return call[call.index(flag) + 1]


def story_gets(fake: FakeMeegle) -> list[list[str]]:
    """查需求(所属项目)的 workitem get。创建人也是用 workitem get 查的,要分开数。"""
    return [c for c in fake.args_of("workitem get") if "field_b1035c" in option(c, "--fields")]


def feishu(fake: FakeMeegle, space="TP项目管理", projects=("TP1", "TP4")) -> FeishuProject:
    return FeishuProject(space=lambda: space, projects=lambda: list(projects), runner=fake)


class TestQuery:
    async def test_matches_the_pending_view_and_never_reads_everything(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        mql = option(fake.args_of("workitem query")[0], "--mql")
        assert f"array_contains(`__经办人`, '<id:{ME}>')" in mql
        for s in ("OPEN", "需要更新资源", "REOPENED", "已修改未提交"):
            assert f"'{s}'" in mql
        assert "RESOLVED" not in mql and "CLOSED" not in mql  # 不含已处理完的
        assert f"FROM `{SPACE}`.`issue`" in mql  # 用的是空间 key,不是名称

    async def test_field_keys_come_from_metadata_not_from_guessing(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        mql = option(fake.args_of("workitem query")[0], "--mql")
        for key in ("template", "_field_linked_story", "planning_version", "start_time"):
            assert f"`{key}`" in mql
        # 报告人是角色:查询里写 `__报告人`,而返回的结果里这一列叫 __role_<空间>_issue_reporter(真实行为)
        assert "`__报告人`" in mql

    async def test_every_call_asks_for_json(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        assert all(c[-2:] == ["--format", "json"] for c in fake.calls)

    async def test_metadata_is_fetched_once(self):
        fake = FakeMeegle()
        f = feishu(fake)
        await f.fetch_assigned()
        await f.fetch_assigned()
        assert len(fake.args_of("workitem meta-roles")) == 1 and len(fake.args_of("project search")) == 1

    def test_the_query_text(self):
        from fix_mate.adapters.feishu import _Meta

        meta = _Meta("p", {"name": "name", "type": "template"}, {"经办人": "operator"}, None, None)
        mql = _build_query("p", meta, "u1")
        assert mql.startswith("SELECT `work_item_id`, `name`, `template` FROM `p`.`issue` WHERE")


class TestMapping:
    async def test_a_defect_is_mapped_from_the_real_structure(self):
        fake = FakeMeegle(**{"workitem query": ok(result(row(story=(7014589669, "【TP1】赛季29-前妻的博弈"))))})
        defects = await feishu(fake).fetch_assigned()
        assert len(defects) == 1
        d = defects[0]
        assert d.id == "BUG-7062131562" and d.state == "queued"
        assert (d.type, d.priority, d.reporter) == ("Bug", "Major", "张德宁")
        assert d.title == "【前妻】连续合成两个最高级物品" and d.requirement == "【TP1】赛季29-前妻的博弈"
        assert d.created_at.year == 2026 and d.created_at.month == 7
        assert "剧情和砸冰块" in d.description

    async def test_the_legacy_type_has_a_longer_name_in_feishu(self):
        legacy = row(kind="历史遗留问题/老功能线上问题")
        fake = FakeMeegle(**{"workitem query": ok(result(legacy))})
        assert (await feishu(fake).fetch_assigned())[0].type == "历史遗留问题"

    async def test_unsupported_types_and_priorities_are_skipped_not_fatal(self):
        rows = [row(1, kind="优化"), row(2, priority="P0"), row(3)]
        fake = FakeMeegle(**{"workitem query": ok(result(*rows))})
        assert [d.id for d in await feishu(fake).fetch_assigned()] == ["BUG-3"]

    async def test_the_planned_version_is_optional(self):
        fake = FakeMeegle(**{"workitem query": ok(result(row(version="(TP1)7.27-7.31发版计划")))})
        assert (await feishu(fake).fetch_assigned())[0].version == "(TP1)7.27-7.31发版计划"
        fake = FakeMeegle(**{"workitem query": ok(result(row()))})
        assert (await feishu(fake).fetch_assigned())[0].version == ""


class TestProject:
    """项目的判断规则(用户定的):先看关联需求的所属项目,否则看需求名称里有没有已配置的项目名,都没有就跳过。"""

    async def test_the_requirements_own_project_comes_first(self):
        fake = FakeMeegle(**{
            "workitem query": ok(result(row(story=(7014589669, "【TP4】移植")))),
            "workitem get": lambda args: ok(story_detail(["TP1"])),
        })  # fmt: skip
        d = (await feishu(fake).fetch_assigned())[0]
        assert d.project == "TP1" and d.skip_reason is None  # 需求的所属项目优先于名称里的 TP4

    async def test_otherwise_the_name_of_the_requirement_decides(self):
        fake = FakeMeegle(**{
            "workitem query": ok(result(row(story=(7002463826, "【TP4】移植:28赛季主棋盘")))),
            "workitem get": lambda args: ok(story_detail([])),  # 需求没有标明所属项目
        })  # fmt: skip
        d = (await feishu(fake).fetch_assigned())[0]
        assert d.project == "TP4" and d.skip_reason is None

    async def test_no_requirement_and_no_own_project_means_the_defect_is_skipped_with_a_reason(self):
        d = (await feishu(FakeMeegle()).fetch_assigned())[0]
        assert d.project is None
        assert "缺少所属项目信息" in d.skip_reason and "没有关联需求" in d.skip_reason
        assert "缺陷自己的「所属项目」也没有填" in d.skip_reason

    async def test_the_defects_own_project_is_the_last_resort(self):
        """没有关联需求的缺陷常常只填了自己的「所属项目」(真实数据里的三条历史遗留问题就是这样)。"""
        fake = FakeMeegle(**{"workitem query": ok(result(row(own_project="TP4")))})
        d = (await feishu(fake).fetch_assigned())[0]
        assert d.project == "TP4" and d.skip_reason is None
        assert story_gets(fake) == []  # 没有关联需求,不需要查需求

    async def test_the_requirement_beats_the_defects_own_project(self):
        fake = FakeMeegle(
            **{
                "workitem query": ok(result(row(story=(1, "x"), own_project="TP4"))),
                "workitem get": lambda args: ok(story_detail(["TP1"])),
            }
        )
        assert (await feishu(fake).fetch_assigned())[0].project == "TP1"

    async def test_the_name_of_the_requirement_beats_the_defects_own_project(self):
        fake = FakeMeegle(
            **{
                "workitem query": ok(result(row(story=(1, "【TP1】某需求"), own_project="TP4"))),
                "workitem get": lambda args: ok(story_detail([])),
            }
        )
        assert (await feishu(fake).fetch_assigned())[0].project == "TP1"

    async def test_several_own_projects_do_not_guess(self):
        fake = FakeMeegle(**{"workitem query": ok(result(row(own_project=["TP1", "TP4"])))})
        d = (await feishu(fake).fetch_assigned())[0]
        assert d.project is None and d.skip_reason

    async def test_a_requirement_with_no_project_and_an_unknown_name_is_skipped(self):
        fake = FakeMeegle(**{
            "workitem query": ok(result(row(story=(1, "【海外】某需求")))),
            "workitem get": lambda args: ok(story_detail([])),
        })  # fmt: skip
        d = (await feishu(fake).fetch_assigned())[0]
        assert d.project is None and "没有标明所属项目" in d.skip_reason and "TP1、TP4" in d.skip_reason

    async def test_a_requirement_with_several_projects_does_not_guess(self):
        fake = FakeMeegle(**{
            "workitem query": ok(result(row(story=(1, "【海外】某需求")))),
            "workitem get": lambda args: ok(story_detail(["TP1", "TP4"])),
        })  # fmt: skip
        assert (await feishu(fake).fetch_assigned())[0].project is None

    async def test_a_requirement_shared_by_several_defects_is_only_looked_up_once(self):
        fake = FakeMeegle(
            **{"workitem query": ok(result(row(1, story=(5, "x")), row(2, story=(5, "x")), row(3, story=(5, "x"))))}
        )
        defects = await feishu(fake).fetch_assigned()
        assert len(story_gets(fake)) == 1 and [d.project for d in defects] == ["TP1"] * 3

    def test_the_rules_in_isolation(self):
        known = ["TP1", "TP4"]
        assert decide_project("TP1", "【TP4】x", "TP4", known) == ("TP1", None)
        assert decide_project(None, "【TP4】x", "TP1", known) == ("TP4", None)
        assert decide_project(None, "【tp4】x", None, known) == ("TP4", None)  # 不分大小写
        assert decide_project(None, "", "TP1", known) == ("TP1", None)
        project, reason = decide_project(None, "", None, known)
        assert project is None and reason
        _, reason = decide_project(None, "【TP1】和【TP4】", "TP1", known)
        assert "同时出现了多个项目名" in reason  # 名称有歧义时不去猜,也不偷偷改用自己的所属项目
        _, reason = decide_project(None, "x", None, [])
        assert "还没有配置任何项目" in reason

    def test_a_longer_project_name_wins_over_the_one_it_contains(self):
        assert decide_project(None, "【TP10】x", None, ["TP1", "TP10"]) == ("TP10", None)

    async def test_the_project_names_are_the_configured_ones(self):
        fake = FakeMeegle(**{"workitem query": ok(result(row(story=(1, "【ABC】x"))))})
        fake.responses["workitem get"] = lambda args: ok(story_detail([]))
        d = (await feishu(fake, projects=("ABC",)).fetch_assigned())[0]
        assert d.project == "ABC"


class TestPaging:
    async def test_all_pages_are_fetched_with_the_session(self):
        def respond(args):
            if "--mql" in args:  # 首页:带总数、分组和 session_id
                return ok(result(row(1), count=120, session="sess", group="7"))
            page = json.loads(option(args, "--group-pagination-list"))[0]["page_num"]
            return ok({"data": {"7": [row(100 + page)]}})  # 翻页:只有数据

        fake = FakeMeegle(**{"workitem query": respond})
        defects = await feishu(fake).fetch_assigned()
        queries = fake.args_of("workitem query")
        assert len(queries) == 3  # 120 条 = 3 页(每页 50)
        assert "--mql" not in queries[1] and option(queries[1], "--session-id") == "sess"
        assert json.loads(option(queries[2], "--group-pagination-list")) == [{"group_id": "7", "page_num": 3}]
        assert {d.id for d in defects} == {"BUG-1", "BUG-102", "BUG-103"}


class TestSpace:
    async def test_unknown_space(self):
        fake = FakeMeegle(**{"project search": ok({"projects": []})})
        with pytest.raises(FeishuError, match="找不到飞书空间「TP项目管理」"):
            await feishu(fake).fetch_assigned()

    async def test_ambiguous_space_is_never_guessed(self):
        other = [{"project_key": "a", "name": "TP项目管理-海外"}, {"project_key": "b", "name": "TP项目管理-国内"}]
        fake = FakeMeegle(**{"project search": ok({"projects": other})})
        with pytest.raises(FeishuError, match="匹配到多个"):
            await feishu(fake).fetch_assigned()
        assert fake.args_of("workitem query") == []

    async def test_an_exact_name_wins_over_partial_matches(self):
        fake = FakeMeegle(
            **{"project search": ok({"projects": [{"project_key": "x", "name": "TP项目管理2"}, PROJECT]})}
        )
        await feishu(fake).fetch_assigned()
        assert option(fake.args_of("workitem query")[0], "--project-key") == SPACE

    async def test_the_space_may_be_given_by_its_short_name(self):
        await feishu(FakeMeegle(), space="tp000").fetch_assigned()

    async def test_no_space_configured(self):
        with pytest.raises(FeishuError, match="还没有设置飞书空间"):
            await feishu(FakeMeegle(), space="").fetch_assigned()

    async def test_missing_required_fields(self):
        fake = FakeMeegle(**{"workitem meta-fields": ok({"list": [ISSUE_FIELDS[0]], "pagination": {}})})
        with pytest.raises(FeishuError, match="找不到这些字段"):
            await feishu(fake).fetch_assigned()

    async def test_missing_assignee_role(self):
        fake = FakeMeegle(**{"workitem meta-roles": ok({"list": [{"role_id": "reporter", "role_name": "报告人"}]})})
        with pytest.raises(FeishuError, match="找不到角色「经办人」"):
            await feishu(fake).fetch_assigned()

    async def test_metadata_is_paged(self):
        def respond(args):
            if "story" in args:
                return ok({"list": [STORY_PROJECT_FIELD], "pagination": {"has_more": False}})
            if option(args, "--page-num") == "1":
                return ok({"list": ISSUE_FIELDS[:3], "pagination": {"has_more": True}})
            return ok({"list": ISSUE_FIELDS[3:], "pagination": {"has_more": False}})

        fake = FakeMeegle(**{"workitem meta-fields": respond})
        await feishu(fake).fetch_assigned()
        assert len(fake.args_of("workitem meta-fields")) == 4  # 缺陷 2 页 + 需求的所属项目 1 次 + 需求的规划版本 1 次


class TestFailures:
    async def test_meegle_not_installed(self):
        fake = FakeMeegle(**{"project search": CommandNotFound("meegle")})
        with pytest.raises(FeishuError, match="没有找到 meegle"):
            await feishu(fake).fetch_assigned()

    async def test_timeout(self):
        fake = FakeMeegle(**{"project search": CommandTimeout("meegle")})
        with pytest.raises(FeishuError, match="没有及时响应"):
            await feishu(fake).fetch_assigned()

    @pytest.mark.parametrize(
        ("stderr", "expected"),
        [
            ("no local token", "还没有登录"),
            ("token rejected by server", "已失效"),
            ("server unreachable: x", "连不上飞书"),
        ],
    )
    async def test_login_and_network_problems_say_what_to_do(self, stderr, expected):
        fake = FakeMeegle(**{"project search": CommandResult(1, "", stderr)})
        with pytest.raises(FeishuError, match=expected):
            await feishu(fake).fetch_assigned()

    async def test_unparseable_output(self):
        fake = FakeMeegle(**{"project search": CommandResult(0, "not json", "")})
        with pytest.raises(FeishuError, match="无法解析"):
            await feishu(fake).fetch_assigned()


class TestCheck:
    async def test_ok(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": True, "host": "project.feishu.cn"})})
        result_ = await feishu(fake).check()
        assert result_.status == "ok" and "TP项目管理" in result_.detail

    async def test_not_logged_in(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": False, "reason": "no local token"})})
        result_ = await feishu(fake).check()
        assert result_.status == "failed" and "meegle auth login" in result_.detail

    async def test_expired_login(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": False, "reason": "token rejected by server"})})
        assert "已失效" in (await feishu(fake).check()).detail

    async def test_not_installed(self):
        fake = FakeMeegle(**{"auth status": CommandNotFound("meegle")})
        assert (await feishu(fake).check()).status == "failed"

    async def test_check_is_read_only(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": True})})
        await feishu(fake).check()
        assert set(fake.commands()) <= {"auth status", "project search"}


#: 真实的流转列表(OPEN 状态下):需要更新资源、RESOLVED、已修改未提交
TRANSITIONS = {
    "state_key": "OPEN",
    "state_name": "OPEN",
    "transition": [
        {"id": 11999423, "state_key": "IN PROGRESS", "state_name": "需要更新资源", "confirm_form": None},
        {"id": 11999424, "state_key": "RESOLVED", "state_name": "RESOLVED", "confirm_form": [{"key": "field_42747f"}]},
        {"id": 11999425, "state_key": "LKUJ5NQE4", "state_name": "已修改未提交", "confirm_form": None},
    ],
}


def at(state):
    return ok({"work_item_attribute": {"work_item_status": {"key": state, "name": state}}})


def resolvable(state="OPEN", **extra):
    return FakeMeegle(**{
        "workitem get": at(state),
        "workflow list-state-transitions": ok(TRANSITIONS),
        "workitem update": ok({}),
        "workflow transition-state": ok({}),
        **extra,
    })  # fmt: skip


class TestFetchOne:
    """重新处理时只读这一条的最新内容,条件和「待处理」视图一致,所以飞书里不在待处理的就读不到。"""

    async def test_queries_only_that_defect_with_the_same_conditions(self):
        fake = FakeMeegle()
        defect = await feishu(fake).fetch_one("BUG-7062131562")
        mql = option(fake.args_of("workitem query")[0], "--mql")
        assert "`work_item_id` = 7062131562" in mql
        assert f"array_contains(`__经办人`, '<id:{ME}>')" in mql and "'OPEN'" in mql  # 仍是待处理视图的条件
        assert defect is not None and defect.id == "BUG-7062131562"

    async def test_returns_the_latest_content(self):
        fake = FakeMeegle(**{"workitem query": ok(result(row(name="【Journey】pepper_path 入口红点不显示")))})
        defect = await feishu(fake).fetch_one("BUG-7062131562")
        assert defect is not None and defect.title == "【Journey】pepper_path 入口红点不显示"

    async def test_a_defect_no_longer_pending_is_none(self):
        fake = FakeMeegle(**{"workitem query": ok(result())})  # 被改派、关闭或终止:查不到
        assert await feishu(fake).fetch_one("BUG-7062131562") is None

    async def test_a_defect_that_did_not_come_from_feishu_is_refused_before_any_call(self):
        fake = FakeMeegle()
        with pytest.raises(FeishuError, match="不是从飞书导入的"):
            await feishu(fake).fetch_one("X-1")
        assert fake.calls == []

    async def test_fetch_assigned_still_reads_everything_assigned(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        assert "`work_item_id` =" not in option(fake.args_of("workitem query")[0], "--mql")


class TestWebBase:
    """「在飞书中打开」的链接前缀:域名取自已登录的 meegle,空间简称取自空间查询,不写死、不猜。"""

    async def checked(self, **auth):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": True, "host": "project.feishu.cn", **auth})})
        adapter = feishu(fake)
        await adapter.check()
        return adapter

    async def test_it_is_the_logged_in_host_plus_the_spaces_short_name(self):
        assert (await self.checked()).web_base() == "https://project.feishu.cn/tp000"

    async def test_it_follows_the_host_the_user_is_logged_in_to(self):
        assert (await self.checked(host="meegle.com")).web_base() == "https://meegle.com/tp000"

    async def test_it_is_none_before_anything_has_been_checked(self):
        assert feishu(FakeMeegle()).web_base() is None

    async def test_it_is_none_when_not_logged_in(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": False, "reason": "no local token"})})
        adapter = feishu(fake)
        await adapter.check()
        assert adapter.web_base() is None

    async def test_it_is_none_when_the_space_has_no_short_name(self):
        project = {k: v for k, v in PROJECT.items() if k != "simple_name"}
        fake = FakeMeegle(
            **{
                "auth status": ok({"authenticated": True, "host": "project.feishu.cn"}),
                "project search": ok({"projects": [project], "pagination": {"has_more": False}}),
            }
        )
        adapter = feishu(fake)
        await adapter.check()
        assert adapter.web_base() is None  # 不拿 project_key 代替简称:那样链接是错的

    async def test_it_stops_applying_when_the_space_setting_is_changed(self):
        space = {"name": "TP项目管理"}
        fake = FakeMeegle(**{"auth status": ok({"authenticated": True, "host": "project.feishu.cn"})})
        adapter = FeishuProject(space=lambda: space["name"], projects=lambda: [], runner=fake)
        await adapter.check()
        assert adapter.web_base() == "https://project.feishu.cn/tp000"
        space["name"] = "另一个空间"  # 改了设置,旧空间的简称不能再用
        assert adapter.web_base() is None

    async def test_the_short_name_is_escaped_so_it_cannot_change_the_path(self):
        project = {**PROJECT, "simple_name": "a/b?c"}
        fake = FakeMeegle(
            **{
                "auth status": ok({"authenticated": True, "host": "project.feishu.cn"}),
                "project search": ok({"projects": [project], "pagination": {"has_more": False}}),
            }
        )
        adapter = feishu(fake)
        await adapter.check()
        assert adapter.web_base() == "https://project.feishu.cn/a%2Fb%3Fc"


def comment(content, *, creator="u1", created="2026-08-03 15:28:05", file_url="", comment_id="c1"):
    return {
        "comment_id": comment_id,
        "content": content,
        "creator": creator,
        "created_at": created,
        "file_url": file_url,
    }


def comments_page(*items, page=1, pages=1):
    return ok(
        {
            "comments": list(items),
            "pagination": {"page_num": page, "page_size": 20, "total": len(items), "total_pages": pages},
        }
    )


def users(**names):
    """假的 user search:{userkey: 姓名}。按请求里的 key 返回对应的人,查不到的不返回。"""

    def respond(args):
        # 和真实的 meegle 一样:多个 key 必须用逗号连成一个参数,写成多个参数只会查第一个
        asked = args[args.index("--user-keys") + 1].split(",")
        return ok([{"user_key": k, "name_cn": names[k]} for k in asked if k in names])

    return respond


class TestFetchComments:
    """AI 处理缺陷时要读评论区:QA 补充的重现步骤、同事的结论都在里面。读到的评论不存起来,每次都是最新的。"""

    async def fetch(self, *pages, names=None, **extra):
        remaining = iter(pages)
        responses = {"comment list": pages[0] if len(pages) == 1 else (lambda _args: next(remaining))}
        fake = FakeMeegle(**{**responses, "user search": users(**(names or {"u1": "王若冲"})), **extra})
        return await feishu(fake).fetch_comments("BUG-7062131562"), fake

    async def test_reads_the_comments_of_that_defect_in_time_order_with_author_names(self):
        newer = comment("上面的方案仍然不成熟,暂时不改了", created="2026-08-04 09:00:00", comment_id="c2")
        older = comment("解决思路:onNewItem 首行加判断", created="2026-08-03 15:28:05")
        found, fake = await self.fetch(comments_page(newer, older))  # 飞书给的顺序不一定是时间顺序
        assert [c.content for c in found] == ["解决思路:onNewItem 首行加判断", "上面的方案仍然不成熟,暂时不改了"]
        assert found[0].author == "王若冲" and found[0].created_at == "2026-08-03 15:28:05"
        call = fake.args_of("comment list")[0]
        assert option(call, "--work-item-id") == "7062131562" and option(call, "--project-key") == SPACE

    async def test_the_authors_userkey_is_never_handed_over(self):
        found, _ = await self.fetch(comments_page(comment("hi", creator="u9")), names={})
        assert found[0].author == "某位同事" and "u9" not in found[0].author  # 查不到姓名就退化,不暴露 userkey

    async def test_each_author_is_looked_up_once_in_one_call(self):
        page = comments_page(
            comment("a", creator="u1"),
            comment("b", creator="u2", comment_id="c2"),
            comment("c", creator="u1", comment_id="c3"),
        )
        found, fake = await self.fetch(page, names={"u1": "王若冲", "u2": "张三"})
        assert [c.author for c in found] == ["王若冲", "张三", "王若冲"]
        assert len(fake.args_of("user search")) == 1

    async def test_its_own_and_empty_comments_are_skipped(self):
        page = comments_page(
            comment("【FixMate】\n\n#999001\n", comment_id="c1"),  # FixMate 自己发的,对 AI 没有帮助
            comment("   \n", comment_id="c2"),
            comment("有用的补充", comment_id="c3"),
        )
        found, _ = await self.fetch(page)
        assert [c.content for c in found] == ["有用的补充"]

    async def test_a_comment_with_an_attachment_outside_feishu_is_noted_and_not_read(self):
        found, _ = await self.fetch(comments_page(comment("看截图", file_url="https://x/y.png")))
        assert found[0].content == "看截图\n[附件:不是飞书里的链接,未读取]"

    async def test_reads_further_pages_but_not_endlessly(self):
        pages = [comments_page(comment(f"第{n}页", comment_id=f"c{n}"), page=n, pages=9) for n in range(1, 10)]
        found, fake = await self.fetch(*pages)
        assert len(fake.args_of("comment list")) == 3  # 最多读 3 页
        assert len(found) == 3

    async def test_no_comments_is_an_empty_list(self):
        found, fake = await self.fetch(comments_page())
        assert found == [] and fake.args_of("user search") == []  # 没有评论就不去查人

    async def test_a_defect_that_did_not_come_from_feishu_has_no_comments_and_no_calls(self):
        fake = FakeMeegle()
        assert await feishu(fake).fetch_comments("SUG-1120") == []
        assert fake.calls == []

    async def test_a_failure_to_read_says_why(self):
        fake = FakeMeegle(**{"comment list": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await feishu(fake).fetch_comments("BUG-7062131562")

    async def test_failing_to_look_up_names_does_not_lose_the_comments(self):
        """评论本身比作者名重要:查人失败时评论照样交给 AI,作者退化成「某位同事」。"""
        fake = FakeMeegle(
            **{"comment list": comments_page(comment("补充的重现步骤")), "user search": CommandResult(1, "", "boom")}
        )
        found = await feishu(fake).fetch_comments("BUG-7062131562")
        assert [(c.content, c.author) for c in found] == [("补充的重现步骤", "某位同事")]


class TestMarkResolved:
    async def test_fills_the_required_resolve_status_and_then_transitions(self):
        fake = resolvable()
        await feishu(fake).mark_resolved("BUG-7062131562")
        order = [c for c in fake.commands() if c in ("workitem update", "workflow transition-state")]
        assert order == ["workitem update", "workflow transition-state"]  # 必填项先写,再流转
        update = fake.args_of("workitem update")[0]
        assert option(update, "--work-item-id") == "7062131562"  # 回写的是飞书自己的 ID
        # 选项要传 id 而不是文字:「已解决」是 9c15rd_pn
        assert json.loads(option(update, "--fields")) == [{"field_key": "field_42747f", "field_value": "9c15rd_pn"}]
        assert option(fake.args_of("workflow transition-state")[0], "--transition-id") == "11999424"

    async def test_resolves_a_reopened_defect_using_its_own_transition(self):
        transitions = {
            "state_key": "REOPENED",
            "state_name": "REOPENED",
            "transition": [{**TRANSITIONS["transition"][1], "id": 12345}],
        }
        fake = resolvable("REOPENED", **{"workflow list-state-transitions": ok(transitions)})
        await feishu(fake).mark_resolved("BUG-1")
        assert option(fake.args_of("workflow transition-state")[0], "--transition-id") == "12345"

    async def test_already_resolved_is_a_success_and_writes_nothing(self):
        fake = resolvable("RESOLVED")
        await feishu(fake).mark_resolved("BUG-1")
        assert "workitem update" not in fake.commands() and "workflow transition-state" not in fake.commands()

    async def test_no_way_to_resolve_explains_why_and_writes_nothing(self):
        fake = resolvable("CLOSED", **{"workflow list-state-transitions": ok({"transition": []})})
        with pytest.raises(FeishuError, match=r"不能流转到 RESOLVED.*当前状态:CLOSED"):
            await feishu(fake).mark_resolved("BUG-1")
        assert "workitem update" not in fake.commands()

    async def test_a_missing_resolve_option_is_reported_before_any_write(self):
        fields = [f for f in ISSUE_FIELDS if f["field_key"] != "field_42747f"]
        fields.append(
            {
                "field_key": "field_42747f",
                "field_name": "Resolve状态",
                "option": [{"option_id": "x", "option_name": "别的"}],
            }
        )
        fake = resolvable(
            **{
                "workitem meta-fields": lambda a: ok(
                    {"list": [STORY_PROJECT_FIELD] if "story" in a else fields, "pagination": {}}
                )
            }
        )
        with pytest.raises(FeishuError, match="找不到选项「已解决」"):
            await feishu(fake).mark_resolved("BUG-1")
        assert "workitem update" not in fake.commands()

    async def test_a_defect_that_did_not_come_from_feishu_is_refused_before_any_call(self):
        fake = FakeMeegle()
        for call in (feishu(fake).mark_resolved("BUG-abc"), feishu(fake).comment("X-1", "#1")):
            with pytest.raises(FeishuError, match="不是从飞书导入的"):
                await call
        assert fake.calls == []

    async def test_a_failed_transition_is_reported(self):
        fake = resolvable(**{"workflow transition-state": CommandResult(1, "", "required field missing")})
        with pytest.raises(FeishuError, match="required field missing"):
            await feishu(fake).mark_resolved("BUG-1")


class TestCheckWritable:
    async def test_passes_when_the_defect_can_be_resolved(self):
        fake = resolvable()
        await feishu(fake).check_writable("BUG-1")
        assert "workitem update" not in fake.commands() and "workflow transition-state" not in fake.commands()  # 只读

    async def test_passes_when_already_resolved(self):
        await feishu(resolvable("RESOLVED")).check_writable("BUG-1")

    async def test_fails_when_it_cannot_be_resolved(self):
        fake = resolvable(**{"workflow list-state-transitions": ok({"transition": []})})
        with pytest.raises(FeishuError, match="不能流转到 RESOLVED"):
            await feishu(fake).check_writable("BUG-1")

    async def test_fails_when_not_logged_in(self):
        fake = resolvable(**{"workitem get": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await feishu(fake).check_writable("BUG-1")


class TestComment:
    async def test_signs_the_comment_and_keeps_the_version_tag_on_its_own_line(self):
        fake = FakeMeegle(**{"comment add": ok({})})
        await feishu(fake).comment("BUG-7062131562", "#3.8.0.2401")
        call = fake.args_of("comment add")[0]
        assert option(call, "--work-item-id") == "7062131562"
        assert option(call, "--content") == "【FixMate】\n\n#3.8.0.2401"
        assert option(call, "--project-key") == SPACE


# ---------------------------------------------------------------- 信息不足时 @ 创建人(未经真实飞书验证的部分)
# 下面的假输出是按 meegle 技能文档和已知事实写的(创建人在 work_item_attribute.create_by,@ 的写法见富文本语法文档),
# 不是真实飞书的返回。这些测试只保证:发出去的命令和内容的形状是我们设计的、取不到时不会弄坏别的功能。

CREATOR = "u7"


def creator_detail(key=CREATOR, name=None):
    """真实飞书的 create_by 是 {"key", "name"}(用真实环境验证过);name 为 None 时模拟只有 userkey 的旧写法。"""
    create_by = {"key": key, "name": name} if name else key
    return {"work_item_attribute": {"create_by": create_by, "work_item_name": "x"}}


def with_creator(key=CREATOR, **extra):
    """假 meegle:`workitem get` 按查的字段回答(创建人、需求的所属项目),查人返回姓名。"""

    def get(args):
        fields = option(args, "--fields")
        return ok(creator_detail(key) if "create_by" in fields else story_detail(["TP1"]))

    return FakeMeegle(**{"workitem get": get, "user search": users(**{CREATOR: "张德宁"}), **extra})


USER = {
    "user_key": CREATOR,
    "name_cn": "张德宁",
    "name_en": "Zhang Dening",
    "email": "zhangdn@example.com",
    "lark_user_id": "lark_user_id_7361",
}


class TestCreator:
    async def test_the_creator_is_read_with_workitem_get_and_named_with_user_search(self):
        fake = with_creator()
        [d] = await feishu(fake).fetch_assigned()
        assert (d.creator_key, d.creator_name) == (CREATOR, "张德宁")
        [call] = [c for c in fake.args_of("workitem get") if "create_by" in option(c, "--fields")]
        assert option(call, "--work-item-id") == "7062131562" and option(call, "--project-key") == SPACE
        assert json.loads(option(call, "--fields")) == ["create_by"]
        assert call[-2:] == ["--format", "json"]
        search = fake.args_of("user search")[0]
        assert search[2:4] == ["--user-keys", CREATOR]

    async def test_the_exact_create_time_replaces_the_day_only_raised_date(self):
        """「提出时间」只到天,界面会显示成「10 小时前」;创建时间(带时区)是精确的。"""
        detail = {
            "work_item_attribute": {
                "create_by": {"key": CREATOR, "name": "张德宁"},
                "create_time": "2026-12-09T18:13:21+08:00",
            }
        }
        fake = FakeMeegle(
            **{
                "workitem get": lambda args: (
                    ok(detail) if "create_by" in option(args, "--fields") else ok(story_detail(["TP1"]))
                )
            }
        )
        [d] = await feishu(fake).fetch_assigned()
        assert d.created_at.isoformat() == "2026-12-09T18:13:21+08:00"

    async def test_the_real_create_by_shape_carries_the_name_so_no_user_search_is_needed(self):
        fake = FakeMeegle(
            **{
                "workitem get": lambda args: (
                    ok(creator_detail(CREATOR, "张德宁"))
                    if "create_by" in option(args, "--fields")
                    else ok(story_detail(["TP1"]))
                )
            }
        )
        [d] = await feishu(fake).fetch_assigned()
        assert (d.creator_key, d.creator_name) == (CREATOR, "张德宁")
        assert fake.args_of("user search") == []

    async def test_reporter_is_untouched_and_the_creator_is_a_separate_thing(self):
        [d] = await feishu(with_creator()).fetch_assigned()
        assert d.reporter == "张德宁" and d.creator_key == CREATOR  # 报告人来自角色列,创建人另查

    async def test_it_is_looked_up_once_per_defect_not_on_every_poll(self):
        fake = with_creator()
        f = feishu(fake)
        await f.fetch_assigned()
        await f.fetch_assigned()
        assert len([c for c in fake.args_of("workitem get") if "create_by" in option(c, "--fields")]) == 1
        assert len(fake.args_of("user search")) == 1

    async def test_names_of_all_creators_are_looked_up_in_one_call(self):
        def get(args):
            who = {"1": "u1", "2": "u2"}[option(args, "--work-item-id")]
            return ok(creator_detail(who))

        fake = FakeMeegle(
            **{
                "workitem query": ok(result(row(1), row(2))),
                "workitem get": get,
                "user search": users(u1="甲", u2="乙"),
            }
        )
        defects = await feishu(fake).fetch_assigned()
        assert [(d.creator_key, d.creator_name) for d in defects] == [("u1", "甲"), ("u2", "乙")]
        assert len(fake.args_of("user search")) == 1

    async def test_fetch_one_fills_it_too(self):
        d = await feishu(with_creator()).fetch_one("BUG-7062131562")
        assert d is not None and (d.creator_key, d.creator_name) == (CREATOR, "张德宁")

    @pytest.mark.parametrize(
        "response",
        [
            CommandResult(1, "", "boom"),  # 命令失败
            ok({}),  # 没有这个字段
            ok({"work_item_attribute": {"create_by": ""}}),
            ok({"work_item_attribute": None}),
            CommandResult(0, "不是 json", ""),
        ],
    )
    async def test_a_missing_creator_never_fails_the_import(self, response):
        fake = with_creator(
            **{
                "workitem get": lambda args: (
                    response if "create_by" in option(args, "--fields") else ok(story_detail(["TP1"]))
                )
            }
        )
        [d] = await feishu(fake).fetch_assigned()
        assert d.id == "BUG-7062131562" and d.creator_key is None and d.creator_name is None
        assert d.project is None or d.project == "TP1"

    async def test_a_creator_whose_name_cannot_be_found_keeps_the_key(self):
        fake = with_creator(**{"user search": CommandResult(1, "", "boom")})
        [d] = await feishu(fake).fetch_assigned()
        assert d.creator_key == CREATOR and d.creator_name is None  # 还能 @(用 userkey),只是没有名字

    async def test_a_failure_for_one_defect_does_not_hide_the_others_creators(self):
        def get(args):
            if option(args, "--work-item-id") == "1":
                return CommandResult(1, "", "boom")
            return ok(creator_detail("u2"))

        fake = FakeMeegle(
            **{"workitem query": ok(result(row(1), row(2))), "workitem get": get, "user search": users(u2="乙")}
        )
        defects = await feishu(fake).fetch_assigned()
        assert [d.creator_key for d in defects] == [None, "u2"]


class TestCurrentUserKey:
    async def test_it_is_the_logged_in_users_key(self):
        assert await feishu(FakeMeegle()).current_user_key() == ME

    async def test_not_logged_in_says_so(self):
        fake = FakeMeegle(**{"user me": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await feishu(fake).current_user_key()


def mention_meta(content: str) -> dict:
    """从评论内容里取出 @ 的元数据(注释里的 JSON)。"""
    start = content.index("<!-- mention:") + len("<!-- mention:")
    return json.loads(content[start : content.index(" -->", start)])


class TestCommentMentioning:
    async def post(self, text="请补充:\n1. 在哪个页面?", user=USER, **extra):
        fake = FakeMeegle(**{"user search": ok([user]), "comment add": ok({"comment_id": "99"}), **extra})
        comment_id = await feishu(fake).comment_mentioning("BUG-7062131562", text, CREATOR)
        return comment_id, fake

    async def test_the_command_and_the_content_have_the_designed_shape(self):
        comment_id, fake = await self.post()
        assert comment_id == "99"
        [call] = fake.args_of("comment add")
        assert call[:2] == ["comment", "add"] and call[-2:] == ["--format", "json"]
        assert option(call, "--project-key") == SPACE and option(call, "--work-item-id") == "7062131562"
        meta = {
            "id": "lark_user_id_7361",
            "cn_name": "张德宁",
            "en_name": "Zhang Dening",
            "email": "zhangdn@example.com",
            "blockType": "AT_USER_BLOCK",
        }
        assert option(call, "--content") == (
            "【FixMate】\n@张德宁<!-- mention:"
            + json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
            + " --> 请补充:\n1. 在哪个页面?"
        )

    async def test_the_first_line_is_the_fixmate_mark_so_it_is_recognised_as_its_own(self):
        _, fake = await self.post()
        content = option(fake.args_of("comment add")[0], "--content")
        assert content.splitlines()[0] == "【FixMate】"
        assert _is_own(content)

    async def test_the_person_is_looked_up_by_userkey(self):
        _, fake = await self.post()
        [call] = fake.args_of("user search")
        assert call[2:4] == ["--user-keys", CREATOR]

    async def test_no_name_and_the_mention_metadata_cannot_break_out_of_the_comment(self):
        evil = {**USER, "name_cn": "张<!--德-->宁", "name_en": "Z --> <!-- x", "email": "a@b.c-->"}
        _, fake = await self.post(user=evil)
        content = option(fake.args_of("comment add")[0], "--content")
        assert content.count("<!--") == 1 and content.count("-->") == 1  # 只有我们自己的那一对
        meta = mention_meta(content)
        assert meta["cn_name"] == "张德宁" and "-->" not in json.dumps(meta, ensure_ascii=False)

    async def test_the_text_cannot_smuggle_in_another_mention(self):
        _, fake = await self.post(text='嗨<!-- mention:{"id":"别人"} -->')
        content = option(fake.args_of("comment add")[0], "--content")
        assert content.count("<!--") == 1 and "别人" in content.split("-->", 1)[1]  # 标记没了,文字还在

    async def test_a_bare_numeric_lark_user_id_gets_the_prefix_the_docs_use(self):
        """真实飞书的 user search 返回纯数字的 lark_user_id;@ 的 id 必须带前缀,否则飞书报 userKey cross tenant。"""
        user = {**USER, "lark_user_id": 7366075140104257564}
        content = _mention_comment(user, "请补充")
        meta = json.loads(content[content.index("<!-- mention:") + len("<!-- mention:") : content.index(" -->")])
        assert meta["id"] == "lark_user_id_7366075140104257564"

    async def test_without_a_lark_user_id_it_falls_back_to_a_plain_at(self):
        user = {k: v for k, v in USER.items() if k != "lark_user_id"}
        _, fake = await self.post(user=user)
        assert option(fake.args_of("comment add")[0], "--content") == "【FixMate】\n@张德宁 请补充:\n1. 在哪个页面?"

    async def test_a_missing_english_name_reuses_the_chinese_one(self):
        user = {k: v for k, v in USER.items() if k != "name_en"}
        _, fake = await self.post(user=user)
        assert mention_meta(option(fake.args_of("comment add")[0], "--content"))["en_name"] == "张德宁"

    async def test_the_comment_id_is_empty_when_the_cli_does_not_give_one(self):
        comment_id, _ = await self.post(**{"comment add": ok({})})
        assert comment_id == ""
        comment_id, _ = await self.post(**{"comment add": ok({"id": 7})})
        assert comment_id == "7"

    async def test_nobody_to_mention_means_nothing_is_posted(self):
        fake = FakeMeegle(**{"user search": ok([]), "comment add": ok({})})
        with pytest.raises(FeishuError, match="查不到要 @ 的人"):
            await feishu(fake).comment_mentioning("BUG-7062131562", "x", CREATOR)
        assert fake.args_of("comment add") == []

    async def test_a_defect_that_did_not_come_from_feishu_is_refused_before_any_call(self):
        fake = FakeMeegle()
        with pytest.raises(FeishuError, match="不是从飞书导入的"):
            await feishu(fake).comment_mentioning("SUG-1", "x", CREATOR)
        assert fake.calls == []

    async def test_a_failed_post_is_reported(self):
        fake = FakeMeegle(**{"user search": ok([USER]), "comment add": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await feishu(fake).comment_mentioning("BUG-7062131562", "x", CREATOR)


def _is_own(content: str) -> bool:
    from fix_mate.adapters.feishu import _is_useful_comment

    return not _is_useful_comment({"content": content})


class TestFetchThread:
    async def thread(self, *items, names=None):
        fake = FakeMeegle(
            **{
                "comment list": comments_page(*items),
                "user search": users(**(names or {"u1": "王若冲", "u2": "张德宁"})),
            }
        )
        return await feishu(fake).fetch_thread("BUG-7062131562"), fake

    async def test_each_comment_has_id_author_time_and_whether_it_is_fixmates_own(self):
        own = comment("【FixMate】\n@张德宁 请补充", creator="u1", created="2026-08-03 15:00:00", comment_id="c1")
        theirs = comment("在 iOS 上", creator="u2", created="2026-08-03 16:30:05", comment_id="c2")
        found, fake = await self.thread(theirs, own)  # 飞书给的顺序不一定是时间顺序
        assert [c.id for c in found] == ["c1", "c2"]
        a, b = found
        assert (a.author_key, a.author_name, a.is_own) == ("u1", "王若冲", True)
        assert (b.author_key, b.author_name, b.is_own, b.content) == ("u2", "张德宁", False, "在 iOS 上")
        assert (b.created_at.year, b.created_at.month, b.created_at.hour, b.created_at.minute) == (2026, 8, 16, 30)
        assert b.created_at.tzinfo is not None  # 带时区,才能和我们自己的时间比
        assert option(fake.args_of("comment list")[0], "--work-item-id") == "7062131562"

    async def test_own_comments_are_included_unlike_the_comments_for_the_ai(self):
        found, _ = await self.thread(comment("【FixMate】\n问题", comment_id="c1"), comment("回复", comment_id="c2"))
        assert [c.is_own for c in found] == [True, False]

    async def test_empty_comments_are_dropped_and_names_fall_back(self):
        found, _ = await self.thread(
            comment("  \n", comment_id="c1"), comment("有内容", creator="u9", comment_id="c2"), names={}
        )
        assert [(c.id, c.author_name) for c in found] == [("c2", "某位同事")]

    async def test_an_unparseable_time_is_none_not_an_error(self):
        found, _ = await self.thread(
            comment("x", created="昨天", comment_id="c1"), comment("y", created="", comment_id="c2")
        )
        assert [c.created_at for c in found] == [None, None]

    async def test_failing_to_look_up_names_does_not_lose_the_comments(self):
        fake = FakeMeegle(
            **{"comment list": comments_page(comment("回复")), "user search": CommandResult(1, "", "boom")}
        )
        found = await feishu(fake).fetch_thread("BUG-7062131562")
        assert [(c.content, c.author_name) for c in found] == [("回复", "某位同事")]

    async def test_a_failure_to_read_says_why(self):
        fake = FakeMeegle(**{"comment list": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await feishu(fake).fetch_thread("BUG-7062131562")

    async def test_the_comments_for_the_ai_are_unchanged(self):
        """fetch_comments 的行为不能因为新增了 fetch_thread 而变:跳过自己的和空的评论。"""
        fake = FakeMeegle(
            **{
                "comment list": comments_page(
                    comment("【FixMate】\nx", comment_id="c1"), comment("有用", comment_id="c2")
                ),
                "user search": users(u1="王若冲"),
            }
        )
        found = await feishu(fake).fetch_comments("BUG-7062131562")
        assert [c.content for c in found] == ["有用"]


def test_a_failure_reports_only_the_message_not_the_whole_json_with_logid():
    from fix_mate.adapters.feishu import _explain_failure
    from fix_mate.adapters.shell import CommandResult

    out = '{"data": null, "error": {"code": "SERVER_CALL_FAILED", "message": "error=ErrCrossTenant,cross tenant"}, "meta": {"logid": "x"}}'
    text = _explain_failure(CommandResult(1, out, ""))
    assert text == "飞书操作失败:error=ErrCrossTenant,cross tenant" and "logid" not in text


def work_item(status_name: str, operators: list[tuple[str, str]], *, others=True) -> dict:
    """`workitem get` 默认字段的返回(结构来自一次真实调用,内容精简):状态在 work_item_status,
    角色在 role_members[],经办人的 key 是 operator。"""
    roles = [{"key": "operator", "members": [{"key": k, "name": n} for k, n in operators], "name": "经办人"}]
    if others:
        roles.append({"key": "reporter", "members": [{"key": "u9", "name": "张德宁"}], "name": "报告人"})
    return {
        "work_item_attribute": {
            "work_item_status": {"key": status_name, "name": status_name},
            "role_members": roles,
        }
    }


class TestFetchStatus:
    async def status(self, detail, defect_id="BUG-7062131562"):
        fake = FakeMeegle(**{"workitem get": ok(detail)})
        return await feishu(fake).fetch_status(defect_id), fake

    async def test_it_reads_the_default_fields_of_this_one_defect(self):
        _, fake = await self.status(work_item("OPEN", [(ME, "王若冲")]))
        [call] = fake.args_of("workitem get")
        assert option(call, "--work-item-id") == "7062131562" and option(call, "--project-key") == SPACE
        assert "--fields" not in call  # 默认字段里就有状态和角色

    @pytest.mark.parametrize("name", ["OPEN", "需要更新资源", "REOPENED", "已修改未提交"])
    async def test_mine_and_pending_is_active(self, name):
        s, _ = await self.status(work_item(name, [(ME, "王若冲"), ("u2", "李四")]))
        assert (s.active, s.mine, s.status) == (True, True, name)
        assert s.assignees == ("王若冲", "李四")

    async def test_resolved_by_someone_else_says_who(self):
        s, _ = await self.status(work_item("RESOLVED", [("u2", "张三")]))
        assert s.active is False and s.mine is False
        assert s.reason() == "已被 张三 解决(状态 RESOLVED)"

    async def test_resolved_while_still_mine_is_not_active_either(self):
        s, _ = await self.status(work_item("RESOLVED", [(ME, "王若冲")]))
        assert s.active is False and s.mine is True and s.reason() == "已被解决(状态 RESOLVED)"

    async def test_closed(self):
        s, _ = await self.status(work_item("CLOSED", [(ME, "王若冲")]))
        assert s.active is False and s.reason() == "已关闭"

    async def test_reassigned_to_someone_else(self):
        s, _ = await self.status(work_item("OPEN", [("u3", "李四")]))
        assert s.active is False and s.mine is False and s.reason() == "已改派给 李四"

    async def test_other_status_and_no_assignee_are_explained(self):
        s, _ = await self.status(work_item("已终止", [(ME, "王若冲")]))
        assert s.active is False and s.reason() == "状态已变为 已终止"
        s, _ = await self.status(work_item("OPEN", [], others=False))
        assert s.active is False and s.reason() == "已不再分配给你"

    async def test_only_the_assignee_role_counts_not_the_reporter(self):
        detail = work_item("OPEN", [("u3", "李四")])
        detail["work_item_attribute"]["role_members"][1]["members"].append({"key": ME, "name": "王若冲"})
        s, _ = await self.status(detail)
        assert s.active is False  # 我是报告人,不是经办人

    async def test_an_unexpected_response_is_an_error_not_a_guess(self):
        with pytest.raises(FeishuError, match="没有返回"):
            await self.status({})

    async def test_a_failed_call_is_an_error(self):
        fake = FakeMeegle(**{"workitem get": CommandResult(1, "", "unreachable")})
        with pytest.raises(FeishuError, match="连不上飞书"):
            await feishu(fake).fetch_status("BUG-1")

    async def test_a_defect_that_did_not_come_from_feishu_is_refused_before_any_call(self):
        fake = FakeMeegle()
        with pytest.raises(FeishuError, match="不是从飞书导入的"):
            await feishu(fake).fetch_status("SUG-1098")
        assert fake.calls == []


# ---------------------------------------------------------------- 飞书里的图片和视频


FILE_URL = "https://project.feishu.cn/goapi/v5/platform/file/stream/download/"
ATTACHMENT_KEY = "multi_attachment"


def md(*images: str, text="现象:红点不消失") -> str:
    """真实的描述 markdown:图片是 `![](链接)<!-- image:{...} -->`。"""
    return text + "".join(f'\n![]({u})<!-- image:{{"width":1334}} -->\n' for u in images)


def attachments_result(*files: tuple[str, str]):
    """「多个附件」的查询结果:key 是下载链接,label 是文件名(真实结构)。"""
    value = {"key_label_value_list": [{"key": u, "label": n} for u, n in files]}
    fields = [
        {"key": "work_item_id", "value": {"long_value": 7062131562}, "value_type": "long_value"},
        {"key": ATTACHMENT_KEY, "value": value, "value_type": "key_label_value_list"},
    ]
    return result({"moql_field_list": fields})


def description_get(markdown: str):
    return lambda args: ok({"work_item_fields": [{"key": "description", "name": "任务描述", "value": markdown}]})


class MediaMeegle(FakeMeegle):
    """在 FakeMeegle 上加 `attachment +download`:按链接给出文件内容(写到 --output),没登记的链接下载失败。"""

    def __init__(self, *, markdown="", files=(), contents: dict[str, bytes] | None = None, names=None, **responses):
        self.contents = contents or {}
        self.names = names or {}  # 下载结果里的文件名(真实的会给,如 christmas_cheer.png)
        super().__init__(
            **{
                "workitem get": description_get(markdown),
                "workitem query": ok(attachments_result(*files)),
                "attachment +download": self._download,
                **responses,
            }
        )

    def _download(self, args):
        content = self.contents.get(args[2])
        if content is None:
            return CommandResult(1, "", '{"error":{"code":"x","message":"下载失败了"}}')
        Path(option(args, "--output")).write_bytes(content)
        name = self.names.get(args[2], "x")
        return ok({"path": option(args, "--output"), "size": len(content), "name": name, "mime_type": "x/y"})

    def downloads(self) -> list[str]:
        return [c[2] for c in self.args_of("attachment +download")]


def media_feishu(fake: FakeMeegle, tmp_path) -> FeishuProject:
    return FeishuProject(
        space=lambda: "TP项目管理", projects=lambda: ["TP1"], runner=fake, media_dir=tmp_path / "media"
    )


class TestFetchMedia:
    """AI 处理缺陷时要看的图片:描述里内嵌的、「多个附件」里的;视频只记名字。规矩见 services/media.py。"""

    async def test_description_images_are_found_in_the_markdown_and_downloaded(self, tmp_path):
        u1, u2 = FILE_URL + "tok1", FILE_URL + "tok2"
        fake = MediaMeegle(markdown=md(u1, u2), contents={u1: PNG, u2: JPEG})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["描述图 1", "描述图 2"]
        assert [i.path.suffix for i in found.images] == [".png", ".jpg"]  # 扩展名由文件头决定
        assert all(i.path.is_file() and i.path.parent == tmp_path / "media" / "BUG-7062131562" for i in found.images)
        assert (found.failed, found.skipped, found.videos, found.others) == (0, 0, (), ())

    async def test_the_commands_have_the_verified_shape(self, tmp_path):
        url = FILE_URL + "tok1"
        fake = MediaMeegle(markdown=md(url), contents={url: PNG})
        await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        [get] = fake.args_of("workitem get")
        assert option(get, "--fields") == '["description"]' and option(get, "--work-item-id") == "7062131562"
        [download] = fake.args_of("attachment +download")
        assert download[2] == url and option(download, "--project-key") == SPACE
        assert option(download, "--work-item-id") == "7062131562" and "--output" in download
        assert option(download, "--format") == "json"
        assert fake.timeouts[fake.calls.index(download)] == 120  # 图片可能几 MB,比普通调用等得久

    async def test_only_the_feishu_project_host_is_downloaded(self, tmp_path):
        good = FILE_URL + "ok"
        evil = [
            "https://evil.example.com/a.png",
            "http://project.feishu.cn/a.png",  # 不是 https
            "https://project.feishu.cn.evil.com/a.png",
            "https://project.feishu.cn@evil.com/a.png",
            "https://evilproject.feishu.cn/a.png",
            "file:///etc/passwd",
        ]
        fake = MediaMeegle(markdown=md(*evil, good), contents={good: PNG})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert fake.downloads() == [good] and [i.label for i in found.images] == ["描述图 1"]
        assert found.failed == 0  # 被忽略的链接不算失败

    async def test_links_that_are_not_images_are_ignored(self, tmp_path):
        url = FILE_URL + "tok"
        fake = MediaMeegle(
            markdown=f"[文档]({url}) 和 {url} 还有 ![](  {url}  ) 和 ![](  {url}  )", contents={url: PNG}
        )
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert len(found.images) == 1 and fake.downloads() == [url]  # 只认 ![](…),同一链接去重

    async def test_attachments_are_classified_by_the_file_name_extension(self, tmp_path):
        png, jpg = FILE_URL + "a", FILE_URL + "b"
        files = [
            (png, "截图.PNG"),
            (jpg, "b.jpeg"),
            (FILE_URL + "v1", "IMG_8460.MP4"),
            (FILE_URL + "v2", "录屏.mov"),
            (FILE_URL + "o1", "日志.zip"),
            (FILE_URL + "o2", "照片.heic"),
            (FILE_URL + "o3", "没有扩展名"),
        ]
        fake = MediaMeegle(files=files, contents={png: PNG, jpg: JPEG})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["截图.PNG", "b.jpeg"]
        assert found.videos == ("IMG_8460.MP4", "录屏.mov") and found.others == ("日志.zip", "照片.heic", "没有扩展名")
        assert fake.downloads() == [png, jpg]  # 视频和其它不下载
        mql = option(fake.args_of("workitem query")[0], "--mql")
        assert (
            f"`{ATTACHMENT_KEY}`" in mql and "`work_item_id` = 7062131562" in mql and f"FROM `{SPACE}`.`issue`" in mql
        )

    async def test_description_images_come_first_and_the_same_link_is_not_downloaded_twice(self, tmp_path):
        d, a = FILE_URL + "d", FILE_URL + "a"
        fake = MediaMeegle(markdown=md(d), files=[(a, "x.png"), (d, "同一张.png")], contents={d: PNG, a: JPEG})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["描述图 1", "x.png"] and fake.downloads() == [d, a]

    async def test_a_file_that_is_not_an_image_is_discarded_and_counted_as_failed(self, tmp_path):
        url = FILE_URL + "fake"
        fake = MediaMeegle(files=[(url, "x.png")], contents={url: b"<html>login</html>"})  # 扩展名骗人
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert found.images == () and found.failed == 1
        assert list((tmp_path / "media" / "BUG-7062131562").iterdir()) == []  # 没留下任何文件

    async def test_an_oversized_image_is_discarded(self, tmp_path):
        url = FILE_URL + "big"
        fake = MediaMeegle(files=[(url, "big.png")], contents={url: PNG + b"\0" * (8 * 1024 * 1024)})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert found.images == () and found.failed == 1
        assert list((tmp_path / "media" / "BUG-7062131562").iterdir()) == []

    async def test_at_most_eight_images_and_the_rest_are_counted_as_skipped(self, tmp_path):
        urls = [FILE_URL + f"t{n}" for n in range(11)]
        fake = MediaMeegle(
            markdown=md(*urls[:3]),
            files=[(u, f"{n}.png") for n, u in enumerate(urls[3:])],
            contents={u: PNG for u in urls},
        )
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert len(found.images) == 8 and found.skipped == 3 and found.failed == 0
        assert fake.downloads() == urls[:8]  # 描述里的优先,超出的不下载

    async def test_a_failed_download_is_counted_and_never_raised(self, tmp_path):
        ok_url, bad = FILE_URL + "ok", FILE_URL + "bad"
        fake = MediaMeegle(files=[(bad, "bad.png"), (ok_url, "ok.png")], contents={ok_url: PNG})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["ok.png"] and found.failed == 1  # 失败的不影响后面的

    async def test_a_download_that_times_out_or_loses_the_login_is_just_a_failure(self, tmp_path):
        url = FILE_URL + "slow"
        for response in (CommandTimeout("x"), CommandResult(1, "", "no local token")):
            fake = MediaMeegle(files=[(url, "a.png")], **{"attachment +download": response})
            found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
            assert found.failed == 1 and found.images == ()

    async def test_an_image_already_in_the_cache_is_not_downloaded_again(self, tmp_path):
        url = FILE_URL + "tok"
        fake = MediaMeegle(files=[(url, "a.png")], contents={url: PNG})
        feishu_ = media_feishu(fake, tmp_path)
        first = await feishu_.fetch_media("BUG-7062131562")
        second = await feishu_.fetch_media("BUG-7062131562")
        assert fake.downloads() == [url] and second.images == first.images

    async def test_a_corrupt_cache_file_is_downloaded_again(self, tmp_path):
        url = FILE_URL + "tok"
        fake = MediaMeegle(files=[(url, "a.png")], contents={url: PNG})
        feishu_ = media_feishu(fake, tmp_path)
        [image] = (await feishu_.fetch_media("BUG-7062131562")).images
        image.path.write_bytes(b"broken")
        [again] = (await feishu_.fetch_media("BUG-7062131562")).images
        assert fake.downloads() == [url, url] and again.path.read_bytes() == PNG

    async def test_nothing_in_feishu_is_an_empty_result(self, tmp_path):
        fake = MediaMeegle(markdown="只有文字", **{"workitem query": ok(result())})
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert found.empty and fake.downloads() == []

    async def test_a_space_without_the_attachment_field_just_has_no_attachments(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "tests.test_feishu.ISSUE_FIELDS", [f for f in ISSUE_FIELDS if f["field_key"] != ATTACHMENT_KEY]
        )
        fake = MediaMeegle(markdown="x")
        found = await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")
        assert found.empty and fake.args_of("workitem query") == []

    async def test_the_attachment_field_is_optional_for_importing_defects(self):
        fake = FakeMeegle()
        assert [d.id for d in await feishu(fake).fetch_assigned()] == ["BUG-7062131562"]
        mql = option(fake.args_of("workitem query")[0], "--mql")
        assert ATTACHMENT_KEY not in mql  # 导入缺陷时不读附件

    async def test_without_a_cache_dir_images_cannot_be_kept_and_are_counted_as_failed(self):
        url = FILE_URL + "tok"
        fake = MediaMeegle(markdown=md(url), contents={url: PNG})
        found = await feishu(fake).fetch_media("BUG-7062131562")
        assert found.failed == 1 and fake.downloads() == []

    async def test_a_defect_that_did_not_come_from_feishu_has_no_media_and_no_calls(self, tmp_path):
        fake = MediaMeegle()
        assert (await media_feishu(fake, tmp_path).fetch_media("SUG-1103")).empty and fake.calls == []

    async def test_not_being_able_to_read_the_description_raises_with_the_reason(self, tmp_path):
        fake = MediaMeegle(**{"workitem get": CommandResult(1, "", "no local token")})
        with pytest.raises(FeishuError, match="还没有登录"):
            await media_feishu(fake, tmp_path).fetch_media("BUG-7062131562")


class TestCommentImages:
    """评论里的截图(真实飞书验证过:评论内容是 markdown `![](链接)<!-- 编号 -->`,链接能下载)要读给 AI 看。"""

    def feishu_with(self, tmp_path, comments, *, contents=None, markdown="", **extra):
        fake = MediaMeegle(
            markdown=markdown,
            contents=contents or {},
            **{"comment list": comments_page(*comments), "user search": users(u1="张三"), **extra},
        )
        return media_feishu(fake, tmp_path), fake

    async def test_an_image_only_comment_becomes_a_placeholder_and_the_image_is_downloaded(self, tmp_path):
        url = FILE_URL + "tok1"
        real = f"![]({url})<!-- 94F2DFBD-1772-4542-80E0-7C47071EE519 -->\n"  # 真实评论的形状
        feishu_, fake = self.feishu_with(tmp_path, [comment(real)], contents={url: PNG})
        [c] = await feishu_.fetch_comments("BUG-7062131562")
        assert c.content == "[截图:评论图 1]" and url not in c.content and "94F2DFBD" not in c.content
        found = await feishu_.fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["评论图 1"] and found.images[0].path.read_bytes() == PNG
        assert fake.downloads() == [url]

    async def test_text_is_kept_next_to_the_image(self, tmp_path):
        url = FILE_URL + "tok1"
        feishu_, _ = self.feishu_with(
            tmp_path, [comment(f"点开就这样\n![]({url})<!-- x -->\n再没别的了")], contents={url: PNG}
        )
        [c] = await feishu_.fetch_comments("BUG-7062131562")
        assert c.content == "点开就这样\n[截图:评论图 1]\n再没别的了"

    async def test_numbers_follow_time_order_and_match_between_comments_and_images(self, tmp_path):
        a, b = FILE_URL + "a", FILE_URL + "b"
        comments = [  # 飞书返回的顺序和时间顺序不一样
            comment(f"![]({b})", created="2026-08-03 16:00:00", comment_id="c2"),
            comment(f"![]({a})", created="2026-08-03 15:00:00", comment_id="c1"),
        ]
        feishu_, _ = self.feishu_with(tmp_path, comments, contents={a: PNG, b: JPEG})
        texts = [c.content for c in await feishu_.fetch_comments("BUG-7062131562")]
        assert texts == ["[截图:评论图 1]", "[截图:评论图 2]"]  # 早的是 1
        found = await feishu_.fetch_media("BUG-7062131562")
        assert [(i.label, i.path.suffix) for i in found.images] == [("评论图 1", ".png"), ("评论图 2", ".jpg")]

    async def test_the_same_image_in_two_comments_is_one_image(self, tmp_path):
        url = FILE_URL + "same"
        comments = [
            comment(f"![]({url})", comment_id="c1"),
            comment(f"又一次 ![]({url})", created="2026-08-03 16:00:00", comment_id="c2"),
        ]
        feishu_, fake = self.feishu_with(tmp_path, comments, contents={url: PNG})
        texts = [c.content for c in await feishu_.fetch_comments("BUG-7062131562")]
        assert texts == ["[截图:评论图 1]", "又一次 [截图:评论图 1]"]
        assert len((await feishu_.fetch_media("BUG-7062131562")).images) == 1 and fake.downloads() == [url]

    async def test_description_images_come_first_then_comment_images(self, tmp_path):
        d, c = FILE_URL + "desc", FILE_URL + "cmt"
        feishu_, _ = self.feishu_with(tmp_path, [comment(f"![]({c})")], contents={d: PNG, c: JPEG}, markdown=md(d))
        found = await feishu_.fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["描述图 1", "评论图 1"]

    async def test_a_link_outside_feishu_is_not_downloaded_and_says_so(self, tmp_path):
        evil = "https://evil.example.com/a.png"
        feishu_, fake = self.feishu_with(tmp_path, [comment(f"![]({evil})")])
        [c] = await feishu_.fetch_comments("BUG-7062131562")
        assert "未读取" in c.content and evil not in c.content
        assert (await feishu_.fetch_media("BUG-7062131562")).empty and fake.downloads() == []

    async def test_unreadable_comments_do_not_cost_the_description_images(self, tmp_path):
        d = FILE_URL + "desc"
        feishu_, _ = self.feishu_with(
            tmp_path, [], contents={d: PNG}, markdown=md(d), **{"comment list": CommandResult(1, "", "boom")}
        )
        found = await feishu_.fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["描述图 1"]


class TestCommentAttachments:
    """以附件形式发的评论文件。真实形状(BUG-7207896569):带附件发的评论被飞书拆成两条,
    一条文字「活动截图」,一条 content 为空、只有 file_url;下载结果里有文件名(christmas_cheer.png)。"""

    def feishu_with(self, tmp_path, comments, **kw):
        fake = MediaMeegle(**{"comment list": comments_page(*comments), "user search": users(u1="张三"), **kw})
        return media_feishu(fake, tmp_path), fake

    async def test_an_attachment_only_comment_is_not_dropped_and_its_image_is_read(self, tmp_path):
        url = FILE_URL + "att1"
        comments = [
            comment("活动截图\n", created="2026-12-14 18:38:06", comment_id="c1"),
            comment("", file_url=url, created="2026-12-14 18:38:06", comment_id="c2"),
        ]
        feishu_, _ = self.feishu_with(tmp_path, comments, contents={url: PNG}, names={url: "christmas_cheer.png"})
        texts = [c.content for c in await feishu_.fetch_comments("BUG-7062131562")]
        assert texts == ["活动截图", "[附件:评论附件 1]"]
        found = await feishu_.fetch_media("BUG-7062131562")
        assert [i.label for i in found.images] == ["评论附件 1"] and found.images[0].path.read_bytes() == PNG
        assert (found.videos, found.others, found.failed) == ((), (), 0)

    async def test_a_video_attachment_is_named_not_kept_and_not_downloaded_again(self, tmp_path):
        url = FILE_URL + "vid"
        feishu_, fake = self.feishu_with(
            tmp_path,
            [comment("", file_url=url)],
            contents={url: b"\x00\x00\x00\x18ftypmp42" + b"\0" * 64},
            names={url: "bug.mp4"},
        )
        found = await feishu_.fetch_media("BUG-7062131562")
        assert found.images == () and found.videos == ("评论附件 1(bug.mp4)",) and found.failed == 0
        assert not list((tmp_path / "media" / "BUG-7062131562").glob("*.part"))  # 临时文件没留下
        again = await feishu_.fetch_media("BUG-7062131562")
        assert again.videos == found.videos and fake.downloads() == [url]  # 第二次靠标记,没有再下载

    async def test_other_files_are_listed_by_name(self, tmp_path):
        url = FILE_URL + "log"
        feishu_, _ = self.feishu_with(
            tmp_path, [comment("", file_url=url)], contents={url: b"hello"}, names={url: "run.log"}
        )
        found = await feishu_.fetch_media("BUG-7062131562")
        assert found.others == ("评论附件 1(run.log)",) and found.videos == ()

    async def test_a_failed_download_is_counted_and_retried_next_time(self, tmp_path):
        url = FILE_URL + "gone"
        feishu_, fake = self.feishu_with(tmp_path, [comment("", file_url=url)], contents={})  # 下载会失败
        assert (await feishu_.fetch_media("BUG-7062131562")).failed == 1
        assert (await feishu_.fetch_media("BUG-7062131562")).failed == 1 and len(fake.downloads()) == 2  # 失败不记标记

    async def test_a_picture_with_an_image_name_but_wrong_content_is_a_failure_not_a_video(self, tmp_path):
        url = FILE_URL + "fake"
        feishu_, _ = self.feishu_with(
            tmp_path, [comment("", file_url=url)], contents={url: b"not an image"}, names={url: "a.png"}
        )
        found = await feishu_.fetch_media("BUG-7062131562")
        assert found.images == () and found.videos == () and found.failed == 1

    async def test_inline_screenshots_and_attachments_are_numbered_separately(self, tmp_path):
        inline, att = FILE_URL + "inline", FILE_URL + "att"
        comments = [
            comment(f"![]({inline})", created="2026-12-14 18:00:00", comment_id="c1"),
            comment("", file_url=att, created="2026-12-14 18:30:00", comment_id="c2"),
        ]
        feishu_, _ = self.feishu_with(tmp_path, comments, contents={inline: PNG, att: JPEG}, names={att: "b.jpg"})
        texts = [c.content for c in await feishu_.fetch_comments("BUG-7062131562")]
        assert texts == ["[截图:评论图 1]", "[附件:评论附件 1]"]
        assert [i.label for i in (await feishu_.fetch_media("BUG-7062131562")).images] == ["评论图 1", "评论附件 1"]

    async def test_an_own_fixmate_comment_is_still_skipped_even_with_a_file(self, tmp_path):
        feishu_, _ = self.feishu_with(tmp_path, [comment("【FixMate】\n@张三 请补充", file_url=FILE_URL + "x")])
        assert await feishu_.fetch_comments("BUG-7062131562") == []


STORY_VERSION_FIELD = {"field_key": "field_60a893", "field_name": "规划版本", "field_type": "multi_select"}


class TestRequirementPlanningVersion:
    """真实数据:缺陷自己的「规划版本」在有关联需求时常常是空的,缺陷页上看到的「关联需求的规划版本」
    (如 (Journey)12.14-12.18发版计划)在需求上。清单筛选里输入 12.14 找不到这周的缺陷,就是因为只读了缺陷自己的。"""

    def meta_fields(self, args):
        if "story" in args:
            return ok({"list": [STORY_PROJECT_FIELD, STORY_VERSION_FIELD], "pagination": {"has_more": False}})
        return ok({"list": ISSUE_FIELDS, "pagination": {"has_more": False}})

    def story(self, version):
        fields = [{"key": "field_b1035c", "name": "所属项目", "value": {"id": 1, "name": "TP1"}}]
        if version is not None:
            fields.append({"key": "field_60a893", "name": "规划版本", "value": version})
        return lambda args: ok({"work_item_fields": fields})

    async def fetch(self, own_version, story_version):
        fake = FakeMeegle(
            **{
                "workitem meta-fields": self.meta_fields,
                "workitem get": self.story(story_version),
                "workitem query": ok(result(row(story=(111, "需求"), version=own_version))),
            }
        )
        return await feishu(fake).fetch_assigned(), fake

    async def test_the_requirements_planning_version_fills_an_empty_one(self):
        defects, fake = await self.fetch(None, [{"id": 1, "name": "(Journey)12.14-12.18发版计划"}])
        assert defects[0].version == "(Journey)12.14-12.18发版计划"
        gets = [c for c in fake.args_of("workitem get") if "--fields" in c]
        assert json.loads(option(gets[0], "--fields")) == ["field_b1035c", "field_60a893"]  # 一次查完两个字段

    async def test_the_defects_own_version_wins(self):
        defects, _ = await self.fetch("(TP1)12.9-12.13发版计划", [{"id": 1, "name": "(Journey)12.14-12.18发版计划"}])
        assert defects[0].version == "(TP1)12.9-12.13发版计划"

    async def test_no_version_anywhere_is_empty(self):
        defects, _ = await self.fetch(None, None)
        assert defects[0].version == ""
