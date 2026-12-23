"""契约测试:Python 模型的字段必须和前端 `web/src/types/` 里的 TypeScript 类型一致。

前后端各写一份类型,最容易悄悄跑偏。这里直接读 TypeScript 源文件比对,任何一边改了字段,这个测试就会失败。
"""

import re
import typing
from pathlib import Path

import pytest

from fix_mate.domain import models as m
from fix_mate.domain import stats as st
from fix_mate.domain.claude_catalog import ClaudeChoice, ClaudeOptions
from fix_mate.domain.settings import AppSettings, Checks, GitProject, ProjectWorkspaceState, SetupState, WorkspaceState

TYPES_DIR = Path(__file__).parents[2] / "web" / "src" / "types"


def _ts(file: str) -> str:
    return (TYPES_DIR / file).read_text()


def ts_interface(file: str, name: str) -> dict[str, bool]:
    """TypeScript 接口的字段:{字段名: 是否可选}。只看顶层字段(缩进 2 格)。"""
    body = re.search(rf"export interface {name}\s*\{{(.*?)^\}}", _ts(file), re.S | re.M)
    assert body, f"在 {file} 里没找到接口 {name}"
    text = re.sub(r"/\*\*.*?\*/", "", body.group(1), flags=re.S)
    text = re.sub(r"//.*", "", text)
    return {f.group(1): bool(f.group(2)) for f in re.finditer(r"^ {2}(\w+)(\?)?:", text, re.M)}


def py_model(model: type[m.BaseModel]) -> dict[str, bool]:
    """Python 模型的字段:{JSON 字段名: 是否可选}。

    「可选」指输出时字段可以不存在(默认值是 None,序列化时被去掉)。有非空默认值的字段总会输出,
    在 TypeScript 里是必填的。
    """
    return {(f.alias or n): (not f.is_required() and f.default is None) for n, f in model.model_fields.items()}


def ts_union(file: str, name: str) -> set[str]:
    """TypeScript 字面量联合类型的取值。"""
    body = re.search(rf"export type {name} =(.*?)(?=\n\n|\nexport|\n/\*\*|\Z)", _ts(file), re.S)
    assert body, f"在 {file} 里没找到类型 {name}"
    return set(re.findall(r"'([^']+)'", re.sub(r"//.*", "", body.group(1))))


def ts_variants(file: str, name: str, tag: str) -> dict[str, dict[str, bool]]:
    """联合类型里写成对象字面量的各个变体:{tag 的取值: {字段名: 是否可选}}。如 Outcome、ServerEvent。"""
    body = re.search(rf"export type {name} =(.*?)(?=\n\n|\nexport|\n/\*\*|\Z)", _ts(file), re.S)
    assert body, f"在 {file} 里没找到类型 {name}"
    result = {}
    for variant in re.findall(r"\{(.*?)\}", re.sub(r"//.*", "", body.group(1)), re.S):
        fields = {f.group(1): bool(f.group(2)) for f in re.finditer(r"(?:^|[;{])\s*(\w+)(\?)?:", variant)}
        value = re.search(rf"{tag}:\s*'([^']+)'", variant)
        assert value, f"{name} 的变体里没有 {tag}:{variant}"
        result[value.group(1)] = fields
    return result


def ts_inline_fields(file: str, interface: str, field: str) -> dict[str, bool]:
    """接口里某个字段的类型写成对象字面量(可能是数组元素)时,里面的字段:{字段名: 是否可选}。如 Stats 的 totals。"""
    body = re.search(rf"export interface {interface}\s*\{{(.*?)^\}}", _ts(file), re.S | re.M)
    assert body, f"在 {file} 里没找到接口 {interface}"
    text = re.sub(r"//.*", "", re.sub(r"/\*\*.*?\*/", "", body.group(1), flags=re.S))
    start = re.search(rf"^ {{2}}{field}\??:", text, re.M)
    assert start, f"{interface} 里没有字段 {field}"
    rest = text[start.end() :]
    end = re.search(r"^ {2}\w+\??:", rest, re.M)
    literal = rest[: end.start() if end else len(rest)]
    return {f.group(1): bool(f.group(2)) for f in re.finditer(r"(?:[{;\n])\s*(\w+)(\?)?:", literal)}


INTERFACES = [
    ("defect.ts", "Defect", m.Defect),
    ("defect.ts", "Fix", m.Fix),
    ("defect.ts", "FixFile", m.FixFile),
    ("defect.ts", "DiffLine", m.DiffLine),
    ("defect.ts", "FixConflict", m.FixConflict),
    ("defect.ts", "PauseInfo", m.PauseInfo),
    ("defect.ts", "Repro", m.Repro),
    ("defect.ts", "WaitInfo", m.WaitInfo),
    ("defect.ts", "WaitMessage", m.WaitMessage),
    ("defect.ts", "AcceptError", m.AcceptError),
    ("defect.ts", "AcceptingInfo", m.AcceptingInfo),
    ("defect.ts", "FeishuComment", m.FeishuComment),
    ("defect.ts", "DefectNote", m.DefectNote),
    ("defect.ts", "NoteImage", m.NoteImage),
    ("defect.ts", "SourceMediaInfo", m.SourceMediaInfo),
    ("list.ts", "DefectList", m.DefectList),
    ("events.ts", "AppNotification", m.AppNotification),
    ("settings.ts", "AppSettings", AppSettings),
    ("settings.ts", "GitProject", GitProject),
    ("settings.ts", "ProjectWorkspaceState", ProjectWorkspaceState),
    ("settings.ts", "WorkspaceState", WorkspaceState),
    ("settings.ts", "Checks", Checks),
    ("settings.ts", "ClaudeChoice", ClaudeChoice),
    ("settings.ts", "ClaudeOptions", ClaudeOptions),
    ("settings.ts", "SetupState", SetupState),
    ("stats.ts", "StatRecord", st.StatRecord),
    ("stats.ts", "Stats", st.Stats),
]


