"""修复生成后的轻量代码检查:AI 改完代码、整理成提交之前,在它的工作目录里跑一遍。

只做两件很快的事(合起来几秒),不是构建和测试:

1. **coffee 语法**:对改动的 `.coffee` 文件逐个 `coffee -p -c`(只编译、不输出文件)。语法错误是 AI 改坏了代码,
   审核的人看 diff 往往看不出来,让它在方案出来之前就暴露。
2. **项目自带的检查**:仓库里有 `tools/checkCode.py` 就跑它(`if` 里误用 `=`、事件名拼错、缺 `module.exports`)。
   它检查的是整个 client 目录,现有代码里本来就有警告,所以**只看 AI 这次改动的行**上的警告。

coffee 编译器不随项目装(专属仓库里没有 `node_modules`),装在 FixMate 自己的工具目录里(版本和项目 package.json 一致),
第一次用时装,以后复用;装不上、没有 npm 时这一项显示「没有检查」,不影响出方案。
"""

import asyncio
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from fix_mate.adapters.shell import CommandNotFound, CommandTimeout, run
from fix_mate.domain.scratch import EXCLUDE_SCRATCH_PATHSPEC
from fix_mate.engine.external import CheckItem

log = logging.getLogger(__name__)

COFFEE_PACKAGE = "coffee-script@1.12.7"  # 和项目 package.json 里声明的一致
#: 一次最多检查多少个 coffee 文件(AI 改很多文件时也不拖慢)
MAX_FILES = 30
SYNTAX_PARALLEL = 4
SYNTAX_TIMEOUT = 60
PROJECT_CHECK_TIMEOUT = 120
INSTALL_TIMEOUT = 180
CHECK_SCRIPT = "tools/checkCode.py"

NAME_SYNTAX = "coffee 语法"
NAME_PROJECT = "项目自带检查"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LINE_WARNING = re.compile(r"检测到文件(.+?)的第(\d+)行(.*?)!{0,3}\s*$")
_FILE_WARNING = re.compile(r"检测到文件(.+?)没有module\.exports")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


@dataclass
class Changed:
    """一个改动过的文件:改了哪些行(新文件时整个文件都算)。"""

    path: str
    added: bool = False
    lines: list[tuple[int, int]] = field(default_factory=list)  # 闭区间

    def touches(self, line: int) -> bool:
        return self.added or any(a <= line <= b for a, b in self.lines)


def parse_changes(diff: str) -> dict[str, Changed]:
    """从 `git diff -U0` 里取出每个文件改动的行区间。只删除的文件不要;删除的行(0 行)不算改动行。"""
    out: dict[str, Changed] = {}
    current: Changed | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            if name == "/dev/null":
                current = None
            else:
                path = name.removeprefix("b/")
                current = out.setdefault(path, Changed(path))
        elif current is not None and (m := _HUNK.match(line)):
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            if count:
                current.lines.append((start, start + count - 1))
    return out


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


