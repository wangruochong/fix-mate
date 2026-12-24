"""存储层测试:数据必须真的写进磁盘,重启后还在。"""

import sqlite3
from datetime import timedelta, timezone

from fix_mate.store.db import MIGRATIONS, open_database
from fix_mate.store.repository import Repository
from tests.conftest import NOW, make_defect, make_list


def test_writes_outside_a_transaction_survive_reopening(tmp_path):
    path = tmp_path / "fixmate.db"
    repo = Repository(open_database(path))
    repo.save_defect(make_defect("A"))
    repo.save_list(make_list("L1", ["A"]))
    # 不显式提交,直接换一个新连接读取(相当于进程退出后重新启动)
    other = Repository(open_database(path))
    assert [d.id for d in other.all_defects()] == ["A"]
    assert [r.id for r in other.all_lists()] == ["L1"]


def test_archive_migration_keeps_old_records_and_queue_survives_reopen(tmp_path):
    from fix_mate.domain.models import Accepted

    path = tmp_path / "fixmate.db"
    with sqlite3.connect(path) as conn:
        for script in MIGRATIONS[:7]:
            conn.executescript(script)
        conn.execute("PRAGMA user_version = 7")
        conn.row_factory = sqlite3.Row
        old = Repository(conn)
        defect = make_defect("BUG-1", "accepted", outcome=Accepted(ota="42", commit="fix"))
        old.save_defect(defect)
        old.add_event(defect.id, NOW, "resolved", {"outcome": "accepted"})

    repo = Repository(open_database(path))
    assert repo.visible_defects() == [defect]
    event = repo.current_completion(defect.id)
    assert event is not None
    repo.archive_defect(defect, event.id, "测试空间")
    fresh = Repository(open_database(path))
    assert fresh.visible_defects() == [] and fresh.get_defect(defect.id) == defect
    assert fresh.pending_archives(0, 10) == [(defect.id, event.id)]
    assert fresh.all_events() == [event]


