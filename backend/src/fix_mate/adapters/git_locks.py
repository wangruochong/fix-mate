"""git 残留的锁文件(`index.lock` 等)。

git 做事时会建一个 `.lock` 文件,做完删掉。如果 git 进程做到一半被掐断(程序重启、Ctrl+C、超时被杀、电脑睡死),
锁会留下来,之后所有 git 命令都报「Unable to create '….lock': File exists」,
专属仓库就一直「准备失败」,用户自己很难想到去删它。

专属仓库只有 FixMate 自己在用(同一个数据目录同时只有一个 FixMate 实例,见 local_server.acquire_instance_lock),
所以出现锁多半是残留的。但不能一见锁就删:FixMate 内部有两处各自串行的 git 调用(准备仓库、引擎),理论上可能撞上,
正在写索引的 git(大仓库检出要二三十秒)持有的锁是活的,删了会弄坏索引。所以**只删放了足够久的锁**(STALE_AFTER_SECONDS),
并且只删**报错信息里点名的那一个**、只在 FixMate 管理的目录之内:路径不在里面(比如用户自己的项目)绝不碰。
"""

import logging
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path

log = logging.getLogger(__name__)

_LOCK = re.compile(r"Unable to create '([^']+\.lock)': File exists")

#: 锁放了多久以上才当作残留(秒)。活的 git 操作最多持有几十秒,两分钟没动静的一定是被中断的
STALE_AFTER_SECONDS = 120


def lock_in_error(error: str) -> Path | None:
    """报错信息里点名的锁文件(不管新旧、在不在管理的目录里),用来给用户写提示。"""
    match = _LOCK.search(error)
    return Path(match.group(1)) if match else None


def stale_lock(error: str, managed_roots: Iterable[Path], *, now: Callable[[], float] = time.time) -> Path | None:
    """错误信息里点名的残留锁文件。不是锁的报错、文件已经不在、还很新(可能是活的)、
    或者不在 FixMate 管理的目录里,都返回 None。"""
    match = _LOCK.search(error)
    if match is None:
        return None
    path = Path(match.group(1))
    try:
        resolved = path.resolve()
        if not path.is_file() or not any(resolved.is_relative_to(root.resolve()) for root in managed_roots):
            return None
        if now() - path.stat().st_mtime < STALE_AFTER_SECONDS:
            return None
    except OSError:
        return None
    return path


def clear_stale_lock(error: str, managed_roots: Iterable[Path], *, now: Callable[[], float] = time.time) -> bool:
    """删掉报错点名的残留锁文件。返回是不是删了(删了就值得把失败的命令重试一次)。"""
    path = stale_lock(error, managed_roots, now=now)
    if path is None:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    log.warning("删除了 git 残留的锁文件 %s(上一次 git 操作被中断),重试", path)
    return True
