"""FixMate 用的是哪一个 Claude Code 命令行。

claude-agent-sdk 自带一份(`claude_agent_sdk/_bundled/claude`),并且**优先用它**,没有才找 PATH 里的 claude。
所以登录检查、提示用户怎么登录、实际调用 AI,三处必须是同一个命令行,否则会出现「检查说已登录,实际用的那个没登录」。
这里统一找一次,检查和调用都用它(调用时明确传给 SDK 的 `cli_path`)。
"""

import os
import shutil
from pathlib import Path

import claude_agent_sdk


def find_claude_cli() -> str | None:
    bundled = Path(claude_agent_sdk.__file__).resolve().parent / "_bundled" / "claude"
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    return shutil.which("claude")
