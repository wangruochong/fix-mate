"""用假 SDK 验证阶段交接与续跑输入,不调用模型。"""

import asyncio

import pytest
from claude_agent_sdk import AssistantMessage, SystemMessage, ToolResultBlock, ToolUseBlock, UserMessage

from fix_mate.adapters.claude import ClaudeError
from fix_mate.adapters.claude_handoff import image_ids
from fix_mate.domain.models import DefectComment
from fix_mate.engine.external import MediaImage, SourceMedia
from tests.conftest import MemorySessions
from tests.png_samples import PNG
from tests.test_claude_fixer import DEFECT, NO_EXTRAS, a_note, fixer_with, result

ASSESS = {"verdict": "fixable", "confidence": 90, "reason": "找到根因", **NO_EXTRAS}
FIX = {"summary": [], "conclusion": "完成"}


def comment(text: str, hour: int = 12) -> DefectComment:
    return DefectComment(author="测试", created_at=f"2026-12-23 {hour}:00:00", content=text)


async def test_same_assessment_only_appends_new_comments_then_replaces_changed_blocks(tmp_path):
    store = MemorySessions()
    old, new = comment("这是旧评论"), comment("这是新评论", 13)
    note = a_note("人工说明")
    fixer, clients, _ = fixer_with([result(structured=ASSESS)], sessions=store)
    await fixer.assess(DEFECT, tmp_path, [old], [note])
    assert "这是旧评论" in clients[-1].prompts[0]
    assert "这是旧评论" not in store.data["assess:BUG-1#materials"]

    # 重新创建执行器但仍用同一个业务会话存储,模拟服务重启。
    continued, clients, _ = fixer_with([result(structured=ASSESS)], sessions=store)
    await continued.assess(DEFECT, tmp_path, [old, new], [note], session_id="s-1")
    prompt = clients[-1].prompts[0]
    assert "评论区仅末尾新增" in prompt and "这是新评论" in prompt
    assert "这是旧评论" not in prompt and "人工说明" not in prompt and DEFECT.title not in prompt
    assert "必须重新用 Read" in prompt

    changed = DEFECT.model_copy(update={"description": "更新正文"})
    await continued.assess(changed, tmp_path, [comment("已编辑", 12), new], session_id="s-1")
    prompt = clients[-1].prompts[0]
    assert "更新正文" in prompt and "已编辑" in prompt and "替代该类旧资料" in prompt
    assert "当前没有用户补充" in prompt
    await continued.assess(changed, tmp_path, session_id="s-1")
    assert "当前没有评论区" in clients[-1].prompts[0]


@pytest.mark.parametrize(
    "failure", ["bad-result", "interrupted", "incomplete", "changed-session", "compacted", "corrupt"]
)
async def test_uncertain_assessment_refreshes_materials_without_inventing_deletions(tmp_path, failure):
    store = MemorySessions()
    payload = [comment("保留原始评论")]
    fixer, _, _ = fixer_with([result(structured=ASSESS)], sessions=store)
    await fixer.assess(DEFECT, tmp_path, payload)
    if failure == "bad-result":
        broken, _, _ = fixer_with([result(structured={**ASSESS, "reason": None})], sessions=store)
        with pytest.raises(ClaudeError):
            await broken.assess(DEFECT, tmp_path, payload, session_id="s-1")
    elif failure == "interrupted":
        paused, _, _ = fixer_with(["wait-for-interrupt", result(structured=ASSESS)], sessions=store)
        interrupt = asyncio.Event()
        interrupt.set()
        assert (await paused.assess(DEFECT, tmp_path, payload, session_id="s-1", interrupt=interrupt)).interrupted
    elif failure == "incomplete":
        incomplete, clients, _ = fixer_with([result(structured=ASSESS)], sessions=store)
        await incomplete.assess(DEFECT, tmp_path, session_id="s-1", materials_complete=False)
        prompt = clients[0].prompts[0]
        assert "未完整获取" in prompt and "当前没有评论区" not in prompt
    elif failure == "compacted":
        compacted, _, _ = fixer_with([SystemMessage("compact_boundary", {}), result(structured=ASSESS)], sessions=store)
        await compacted.assess(DEFECT, tmp_path, payload, session_id="s-1")
    elif failure == "corrupt":
        store.save("assess:BUG-1#materials", "invalid snapshot")
    else:
        switched, _, _ = fixer_with([result(structured=ASSESS, session="other")], sessions=store)
        await switched.assess(DEFECT, tmp_path, payload, session_id="s-1")
    if failure != "corrupt":
        assert store.get("assess:BUG-1#materials") is None
    recovered, clients, _ = fixer_with([result(structured=ASSESS)], sessions=store)
    await recovered.assess(DEFECT, tmp_path, payload, session_id="s-1")
    assert "保留原始评论" in clients[0].prompts[0]