class CoffeeChecker:
    def __init__(self, tools_dir: Path, *, runner=run, which=shutil.which):
        self._tools = tools_dir
        self._run = runner
        self._which = which
        self._install_failed: str | None = None  # 装不上的原因:本次运行里不再反复尝试

    async def check(self, workdir: Path, base_commit: str) -> list[CheckItem]:
        try:
            changes = await self._changes(workdir, base_commit)
            coffee = {p: c for p, c in changes.items() if p.endswith(".coffee")}
            if not coffee:
                return []
            items = [await self._syntax(workdir, sorted(coffee)[:MAX_FILES])]
            project = await self._project(workdir, coffee)
            if project is not None:
                items.append(project)
            return items
        except Exception as e:  # 检查本身出问题,不能挡住出方案
            log.warning("代码检查没能完成:%s", e)
            return [CheckItem(NAME_SYNTAX, "skipped", f"检查没能完成:{e}")]

    # ------------------------------------------------------------ 改了哪些文件

    async def _git(self, workdir: Path, *args: str) -> str:
        result = await self._run(["git", *args], cwd=workdir, timeout=120)
        if not result.ok:
            raise RuntimeError(f"git {' '.join(args[:2])} 失败:{result.err.strip()[:200]}")
        return result.out

    async def _changes(self, workdir: Path, base_commit: str) -> dict[str, Changed]:
        """工作目录相对基线的改动(已提交的、没提交的都算),加上还没被 git 跟踪的新文件。"""
        diff = await self._git(
            workdir, "diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=AMR", base_commit,
            "--", EXCLUDE_SCRATCH_PATHSPEC,
        )  # fmt: skip
        changes = parse_changes(diff)
        untracked = await self._git(
            workdir, "ls-files", "--others", "--exclude-standard", "--", EXCLUDE_SCRATCH_PATHSPEC
        )
        for name in untracked.splitlines():
            if name.strip():
                changes[name.strip()] = Changed(name.strip(), added=True)
        return changes

    # ------------------------------------------------------------ coffee 语法

    async def _coffee(self) -> str | None:
        """coffee 编译器的路径。项目自己的、PATH 里的优先,否则用(必要时先装好)FixMate 自己工具目录里的。"""
        if found := self._which("coffee"):
            return found
        mine = self._tools / "node_modules" / ".bin" / "coffee"
        if mine.is_file():
            return str(mine)
        if self._install_failed:
            return None
        if not self._which("npm"):
            self._install_failed = "没有找到 npm,没法安装 coffee 编译器"
            return None
        self._tools.mkdir(parents=True, exist_ok=True)
        try:
            result = await self._run(
                ["npm", "install", "--prefix", str(self._tools), "--no-audit", "--no-fund", "--silent", COFFEE_PACKAGE],
                timeout=INSTALL_TIMEOUT,
            )
        except (CommandNotFound, CommandTimeout) as e:
            self._install_failed = f"安装 coffee 编译器失败:{e}"
            return None
        if not result.ok or not mine.is_file():
            self._install_failed = f"安装 coffee 编译器失败:{(result.err or result.out).strip()[:200]}"
            return None
        return str(mine)

    async def _syntax(self, workdir: Path, files: list[str]) -> CheckItem:
        coffee = await self._coffee()
        if coffee is None:
            return CheckItem(NAME_SYNTAX, "skipped", f"没有检查语法:{self._install_failed or '找不到 coffee 编译器'}")
        gate = asyncio.Semaphore(SYNTAX_PARALLEL)

        async def one(name: str) -> str | None:
            async with gate:
                try:
                    result = await self._run([coffee, "-p", "-c", name], cwd=workdir, timeout=SYNTAX_TIMEOUT)
                except CommandTimeout:
                    return f"{name}:编译超时"
                except CommandNotFound:
                    return None
                if result.ok:
                    return None
                first = strip_ansi(result.err or result.out).strip().splitlines()[:3]
                return "\n".join(first) or f"{name}:编译失败"

        errors = [e for e in await asyncio.gather(*(one(f) for f in files)) if e]
        if errors:
            return CheckItem(NAME_SYNTAX, "fail", "\n".join(errors))
        return CheckItem(NAME_SYNTAX, "ok", f"改动的 {len(files)} 个 coffee 文件都能编译")

    # ------------------------------------------------------------ 项目自带的检查

    async def _project(self, workdir: Path, coffee: dict[str, Changed]) -> CheckItem | None:
        if not (workdir / CHECK_SCRIPT).is_file():
            return None
        try:
            result = await self._run(["python3", CHECK_SCRIPT], cwd=workdir, timeout=PROJECT_CHECK_TIMEOUT)
        except (CommandNotFound, CommandTimeout) as e:
            return CheckItem(NAME_PROJECT, "skipped", f"没有运行 {CHECK_SCRIPT}:{e}")
        mine = []
        for raw in strip_ansi(result.out).splitlines():
            if (m := _LINE_WARNING.search(raw)) is not None:
                path = os.path.relpath(m.group(1), workdir) if os.path.isabs(m.group(1)) else m.group(1)
                change = coffee.get(path)
                if change is not None and change.touches(int(m.group(2))):
                    mine.append(f"{path} 第 {m.group(2)} 行{m.group(3).strip()}")
            elif (m := _FILE_WARNING.search(raw)) is not None:
                path = os.path.relpath(m.group(1), workdir) if os.path.isabs(m.group(1)) else m.group(1)
                change = coffee.get(path)
                if change is not None and change.added:  # 老文件缺 module.exports 不是这次改动造成的
                    mine.append(f"{path} 没有 module.exports")
        if mine:
            return CheckItem(NAME_PROJECT, "warn", "\n".join(mine))
        return CheckItem(NAME_PROJECT, "ok", "AI 改动的地方没有新增警告")
