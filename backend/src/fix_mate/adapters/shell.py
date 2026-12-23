"""运行外部命令的小工具:带超时、不会等用户输入、不继承终端。"""

import asyncio
import os
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CommandResult:
    code: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.code == 0


class CommandTimeout(Exception):
    pass


class CommandNotFound(Exception):
    pass


async def run(args: list[str], *, cwd: Path | None = None, timeout: float = 30) -> CommandResult:
    """运行命令并收集输出。命令不存在抛 CommandNotFound,超时抛 CommandTimeout(进程会被杀掉)。

    GIT_TERMINAL_PROMPT=0:git 需要账号密码时直接失败,而不是卡住等输入。
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as e:
        raise CommandNotFound(args[0]) from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as e:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.communicate()
        if isinstance(e, TimeoutError):
            raise CommandTimeout(" ".join(args[:3])) from e
        raise
    return CommandResult(proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace"))