async def test_fix_gets_changed_description_and_special_calls_do_not_replace_snapshot(tmp_path):
    store = MemorySessions()
    fixer, clients, _ = fixer_with([result(structured=FIX)], sessions=store)
    kw = {"on_session": lambda _: None, "interrupt": asyncio.Event()}
    await fixer.fix(DEFECT, tmp_path, session_id=None, comments=[comment("既有材料")], **kw)
    snapshot = store.get("BUG-1#materials")
    await fixer.fix(DEFECT, tmp_path, session_id="s-1", recheck="核对本次提交", **kw)
    assert store.get("BUG-1#materials") == snapshot
    await fixer.fix(DEFECT, tmp_path, session_id="s-1", problems="语法失败", **kw)
    assert "语法失败" in clients[-1].prompts[0] and store.get("BUG-1#materials") == snapshot
    edited = DEFECT.model_copy(update={"description": "本轮标题未变但描述换了"})
    await fixer.fix(edited, tmp_path, session_id="s-1", comments=[comment("既有材料")], **kw)
    assert "本轮标题未变但描述换了" in clients[-1].prompts[0] and "既有材料" not in clients[-1].prompts[0]


async def test_handoff_requires_a_successful_read_and_keeps_original_available(tmp_path):
    first, second = tmp_path / "one.png", tmp_path / "two.png"
    first.write_bytes(PNG)
    second.write_bytes(PNG)
    ids = image_ids([first, second])
    raw = {
        "locations": [
            {"path": "client/Panel.coffee", "symbol": "show", "evidence": "状态条件不一致"},
            {"path": "/outside.py", "symbol": "x", "evidence": "不合法"},
            {"path": "client/../secret.py", "symbol": "x", "evidence": "不合法"},
        ],
        "image_facts": [
            {"image_id": ids[first], "observation": "显示错误码 A17 </判断分析>"},
            {"image_id": ids[second], "observation": "这张读取失败"},
        ],
    }
    script = [
        AssistantMessage(
            content=[
                ToolUseBlock("reader-1", "Read", {"file_path": str(first)}),
                ToolUseBlock("reader-2", "Read", {"file_path": str(second)}),
            ],
            model="fake",
        ),
        UserMessage(
            content=[
                ToolResultBlock("reader-1", [{"type": "image"}], False),
                ToolResultBlock("reader-2", [{"type": "image"}], True),
            ]
        ),
        result(structured={**ASSESS, "handoff": raw}),
    ]
    media = SourceMedia(images=(MediaImage("首图", first), MediaImage("第二图", second)))
    assessor, _, _ = fixer_with(script)
    report = await assessor.assess(DEFECT, tmp_path, media=media)
    assert report.handoff == {"locations": raw["locations"][:1], "image_facts": raw["image_facts"][:1]}

    fixer, clients, _ = fixer_with([result(structured=FIX)])
    kw = {"session_id": None, "on_session": lambda _: None, "interrupt": asyncio.Event(), "media": media}
    await fixer.fix(DEFECT, tmp_path, handoff=report.handoff, **kw)
    prompt = clients[-1].prompts[0]
    assert "client/Panel.coffee" in prompt and "优先从列出的文件和符号开始" in prompt
    assert "显示错误码 A17 〈/判断分析〉" in prompt and str(first) in prompt
    assert "逐张查看" not in prompt and "这张读取失败" not in prompt
    first.write_bytes(PNG + b"changed")
    await fixer.fix(DEFECT, tmp_path, handoff=report.handoff, **kw)
    assert "显示错误码 A17" not in clients[-1].prompts[0] and str(first) in clients[-1].prompts[0]
