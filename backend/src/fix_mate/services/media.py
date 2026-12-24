"""飞书缺陷里的图片:哪些链接可以下载、下载下来的文件怎么校验和缓存。

缺陷内容是第三方写的,里面的链接、文件都不可信,所以规矩都在这里写死:
- 只下载 `project.feishu.cn` 的链接(描述 markdown 里别的网址一律忽略);
- 类型只看文件头的魔数(复用 `sniff_image`),不信扩展名和 Content-Type;
- 单张 ≤ 8MB,每个缺陷最多 8 张;不合格的文件立刻删掉;
- 缓存文件名由链接的哈希生成:`<root>/<缺陷编号>/<sha1(链接)[:16]>.<扩展名>`,同一个链接不重复下载。
"""

import hashlib
import json
import re
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fix_mate.services.attachments import sniff_image

#: 只从这个域名下载(飞书项目的文件下载地址)
ALLOWED_HOST = "project.feishu.cn"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 8
#: 单次下载最多等多久(秒):图片可能有好几 MB,比普通的 meegle 调用要久
DOWNLOAD_TIMEOUT = 120.0

IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "gif", "webp"})
VIDEO_EXTS = frozenset({"mp4", "mov", "avi", "mkv", "webm", "m4v"})

#: markdown 里的图片:`![说明](链接)`,链接后面常跟着 `<!-- image:{...} -->` 注释(不影响匹配)
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(https?://[^)\s]+)\s*\)")
_CACHE_EXTS = ("png", "jpg", "gif", "webp")
_DOWNLOAD_PATH = re.compile(
    r"/goapi/(?:v5/platform/file/stream/download/[A-Za-z0-9_~+=.-]+"
    r"|v1/tos/file/meego-business/checklist/[A-Za-z0-9_-]+\.(?:png|jpe?g|gif|webp))",
    re.IGNORECASE,
)
_IMAGE_COMMENT = re.compile(
    r"[ \t]*<!--[ \t]*(?:image:[^\r\n]*?|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})[ \t]*-->",
    re.IGNORECASE,
)
_LITERAL_TAGS = {"script", "style", "iframe", "object", "embed", "template", "noscript", "svg", "math", "pre", "code"}
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(`+)[^\n]*?\1")


def description_download_url(url: str) -> bool:
    """浏览器预览只认可真实飞书文件下载端点,不把任意飞书链接当图片下载。"""
    if len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url) or not allowed_url(url):
        return False
    parts = urlsplit(url)
    path = unquote(parts.path)
    return bool(
        parts.netloc.lower() in {ALLOWED_HOST, f"{ALLOWED_HOST}:443"}
        and not parts.fragment and _DOWNLOAD_PATH.fullmatch(path) and path.rsplit("/", 1)[-1] not in {".", ".."}
    )  # fmt: skip


class _DescriptionImages(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0, *(m.end() for m in re.finditer("\n", source))]
        self.literal: list[str] = []
        self.refs: list[tuple[int, int, str]] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _LITERAL_TAGS:
            self.literal.append(tag)
        elif tag == "img" and not self.literal:
            sources = [value for key, value in attrs if key == "src"]
            raw = self.get_starttag_text()
            if raw and len(sources) == 1 and sources[0] and description_download_url(sources[0]):
                start = self._offset()
                self.refs.append((start, start + len(raw), sources[0]))

    def handle_endtag(self, tag: str) -> None:
        if self.literal and tag == self.literal[-1]:
            self.literal.pop()

    def handle_data(self, data: str) -> None:
        if self.literal:
            return
        start = self._offset()
        for match in _MD_IMAGE.finditer(data):
            url = unescape(match[1])
            if not description_download_url(url):
                continue
            end = start + match.end()
            if comment := _IMAGE_COMMENT.match(self.source, end):
                end = comment.end()
            self.refs.append((start + match.start(), end, url))


def description_image_refs(source: str) -> list[tuple[int, int, str]]:
    """取原文中确定的位置;注释、代码和不挂载的 HTML 节点不算描述图。"""
    fence = ""
    lines = []
    for line in source.splitlines(keepends=True):
        match = _FENCE.match(line)
        if fence or match:
            if match and not fence:
                fence = match[1]
            elif match and match[1].startswith(fence):
                fence = ""
            lines.append(re.sub(r"[^\r\n]", " ", line))  # 不改变原文偏移
        else:
            lines.append(_INLINE_CODE.sub(lambda m: " " * len(m[0]), line))
    parser = _DescriptionImages("".join(lines))
    parser.feed(parser.source)
    parser.close()
    return parser.refs


def allowed_url(url: str) -> bool:
    """只认 https 的飞书项目域名。用解析后的主机名比对,`project.feishu.cn.evil.com`、`…@evil.com` 都不算。"""
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname == ALLOWED_HOST and parts.port in (None, 443)
    except ValueError:
        return False


def description_image_urls(markdown: str) -> list[str]:
    """描述 markdown 里内嵌的图片链接,按出现顺序、去重,只留允许的域名。"""
    found: list[str] = []
    for url in _MD_IMAGE.findall(markdown):
        if allowed_url(url) and url not in found:
            found.append(url)
    return found


def classify(file_name: str) -> str:
    """按文件名的扩展名分类:image / video / other。不用下载就能分。"""
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext in IMAGE_EXTS:
        return "image"
    return "video" if ext in VIDEO_EXTS else "other"


def url_key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]  # 只是缓存文件名,不是安全用途


def _valid_image(path: Path) -> str | None:
    """文件是合格的图片(普通文件、非符号链接、大小在上限内、文件头是支持的格式)就返回扩展名,否则 None。"""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        with path.open("rb") as f:
            return sniff_image(f.read(16))
    except OSError:
        return None


def cached_image(folder: Path, key: str) -> Path | None:
    """这个链接已经下载过、文件还合格(文件头和扩展名一致)就返回路径。"""
    for ext in _CACHE_EXTS:
        path = folder / f"{key}.{ext}"
        if _valid_image(path) == ext:
            return path
    return None


def temp_path(folder: Path, key: str) -> Path:
    """下载先写到这个临时名字,校验通过再改名。"""
    return folder / f"{key}.part"


def finish_download(folder: Path, key: str) -> Path | None:
    """校验刚下载好的临时文件:合格就按文件头认出的扩展名改名并返回路径;不合格删掉返回 None。"""
    tmp = temp_path(folder, key)
    ext = _valid_image(tmp)
    if ext is None:
        tmp.unlink(missing_ok=True)
        return None
    final = folder / f"{key}.{ext}"
    tmp.replace(final)
    return final


def _marker_path(folder: Path, key: str) -> Path:
    return folder / f"{key}.meta"


def write_marker(folder: Path, key: str, kind: str, name: str) -> None:
    """不是图片的评论附件(视频等)不留文件,只记它是什么,免得每次处理都再下载一遍。"""
    _marker_path(folder, key).write_text(json.dumps({"kind": kind, "name": name}, ensure_ascii=False), encoding="utf-8")


def read_marker(folder: Path, key: str) -> tuple[str, str] | None:
    """之前下载过、不是图片的评论附件:(video 或 other, 文件名)。没有或损坏就是 None。"""
    try:
        data = json.loads(_marker_path(folder, key).read_text(encoding="utf-8"))
        kind, name = data["kind"], data["name"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (kind, name) if kind in ("video", "other") and isinstance(name, str) else None
