"""运行日志:写进数据目录、自动轮转和清理。"""

import logging
import os
import time

import pytest

from fix_mate import logging_setup as ls


@pytest.fixture(autouse=True)
def restore_logging():
    """setup_logging 改的是全局的日志配置,每个用例结束后还原,免得影响别的测试。"""
    names = ("", "fix_mate", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {
        n: (list(logging.getLogger(n).handlers), logging.getLogger(n).level, logging.getLogger(n).propagate)
        for n in names
    }
    yield
    for handler in list(logging.getLogger().handlers) + list(logging.getLogger("fix_mate").handlers):
        handler.close()
    for n, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(n)
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate


def test_logs_go_to_a_file_under_the_data_directory(tmp_path):
    path = ls.setup_logging(tmp_path)
    assert path == tmp_path / "logs" / "fixmate.log"
    logging.getLogger("fix_mate.test").info("你好,日志")
    for handler in logging.getLogger("fix_mate").handlers:
        handler.flush()
    assert "你好,日志" in path.read_text(encoding="utf-8")


def test_the_log_file_rotates_and_the_total_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "MAX_BYTES", 2000)
    monkeypatch.setattr(ls, "BACKUPS", 2)
    path = ls.setup_logging(tmp_path)
    logger = logging.getLogger("fix_mate.rotate")
    for i in range(400):
        logger.info("第 %d 行,一些填充内容 %s", i, "x" * 40)
    files = sorted(p.name for p in path.parent.iterdir())
    assert files == ["fixmate.log", "fixmate.log.1", "fixmate.log.2"]  # 最多留 2 个旧文件,更早的被删
    assert sum(p.stat().st_size for p in path.parent.iterdir()) < 3 * 2000 + 500


def test_cleanup_removes_files_older_than_the_retention_and_trims_the_service_log(tmp_path):
    old = tmp_path / "old.log"
    old.write_text("旧")
    stale = time.time() - (ls.KEEP_DAYS + 1) * 86400
    os.utime(old, (stale, stale))
    fresh = tmp_path / "fixmate.log.1"
    fresh.write_text("新")
    big = tmp_path / ls.SERVICE_LOG_NAME
    big.write_bytes(b"a" * (ls.SERVICE_LOG_LIMIT * 3))
    ls.cleanup(tmp_path)
    assert not old.exists() and fresh.exists()
    assert big.stat().st_size <= ls.SERVICE_LOG_LIMIT


def test_an_unwritable_directory_falls_back_to_the_console_only(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("不是目录")
    assert ls.setup_logging(blocker) is None  # logs 目录建不出来,不能影响启动
