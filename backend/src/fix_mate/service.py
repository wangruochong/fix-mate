"""macOS 后台服务(实验性):让系统(launchd 的用户级 LaunchAgent)在后台替你执行 `fixmate run`。

登录后自动启动、崩溃 15 秒后自动重启,不占终端。launchd 的环境很干净,找不到 node、claude、meegle、git,
所以安装时把当时终端里的 PATH 记进配置;之后换了这些命令的位置要重新 `fixmate install`。
和 `fixmate run` 同一个程序、同一份数据,同一时间只能有一个(端口会冲突)。

所有会碰系统的动作(launchctl、端口、HTTP)都从参数传入,测试里换成假的。
"""

import os
import plistlib
import shutil
import socket
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

LABEL = "com.fixmate.server"
THROTTLE_SECONDS = 15
SERVICE_LOG = "service.log"

#: 运行 launchctl:参数 → (退出码, 输出)
Launchctl = Callable[[list[str]], tuple[int, str]]


class ServiceError(Exception):
    """消息直接展示给用户。"""


def default_home() -> Path:
    """服务配置放在哪个家目录下。单独成函数,测试里换成临时目录,免得写进用户真实的 LaunchAgents。"""
    return Path.home()


def plist_path(home: Path | None = None) -> Path:
    return (home or default_home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def program_arguments() -> list[str]:
    """让 launchd 执行的命令:当前这个 fixmate + run。

    打包成独立程序时就是它自己;否则优先用 PATH 里的 fixmate,找不到再用当前的 Python 运行模块。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "run"]
    found = shutil.which("fixmate")
    if found:
        return [str(Path(found).resolve()), "run"]
    return [sys.executable, "-m", "fix_mate", "run"]


def make_plist(*, program: list[str], path_env: str, home: Path, data_dir: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": program,
            "EnvironmentVariables": {"PATH": path_env, "HOME": str(home)},
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": THROTTLE_SECONDS,
            "StandardOutPath": str(data_dir / "logs" / SERVICE_LOG),
            "StandardErrorPath": str(data_dir / "logs" / SERVICE_LOG),
        }
    )


def run_launchctl(args: list[str]) -> tuple[int, str]:
    result = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)
    return result.returncode, (result.stdout + result.stderr).strip()


def port_in_use(host: str, port: int) -> bool:
    """端口上是不是已经有程序在监听。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0


def responding(host: str, port: int) -> bool:
    """FixMate 的服务是不是在响应(请求 /api/setup,3 秒超时)。"""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/setup", timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


@dataclass
class ServiceStatus:
    installed: bool
    loaded: bool
    details: list[str]  # launchd 报告的 state、pid、last exit code


def install(
    *,
    data_dir: Path,
    host: str,
    port: int,
    demo: bool = False,
    home: Path | None = None,
    path_env: str | None = None,
    launchctl: Launchctl | None = None,
    in_use: Callable[[str, int], bool] | None = None,
    program: list[str] | None = None,
    uid: int | None = None,
) -> Path:
    """写好配置并让 launchd 启动服务。返回配置文件路径。

    launchctl、in_use 默认到调用时才取真的实现(不能写成参数默认值:那样在定义时就固定了,测试里换不掉,
    测试就可能真的往用户的系统里装一个服务)。
    """
    launchctl = launchctl or run_launchctl
    in_use = in_use or port_in_use
    if demo:
        raise ServiceError("演示模式不能装成后台服务。")
    if in_use(host, port):
        raise ServiceError(
            f"端口 {port} 已经有程序在监听(可能是你手动运行的 fixmate,或者服务已经装好了)。"
            "请先停掉它(终端里按 Ctrl+C,或 fixmate uninstall)再安装。"
        )
    home = home or default_home()
    path = plist_path(home)
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        make_plist(
            program=program or program_arguments(),
            path_env=path_env if path_env is not None else os.environ.get("PATH", ""),
            home=home,
            data_dir=data_dir,
        )
    )
    domain = f"gui/{os.getuid() if uid is None else uid}"
    launchctl(["bootout", f"{domain}/{LABEL}"])  # 之前装过的先卸掉;没装过会报错,忽略
    code, output = launchctl(["bootstrap", domain, str(path)])
    if code != 0:
        raise ServiceError(f"让 launchd 启动服务失败:{output or f'退出码 {code}'}")
    return path


def uninstall(*, home: Path | None = None, launchctl: Launchctl | None = None, uid: int | None = None) -> bool:
    """卸载服务并删掉配置,数据不动。返回之前是否装过。"""
    launchctl = launchctl or run_launchctl
    path = plist_path(home)
    was_installed = path.exists()
    launchctl(["bootout", f"gui/{os.getuid() if uid is None else uid}/{LABEL}"])
    path.unlink(missing_ok=True)
    return was_installed


def status(*, home: Path | None = None, launchctl: Launchctl | None = None, uid: int | None = None) -> ServiceStatus:
    launchctl = launchctl or run_launchctl
    installed = plist_path(home).exists()
    code, output = launchctl(["print", f"gui/{os.getuid() if uid is None else uid}/{LABEL}"])
    if code != 0:
        return ServiceStatus(installed=installed, loaded=False, details=[])
    wanted = ("state =", "pid =", "last exit code")
    details = [line.strip() for line in output.splitlines() if any(line.strip().startswith(w) for w in wanted)]
    return ServiceStatus(installed=installed, loaded=True, details=details)
