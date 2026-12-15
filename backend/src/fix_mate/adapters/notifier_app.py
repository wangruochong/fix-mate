"""FixMate 通知小应用(macOS):一个只负责发系统通知的原生小应用,图标和名字是 FixMate 的。

为什么不用 osascript:它发的通知,发送者永远是「脚本编辑器」(灰色钢笔图标),点一下还会打开脚本编辑器的「打开文件」窗口。
小应用发的通知,图标是 FixMate 的,点击时由它打开页面并定位到缺陷。源码在仓库的 `notifier/main.swift`,
`scripts/build-notifier.sh` 编译(需要 swiftc)。

应用放在**数据目录里**(`<数据目录>/helper/FixMate.app`)而不是 /tmp 或安装目录:macOS 只认向「启动服务」登记过的位置,
/tmp 下的应用通知会被系统拒绝。来源有两个:
- 安装包里的:打包时编译好,放在 fixmate 可执行文件旁边,第一次用时复制到数据目录(升级后版本号变了会重新复制);
- 源码运行(开发):数据目录里没有,仓库里有编译脚本和 swiftc 就现编一次。
都没有就返回 None,调用方退回到 osascript。
"""

import logging
import shutil
import sys
from pathlib import Path

from fix_mate import __version__
from fix_mate.adapters.shell import run

log = logging.getLogger(__name__)

APP_NAME = "FixMate.app"
#: 版本标记放在应用外面(helper/ 目录里):写进应用包里会破坏它的签名
STAMP = ".fixmate-version"
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
#: 仓库根目录(源码运行时才有):notifier/ 和 scripts/ 在这里
REPO_ROOT = Path(__file__).resolve().parents[4]


def target_path(data_dir: Path) -> Path:
    return data_dir / "helper" / APP_NAME


def bundled_app() -> Path | None:
    """安装包里随程序带的小应用(只有打包后的程序才有)。"""
    if not getattr(sys, "frozen", False):
        return None
    candidate = Path(sys.executable).resolve().parent / APP_NAME
    return candidate if candidate.is_dir() else None


def _native_arch() -> str:
    import platform

    return "arm64" if platform.machine() == "arm64" else "x86_64"


async def _register(app: Path, runner=run) -> None:
    """向 macOS 登记这个应用(它才认得这个应用的标识,才肯让它发通知)。"""
    try:
        await runner([LSREGISTER, "-f", "-R", "-trusted", str(app)], timeout=30)
    except Exception:
        log.warning("向 macOS 登记通知小应用失败", exc_info=True)


async def ensure_app(
    data_dir: Path, *, runner=run, bundled: Path | None = None, repo_root: Path | None = None
) -> Path | None:
    """确保数据目录里有可用的通知小应用,返回它的路径;没有办法得到就返回 None。失败只记日志,不抛出。"""
    target = target_path(data_dir)
    stamp = target.parent / STAMP
    try:
        src = bundled if bundled is not None else bundled_app()
        if src is not None:
            if target.is_dir() and stamp.is_file() and stamp.read_text().strip() == __version__:
                return target
            shutil.rmtree(target, ignore_errors=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, target, symlinks=True)
            stamp.write_text(__version__)
            await _register(target, runner)
            return target
        if target.is_dir():
            return target  # 源码运行,之前编过
        root = repo_root if repo_root is not None else REPO_ROOT
        script = root / "scripts" / "build-notifier.sh"
        if not script.is_file() or shutil.which("swiftc") is None:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        result = await runner([str(script), _native_arch(), str(target)], timeout=300)
        if not result.ok:
            log.warning("编译通知小应用失败:%s", result.err[:300])
            shutil.rmtree(target, ignore_errors=True)
            return None
        stamp.write_text("source")
        await _register(target, runner)
        return target
    except Exception:
        log.warning("准备通知小应用失败,退回到 osascript", exc_info=True)
        return None
