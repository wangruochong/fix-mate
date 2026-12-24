"""仓储:所有读写数据库的方法都在这里,别处不写 SQL。

调用方负责保证同一时间只有一个修改在进行(见 services/scheduler.py 的锁),
需要多步修改同时成功或同时失败时,用 `with repo.transaction():`。
"""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from fix_mate.domain.events_log import DefectEvent
from fix_mate.domain.models import AcceptRecord, AppNotification, Defect, ListRecord, WorkTarget
from fix_mate.domain.settings import AppSettings


class Repository:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._in_transaction = False

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """块里的修改要么全部生效,要么全部撤销。可以嵌套,以最外层为准。"""
        if self._in_transaction:
            yield
            return
        self._conn.execute("BEGIN")
        self._in_transaction = True
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")
        finally:
            self._in_transaction = False

    # ---------------------------------------------------------------- 缺陷

    def all_defects(self) -> list[Defect]:
        """新的在前。"""
        rows = self._conn.execute("SELECT data FROM defects ORDER BY created_at DESC, id").fetchall()
        return [Defect.model_validate_json(r["data"]) for r in rows]

    def visible_defects(self) -> list[Defect]:
        rows = self._conn.execute(
            "SELECT data FROM defects WHERE NOT EXISTS "
            "(SELECT 1 FROM closed_archives WHERE defect_id = defects.id AND active = 1) "
            "ORDER BY created_at DESC, id"
        )
        return [Defect.model_validate_json(r["data"]) for r in rows]

    def archived_ids(self) -> set[str]:
        rows = self._conn.execute("SELECT defect_id FROM closed_archives WHERE active = 1")
        return {row["defect_id"] for row in rows}

    def active_archive(self, defect_id: str) -> tuple[int, str, bool] | None:
        row = self._conn.execute(
            "SELECT completion_id, space, pending FROM closed_archives WHERE defect_id = ? AND active = 1", (defect_id,)
        ).fetchone()
        return (row["completion_id"], row["space"], bool(row["pending"])) if row else None

    def archive_candidates(self, cutoff: datetime, after: str, limit: int) -> list[tuple[str, int]]:
        rows = self._conn.execute(
            """
            SELECT d.id, e.id AS completion_id FROM defects d
            JOIN defect_events e ON e.id = (
                SELECT id FROM defect_events WHERE defect_id = d.id AND kind IN ('resolved', 'reopened', 'reprocessed')
                ORDER BY id DESC LIMIT 1
            )
            WHERE d.id > ? AND d.state IN ('accepted', 'rejected', 'passed')
            AND e.kind = 'resolved' AND e.at < ? AND json_extract(e.data, '$.outcome') = d.state
            AND NOT EXISTS (SELECT 1 FROM closed_archives WHERE defect_id = d.id AND active = 1)
            ORDER BY d.id LIMIT ?
            """,
            (after, _event_time(cutoff), limit),
        )
        return [(row["id"], row["completion_id"]) for row in rows]

    def current_completion(self, defect_id: str) -> DefectEvent | None:
        row = self._conn.execute(
            "SELECT * FROM defect_events WHERE defect_id = ? AND kind IN ('resolved', 'reopened', 'reprocessed') "
            "ORDER BY id DESC LIMIT 1",
            (defect_id,),
        ).fetchone()
        return _event_from_row(row) if row and row["kind"] == "resolved" else None

    def archive_defect(self, defect: Defect, completion_id: int, space: str) -> None:
        assert defect.outcome is not None
        self._conn.execute(
            "INSERT INTO closed_archives (completion_id, defect_id, space, outcome) VALUES (?, ?, ?, ?)",
            (completion_id, defect.id, space, defect.outcome.model_dump_json()),
        )

    def pending_archives(self, after: int, limit: int) -> list[tuple[str, int]]:
        rows = self._conn.execute(
            "SELECT defect_id, completion_id FROM closed_archives WHERE active = 1 AND pending = 1 "
            "AND completion_id > ? ORDER BY completion_id LIMIT ?",
            (after, limit),
        )
        return [(row["defect_id"], row["completion_id"]) for row in rows]

    def finish_archive_cleanup(self, completion_id: int) -> None:
        self._conn.execute("UPDATE closed_archives SET pending = 0 WHERE completion_id = ?", (completion_id,))

    def restore_archive(self, completion_id: int) -> None:
        self._conn.execute(
            "UPDATE closed_archives SET active = 0, pending = 0 WHERE completion_id = ?", (completion_id,)
        )

    def known_defect_ids(self) -> set[str]:
        return {row["id"] for row in self._conn.execute("SELECT id FROM defects")}

    def get_defect(self, defect_id: str) -> Defect | None:
        row = self._conn.execute("SELECT data FROM defects WHERE id = ?", (defect_id,)).fetchone()
        return Defect.model_validate_json(row["data"]) if row else None

    def save_defect(self, defect: Defect) -> None:
        self._conn.execute(
            """
            INSERT INTO defects (id, state, created_at, data) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET state = excluded.state, data = excluded.data
            """,
            (
                defect.id,
                defect.state,
                defect.created_at.isoformat(),
                # pinned 是读取时按置顶列表算出来的,存下来只会过期
                defect.model_dump_json(exclude_none=True, exclude={"pinned", "accepting"}),
            ),
        )

    # ---------------------------------------------------------------- 清单

    def all_lists(self) -> list[ListRecord]:
        """按创建顺序。"""
        rows = self._conn.execute("SELECT data FROM lists ORDER BY position").fetchall()
        return [ListRecord.model_validate_json(r["data"]) for r in rows]

    def save_list(self, record: ListRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO lists (id, position, data)
            VALUES (?, (SELECT COALESCE(MAX(position), 0) + 1 FROM lists), ?)
            ON CONFLICT(id) DO UPDATE SET data = excluded.data
            """,
            (record.id, record.model_dump_json()),
        )

    def delete_list(self, list_id: str) -> None:
        self._conn.execute("DELETE FROM lists WHERE id = ?", (list_id,))

    # ---------------------------------------------------------------- 置顶列表

    def pin_ids(self) -> list[str]:
        """置顶的缺陷,按处理顺序(最靠前的在前)。"""
        return [r["defect_id"] for r in self._conn.execute("SELECT defect_id FROM pins ORDER BY position")]

    def add_pin(self, defect_id: str) -> None:
        """追加到置顶列表末尾。已经在列表里就不动(位置不变)。"""
        self._conn.execute("INSERT OR IGNORE INTO pins (defect_id) VALUES (?)", (defect_id,))

    def add_pin_front(self, defect_id: str) -> None:
        """放到置顶列表最前面。已经在列表里就移过去。"""
        with self.transaction():
            self.remove_pin(defect_id)
            self._conn.execute(
                "INSERT INTO pins (position, defect_id) VALUES ((SELECT COALESCE(MIN(position), 1) - 1 FROM pins), ?)",
                (defect_id,),
            )

    def remove_pin(self, defect_id: str) -> None:
        self._conn.execute("DELETE FROM pins WHERE defect_id = ?", (defect_id,))

    def remove_pins(self, defect_ids: Iterable[str]) -> None:
        with self.transaction():
            for defect_id in defect_ids:
                self.remove_pin(defect_id)

    # ---------------------------------------------------------------- 事件日志

    def add_event(self, defect_id: str, at: datetime, kind: str, data: dict | None = None) -> None:
        self._conn.execute(
            "INSERT INTO defect_events (defect_id, at, kind, data) VALUES (?, ?, ?, ?)",
            (defect_id, _event_time(at), kind, json.dumps(data or {}, ensure_ascii=False)),
        )

    def events_since(self, since: datetime, kinds: Iterable[str] | None = None) -> list[DefectEvent]:
        """发生在 since 及之后的事件,按时间先后。kinds 不为空时只要这些种类。"""
        rows = self._conn.execute(
            "SELECT * FROM defect_events WHERE at >= ? ORDER BY at, id", (_event_time(since),)
        ).fetchall()
        wanted = set(kinds) if kinds is not None else None
        return [_event_from_row(r) for r in rows if wanted is None or r["kind"] in wanted]

    def all_events(self) -> list[DefectEvent]:
        rows = self._conn.execute("SELECT * FROM defect_events ORDER BY at, id").fetchall()
        return [_event_from_row(r) for r in rows]

    # ---------------------------------------------------------------- 强制处理的缺陷

    def forced_ids(self) -> set[str]:
        """用户点了「继续」(或对方回复后要继续处理)的缺陷:不受自动处理开关和每日额度的限制。开始处理时移除。"""
        return self._scheduled_ids("forced_ids")

    def manual_start_ids(self) -> set[str]:
        """排队期间点了底栏「开始处理」的缺陷,不和继续/重新处理混用。"""
        return self._scheduled_ids("manual_start_ids")

    def add_manual_start(self, defect_id: str) -> None:
        self._save_scheduled_ids("manual_start_ids", self.manual_start_ids() | {defect_id})

    def remove_manual_start(self, defect_id: str) -> None:
        current = self.manual_start_ids()
        if defect_id in current:
            self._save_scheduled_ids("manual_start_ids", current - {defect_id})

    def _scheduled_ids(self, key: str) -> set[str]:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return set(json.loads(row["value"])) if row else set()

    def add_forced(self, defect_id: str) -> None:
        self._save_forced(self.forced_ids() | {defect_id})

    def remove_forced(self, defect_id: str) -> None:
        current = self.forced_ids()
        if defect_id in current:
            self._save_forced(current - {defect_id})

    def _save_forced(self, ids: set[str]) -> None:
        self._save_scheduled_ids("forced_ids", ids)

    def _save_scheduled_ids(self, key: str, ids: set[str]) -> None:
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(sorted(ids))),
        )

    # ---------------------------------------------------------------- 通知

    def add_notification(self, notification: AppNotification) -> None:
        self._conn.execute(
            "INSERT INTO notifications (id, position, data) "
            "VALUES (?, (SELECT COALESCE(MAX(position), 0) + 1 FROM notifications), ?)",
            (notification.id, notification.model_dump_json(exclude_none=True)),
        )

    def notifications(self, limit: int = 50) -> list[AppNotification]:
        """新的在前。"""
        rows = self._conn.execute("SELECT data FROM notifications ORDER BY position DESC LIMIT ?", (limit,)).fetchall()
        return [AppNotification.model_validate_json(r["data"]) for r in rows]

    def mark_notifications_read(self) -> None:
        for n in self.notifications(limit=1000):
            if n.unread:
                n.unread = False
                self._conn.execute(
                    "UPDATE notifications SET data = ? WHERE id = ?", (n.model_dump_json(exclude_none=True), n.id)
                )

    # ---------------------------------------------------------------- 处理目标

    def get_work_target(self, defect_id: str) -> WorkTarget | None:
        row = self._conn.execute("SELECT data FROM work_targets WHERE defect_id = ?", (defect_id,)).fetchone()
        return WorkTarget.model_validate_json(row["data"]) if row else None

    def save_work_target(self, defect_id: str, target: WorkTarget) -> None:
        self._conn.execute(
            "INSERT INTO work_targets (defect_id, data) VALUES (?, ?) "
            "ON CONFLICT(defect_id) DO UPDATE SET data = excluded.data",
            (defect_id, target.model_dump_json()),
        )

    def delete_work_target(self, defect_id: str) -> None:
        self._conn.execute("DELETE FROM work_targets WHERE defect_id = ?", (defect_id,))

    # ---------------------------------------------------------------- AI 会话号

    def get_session_id(self, defect_id: str) -> str | None:
        row = self._conn.execute("SELECT session_id FROM fix_sessions WHERE defect_id = ?", (defect_id,)).fetchone()
        return row["session_id"] if row else None

    def save_session_id(self, defect_id: str, session_id: str) -> None:
        self._conn.execute(
            "INSERT INTO fix_sessions (defect_id, session_id) VALUES (?, ?) "
            "ON CONFLICT(defect_id) DO UPDATE SET session_id = excluded.session_id",
            (defect_id, session_id),
        )

    def delete_session_id(self, key: str) -> None:
        """键是缺陷编号(修复会话)或 `assess:<编号>`(判断会话),见 engine/external.py 的 assess_session_key。
        累计费用与材料快照随会话一起删除。"""
        self._conn.execute(
            "DELETE FROM fix_sessions WHERE defect_id IN (?, ?, ?)", (key, f"{key}#cost", f"{key}#materials")
        )

    # ---------------------------------------------------------------- 方案的基线提交

    def get_fix_base(self, defect_id: str) -> str | None:
        row = self._conn.execute("SELECT base_commit FROM fix_bases WHERE defect_id = ?", (defect_id,)).fetchone()
        return row["base_commit"] if row else None

    def save_fix_base(self, defect_id: str, base_commit: str) -> None:
        self._conn.execute(
            "INSERT INTO fix_bases (defect_id, base_commit) VALUES (?, ?) "
            "ON CONFLICT(defect_id) DO UPDATE SET base_commit = excluded.base_commit",
            (defect_id, base_commit),
        )

    def delete_fix_base(self, defect_id: str) -> None:
        self._conn.execute("DELETE FROM fix_bases WHERE defect_id = ?", (defect_id,))

    # ---------------------------------------------------------------- 接受流程的进度

    def get_accept_record(self, defect_id: str) -> AcceptRecord:
        row = self._conn.execute("SELECT data FROM accept_progress WHERE defect_id = ?", (defect_id,)).fetchone()
        return AcceptRecord.model_validate_json(row["data"]) if row else AcceptRecord()

    def save_accept_record(self, defect_id: str, record: AcceptRecord) -> None:
        self._conn.execute(
            "INSERT INTO accept_progress (defect_id, data) VALUES (?, ?) "
            "ON CONFLICT(defect_id) DO UPDATE SET data = excluded.data",
            (defect_id, record.model_dump_json()),
        )

    def delete_accept_record(self, defect_id: str) -> None:
        self._conn.execute("DELETE FROM accept_progress WHERE defect_id = ?", (defect_id,))

    def has_accept_record(self, defect_id: str) -> bool:
        return (
            self._conn.execute("SELECT 1 FROM accept_progress WHERE defect_id = ?", (defect_id,)).fetchone() is not None
        )

    def unfinished_accepts(self) -> dict[str, AcceptRecord]:
        """做了一半的接受流程:defect_id -> 进度。"""
        rows = self._conn.execute("SELECT defect_id, data FROM accept_progress").fetchall()
        return {r["defect_id"]: AcceptRecord.model_validate_json(r["data"]) for r in rows}

    # ---------------------------------------------------------------- 界面里可以修改的设置

    def get_app_settings(self) -> AppSettings | None:
        """还没保存过就返回 None,由调用方用环境变量给出的默认值。"""
        row = self._conn.execute("SELECT data FROM settings WHERE key = 'app'").fetchone()
        return AppSettings.model_validate_json(row["data"]) if row else None

    def save_app_settings(self, settings: AppSettings) -> None:
        self._conn.execute(
            "INSERT INTO settings (key, data) VALUES ('app', ?) ON CONFLICT(key) DO UPDATE SET data = excluded.data",
            (settings.model_dump_json(),),
        )

    # ---------------------------------------------------------------- 计数器和杂项

    def next_counter(self, name: str) -> int:
        """递增并返回一个计数器,用来生成不重复的 id。"""
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (name,)).fetchone()
        value = (int(row["value"]) if row else 0) + 1
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (name, str(value)),
        )
        return value

    def take_checkpoint_reset(self) -> bool:
        """业务库刚做过「清空重来」的迁移、检查点库还没跟着清吗?返回 True 时标记同时清掉,调用方必须马上去删检查点库。"""
        cur = self._conn.execute("DELETE FROM meta WHERE key = 'reset_checkpoints'")
        return cur.rowcount > 0

    def is_empty(self) -> bool:
        return self._conn.execute("SELECT COUNT(*) FROM defects").fetchone()[0] == 0

    def clear_all(self) -> None:
        for table in (
            "defects", "lists", "notifications", "meta", "fix_sessions", "accept_progress", "pins", "defect_events",
            "fix_bases", "work_targets", "closed_archives",
        ):  # fmt: skip
            self._conn.execute(f"DELETE FROM {table}")


def _event_time(at: datetime) -> str:
    """事件时间统一存成 UTC、固定带微秒的 ISO 文本,这样可以直接按字符串比较先后。"""
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _event_from_row(row: sqlite3.Row) -> DefectEvent:
    return DefectEvent(
        id=row["id"],
        defect_id=row["defect_id"],
        at=datetime.fromisoformat(row["at"]),
        kind=row["kind"],
        data=json.loads(row["data"]),
    )


class RepositorySessions:
    """把 Repository 适配成引擎需要的 `SessionStore`。"""

    def __init__(self, repo: Repository):
        self._repo = repo

    def get(self, key: str) -> str | None:
        return self._repo.get_session_id(key)

    def save(self, key: str, session_id: str) -> None:
        self._repo.save_session_id(key, session_id)

    def delete(self, key: str) -> None:
        self._repo.delete_session_id(key)


class RepositoryAcceptProgress:
    """把 Repository 适配成接受流程需要的 `AcceptProgressStore`。"""

    def __init__(self, repo: Repository):
        self._repo = repo

    def get(self, defect_id: str) -> AcceptRecord:
        return self._repo.get_accept_record(defect_id)

    def save(self, defect_id: str, record: AcceptRecord) -> None:
        self._repo.save_accept_record(defect_id, record)

    def delete(self, defect_id: str) -> None:
        self._repo.delete_accept_record(defect_id)

    def unfinished(self) -> dict[str, AcceptRecord]:
        return self._repo.unfinished_accepts()
