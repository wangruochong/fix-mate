"""命令行入口:`fixmate <子命令>`。不带子命令就是 `fixmate run`。

- `fixmate run [-d]`:前台运行(Ctrl+C 停止)。`-d` 是演示模式:假的飞书、Jenkins 和改代码,带演示数据,用独立的数据目录
- `fixmate status`:服务有没有在响应
- `fixmate logs [-f] [-n 行数]`:看日志
- `fixmate notify-test`:发一条测试系统通知(第一次会请求通知授权),看通知能不能收到
"""

import argparse
import os
import sys
import time
from collections.abc import MutableMapping, Sequence
from pathlib import Path

from fix_mate import __version__, local_server
from fix_mate.config import DEMO_DATA_DIR, Settings
from fix_mate.logging_setup import LOG_NAME, log_dir, setup_logging
from fix_mate.store.db import OldDatabase, reject_old_database

#: 演示模式的假 AI 放慢 10 倍(每个缺陷约十几秒,假 Jenkins 约 10 秒),看起来更像真实处理
DEMO_STUB_SPEED = "0.1"


def apply_demo_env(environ: MutableMapping[str, str]) -> None:
    """演示模式的环境变量:你自己已经设置的优先。必须在读取配置之前调用。"""
    environ["FIXMATE_ENV"] = "dev"
    environ.setdefault("FIXMATE_DATA_DIR", str(DEMO_DATA_DIR))
    environ.setdefault("FIXMATE_STUB_SPEED", DEMO_STUB_SPEED)


def port_number(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"端口要是数字,收到:{text}") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"端口要在 1 到 65535 之间,收到:{value}")
    return value


