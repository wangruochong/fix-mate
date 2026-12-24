"""缺陷描述图片预览:只为当前飞书原文中确认的图片发短时标识。"""

import asyncio
import re
from collections import Counter, OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Protocol
from uuid import uuid4

from fix_mate.services import media
from fix_mate.services.errors import NotFound

_TTL = 600
_MAX_TICKETS = 256
_DOWNLOAD_LINK = re.compile(
    r"https://project\.feishu\.cn(?::443)?/goapi/"
    r"(?:v5/platform/file/stream/download|v1/tos/file/meego-business/checklist)/[^\s<>\"')]+",
    re.IGNORECASE,
)
Scope = tuple[str, str, str]  # 设置的空间、实际 project_key、当前用户


class DescriptionSource(Protocol):
    async def description_image_scope(self) -> Scope: ...

    async def description_for_preview(self, scope: Scope, defect_id: str) -> str: ...

    async def read_description_image(self, scope: Scope, defect_id: str, url: str) -> Path | None: ...


@dataclass(frozen=True)
class _Ticket:
    scope: Scope
    defect_id: str
    url: str
    expires: float


def _place_images(description: str, ids: dict[str, str]) -> str | None:
    edits = [(start, end, ids[url]) for start, end, url in media.description_image_refs(description) if url in ids]
    # MQL 可能只保留一行纯 URL;只有在原文中确认为图片时才替换,不猜普通链接的用途。
    offset = 0
    refs = iter(edits)
    current = next(refs, None)
    bare = []
    for line in description.splitlines(keepends=True):
        trimmed = line.strip()
        start = offset + len(line) - len(line.lstrip())
        end = start + len(trimmed)
        while current is not None and current[1] <= start:
            current = next(refs, None)
        if trimmed in ids and (current is None or current[0] >= end):
            bare.append((start, end, ids[trimmed]))
        offset += len(line)
    if not edits and not bare:
        hidden = _DOWNLOAD_LINK.sub("[飞书文件链接]", description)
        return hidden if hidden != description else None
    parts = []
    offset = 0
    for start, end, image_id in sorted(edits + bare):
        parts.append(_DOWNLOAD_LINK.sub("[飞书文件链接]", description[offset:start]))
        parts.append(f"[[fixmate-image:{image_id}]]")
        offset = end
    parts.append(_DOWNLOAD_LINK.sub("[飞书文件链接]", description[offset:]))
    return "".join(parts)


class DescriptionImages:
    def __init__(self, source: DescriptionSource | None):
        self._source = source
        self._tickets: OrderedDict[str, _Ticket] = OrderedDict()
        self._requests = asyncio.Semaphore(4)
        self._active: Counter[str] = Counter()

    @contextmanager
    def accessing(self, defect_id: str):
        self._active[defect_id] += 1
        try:
            yield
        finally:
            self._active[defect_id] -= 1
            if not self._active[defect_id]:
                del self._active[defect_id]

    def busy(self, defect_id: str) -> bool:
        return bool(self._active[defect_id])

    def forget(self, defect_id: str) -> None:
        for key in [key for key, ticket in self._tickets.items() if ticket.defect_id == defect_id]:
            del self._tickets[key]

    async def manifest(self, defect_id: str, description: str, *, space: str | None = None) -> dict:
        if self._source is None or not re.fullmatch(r"BUG-[0-9]+", defect_id):
            return {"images": []}
        async with self._requests:
            scope = await self._source.description_image_scope()
            if space and scope[0] != space:
                return {"images": []}
            original = await self._source.description_for_preview(scope, defect_id)
        urls = list(dict.fromkeys(url for _, _, url in media.description_image_refs(original)))
        ids = {url: uuid4().hex for url in urls[: media.MAX_IMAGES]}
        now = monotonic()
        for url, image_id in ids.items():
            self._tickets[image_id] = _Ticket(scope, defect_id, url, now + _TTL)
        while self._tickets:
            oldest = next(iter(self._tickets.values()))
            if len(self._tickets) <= _MAX_TICKETS and oldest.expires > now:
                break
            self._tickets.popitem(last=False)
        text = _place_images(description, ids) if ids else None
        return {
            "images": [{"id": image_id, "label": f"描述截图 {n}"} for n, image_id in enumerate(ids.values(), 1)],
            "omitted": max(0, len(urls) - media.MAX_IMAGES),
            **({"text": text} if text is not None else {}),
        }

    async def image(self, defect_id: str, image_id: str, *, space: str | None = None) -> Path:
        ticket = self._tickets.get(image_id)
        if (
            self._source is None
            or ticket is None
            or ticket.defect_id != defect_id
            or ticket.expires <= monotonic()
            or (space and ticket.scope[0] != space)
        ):
            raise NotFound("截图不可用,请重新打开缺陷详情。")
        async with self._requests:
            if ticket.expires <= monotonic() or await self._source.description_image_scope() != ticket.scope:
                raise NotFound("截图不可用,请重新打开缺陷详情。")
            path = await self._source.read_description_image(ticket.scope, defect_id, ticket.url)
            if path is None or ticket.expires <= monotonic():
                raise NotFound("截图暂时无法读取,可在飞书查看。")
            return path
