"""运行日志:写进数据目录的 logs/ 下,自动轮转和清理,不会越积越大。

- `fixmate.log`:单个文件最多 5MB,最多留 5 个旧文件(合计不超过约 30MB);超过的最旧的自动删除。
- 启动时再清一次:删掉 logs/ 里超过 30 天没动过的文件,并把后台服务的输出文件 `service.log` 截到 1MB 以内
  (它由 launchd 写,不会自己轮转)。
- FixMate 自己的日志(`fix_mate.*`)记 INFO 及以上,方便事后查「发生了什么」;第三方库只记 WARNING 及以上。
  终端里照常输出。
"""

import logging
import logging.handlers
import os
import time
from pathlib import Path

LOG_NAME = "fixmate.log"
SERVICE_LOG_NAME = "service.log"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 5
KEEP_DAYS = 30
SERVICE_LOG_LIMIT = 1024 * 1024
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def log_dir(data_dir: Path) -> Path:
    return data_dir / "logs"


def cleanup(directory: Path, *, now: float | None = None) -> None:
    """删掉太旧的日志文件,并把后台服务的输出文件截小。任何失败都忽略:清理不能影响启动。"""
    now = time.time() if now is None else now
    for path in directory.glob("*"):
        try:
            if not path.is_file():
                continue
            if now - path.stat().st_mtime > KEEP_DAYS * 86400:
                path.unlink()
            elif path.name == SERVICE_LOG_NAME and path.stat().st_size > SERVICE_LOG_LIMIT:
                data = path.read_bytes()[-SERVICE_LOG_LIMIT // 2 :]
                path.write_bytes(data)
        except OSError:
            continue


def setup_logging(data_dir: Path) -> Path | None:
    """配置日志,返回日志文件路径;目录建不出来(权限等)时只输出到终端,返回 None。"""
    level = getattr(logging, os.environ.get("FIXMATE_LOG_LEVEL", "INFO").upper(), logging.INFO)
    formatter = logging.Formatter(FORMAT)
    console = logging.StreamHandler()
    console.setFormatter(formatter)

    handlers: list[logging.Handler] = [console]
    path: Path | None = None
    try:
        directory = log_dir(data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        cleanup(directory)
        path = directory / LOG_NAME
        file_handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)
    except OSError:
        path = None

    app = logging.getLogger("fix_mate")
    app.setLevel(level)
    app.propagate = False
    _replace(app, handlers)
    # 其它库(uvicorn、httpx、langgraph…)只记警告和错误,以及没被捕获的异常
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    _replace(root, handlers)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)  # 每个请求一行,太吵,而且没有排查价值
    return path


def _replace(logger: logging.Logger, handlers: list[logging.Handler]) -> None:
    for old in list(logger.handlers):
        logger.removeHandler(old)
    for handler in handlers:
        logger.addHandler(handler)
