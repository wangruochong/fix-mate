"""关闭归档和恢复:只用假飞书、假时钟和临时目录。"""

import asyncio
from datetime import timedelta

import pytest

from fix_mate.domain.models import Accepted, AcceptRecord, DefectNote, ListRecord, Passed, Rejected
from fix_mate.engine.external import FeishuStatus
from fix_mate.services.closed_archive import ClosedArchive
from fix_mate.services.errors import NotFound
from fix_mate.services.stats import fold_events
from tests.conftest import NOW, make_defect
from tests.test_feishu_sync import sw as sw

ID = "BUG-1"
SPACE = "测试空间"
CLOSED = FeishuStatus(active=False, status="关闭", key="CLOSED")


def done(w, state="accepted", *, age=11):
    outcome = {
        "accepted": Accepted(ota="123", commit="commit"),
        "rejected": Rejected(category="other", keep_changes=False),
        "passed": Passed(auto=True, category="gone", reason="已跳过"),
    }[state]
    d = make_defect(ID, state, outcome=outcome, notes=[DefectNote(id="note1", text="人工补充", created_at=NOW)])
    w.repo.save_defect(d)
    w.repo.add_event(ID, NOW - timedelta(days=20), "arrived", {"type": "Bug", "version": "v1"})
    w.repo.add_event(ID, NOW - timedelta(days=age), "resolved", {"outcome": state})
    return d


class Source:
    status = CLOSED

    def __init__(self):
        self.calls = []

    async def fetch_status(self, defect_id):
        self.calls.append(defect_id)
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


def worker(w, tmp_path, source):
    return ClosedArchive(w.repo, w.scheduler, source, w.bus, w.clock, lambda: SPACE, w.commands.is_accepting, tmp_path)


@pytest.mark.parametrize(
    "status",
    [
        FeishuStatus(False, "RESOLVED"),
        FeishuStatus(False, ""),
        FeishuStatus(False, "CLOSED", mine=False),
        RuntimeError("offline"),
    ],
)
async def test_only_explicit_closed_status_can_archive(sw, tmp_path, status):
    done(sw)
    source = Source()
    source.status = status
    await worker(sw, tmp_path, source).run_once()
    assert source.calls == [ID] and sw.repo.active_archive(ID) is None


async def test_archive_waits_for_strict_age_and_preserves_history_and_notes(sw, tmp_path):
    d = done(sw, age=10)
    source = Source()
    archive = worker(sw, tmp_path, source)
    sw.repo.save_list(ListRecord(id="L-test", name="清单", created_at=NOW, defect_ids=[ID]))
    await archive.run_once()
    assert not source.calls and sw.commands.defect(ID).id == ID
    sw.clock.advance(seconds=1)
    before = sw.commands.stats("all")
    sw.repo.save_accept_record(ID, AcceptRecord(running=4))
    await archive.run_once()
    assert not source.calls
    sw.repo.delete_accept_record(ID)
    await archive.run_once()
    assert sw.commands.defects() == [] and sw.commands.lists()[0].defect_ids == []
    assert sw.repo.all_lists()[0].defect_ids == [ID]
    await sw.commands.update_list("L-test", "改了清单名", [])
    assert sw.repo.all_lists()[0].defect_ids == [ID]
    with pytest.raises(NotFound):
        sw.commands.defect(ID)
    assert sw.repo.active_archive(ID)[2]
    cache = tmp_path / ID
    cache.mkdir()
    (cache / "fixture.png").write_bytes(b"fake")
    # 新实例续跑持久化任务;先模拟无法明确确认仍关闭。
    source.status = FeishuStatus(False, "RESOLVED")
    await worker(sw, tmp_path, source).run_once()
    assert cache.exists()
    source.status = CLOSED
    await worker(sw, tmp_path, source).run_once()
    assert not cache.exists() and not sw.repo.active_archive(ID)[2]
    saved = sw.repo.get_defect(ID)
    assert saved.notes == d.notes and saved.outcome == d.outcome
    assert sw.commands.stats("all") == before


@pytest.mark.parametrize("state", ["accepted", "rejected", "passed"])
async def test_reopen_restores_same_defect_and_cancels_old_cleanup(sw, tmp_path, state):
    d = done(sw, state)
    source = Source()
    archive = worker(sw, tmp_path, source)
    sw.settings.auto_process = False
    await archive.run_once()
    completion, _, _ = sw.repo.active_archive(ID)
    sw.commands._sync._space = lambda: SPACE
    latest = make_defect(ID, title="重开后的新标题")
    sw.feishu.inbox.append(latest)
    assert await sw.commands.sync_from_feishu(await sw.feishu.fetch_assigned()) == 0
    assert sw.repo.active_archive(ID) is None
    restored = sw.commands.defect(ID)
    assert restored.state == "queued" and restored.title == latest.title and restored.notes == d.notes
    assert restored.created_at == d.created_at and restored.outcome is None
    assert [e.kind for e in sw.repo.all_events()] == ["arrived", "resolved", "reopened"]
    assert len(fold_events(sw.repo.all_events())) == 2
    cache = tmp_path / ID
    cache.mkdir()
    await archive._clean(ID, completion, SPACE)
    assert cache.exists()


async def test_status_fetch_never_holds_scheduler_lock_or_archives_a_new_round(sw, tmp_path):
    d = done(sw)
    requested, release = asyncio.Event(), asyncio.Event()

    class SlowSource(Source):
        async def fetch_status(self, defect_id):
            requested.set()
            await release.wait()
            return CLOSED

    task = asyncio.create_task(worker(sw, tmp_path, SlowSource()).run_once())
    try:
        async with asyncio.timeout(2):
            await requested.wait()
            assert sw.commands.defects()[0].id == ID
            async with sw.scheduler.lock:
                sw.repo.add_event(ID, NOW, "reprocessed")
                sw.repo.save_defect(d.model_copy(update={"state": "queued", "outcome": None}))
            release.set()
            await task
        assert sw.repo.active_archive(ID) is None
    finally:
        release.set()
        await task


async def test_cleanup_refuses_cache_symlink(sw, tmp_path):
    done(sw)
    cache = tmp_path / "media"
    cache.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    (cache / ID).symlink_to(outside, target_is_directory=True)
    archive = worker(sw, cache, Source())
    await archive.run_once()
    await archive.run_once()
    assert (outside / "keep").exists() and (cache / ID).is_symlink()
    assert sw.repo.active_archive(ID)[2]
