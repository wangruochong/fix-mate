"""应用工厂:装配存储、事件总线和运行时,挂上接口。

真正的业务装配在 `runtime.py`:引擎可以在首次设置完成后才启动,也可以在设置改变后重新装配。
"""

import logging
import mimetypes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from fix_mate.adapters.secrets import SecretStore
from fix_mate.api import routes
from fix_mate.api.security import BodyLimitMiddleware, LocalOnlyMiddleware
from fix_mate.clock import Clock, OffsetClock
from fix_mate.config import Settings
from fix_mate.engine.ports import Accepter, Runner
from fix_mate.runtime import Overrides, Runtime
from fix_mate.seed import apply_seed
from fix_mate.services.attachments import MAX_REQUEST_BYTES
from fix_mate.services.errors import DomainError
from fix_mate.services.events import EventBus
from fix_mate.store.db import open_database, reject_old_database
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)

# 网页应用清单的类型:系统自带的类型表里可能没有 .webmanifest,浏览器要按这个类型读它
mimetypes.add_type("application/manifest+json", ".webmanifest")


def create_app(
    settings: Settings | None = None,
    *,
    runner: Runner | None = None,
    accepter: Accepter | None = None,
    secrets: SecretStore | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    """runner、accepter、secrets 是给测试注入替身用的;传了 runner 就不需要首次设置。"""
    settings = settings or Settings.from_env()
    clock = clock or (OffsetClock() if settings.dev else Clock())  # 开发模式的时钟可以拨(「过一天」)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_path = settings.data_dir / "fixmate.db"
        if settings.multi_project_only:
            reject_old_database(db_path)
        conn = open_database(db_path)
        repo = Repository(conn)
        if settings.seed and repo.is_empty():
            with repo.transaction():
                apply_seed(repo, clock.now())

        bus = EventBus()
        runtime = Runtime(settings, repo, bus, clock, Overrides(runner, accepter, secrets))
        app.state.bus = bus
        app.state.runtime = runtime
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()
            conn.close()

    app = FastAPI(title="FixMate", lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware, max_bytes=MAX_REQUEST_BYTES + 1024 * 1024)  # 留 1MB 给文字和分隔符
    app.add_middleware(LocalOnlyMiddleware)
    app.include_router(routes.router)
    app.include_router(routes.setup_router)
    if settings.dev:
        app.include_router(routes.dev_router)

    web_root = settings.web_root
    if web_root is not None:  # 最后挂载,让 /api 优先匹配;前端是单页应用,所有页面都是同一个 index.html
        app.mount("/", StaticFiles(directory=web_root, html=True), name="web")

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, e: DomainError) -> JSONResponse:
        return routes.error_response(e.message, e.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, e: RequestValidationError) -> JSONResponse:
        return routes.error_response("请求参数不正确", 422)

    return app
