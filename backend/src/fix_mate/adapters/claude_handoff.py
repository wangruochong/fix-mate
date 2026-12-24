"""把判断换成可核对的线索,而不把旧分析当作修复指令。"""

import hashlib
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage

from fix_mate.engine.external import AssessmentHandoff, CodeClue, ImageFact

MAX_CLUES = 5
MAX_FACTS = 8
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_HASHED_IMAGES = 24


def image_ids(paths: Sequence[Path]) -> dict[Path, str]:
    """ID 绑定本地来源路径和文件内容;同一路径换图不会复用事实。"""
    ids = {}
    for path in list(dict.fromkeys(paths))[:_MAX_HASHED_IMAGES]:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_IMAGE_BYTES:
                continue
            with path.open("rb") as image:
                digest = hashlib.sha256(str(path).encode() + b"\0")
                data = image.read(_MAX_IMAGE_BYTES + 1)
            if 0 < len(data) <= _MAX_IMAGE_BYTES:
                digest.update(data)
                ids[path] = "img-" + digest.hexdigest()[:24]
        except OSError:
            continue  # 原图仍由原权限判断是否可读,只是不参与交接
    return ids


class ImageReads:
    """只有 Read 对应的成功图像结果才能佐证判断阶段的逐图事实。"""

    def __init__(self, paths: dict[Path, str], cwd: Path):
        self._paths = paths
        self._cwd = cwd
        self._pending: dict[str, str] = {}
        self.confirmed: set[str] = set()

    def observe(self, message: object) -> None:
        if not isinstance(message, (AssistantMessage, UserMessage)) or not isinstance(message.content, list):
            return
        for block in message.content:
            if isinstance(message, AssistantMessage) and isinstance(block, ToolUseBlock) and block.name == "Read":
                value = block.input.get("file_path")
                # 只比对宿主已登记的图片,不打开工具输入里的未知路径。
                if isinstance(value, str) and (image_id := self._paths.get(self._cwd / value)):
                    self._pending[block.id] = image_id
            elif isinstance(block, ToolResultBlock):
                image_id = self._pending.pop(block.tool_use_id, None)
                if (
                    image_id
                    and not block.is_error
                    and isinstance(block.content, list)
                    and any(isinstance(item, dict) and item.get("type") == "image" for item in block.content)
                ):
                    self.confirmed.add(image_id)


def _text(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def clean_handoff(value: object, image_ids: set[str]) -> AssessmentHandoff | None:
    if not isinstance(value, dict):
        return None
    locations: list[CodeClue] = []
    facts: list[ImageFact] = []
    raw_locations = value.get("locations")
    for item in raw_locations[:MAX_CLUES] if isinstance(raw_locations, list) else []:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not 0 < len(path) <= 260 or any(ord(c) < 32 for c in path):
            continue
        parsed = PurePosixPath(path)
        if not parsed.parts or parsed.is_absolute() or ".." in parsed.parts or "\\" in path or ":" in path:
            continue
        if evidence := _text(item.get("evidence"), 240):
            locations.append({"path": str(parsed), "symbol": _text(item.get("symbol"), 100), "evidence": evidence})
    raw_facts = value.get("image_facts")
    for item in raw_facts[:MAX_FACTS] if isinstance(raw_facts, list) else []:
        if not isinstance(item, dict):
            continue
        image_id = item.get("image_id")
        if isinstance(image_id, str) and image_id in image_ids and (fact := _text(item.get("observation"), 240)):
            facts.append({"image_id": image_id, "observation": fact})
            image_ids = image_ids - {image_id}
    return {"locations": locations, "image_facts": facts} if locations or facts else None
