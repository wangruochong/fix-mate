"""命令行入口:`fixmate <子命令>`。不带子命令就是 `fixmate run`。

- `fixmate run [-d]`:前台运行(Ctrl+C 停止)。`-d` 是演示模式:假的飞书、Jenkins 和改代码,带演示数据,用独立的数据目录
- `fixmate status`:服务有没有在响应,后台服务装没装、状态如何
- `fixmate logs [-f] [-n 行数]`:看日志
- `fixmate install` / `fixmate uninstall`:(实验性)装成/卸载 macOS 后台服务,见 `fix_mate.service`
"""

import argparse
import os
import sys
import time
from collections.abc import MutableMapping, Sequence
from pathlib import Path

from fix_mate import __version__, service
from fix_mate.config import Settings
from fix_mate.logging_setup import LOG_NAME, log_dir, setup_logging

DEMO_DATA_DIR = Path.home() / ".fixmate-demo"
#: 演示模式的假 AI 放慢 10 倍(每个缺陷约十几秒,假 Jenkins 约 10 秒),看起来更像真实处理
DEMO_STUB_SPEED = "0.1"


def apply_demo_env(environ: MutableMapping[str, str]) -> None:
    """演示模式的环境变量:你自己已经设置的优先。必须在读取配置之前调用。"""
    environ["FIXMATE_ENV"] = "dev"
    environ.setdefault("FIXMATE_DATA_DIR", str(DEMO_DATA_DIR))
    environ.setdefault("FIXMATE_STUB_SPEED", DEMO_STUB_SPEED)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fixmate", description="FixMate:飞书缺陷 → Claude 修复 → 你审核 → 接受发布")
    parser.add_argument("-V", "--version", action="version", version=f"fixmate {__version__}")
    parser.add_argument("-d", "--demo", action="store_true", dest="root_demo", help="等同于 fixmate run -d")
    sub = parser.add_subparsers(dest="command", metavar="命令")

    run = sub.add_parser("run", help="前台运行(默认命令),Ctrl+C 停止")
    run.add_argument(
        "-d", "--demo", action="store_true", help="演示模式:假的飞书、Jenkins 和改代码,带演示数据,不碰真实系统"
    )

    sub.add_parser("status", help="看服务有没有在响应,以及后台服务的状态")

    logs = sub.add_parser("logs", help="看日志")
    logs.add_argument("-f", "--follow", action="store_true", help="持续跟随新日志,Ctrl+C 退出")
    logs.add_argument("-n", "--lines", type=int, default=50, help="先显示最后多少行(默认 50)")

    sub.add_parser("install", help="(实验性)装成 macOS 后台服务:登录后自动启动、崩溃自动重启")
    sub.add_parser("uninstall", help="(实验性)卸载后台服务,数据不受影响")
    return parser


def main(argv: Sequence[str] | None = None, environ: MutableMapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    args = build_parser().parse_args(argv)
    command = args.command or "run"
    if command == "run":
        return cmd_run(demo=getattr(args, "demo", False) or args.root_demo, environ=environ)
    if args.root_demo:
        print("-d 只用于运行:fixmate run -d", file=sys.stderr)
        return 2
    settings = Settings.from_env()
    if command == "status":
        return cmd_status(settings)
    if command == "logs":
        return cmd_logs(settings, follow=args.follow, lines=args.lines)
    if command == "install":
        return cmd_install(settings)
    return cmd_uninstall(settings)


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


def cmd_run(*, demo: bool, environ: MutableMapping[str, str], in_use=None, serve_fn=None) -> int:
    in_use = in_use or service.port_in_use  # 到调用时才取真的实现,测试里才换得掉
    serve_fn = serve_fn or serve
    if demo:
        apply_demo_env(environ)
    settings = Settings.from_env()
    if in_use(settings.host, settings.port):
        print(
            f"端口 {settings.port} 已经有程序在监听,很可能 FixMate 已经在运行了。\n"
            "  fixmate status     看它是不是 FixMate\n"
            "  fixmate uninstall  如果是装成了后台服务,先卸载\n"
            "  或者换个端口:FIXMATE_PORT=8788 fixmate run",
            file=sys.stderr,
        )
        return 1
    where = "前端页面由本服务提供" if settings.web_root else "没有找到前端构建产物(先在 web/ 里运行 npm run build)"
    mode = "演示模式:假数据,不碰飞书、Jenkins 和 Claude" if settings.dev else "真实模式"
    print(f"FixMate 启动中({mode}):http://{settings.host}:{settings.port}  ({where})", flush=True)
    print(f"数据目录:{settings.data_dir}", flush=True)
    log_file = setup_logging(settings.data_dir)
    if log_file:
        print(f"日志文件:{log_file}(自动轮转,最多约 30MB)", flush=True)
    serve_fn(settings)
    return 0


# ------------------------------------------------------------------ status / logs


def cmd_status(settings: Settings, *, responding=None, launchctl=None) -> int:
    responding = responding or service.responding
    url = f"http://{settings.host}:{settings.port}"
    if responding(settings.host, settings.port):
        print(f"服务运行中:{url}")
    else:
        print(f"服务没有在 {url} 运行")
    state = service.status(launchctl=launchctl)
    if state.loaded:
        print(f"后台服务:已安装并加载({service.LABEL})")
        for line in state.details:
            print(f"  {line}")
    elif state.installed:
        print("后台服务:配置在,但没有加载(fixmate install 重新装一次)")
    else:
        print("后台服务:没有安装(实验性:fixmate install)")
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


# ------------------------------------------------------------------ install / uninstall


def cmd_install(settings: Settings, **kw) -> int:
    try:
        path = service.install(data_dir=settings.data_dir, host=settings.host, port=settings.port, **kw)
    except service.ServiceError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"已安装并启动后台服务({service.LABEL},实验性)。打开 http://{settings.host}:{settings.port}")
    print(f"配置:{path}")
    print("看状态:fixmate status    日志:fixmate logs -f    卸载:fixmate uninstall")
    print("注意:电脑休眠时服务也会暂停(不会拉取新缺陷),唤醒后自动继续。node、claude、meegle 换了位置要重新 install。")
    return 0


def cmd_uninstall(settings: Settings, **kw) -> int:
    was = service.uninstall(**kw)
    print("已卸载后台服务。数据不受影响。" if was else "后台服务本来就没有安装。")
    return 0
