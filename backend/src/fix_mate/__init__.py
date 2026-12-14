"""FixMate 后端:自动拉取飞书缺陷,让 AI 修复,用户只负责审核。"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("fix-mate")
except PackageNotFoundError:  # 不是装出来的(比如直接从源码目录运行)
    __version__ = "0.0.0+source"
