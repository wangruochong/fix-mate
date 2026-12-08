"""AI 向创建人提的问题:发到飞书评论区之前的清洗。

问题是 AI 根据缺陷内容(第三方写的,不可信)生成的,而且会原样发到评论区、@ 到真人。所以不能直接信:
- 评论里的 `<!-- -->` 是飞书 @ 和格式的标记,AI 的文字里混进去就可能伪造一个 @(骚扰别人)或打乱评论;
- 换行和控制字符会让一个问题变成好几行、或藏起内容;
- 太多、太长的问题没人愿意回答。
纯函数,不碰外部系统。
"""

import re
import unicodedata
from collections.abc import Iterable

#: 最多几个问题,每个问题最多几个字
MAX_QUESTIONS = 3
MAX_QUESTION_CHARS = 100

#: AI 没有给出任何可用的问题时,退而求其次问的话
GENERIC_QUESTION = "请补充复现步骤和期望结果。"

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
#: AI 自己写的序号(「1. 」「2)」「③」),我们发出去时统一编号,不要出现「1. 1. xxx」
_LEADING_NUMBER = re.compile(r"^\s*(?:[(（]?\d{1,2}[.、)）:：]|[①-⑳])\s*")
_SPACES = re.compile(r"\s+")


def _clean_one(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    # 先处理字符再找标记:否则在 `<!--` 中间塞一个零宽字符就能躲过
    # 换行、制表符和各种 Unicode 空白变成一个空格;其余控制和格式字符(零宽字符、方向控制等)直接去掉
    text = "".join(" " if ch.isspace() else ("" if unicodedata.category(ch) in ("Cc", "Cf") else ch) for ch in raw)
    text = _HTML_COMMENT.sub(" ", text)  # 整段标记(包括伪造的 @ 元数据)连内容一起去掉
    text = text.replace("<!--", " ").replace("-->", " ")  # 没有成对的残片
    text = text.replace("@", "＠")  # 评论里的 @ 会变成真的提醒,换成全角,只当普通字符
    text = _SPACES.sub(" ", text).strip()
    text = _LEADING_NUMBER.sub("", text).strip()
    if len(text) > MAX_QUESTION_CHARS:
        text = text[: MAX_QUESTION_CHARS - 1].rstrip() + "…"
    return text


def sanitize_questions(raw: Iterable[object] | None) -> list[str]:
    """清洗 AI 给出的问题:去掉标记和控制字符,截断过长的,丢掉空的和重复的,最多 3 个。

    一个可用的问题都没有时返回空列表,由调用方决定怎么办(通常用 `GENERIC_QUESTION`)。
    """
    if raw is None or isinstance(raw, str):  # 单个字符串不是问题列表:别把它拆成一个个字符
        return []
    found: list[str] = []
    for item in raw:
        text = _clean_one(item)
        if text and text not in found:
            found.append(text)
        if len(found) == MAX_QUESTIONS:
            break
    return found
