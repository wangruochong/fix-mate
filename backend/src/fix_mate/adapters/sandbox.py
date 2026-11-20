"""开发用的沙盒:模拟「用户的项目」。一个裸 origin 加一个项目目录,里面是几个演示文件。

开发模式下默认把它当作用户的项目根目录,这样开发和测试每次都走真实的流程:
FixMate 从它复制出专属仓库、把 origin 指回沙盒的远端、在里面建分支、提交、接受。完全不碰任何真实项目。
"""

import subprocess
from pathlib import Path

_FILES = {
    "README.md": "# FixMate 沙盒项目\n\n开发模式下 AI 的修改都发生在专属仓库里。\n",
    "src/app.py": "def main():\n    print('hello')\n",
}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def ensure_sandbox(base: Path) -> Path:
    """返回沙盒里的「用户项目」目录。已经存在就直接用,不会重复创建。"""
    origin, project = base / "origin.git", base / "project"
    if project.exists():
        return project
    base.mkdir(parents=True, exist_ok=True)
    _git(base, "init", "--bare", "-b", "main", str(origin))

    seed = base / "seed"
    _git(base, "clone", str(origin), str(seed))
    _configure(seed)
    for name, content in _FILES.items():
        (seed / name).parent.mkdir(parents=True, exist_ok=True)
        (seed / name).write_text(content)
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "init")
    _git(seed, "push", "origin", "main")

    _git(base, "clone", str(origin), str(project))
    return project


def _configure(repo: Path) -> None:
    _git(repo, "config", "user.name", "FixMate")
    _git(repo, "config", "user.email", "fixmate@localhost")
    _git(repo, "config", "commit.gpgsign", "false")


#: 沙盒的专属仓库用这个本地身份提交(开发机器不一定有全局 Git 身份)
SANDBOX_IDENTITY = ("FixMate", "fixmate@localhost")
