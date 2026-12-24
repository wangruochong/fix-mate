"""SQLite 连接和表结构。

约定:数据库连接只在事件循环所在的线程里使用,所以不会有并发访问。
本地单用户,数据量小,直接用标准库 sqlite3 加手写 SQL,一眼能看懂。

每张表只把需要查询的字段单独成列,其余整个对象存成 JSON(`data` 列)。
表结构的版本记在 `PRAGMA user_version` 里,改表结构时在 MIGRATIONS 末尾追加一条。
"""

import sqlite3
from contextlib import closing
from pathlib import Path

FIRST_MULTI_PROJECT_SCHEMA = 7

MIGRATIONS = [
    # 版本 0 -> 1:初始表结构
    """
    CREATE TABLE defects (
        id         TEXT PRIMARY KEY,
        state      TEXT NOT NULL,
        created_at TEXT NOT NULL,
        data       TEXT NOT NULL
    );
    CREATE TABLE lists (
        id       TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        data     TEXT NOT NULL
    );
    CREATE TABLE notifications (
        id       TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        data     TEXT NOT NULL
    );
    CREATE TABLE meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # 版本 1 -> 2:AI 会话号。暂停后恢复时,靠它接着上次的对话继续
    """
    CREATE TABLE fix_sessions (
        defect_id  TEXT PRIMARY KEY,
        session_id TEXT NOT NULL
    );
    """,
    # 版本 2 -> 3:接受流程的进度。接受包含不可撤销的动作,做到哪一步必须落盘
    """
    CREATE TABLE accept_progress (
        defect_id TEXT PRIMARY KEY,
        data      TEXT NOT NULL
    );
    """,
    # 版本 3 -> 4:界面里可以修改的设置(整个设置对象存成一行 JSON)
    """
    CREATE TABLE settings (
        key  TEXT PRIMARY KEY,
        data TEXT NOT NULL
    );
    """,
    # 版本 4 -> 5:新的处理模型(单一队列 + 置顶列表 + 事件日志)。**不迁移旧数据,清空重来**:
    # 清单不再有开始/排队/紧急状态,缺陷也多了新状态和字段,旧数据没有保留的价值。设置也一并清掉,飞书和 Jenkins 要重新填。
    # LangGraph 的检查点在另一个文件(checkpoints.db),里面按缺陷编号存着旧进度,缺陷重新导入后会被误当成已有进度,
    # 所以同时在 meta 里留一个标记,引擎打开检查点库之前看到它就删掉那个文件(见 Repository.take_checkpoint_reset)
    """
    BEGIN;
    DELETE FROM defects;
    DELETE FROM notifications;
    DELETE FROM meta;
    DELETE FROM fix_sessions;
    DELETE FROM accept_progress;
    DELETE FROM settings;
    DROP TABLE IF EXISTS lists;
    CREATE TABLE lists (
        id       TEXT PRIMARY KEY,
        position INTEGER NOT NULL,
        data     TEXT NOT NULL
    );
    -- 置顶列表:position 越小越靠前。AUTOINCREMENT 保证追加到末尾时位置只增不减;插到最前面用 MIN(position) - 1
    CREATE TABLE pins (
        position  INTEGER PRIMARY KEY AUTOINCREMENT,
        defect_id TEXT NOT NULL UNIQUE
    );
    -- 事件日志:统计和每日额度都从它算。data 是 JSON 文本,at 是 UTC 的 ISO 时间(定宽,可以直接按字符串比较)
    CREATE TABLE defect_events (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        defect_id TEXT NOT NULL,
        at        TEXT NOT NULL,
        kind      TEXT NOT NULL,
        data      TEXT NOT NULL
    );
    CREATE INDEX defect_events_by_defect ON defect_events (defect_id);
    CREATE INDEX defect_events_by_time ON defect_events (at);
    INSERT INTO meta (key, value) VALUES ('reset_checkpoints', '1');
    COMMIT;
    """,
    # 版本 5 -> 6:方案基于哪个 main 提交。「方案可能过期」按它重算:基线之后 main 上有没有提交改过方案改的文件
    """
    CREATE TABLE fix_bases (
        defect_id   TEXT PRIMARY KEY,
        base_commit TEXT NOT NULL
    );
    """,
    # 多项目:一轮流程绑定到实际使用的专属仓库。旧正式数据目录不由新版本自动打开。
    """
    CREATE TABLE work_targets (
        defect_id TEXT PRIMARY KEY,
        data TEXT NOT NULL
    );
    """,
    # 关闭归档与历史轮次:独立于缺陷、补充和统计事件,不改旧数据。
    """
    CREATE TABLE closed_archives (
        completion_id INTEGER PRIMARY KEY,
        defect_id TEXT NOT NULL,
        space TEXT NOT NULL,
        outcome TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        pending INTEGER NOT NULL DEFAULT 1
    );
    CREATE UNIQUE INDEX active_closed_archive ON closed_archives(defect_id) WHERE active = 1;
    CREATE INDEX defect_events_by_round ON defect_events(defect_id, kind, id);
    """,
]


class OldDatabase(RuntimeError):
    pass


def reject_old_database(path: Path) -> None:
    """正式启动时,即使显式指定数据目录也不打开旧版数据库。只读检查,不触发迁移。"""
    if not path.exists():
        return
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
    if version < FIRST_MULTI_PROJECT_SCHEMA:
        raise OldDatabase(
            "这是旧版 FixMate 的数据目录,新版本不会自动迁移。请用旧版检查并完成未结束的发布,"
            "然后使用新版默认目录 ~/.fixmate-projects,或指定一个新的 FIXMATE_DATA_DIR。旧数据未修改。"
        )


def open_database(path: Path | str) -> sqlite3.Connection:
    """打开数据库,必要时建表或升级。path 可以是 ':memory:'(测试用)。"""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None 是自动提交模式:每条语句立即写入磁盘。
    # (默认模式会悄悄开启事务,不手动 commit 就不落盘,进程一退出数据全丢。)
    # 需要多步一起成功或失败时,用 Repository.transaction() 显式开启事务。
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for target, script in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(script)
        conn.execute(f"PRAGMA user_version = {target}")