@pytest.mark.parametrize(("file", "name", "model"), INTERFACES, ids=[i[1] for i in INTERFACES])
def test_interface_fields_match(file, name, model):
    assert py_model(model) == ts_interface(file, name)


#: Stats 里写成对象字面量的字段,对应的 Python 子模型
STATS_PARTS = {
    "totals": st.StatsTotals, "acceptRate": st.AcceptRate, "fixableRate": st.FixableRate, "cost": st.StatsCost,
    "durations": st.StatsDurations, "funnel": st.FunnelStep, "breakdown": st.BreakdownItem, "weekly": st.WeekBucket,
    "byType": st.TypeStat, "rejectReasons": st.RejectReason, "skipReasons": st.SkipReason, "waiting": st.WaitingStats,
}  # fmt: skip


@pytest.mark.parametrize(("field", "model"), STATS_PARTS.items(), ids=list(STATS_PARTS))
def test_stats_nested_fields_match(field, model):
    assert py_model(model) == ts_inline_fields("stats.ts", "Stats", field)


def test_stats_funnel_keys_match():
    assert set(typing.get_args(typing.get_type_hints(st.FunnelStep)["key"])) == {
        "received",
        "fixable",
        "withFix",
        "accepted",
    }


UNIONS = [
    ("defect.ts", "DefectState", m.DefectState),
    ("defect.ts", "DefectType", m.DefectType),
    ("defect.ts", "Priority", m.Priority),
    ("defect.ts", "PauseCause", m.PauseCause),
    ("defect.ts", "PauseReason", m.PauseReason),
    ("defect.ts", "RejectCategory", m.RejectCategory),
    ("defect.ts", "PassCategory", m.PassCategory),
    ("defect.ts", "DiffLineKind", typing.get_type_hints(m.DiffLine)["kind"]),
    ("events.ts", "NotificationKind", m.NotificationKind),
    ("events.ts", "SystemNotifyKind", m.SystemNotifyKind),
    ("stats.ts", "StatsRange", st.StatsRange),
    ("stats.ts", "StatOutcome", st.StatOutcome),
]


@pytest.mark.parametrize(("file", "name", "literal"), UNIONS, ids=[u[1] for u in UNIONS])
def test_literal_values_match(file, name, literal):
    assert set(typing.get_args(literal)) == ts_union(file, name)


VARIANTS = [
    ("defect.ts", "Outcome", "kind", {"accepted": m.Accepted, "rejected": m.Rejected, "passed": m.Passed}),
    ("events.ts", "ServerEvent", "type", {"changed": m.ChangedEvent, "toast": m.ToastEvent, "accept-progress": m.AcceptProgressEvent}),
]  # fmt: skip


@pytest.mark.parametrize(("file", "name", "tag", "models"), VARIANTS, ids=[v[1] for v in VARIANTS])
def test_variant_fields_match(file, name, tag, models):
    ts = ts_variants(file, name, tag)
    assert set(ts) == set(models)
    for value, model in models.items():
        assert py_model(model) == ts[value], value


def test_old_settings_with_the_removed_list_done_switch_still_load():
    old = {"notify_list_done": False, "notifyListDone": False, "notify_new_defect": False}
    settings = AppSettings.model_validate(old)
    assert settings.notify_new_defect is False and "notify_list_done" not in settings.model_dump()


def test_old_settings_with_one_free_text_model_give_it_to_both_stages():
    """旧版本只有一个自由填写的模型(判断和改代码共用):读旧设置时两个阶段都沿用它,用户填过的值不能丢。"""
    for old in ({"claude_model": "claude-opus-5-5"}, {"claudeModel": "claude-opus-5-5"}):
        s = AppSettings.model_validate(old)
        assert (s.claude_assess_model, s.claude_fix_model) == ("claude-opus-5-5", "claude-opus-5-5")
        assert "claude_model" not in s.model_dump()
    new = AppSettings.model_validate({"claude_model": "x", "claude_fix_model": "claude-sonnet-5-5"})
    assert (new.claude_assess_model, new.claude_fix_model) == ("x", "claude-sonnet-5-5")  # 已经分开设过的不覆盖
    assert AppSettings.model_validate({}).claude_assess_effort == "high"  # 没有强度的旧数据:默认强度
    assert (
        AppSettings.model_validate({"claude_model": ""}).claude_fix_model == "claude-sonnet-5-5"
    )  # 旧的「空=默认」读成明确的默认值


def test_defect_json_omits_missing_fields_instead_of_null():
    from tests.conftest import make_defect

    assert "pause" not in make_defect("a").to_json()
    assert "createdAt" in make_defect("a").to_json()
