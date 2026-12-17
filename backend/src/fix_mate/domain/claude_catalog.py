"""设置里能选的 Claude 模型和强度,以及对它们的限制。

**这张表是唯一的数据源**:界面上的下拉列表(`SetupState.claude_options` 带下去)、保存时的校验、后端传给 Claude 的值,
都以它为准。Claude 没有「列出可用模型」的接口,所以列表只能自己维护:新模型出来要在这里加一行,并随版本发布。

限制写在每一项的 `forbidden` 里:键是阶段(`assess` 判断、`fix` 改代码),值是不能选的原因(界面上灰着显示,写明为什么)。
改限制只改这张表。模型用完整 ID(版本锁定、费用可预期)。
没有「默认」这一项:用户不知道「默认」到底是什么,所以每个值都是明确的。
"""

from typing import Literal

from pydantic import Field

from fix_mate.domain.models import ApiModel

Stage = Literal["assess", "fix"]
STAGE_NAME: dict[str, str] = {"assess": "判断", "fix": "改代码"}


class ClaudeChoice(ApiModel):
    """下拉列表里的一项。"""

    id: str
    label: str
    description: str = ""
    #: 哪些阶段不能选它,以及原因。没有限制就是空
    forbidden: dict[str, str] = Field(default_factory=dict)


class ClaudeOptions(ApiModel):
    models: list[ClaudeChoice]
    efforts: list[ClaudeChoice]


#: 目前只开放这一个模型;其它的在列表里照样显示,灰着不能选,用户看得见有哪些、为什么不能选
DEFAULT_MODEL = "claude-sonnet-5-5"
#: 默认强度。强度不能超过「高」
DEFAULT_EFFORT = "high"

_MODEL_CLOSED = {stage: "暂不开放,目前只能用 Sonnet 5.5" for stage in STAGE_NAME}
_EFFORT_CLOSED = {stage: "暂不开放,强度不能超过「高」" for stage in STAGE_NAME}

MODELS: list[ClaudeChoice] = [
    ClaudeChoice(id="claude-fable-5-1", label="Fable 5.1", description="最强,也最贵", forbidden=_MODEL_CLOSED),
    ClaudeChoice(id="claude-opus-5-5", label="Opus 5.5", description="很强,适合复杂的修复", forbidden=_MODEL_CLOSED),
    ClaudeChoice(id="claude-sonnet-5-5", label="Sonnet 5.5", description="速度和能力平衡"),
    ClaudeChoice(id="claude-haiku-5-5", label="Haiku 5.5", description="最快最便宜", forbidden=_MODEL_CLOSED),
]

EFFORTS: list[ClaudeChoice] = [
    ClaudeChoice(id="low", label="低", description="思考最少,最快最省"),
    ClaudeChoice(id="medium", label="中", description="适度思考"),
    ClaudeChoice(id="high", label="高", description="较深的思考"),
    ClaudeChoice(id="xhigh", label="很高", description="更深的思考,更慢更贵", forbidden=_EFFORT_CLOSED),
    ClaudeChoice(id="max", label="最高", description="思考最深,最慢最贵", forbidden=_EFFORT_CLOSED),
]


def catalog() -> ClaudeOptions:
    return ClaudeOptions(models=MODELS, efforts=EFFORTS)


def reject_reason(kind: Literal["model", "effort"], value: str, stage: Stage) -> str | None:
    """这个值在这个阶段能不能选。能选返回 None,不能选返回原因(中文,直接给用户看)。"""
    choices = MODELS if kind == "model" else EFFORTS
    label = "模型" if kind == "model" else "强度"
    choice = next((c for c in choices if c.id == value), None)
    if choice is None:
        return f"{STAGE_NAME[stage]}的{label}不在可选列表里:{value}"
    if (why := choice.forbidden.get(stage)) is not None:
        return f"{STAGE_NAME[stage]}不能用{label}「{choice.label}」:{why}"
    return None
