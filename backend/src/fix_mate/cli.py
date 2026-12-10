"""命令行入口:`uv run fix-mate` 启动服务。"""

import uvicorn

from fix_mate.config import Settings
from fix_mate.logging_setup import setup_logging


def main() -> None:
    settings = Settings.from_env()
    where = "前端页面由本服务提供" if settings.web_root else "没有找到前端构建产物(先在 web/ 里运行 npm run build)"
    mode = "演示模式:假数据,不碰飞书、Jenkins 和 Claude" if settings.dev else "真实模式"
    print(f"FixMate 启动中({mode}):http://{settings.host}:{settings.port}  ({where})", flush=True)
    print(f"数据目录:{settings.data_dir}", flush=True)
    log_file = setup_logging(settings.data_dir)
    if log_file:
        print(f"日志文件:{log_file}(自动轮转,最多约 30MB)", flush=True)
    uvicorn.run(
        "fix_mate.api.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        # 前端用 SSE 长连接,不设超时的话,按 Ctrl+C 后服务会一直等连接关闭而退不出来
        timeout_graceful_shutdown=3,
        log_config=None,  # 日志由 setup_logging 统一配置,不用 uvicorn 自带的
    )
