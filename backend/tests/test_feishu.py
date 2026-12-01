"""飞书适配器的测试:用假的 meegle 命令输出,不联网、不需要安装 meegle。

注意:meegle 返回的 JSON 结构在官方资料里没有完整示例,这里的假输出是按资料推断的。
第一次用真实飞书联调时,要拿真实输出核对这些假设(见 docs/design.md 的飞书一节)。
"""

import json

import pytest

from fix_mate.adapters.feishu import FeishuError, FeishuProject, _build_query
from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout

PROJECT = {"project_key": "tp000", "name": "TP项目管理"}
FIELDS = [
    {"field_key": "name", "field_name": "缺陷名称"},
    {"field_key": "description", "field_name": "缺陷描述"},
    {"field_key": "issue_type", "field_name": "缺陷类型"},
    {"field_key": "priority", "field_name": "优先级"},
    {"field_key": "related_story", "field_name": "关联需求"},
    {"field_key": "story_project", "field_name": "关联需求的所属项目"},
    {"field_key": "story_version", "field_name": "关联需求的规划版本"},
    {"field_key": "version_no", "field_name": "版本号"},
    {"field_key": "reporter_f", "field_name": "报告人"},
    {"field_key": "resolve_status", "field_name": "Resolve状态"},
]
ROW = {
    "work_item_id": 7062131562,
    "created_at": 1785400000000,
    "name": "【前妻】以后改,连续合成两个最高级物品",
    "description": "【现象】剧情和砸冰块同时出现",
    "issue_type": {"label": "Bug"},
    "priority": {"label": "Major"},
    "related_story": "【TP1】赛季29",
    "story_project": {"label": "TP1"},
    "story_version": "(TP1)7.27-7.31发版计划",
    "version_no": "225242",
    "reporter_f": {"name_cn": "张德宁"},
}


def ok(data) -> CommandResult:
    return CommandResult(0, json.dumps(data, ensure_ascii=False), "")


class FakeMeegle:
    """按命令的前两个词返回预设的输出,并记录每次调用。"""

    def __init__(self, **responses):
        self.calls: list[list[str]] = []
        self.responses: dict[str, object] = {
            "project search": ok({"list": [PROJECT]}),
            "user me": ok({"user_key": "u123"}),
            "workitem meta-fields": ok({"list": FIELDS}),
            "workitem meta-roles": ok({"list": [{"role_name": "经办人", "role_id": "operator"}]}),
            "workitem query": ok({"list": [{"count": 1, "group_infos": [{"group_id": "1"}]}], "session_id": "s1"}),
            **responses,
        }

    async def __call__(self, args: list[str], timeout: float) -> CommandResult:
        self.calls.append(args)
        response = self.responses.get(" ".join(args[:2]), CommandResult(1, "", f"unexpected: {args}"))
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(args)
        return response  # type: ignore[return-value]

    def commands(self) -> list[str]:
        return [" ".join(c[:2]) for c in self.calls]

    def args_of(self, command: str) -> list[list[str]]:
        return [c for c in self.calls if " ".join(c[:2]) == command]


def feishu(fake: FakeMeegle, space="TP项目管理") -> FeishuProject:
    return FeishuProject(space=lambda: space, runner=fake)


def with_rows(*rows, count=None) -> dict:
    return {
        "workitem query": lambda args: ok(
            {"list": [{"count": count or len(rows), "group_infos": [{"group_id": "1"}]}], "session_id": "s1"}
            if "--mql" in args
            else {}
        )
    }