def test_transaction_rolls_back_on_error(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    try:
        with repo.transaction():
            repo.save_defect(make_defect("A"))
            raise RuntimeError("中途出错")
    except RuntimeError:
        pass
    assert repo.all_defects() == []


def test_transaction_commits_all_changes_together(tmp_path):
    path = tmp_path / "fixmate.db"
    repo = Repository(open_database(path))
    with repo.transaction():
        repo.save_defect(make_defect("A"))
        repo.save_defect(make_defect("B"))
    assert len(Repository(open_database(path)).all_defects()) == 2


def test_list_keeps_its_position_when_updated(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.save_list(make_list("L1", []))
    repo.save_list(make_list("L2", []))
    updated = make_list("L1", ["x"])
    repo.save_list(updated)
    assert [r.id for r in repo.all_lists()] == ["L1", "L2"]


def test_counters_do_not_repeat(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    assert [repo.next_counter("n") for _ in range(3)] == [1, 2, 3]
    assert repo.next_counter("other") == 1


def test_schema_version_is_recorded_and_reopening_does_not_migrate_twice(tmp_path):
    path = tmp_path / "fixmate.db"
    assert open_database(path).execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert open_database(path).execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)  # 重复打开不会重复建表


def test_sessions_and_fix_bases_can_be_deleted_by_key(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.save_session_id("BUG-1", "fix")
    repo.save_session_id("assess:BUG-1", "assess")
    repo.delete_session_id("BUG-1")
    assert repo.get_session_id("BUG-1") is None and repo.get_session_id("assess:BUG-1") == "assess"  # 只删这一个键
    repo.delete_session_id("nope")  # 没有则忽略
    repo.save_fix_base("BUG-1", "abc")
    repo.delete_fix_base("BUG-1")
    assert repo.get_fix_base("BUG-1") is None


def test_session_ids_are_saved_and_replaced(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    assert repo.get_session_id("BUG-1") is None
    repo.save_session_id("BUG-1", "s1")
    repo.save_session_id("BUG-1", "s2")
    assert repo.get_session_id("BUG-1") == "s2"


def test_nested_transactions_commit_once_at_the_outermost(tmp_path):
    path = tmp_path / "fixmate.db"
    repo = Repository(open_database(path))
    with repo.transaction():
        repo.save_defect(make_defect("A"))
        with repo.transaction():
            repo.save_defect(make_defect("B"))
        assert Repository(open_database(path)).all_defects() == []  # 还没提交,别的连接看不到
    assert len(Repository(open_database(path)).all_defects()) == 2


# ---------------------------------------------------------------- 置顶列表


def test_pins_keep_their_order_and_appending_is_idempotent(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    for d in ("A", "B", "C"):
        repo.add_pin(d)
    repo.add_pin("A")  # 已经在了:位置不变
    assert repo.pin_ids() == ["A", "B", "C"]


def test_pinning_at_the_front_moves_an_existing_pin(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    for d in ("A", "B"):
        repo.add_pin(d)
    repo.add_pin_front("C")
    repo.add_pin_front("B")  # 已经在列表里:移到最前面,不重复
    assert repo.pin_ids() == ["B", "C", "A"]
    repo.add_pin("D")  # 在最前面插入之后,追加仍然在末尾
    assert repo.pin_ids() == ["B", "C", "A", "D"]


def test_pins_can_be_removed_one_or_many(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    for d in ("A", "B", "C", "D"):
        repo.add_pin(d)
    repo.remove_pin("B")
    repo.remove_pin("nope")  # 不在列表里:忽略
    repo.remove_pins(["A", "D"])
    assert repo.pin_ids() == ["C"]


def test_pins_survive_reopening(tmp_path):
    path = tmp_path / "fixmate.db"
    Repository(open_database(path)).add_pin("A")
    assert Repository(open_database(path)).pin_ids() == ["A"]


# ---------------------------------------------------------------- 强制处理的缺陷


def test_forced_ids_are_added_and_removed(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    assert repo.forced_ids() == set()
    repo.add_forced("A")
    repo.add_forced("B")
    repo.add_forced("A")
    repo.remove_forced("A")
    repo.remove_forced("nope")
    assert repo.forced_ids() == {"B"}
    assert Repository(open_database(tmp_path / "fixmate.db")).forced_ids() == {"B"}


# ---------------------------------------------------------------- 事件日志


def test_events_are_stored_in_time_order_with_their_data(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.add_event("B", NOW + timedelta(minutes=5), "ready")
    repo.add_event("A", NOW, "assessed", {"fixable": True})
    events = repo.all_events()
    assert [(e.defect_id, e.kind, e.data, e.at) for e in events] == [
        ("A", "assessed", {"fixable": True}, NOW),
        ("B", "ready", {}, NOW + timedelta(minutes=5)),
    ]


def test_events_since_filters_by_time_and_kind(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.add_event("A", NOW - timedelta(seconds=1), "cost", {"delta": 1})
    repo.add_event("A", NOW, "cost", {"delta": 2})
    repo.add_event("A", NOW, "ready")
    repo.add_event("A", NOW + timedelta(hours=1), "cost", {"delta": 3})
    assert [e.data["delta"] for e in repo.events_since(NOW, ["cost"])] == [2, 3]  # 含起点,不含更早的
    assert len(repo.events_since(NOW)) == 3


def test_event_times_are_compared_correctly_across_time_zones_and_microseconds(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    plus8 = timezone(timedelta(hours=8))
    repo.add_event("A", NOW.astimezone(plus8), "ready")  # 同一时刻,不同时区写法
    repo.add_event("A", NOW + timedelta(microseconds=5), "ready")
    assert len(repo.events_since(NOW)) == 2
    assert len(repo.events_since(NOW + timedelta(microseconds=1))) == 1


def test_clear_all_also_clears_pins_events_and_forced_ids(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.save_defect(make_defect("A"))
    repo.add_pin("A")
    repo.add_forced("A")
    repo.add_event("A", NOW, "ready")
    repo.clear_all()
    assert (repo.all_defects(), repo.pin_ids(), repo.forced_ids(), repo.all_events()) == ([], [], set(), [])


def test_pinned_is_never_stored_with_the_defect(tmp_path):
    repo = Repository(open_database(tmp_path / "fixmate.db"))
    repo.save_defect(make_defect("A", pinned=True))
    assert repo.get_defect("A").pinned is None


# ---------------------------------------------------------------- 「清空重来」迁移


def _old_database(path):
    """一个升级前(版本 4)的库,里面有各种旧数据。"""
    conn = sqlite3.connect(path)
    for script in MIGRATIONS[:4]:
        conn.executescript(script)
    conn.execute("PRAGMA user_version = 4")
    conn.execute("INSERT INTO defects (id, state, created_at, data) VALUES ('BUG-1', 'queued', '2026-01-01', '{}')")
    conn.execute("INSERT INTO lists (id, position, data) VALUES ('L-URGENT', 1, '{\"urgent\": true}')")
    conn.execute("INSERT INTO notifications (id, position, data) VALUES ('N-1', 1, '{}')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('notification', '9')")
    conn.execute("INSERT INTO fix_sessions (defect_id, session_id) VALUES ('BUG-1', 's')")
    conn.execute("INSERT INTO accept_progress (defect_id, data) VALUES ('BUG-1', '{}')")
    conn.execute("INSERT INTO settings (key, data) VALUES ('app', '{\"notify_list_done\": true}')")
    conn.close()


def test_the_new_model_migration_wipes_all_old_data_and_creates_the_new_tables(tmp_path):
    path = tmp_path / "fixmate.db"
    _old_database(path)
    conn = open_database(path)
    repo = Repository(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert (repo.all_defects(), repo.all_lists(), repo.notifications(), repo.get_app_settings()) == ([], [], [], None)
    assert repo.get_session_id("BUG-1") is None and repo.unfinished_accepts() == {}
    assert repo.next_counter("notification") == 1  # 计数器也清了
    # 新表可用,lists 是新的(没有旧的 urgent 之类)
    repo.add_pin("A")
    repo.add_event("A", NOW, "arrived")
    repo.save_list(make_list("L1", ["A"]))
    assert (repo.pin_ids(), len(repo.all_events()), [r.id for r in repo.all_lists()]) == (["A"], 1, ["L1"])
    indexes = {r[1] for r in conn.execute("SELECT * FROM sqlite_master WHERE type = 'index'")}
    assert {"defect_events_by_defect", "defect_events_by_time"} <= indexes


def test_the_migration_asks_for_the_checkpoints_to_be_reset_exactly_once(tmp_path):
    path = tmp_path / "fixmate.db"
    _old_database(path)
    repo = Repository(open_database(path))
    assert repo.take_checkpoint_reset() is True
    assert repo.take_checkpoint_reset() is False  # 标记用掉了
    assert Repository(open_database(path)).take_checkpoint_reset() is False  # 重新打开也不会再要求


def test_reopening_an_up_to_date_database_does_not_wipe_anything(tmp_path):
    path = tmp_path / "fixmate.db"
    repo = Repository(open_database(path))
    repo.take_checkpoint_reset()
    repo.save_defect(make_defect("A"))
    repo.add_pin("A")
    reopened = Repository(open_database(path))
    assert [d.id for d in reopened.all_defects()] == ["A"] and reopened.pin_ids() == ["A"]


def test_reset_checkpoints_removes_the_database_and_its_side_files(tmp_path):
    from fix_mate.engine.checkpoints import reset_checkpoints

    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"checkpoints.db{suffix}").write_text("x")
    reset_checkpoints(tmp_path / "checkpoints.db")
    reset_checkpoints(tmp_path / "checkpoints.db")  # 已经没有了也不报错
    assert list(tmp_path.iterdir()) == []


def test_deleting_a_session_also_deletes_its_cost_and_materials(tmp_path):
    from fix_mate.store.db import open_database
    from fix_mate.store.repository import Repository

    repo = Repository(open_database(tmp_path / "x.db"))
    repo.save_session_id("assess:BUG-1", "s1")
    repo.save_session_id("assess:BUG-1#cost", "0.5")
    repo.save_session_id("assess:BUG-1#materials", "snapshot")
    repo.save_session_id("BUG-1", "s2")
    repo.delete_session_id("assess:BUG-1")
    assert repo.get_session_id("assess:BUG-1") is None and repo.get_session_id("assess:BUG-1#cost") is None
    assert repo.get_session_id("assess:BUG-1#materials") is None
    assert repo.get_session_id("BUG-1") == "s2"  # 别的会话不受影响
