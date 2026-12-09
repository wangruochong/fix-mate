"""补充信息里的图片文件:存取、校验、删除。

文件放在 `<root>/<缺陷编号>/<补充编号>-<序号>.<扩展名>`,文件名全部由系统生成,不用客户端给的名字。
类型只看文件头的魔数(不信 Content-Type);读取时编号和文件名都按严格的正则校验,
解析后的路径必须落在该缺陷的目录内,符号链接一律不跟。
"""

import re
import shutil
from pathlib import Path

from fix_mate.services.errors import DomainError, InvalidInput, NotFound

#: 和 adapters/git.py 里的缺陷编号规则一致
_DEFECT_ID = re.compile(r"[A-Za-z]+-\d+")
_NOTE_ID = re.compile(r"[0-9a-f]{12}")
_EXTS = ("png", "jpg", "gif", "webp")
_NAME = re.compile(rf"([0-9a-f]{{12}})-\d{{1,2}}\.({'|'.join(_EXTS)})")

MAX_TEXT_CHARS = 4000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_NOTE = 5
MAX_NOTES_PER_DEFECT = 30
#: 一次请求里所有图片加起来的上限
MAX_REQUEST_BYTES = 25 * 1024 * 1024

MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


def sniff_image(data: bytes) -> str | None:
    """按文件头认图片类型,返回扩展名(png/jpg/gif/webp);不是支持的图片返回 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def media_type_of(name: str) -> str:
    return MEDIA_TYPES[name.rsplit(".", 1)[1]]


def validate_note(text: str, images: list[bytes], existing_notes: int) -> list[str]:
    """校验一条新补充,返回每张图的扩展名。不合规矩抛 InvalidInput,消息直接给用户看。"""
    if existing_notes >= MAX_NOTES_PER_DEFECT:
        raise InvalidInput(f"每个缺陷最多 {MAX_NOTES_PER_DEFECT} 条补充信息,请先删掉不需要的")
    if len(text) > MAX_TEXT_CHARS:
        raise InvalidInput(f"补充的文字最多 {MAX_TEXT_CHARS} 字,现在有 {len(text)} 字")
    if not text.strip() and not images:
        raise InvalidInput("请填写文字或添加图片")
    if len(images) > MAX_IMAGES_PER_NOTE:
        raise InvalidInput(f"每条补充最多 {MAX_IMAGES_PER_NOTE} 张图片,现在有 {len(images)} 张")
    exts = []
    for n, data in enumerate(images, 1):
        if len(data) > MAX_IMAGE_BYTES:
            raise InvalidInput(f"第 {n} 张图片超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB")
        ext = sniff_image(data)
        if ext is None:
            raise InvalidInput(f"第 {n} 张不是支持的图片,只支持 PNG、JPEG、GIF、WebP")
        exts.append(ext)
    return exts


class AttachmentStore:
    def __init__(self, root: Path):
        self._root = root

    def save(self, defect_id: str, note_id: str, images: list[bytes]) -> list[str]:
        """保存一条补充的图片(调用前已校验),返回文件名。中途失败会把已写的文件删掉。"""
        folder = self._folder(defect_id)
        self._check_note_id(note_id)
        names: list[str] = []
        try:
            for n, data in enumerate(images, 1):
                ext = sniff_image(data)
                if ext is None:
                    raise InvalidInput("不是支持的图片")
                if not names:
                    folder.mkdir(parents=True, exist_ok=True)
                name = f"{note_id}-{n}.{ext}"
                (folder / name).write_bytes(data)
                names.append(name)
        except BaseException:
            for name in names:
                (folder / name).unlink(missing_ok=True)
            raise
        return names

    def path_for(self, defect_id: str, note_id: str, name: str) -> Path:
        """读取一张图片要用的路径。编号、文件名不合规、不属于该补充、文件不存在、或会逃出缺陷目录,都按「不存在」处理。"""
        match = _NAME.fullmatch(name)
        if not _DEFECT_ID.fullmatch(defect_id) or not _NOTE_ID.fullmatch(note_id) or not match:
            raise NotFound("图片不存在")
        if match.group(1) != note_id:
            raise NotFound("图片不存在")
        folder = self._root / defect_id
        path = folder / name
        try:
            if path.is_symlink() or folder.is_symlink() or not path.is_file():
                raise NotFound("图片不存在")
            if not path.resolve().is_relative_to(folder.resolve()):
                raise NotFound("图片不存在")
        except OSError:
            raise NotFound("图片不存在") from None
        return path

    def paths(self, defect_id: str, note_id: str) -> list[Path]:
        """一条补充的所有图片的绝对路径(按序号),给 AI 读图用。"""
        if not _DEFECT_ID.fullmatch(defect_id) or not _NOTE_ID.fullmatch(note_id):
            return []
        folder = self._root / defect_id
        if not folder.is_dir() or folder.is_symlink():
            return []
        found = [p for p in folder.glob(f"{note_id}-*") if _NAME.fullmatch(p.name) and not p.is_symlink()]
        found.sort(key=lambda p: int(p.name.split("-")[1].split(".")[0]))
        return [p.resolve() for p in found]

    def delete_note(self, defect_id: str, note_id: str) -> None:
        for path in self.paths(defect_id, note_id):
            path.unlink(missing_ok=True)

    def delete_defect(self, defect_id: str) -> None:
        if not _DEFECT_ID.fullmatch(defect_id):
            return
        folder = self._root / defect_id
        if folder.is_symlink():
            folder.unlink()
        elif folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)

    def _folder(self, defect_id: str) -> Path:
        if not _DEFECT_ID.fullmatch(defect_id):
            raise DomainError("缺陷编号不合法")
        return self._root / defect_id

    @staticmethod
    def _check_note_id(note_id: str) -> None:
        if not _NOTE_ID.fullmatch(note_id):
            raise DomainError("补充编号不合法")