class TestQuery:
    def test_matches_the_pending_view_and_never_reads_everything(self):
        mql = _build_query("tp000", {"name": "name"}, "__经办人", "u123")
        assert "array_contains(`__经办人`, '<id:u123>')" in mql
        for status in ("OPEN", "需要更新资源", "REOPENED", "已修改未提交"):
            assert f"'{status}'" in mql
        assert "RESOLVED" not in mql and "CLOSED" not in mql  # 不含已处理完的

    async def test_field_keys_come_from_metadata_not_from_guessing(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        query = fake.args_of("workitem query")[0]
        mql = query[query.index("--mql") + 1]
        assert "`story_project`" in mql and "`issue_type`" in mql  # 用的是元数据里的真实 key

    async def test_every_call_asks_for_json(self):
        fake = FakeMeegle()
        await feishu(fake).fetch_assigned()
        assert all(c[-2:] == ["--format", "json"] for c in fake.calls)

    async def test_metadata_is_fetched_once(self):
        fake = FakeMeegle()
        f = feishu(fake)
        await f.fetch_assigned()
        await f.fetch_assigned()
        assert len(fake.args_of("workitem meta-fields")) == 1 and len(fake.args_of("project search")) == 1


class TestMapping:
    async def test_a_defect_is_mapped_with_its_project(self):
        fake = FakeMeegle(**{"workitem query": ok({"list": [ROW, {"count": 1, "group_infos": [{"group_id": "1"}]}]})})
        fake.responses["workitem query"] = ok({"list": [{**ROW}]})
        defects = await feishu(fake).fetch_assigned()
        assert len(defects) == 1
        d = defects[0]
        assert d.id == "BUG-7062131562" and d.project == "TP1" and d.state == "queued"
        assert (d.type, d.priority, d.reporter) == ("Bug", "Major", "张德宁")
        assert d.requirement == "【TP1】赛季29" and d.version == "(TP1)7.27-7.31发版计划"
        assert d.created_at.year == 2026

    async def test_a_defect_without_a_requirement_has_no_project(self):
        row = {**ROW, "related_story": None, "story_project": None}
        fake = FakeMeegle(**{"workitem query": ok({"list": [row]})})
        assert (await feishu(fake).fetch_assigned())[0].project is None

    async def test_unsupported_types_and_priorities_are_skipped_not_fatal(self):
        bad_type = {**ROW, "work_item_id": 1, "issue_type": {"label": "优化"}}
        bad_priority = {**ROW, "work_item_id": 2, "priority": {"label": "P0"}}
        fake = FakeMeegle(**{"workitem query": ok({"list": [bad_type, bad_priority, ROW]})})
        assert [d.id for d in await feishu(fake).fetch_assigned()] == ["BUG-7062131562"]

    async def test_a_row_may_carry_fields_as_a_list(self):
        row = {"work_item_id": 9, "created_at": 1785400000000, "fields": [
            {"field_key": "name", "field_value": "标题"},
            {"field_key": "issue_type", "field_value": {"label": "历史遗留问题"}},
            {"field_key": "priority", "field_value": {"label": "Minor"}},
            {"field_key": "reporter_f", "field_value": {"name_cn": "李辰"}},
        ]}  # fmt: skip
        fake = FakeMeegle(**{"workitem query": ok({"list": [row]})})
        d = (await feishu(fake).fetch_assigned())[0]
        assert (d.title, d.type, d.priority, d.reporter) == ("标题", "历史遗留问题", "Minor", "李辰")


class TestPaging:
    async def test_all_pages_are_fetched_with_the_session(self):
        def respond(args):
            if "--mql" in args:  # 首页:带总数、分组和 session_id
                return ok({"list": [{"count": 120, "group_infos": [{"group_id": "7"}]}], "session_id": "sess"})
            page = json.loads(args[args.index("--group-pagination-list") + 1])[0]["page_num"]
            return ok({"list": [{**ROW, "work_item_id": 100 + page}]})  # 翻页:只有数据行

        fake = FakeMeegle(**{"workitem query": respond})
        defects = await feishu(fake).fetch_assigned()
        queries = fake.args_of("workitem query")
        assert len(queries) == 3  # 120 条 = 3 页(每页 50)
        assert "--mql" not in queries[1] and queries[1][queries[1].index("--session-id") + 1] == "sess"
        assert json.loads(queries[2][queries[2].index("--group-pagination-list") + 1]) == [
            {"group_id": "7", "page_num": 3}
        ]
        assert {d.id for d in defects} == {"BUG-102", "BUG-103"}  # 第 2、3 页的数据


class TestSpace:
    async def test_unknown_space(self):
        fake = FakeMeegle(**{"project search": ok({"list": []})})
        with pytest.raises(FeishuError, match="找不到飞书空间「TP项目管理」"):
            await feishu(fake).fetch_assigned()

    async def test_ambiguous_space_is_never_guessed(self):
        """没有名称完全一致的,又匹配到多个:不猜,让用户写准确。"""
        fake = FakeMeegle(**{"project search": ok({"list": [
            {"project_key": "a", "name": "TP项目管理-海外"}, {"project_key": "b", "name": "TP项目管理-国内"},
        ]})})  # fmt: skip
        with pytest.raises(FeishuError, match="匹配到多个"):
            await feishu(fake).fetch_assigned()
        assert fake.args_of("workitem query") == []  # 没有往下查

    async def test_an_exact_name_wins_over_partial_matches(self):
        fake = FakeMeegle(**{"project search": ok({"list": [{"project_key": "x", "name": "TP项目管理2"}, PROJECT]})})
        await feishu(fake).fetch_assigned()
        assert (
            fake.args_of("workitem meta-fields")[0][fake.args_of("workitem meta-fields")[0].index("--project-key") + 1]
            == "tp000"
        )

    async def test_no_space_configured(self):
        with pytest.raises(FeishuError, match="还没有设置飞书空间"):
            await feishu(FakeMeegle(), space="").fetch_assigned()

    async def test_missing_required_fields(self):
        fake = FakeMeegle(**{"workitem meta-fields": ok({"list": [{"field_key": "name", "field_name": "缺陷名称"}]})})
        with pytest.raises(FeishuError, match="找不到这些字段"):
            await feishu(fake).fetch_assigned()

    async def test_missing_assignee_role(self):
        fake = FakeMeegle(**{"workitem meta-roles": ok({"list": [{"role_name": "报告人"}]})})
        with pytest.raises(FeishuError, match="找不到角色「经办人」"):
            await feishu(fake).fetch_assigned()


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
        result = await feishu(fake).check()
        assert result.status == "ok" and "TP项目管理" in result.detail

    async def test_not_logged_in(self):
        fake = FakeMeegle(**{"auth status": ok({"authenticated": False, "reason": "no local token"})})
        result = await feishu(fake).check()
        assert result.status == "failed" and "meegle auth login" in result.detail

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


TRANSITIONS = {"connections": [
    {"source_state_key": "OPEN", "target_state_key": "RESOLVED", "transition_id": 55},
    {"source_state_key": "OPEN", "target_state_key": "NEED_RES", "transition_id": 56},
]}  # fmt: skip


def get_status(label):
    return ok({"work_item_status": {"label": label}})


class TestMarkResolved:
    async def test_transitions_with_the_required_resolve_reason(self):
        fake = FakeMeegle(**{
            "workitem get": get_status("OPEN"),
            "workflow list-state-transitions": ok(TRANSITIONS),
            "workflow transition-state": ok({}),
        })  # fmt: skip
        await feishu(fake).mark_resolved("BUG-7062131562")
        call = fake.args_of("workflow transition-state")[0]
        assert call[call.index("--work-item-id") + 1] == "7062131562"  # 回写的是飞书自己的 ID
        assert call[call.index("--transition-id") + 1] == "55"
        assert json.loads(call[call.index("--fields") + 1]) == [
            {"field_key": "resolve_status", "field_value": "已解决"}
        ]

    async def test_already_resolved_is_a_success_and_writes_nothing(self):
        fake = FakeMeegle(**{"workitem get": get_status("RESOLVED")})
        await feishu(fake).mark_resolved("BUG-1")
        assert "workflow transition-state" not in fake.commands()

    async def test_no_way_to_resolve_explains_why(self):
        fake = FakeMeegle(**{
            "workitem get": get_status("CLOSED"),
            "workflow list-state-transitions": ok({"connections": []}),
        })  # fmt: skip
        with pytest.raises(FeishuError, match="不能流转到 RESOLVED"):
            await feishu(fake).mark_resolved("BUG-1")
        assert "workflow transition-state" not in fake.commands()

    async def test_a_defect_that_did_not_come_from_feishu_is_refused_before_any_call(self):
        fake = FakeMeegle()
        with pytest.raises(FeishuError, match="不是从飞书导入的"):
            await feishu(fake).mark_resolved("BUG-abc")
        with pytest.raises(FeishuError, match="不是从飞书导入的"):
            await feishu(fake).comment("X-1", "#1")
        assert fake.calls == []  # 一条命令都没有发出

    async def test_a_failed_transition_is_reported(self):
        fake = FakeMeegle(**{
            "workitem get": get_status("OPEN"),
            "workflow list-state-transitions": ok(TRANSITIONS),
            "workflow transition-state": CommandResult(1, "", "required field missing"),
        })  # fmt: skip
        with pytest.raises(FeishuError, match="required field missing"):
            await feishu(fake).mark_resolved("BUG-1")


class TestComment:
    async def test_writes_the_version_tag(self):
        fake = FakeMeegle(**{"comment add": ok({})})
        await feishu(fake).comment("BUG-7062131562", "#3.8.0.2401")
        call = fake.args_of("comment add")[0]
        assert call[call.index("--work-item-id") + 1] == "7062131562"
        assert call[call.index("--content") + 1] == "#3.8.0.2401"