PORT_HELP = (
    "指定端口(默认 8787,也可以用环境变量 FIXMATE_PORT)。端口只管怎么访问,不能用来开第二个实例:同一个数据目录只能有一个"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixmate", description="FixMate:飞书缺陷 → Claude 修复 → 你审核 → 接受发布")
    parser.add_argument("-V", "--version", action="version", version=f"fixmate {__version__}")
    parser.add_argument("-d", "--demo", action="store_true", dest="root_demo", help="等同于 fixmate run -d")
    parser.add_argument("-p", "--port", type=port_number, dest="root_port", help="等同于 fixmate run -p")
    sub = parser.add_subparsers(dest="command", metavar="命令")

    run = sub.add_parser("run", help="前台运行(默认命令),Ctrl+C 停止")
    run.add_argument(
        "-d", "--demo", action="store_true", help="演示模式:假的飞书、Jenkins 和改代码,带演示数据,不碰真实系统"
    )

    run.add_argument("-p", "--port", type=port_number, help=PORT_HELP)

    status = sub.add_parser("status", help="看服务有没有在响应")
    status.add_argument("-p", "--port", type=port_number, help="检查这个端口上的服务(默认 8787)")

    sub.add_parser("notify-test", help="发一条测试系统通知(第一次会请求授权),检查能不能收到")

    logs = sub.add_parser("logs", help="看日志")
    logs.add_argument("-f", "--follow", action="store_true", help="持续跟随新日志,Ctrl+C 退出")
    logs.add_argument("-n", "--lines", type=int, default=50, help="先显示最后多少行(默认 50)")
    return parser


def main(argv: Sequence[str] | None = None, environ: MutableMapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(argv)
    command = args.command or "run"
    if command == "run":
        return cmd_run(
            demo=getattr(args, "demo", False) or args.root_demo,
            port=getattr(args, "port", None) or args.root_port,
            environ=environ,
        )
    if args.root_demo or args.root_port:
        print("-d 和 -p 只用于运行:fixmate run -d -p 8788", file=sys.stderr)
        return 2
    if command == "status" and args.port:
        environ["FIXMATE_PORT"] = str(args.port)
    settings = Settings.from_env()
    if command == "status":
        return cmd_status(settings)
    if command == "logs":
        return cmd_logs(settings, follow=args.follow, lines=args.lines)
    if command == "notify-test":
        return cmd_notify_test(settings)
    raise AssertionError(command)  # argparse 已经限定了子命令


# ------------------------------------------------------------------ run


def serve(settings: Settings) -> None:
    import uvicorn

    uvicorn.run(
        "fix_mate.api.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        # 前端用 SSE 长连接,不设超时的话,按 Ctrl+C 后服务会一直等连接关闭而退不出来
        timeout_graceful_shutdown=3,
        log_config=None,  # 日志由 setup_logging 统一配置,不用 uvicorn 自带的
    )


def cmd_run(
    *, demo: bool, environ: MutableMapping[str, str], port: int | None = None, in_use=None, serve_fn=None
) -> int:
    in_use = in_use or local_server.port_in_use  # 到调用时才取真的实现,测试里才换得掉
    serve_fn = serve_fn or serve
    if demo:
        apply_demo_env(environ)
    if port:
        environ["FIXMATE_PORT"] = str(port)
    settings = Settings.from_env()
    if settings.multi_project_only:
        try:
            reject_old_database(settings.data_dir / "fixmate.db")
        except OldDatabase as e:
            print(e, file=sys.stderr)
            return 1
    try:
        lock = local_server.acquire_instance_lock(settings.data_dir, settings.port)  # 拿着直到进程退出
    except local_server.InstanceRunning as e:
        print(
            f"数据目录 {settings.data_dir} 已经有一个 FixMate 在用了({e}),同一个数据目录只能有一个。\n"
            "  fixmate status   看它在不在响应\n"
            "  要停掉它:在运行它的终端里按 Ctrl+C\n"
            "  想同时开演示模式:fixmate run -d(用的是另一个数据目录)",
            file=sys.stderr,
        )
        return 1
    if in_use(settings.host, settings.port):
        print(
            f"端口 {settings.port} 已经有程序在监听,很可能 FixMate 已经在运行了。\n"
            "  fixmate status   看它是不是 FixMate\n"
            "  要停掉它:在运行它的终端里按 Ctrl+C",
            file=sys.stderr,
        )
        lock.close()
        return 1
    where = "前端页面由本服务提供" if settings.web_root else "没有找到前端构建产物(先在 web/ 里运行 npm run build)"
    mode = "演示模式:假数据,不碰飞书、Jenkins 和 Claude" if settings.dev else "真实模式"
    print(f"FixMate 启动中({mode}):http://{settings.host}:{settings.port}  ({where})", flush=True)
    print(f"数据目录:{settings.data_dir}", flush=True)
    log_file = setup_logging(settings.data_dir)
    if log_file:
        print(f"日志文件:{log_file}(自动轮转,最多约 30MB)", flush=True)
    try:
        serve_fn(settings)
    finally:
        lock.close()
    return 0


# ------------------------------------------------------------------ notify-test


def cmd_notify_test(settings: Settings) -> int:
    import asyncio

    from fix_mate.adapters.desktop_notify import DesktopNotifier
    from fix_mate.adapters.notifier_app import ensure_app

    async def go() -> bool:
        app = await ensure_app(settings.data_dir)
        notifier = DesktopNotifier(
            f"http://{settings.host}:{settings.port}", helper=lambda: ensure_app(settings.data_dir)
        )
        await notifier.notify("FixMate 通知测试", "能看到这条通知,就说明系统通知是通的。点它会打开 FixMate 页面。")
        return app is not None

    used_app = asyncio.run(go())
    if used_app:
        print("已发出一条测试通知(由 FixMate 通知小应用发送)。")
        print("第一次会请求通知授权:请点「允许」。如果没有看到通知:")
        print("  1. 点屏幕右上角的时间,打开通知中心看看;")
        print("  2. 系统设置 → 通知 → FixMate,确认「允许通知」是打开的(建议样式选「提醒」,不会自动消失)。")
    else:
        print(
            "没有找到 FixMate 通知小应用(这个版本没带,或者源码运行时没有 swiftc),已退回用 osascript 发了一条测试通知:"
        )
        print("它显示成「脚本编辑器」发的,点它会打开脚本编辑器的窗口,这是 osascript 的限制。")
    return 0


# ------------------------------------------------------------------ status / logs


def cmd_status(settings: Settings, *, responding=None) -> int:
    responding = responding or local_server.responding
    url = f"http://{settings.host}:{settings.port}"
    if responding(settings.host, settings.port):
        print(f"服务运行中:{url}")
    else:
        print(f"服务没有在 {url} 运行")
    print(f"日志:{log_dir(settings.data_dir) / LOG_NAME}")
    return 0


def tail(path: Path, lines: int) -> list[str]:
    """文件的最后几行。"""
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        block, data = 8192, b""
        while size > 0 and data.count(b"\n") <= lines:
            step = min(block, size)
            size -= step
            f.seek(size)
            data = f.read(step) + data
    return data.decode("utf-8", errors="replace").splitlines()[-lines:] if lines > 0 else []


def cmd_logs(settings: Settings, *, follow: bool, lines: int, sleep=time.sleep, max_polls: int | None = None) -> int:
    path = log_dir(settings.data_dir) / LOG_NAME
    if not path.is_file():
        print(f"还没有日志文件:{path}(先运行一次 fixmate run)", file=sys.stderr)
        return 1
    for line in tail(path, lines):
        print(line)
    if not follow:
        return 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            f.seek(0, os.SEEK_END)
            polls = 0
            while max_polls is None or polls < max_polls:
                polls += 1
                chunk = f.readline()
                if chunk:
                    print(chunk, end="", flush=True)
                    continue
                if path.stat().st_size < f.tell():  # 日志被轮转了,从头读新文件
                    f.seek(0)
                sleep(0.5)
    except KeyboardInterrupt:
        pass
    return 0
