"""接口层测试:通过 HTTP 调用,检查状态码、JSON 格式和事件流。"""

import asyncio
import json

import httpx
import pytest

from fix_mate.api import routes
from fix_mate.api.app import create_app
from fix_mate.config import Settings
from fix_mate.engine.stub import StubExecutor


@pytest.fixture
async def client(tmp_path):
    settings = Settings(data_dir=tmp_path, dev=True, seed=True)
    app = create_app(settings, runner=StubExecutor(interval=None, speed=1000, seed=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


async def test_defects_are_returned_with_camel_case_and_without_nulls(client):
    data = (await client.get("/api/defects")).json()
    assert len(data) == 15
    review = next(d for d in data if d["id"] == "BUG-2481")
    assert review["createdAt"] and review["fix"]["files"][0]["additions"] == 6
    assert "pause" not in review and None not in review.values()
    conflict = next(d for d in data if d["id"] == "BUG-2462")["fix"]["conflicts"][0]
    assert conflict["with"] == "BUG-2481"  # `with` 是 Python 关键字,JSON 里仍叫 with
    # 富文本是结构化的
    assert {"code": "navigate('/reset')"} in review["fix"]["summary"][0]


async def test_lists_are_plain_groups_without_state(client):
    lists = (await client.get("/api/lists")).json()
    assert [x["id"] for x in lists] == ["L-0001", "L-0002", "L-0003", "L-0004"]
    assert all(set(x) == {"id", "name", "createdAt", "defectIds"} for x in lists)


async def test_defects_come_in_processing_order_with_their_pin_status(client):
    data = (await client.get("/api/defects")).json()
    undone = [d for d in data if d["state"] in ("queued", "analyzing", "waiting_reply", "paused")]
    assert [d["id"] for d in data[: len(undone)]] == [d["id"] for d in undone]  # 没处理完的排在前面
    assert [d["id"] for d in undone[:3]] == ["BUG-2476", "BUG-2469", "BUG-2420"]
    pinned = {d["id"] for d in data if d.get("pinned")}
    assert pinned == {"BUG-2476", "BUG-2469"} and all("pinned" not in d for d in data if d["id"] not in pinned)


async def test_unknown_defect_is_404_with_a_chinese_message(client):
    r = await client.get("/api/defects/NOPE")
    assert r.status_code == 404 and r.json() == {"message": "缺陷不存在"}


async def test_domain_errors_become_400_with_the_message(client):
    r = await client.post("/api/defects/BUG-2455/pin")
    assert r.status_code == 400 and r.json()["message"] == "已处理完的缺陷不需要置顶"


async def test_invalid_body_is_422(client):
    r = await client.post("/api/lists", json={"name": "x"})
    assert r.status_code == 422 and r.json() == {"message": "请求参数不正确"}


async def test_pin_and_unpin_a_defect(client):
    assert (await client.post("/api/defects/BUG-2431/pin")).json() == {"ok": True}
    d = (await client.get("/api/defects/BUG-2431")).json()
    assert d["pinned"] is True
    assert (await client.delete("/api/defects/BUG-2431/pin")).json() == {"ok": True}
    assert "pinned" not in (await client.get("/api/defects/BUG-2431")).json()


async def test_pin_and_unpin_a_list_return_how_many_defects_changed(client):
    r = await client.post("/api/lists/L-0001/pin")  # 里面没处理完的:2476、2469 已置顶,SUG-1120 新置顶
    assert r.json() == {"count": 1}
    assert (await client.post("/api/lists/L-0001/pin")).json() == {"count": 0}
    assert (await client.delete("/api/lists/L-0001/pin")).json() == {"count": 3}
    assert (await client.post("/api/lists/NOPE/pin")).status_code == 404


async def test_process_now_puts_the_defect_first_and_refuses_the_wrong_states(client):
    assert (await client.post("/api/defects/BUG-2431/process-now")).json() == {"ok": True}
    data = (await client.get("/api/defects")).json()
    assert data[0]["id"] == "BUG-2431" and data[0]["state"] == "analyzing"
    waiting = await client.post("/api/defects/BUG-2486/process-now")
    assert waiting.status_code == 400 and "等对方补充" in waiting.json()["message"]
    done = await client.post("/api/defects/BUG-2455/process-now")
    assert done.status_code == 400 and done.json()["message"] == "这个缺陷不需要处理"


async def test_resume_continues_a_defect_that_was_handed_back_to_you(client):
    assert (await client.post("/api/defects/TST-0933/resume")).json() == {"ok": True}
    d = (await client.get("/api/defects/TST-0933")).json()
    assert d["state"] in ("queued", "analyzing") and "pause" not in d


async def test_the_removed_list_and_pause_routes_are_gone(client):
    assert (await client.post("/api/lists/L-0001/start")).status_code in (404, 405)
    assert (await client.post("/api/lists/L-0001/pause")).status_code in (404, 405)
    assert (await client.post("/api/lists/L-0001/prioritize")).status_code in (404, 405)
    assert (await client.post("/api/defects/BUG-2476/pause")).status_code in (404, 405)
    assert (await client.post("/api/defects/BUG-2476/urgent", json={"position": "front"})).status_code in (404, 405)


async def test_create_list_returns_its_id_and_accepts_camel_case_body(client):
    r = await client.post("/api/lists", json={"name": "测试", "defectIds": ["BUG-2431"]})
    assert r.json() == {"id": "L-0005"}
    assert any(x["id"] == "L-0005" for x in (await client.get("/api/lists")).json())


async def test_reject_with_keep_changes(client):
    r = await client.post(
        "/api/defects/BUG-2481/reject", json={"keepChanges": True, "category": "too_broad", "reason": "太大"}
    )
    assert r.status_code == 200
    d = (await client.get("/api/defects/BUG-2481")).json()
    assert d["outcome"] == {"kind": "rejected", "category": "too_broad", "keepChanges": True, "reason": "太大"}


async def test_notifications_and_read(client):
    await client.post("/api/dev/new-defect")
    notes = (await client.get("/api/notifications")).json()
    assert notes[0]["unread"] is True and notes[0]["defectId"].startswith("BUG-")
    await client.post("/api/notifications/read")
    assert all(not n["unread"] for n in (await client.get("/api/notifications")).json())


async def test_dev_endpoints_bulk_and_reset(client):
    await client.post("/api/dev/bulk", json={"count": 300})
    defects = (await client.get("/api/defects")).json()
    assert len(defects) == 315 and len({d["id"] for d in defects}) == 315
    await client.post("/api/dev/reset")
    assert len((await client.get("/api/defects")).json()) == 15


async def test_dev_feishu_media_sets_what_the_fake_feishu_has_and_reset_clears_it(client):
    feishu = dev_feishu(client)
    r = await client.post("/api/dev/feishu-media", json={"id": "BUG-2469", "images": 2, "videos": 1})
    assert r.json() == {"ok": True} and feishu.media_on == {"BUG-2469": (2, 1)}
    found = await feishu.fetch_media("BUG-2469")
    assert len(found.images) == 2 and len(found.videos) == 1
    assert (await client.post("/api/dev/feishu-media", json={"id": "BUG-2469", "images": -1})).status_code == 422
    await client.post("/api/dev/reset")
    assert feishu.media_on == {}


async def test_dev_endpoints_are_absent_outside_dev_mode(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, dev=False, seed=True), runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        assert (await c.post("/api/dev/reset")).status_code in (404, 405)


async def test_event_stream_delivers_toast_and_changed_events(client):
    bus = client.app.state.bus
    response = await routes.events(None, bus)  # 直接取事件流的生成器(httpx 的内存传输不支持流式响应)
    stream = response.body_iterator
    assert (await anext(stream)).startswith(": connected")
    await client.post("/api/defects/BUG-2431/pin")
    events = []
    while {"type": "changed"} not in events:  # 提示立即到,「数据变了」会合并后稍晚到
        chunk = await asyncio.wait_for(anext(stream), 2)
        if chunk.startswith("data: "):
            events.append(json.loads(chunk.removeprefix("data: ")))
    toast = next(e for e in events if e["type"] == "toast")
    assert toast["title"] == "已置顶 BUG-2431"
    assert toast["kind"] == "ok" and toast["quiet"] is True
    await stream.aclose()


async def test_data_survives_a_restart_and_seed_is_not_applied_twice(tmp_path):
    settings = Settings(data_dir=tmp_path, dev=True, seed=True)

    async def session(do):
        app = create_app(settings, runner=StubExecutor(interval=None, speed=1000))
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
        ):
            return await do(c)

    async def create(c):
        await c.post("/api/lists", json={"name": "重启测试", "defectIds": []})

    async def read(c):
        lists = (await c.get("/api/lists")).json()
        return [x["name"] for x in lists], len((await c.get("/api/defects")).json())

    await session(create)
    names, defect_count = await session(read)
    assert "重启测试" in names
    assert defect_count == 15  # 没有因为重启再灌一遍演示数据


async def test_built_frontend_is_served_by_the_backend(tmp_path):
    web = tmp_path / "dist"
    web.mkdir()
    (web / "index.html").write_text("<html>FixMate 页面</html>")
    settings = Settings(data_dir=tmp_path / "data", dev=True, seed=True, web_dir=web)
    app = create_app(settings, runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        page = await c.get("/")
        assert page.status_code == 200 and "FixMate 页面" in page.text
        assert (await c.get("/api/lists")).status_code == 200  # 接口不受静态文件影响


async def test_without_a_build_the_root_is_not_found(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", dev=True, seed=True, web_dir=tmp_path / "missing")
    app = create_app(settings, runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        assert (await c.get("/")).status_code == 404


async def test_reprocess_requeues_a_skipped_defect_and_refuses_an_accepted_one(client):
    assert (
        await client.post("/api/defects/BUG-2481/pass", json={"category": "unclear_requirement", "reason": "描述太少"})
    ).status_code == 200
    assert (await client.post("/api/defects/BUG-2481/reprocess")).status_code == 200
    defect = (await client.get("/api/defects/BUG-2481")).json()
    assert defect["state"] in ("queued", "analyzing") and "outcome" not in defect

    refused = await client.post("/api/defects/BUG-2455/reprocess")  # 已接受的不能重来
    assert refused.status_code == 400 and "已接受的缺陷不能重新处理" in refused.json()["message"]
    assert (await client.post("/api/defects/NOPE-1/reprocess")).status_code == 404


async def test_open_review_reports_when_the_mode_does_not_support_it(client):
    refused = await client.post("/api/defects/BUG-2481/open-review")  # 开发模式没有真实的专属仓库
    assert refused.status_code == 400 and "当前模式不支持" in refused.json()["message"]
    assert (await client.post("/api/defects/NOPE-1/open-review")).status_code in (400, 404)


@pytest.fixture
async def real_client(tmp_path):
    """非开发模式的客户端:「选择应用」走真实的选择器(测试里被替换掉)。"""
    app = create_app(Settings(data_dir=tmp_path, dev=False, seed=False), runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        yield c


async def test_pick_app_returns_the_chosen_path_or_null_when_cancelled(real_client, monkeypatch):
    client = real_client
    chosen = {"value": "/Applications/Fork.app"}

    async def fake_pick(kind="diff"):
        return chosen["value"]

    monkeypatch.setattr(routes, "pick_app", fake_pick)
    assert (await client.post("/api/setup/pick-app")).json()["path"] == "/Applications/Fork.app"
    chosen["value"] = None  # 用户点了取消
    assert (await client.post("/api/setup/pick-app")).json()["path"] is None


async def test_pick_project_directory_does_not_save_settings(real_client, monkeypatch, tmp_path):
    chosen = tmp_path / "项目 目录"
    chosen.mkdir()
    before = (await real_client.get("/api/setup")).json()["settings"]

    async def fake_pick():
        return str(chosen)

    monkeypatch.setattr(routes, "pick_project_dir", fake_pick)
    assert (await real_client.post("/api/setup/pick-project-dir")).json() == {"path": str(chosen)}
    assert (await real_client.get("/api/setup")).json()["settings"] == before

    async def cancelled():
        return None

    monkeypatch.setattr(routes, "pick_project_dir", cancelled)
    assert (await real_client.post("/api/setup/pick-project-dir")).json() == {"path": None}


async def test_app_icon_is_404_when_nothing_usable_is_set(client):
    assert (await client.get("/api/setup/app-icon", params={"which": "diff"})).status_code == 404  # 还没有设置
    assert (await client.get("/api/setup/app-icon", params={"which": "editor"})).status_code == 404


async def test_app_icon_returns_the_png_of_the_saved_app(client, monkeypatch, tmp_path):
    async def fake_icon(app_path):
        return b"\x89PNG-fake" if app_path.endswith("Fork.app") else None

    monkeypatch.setattr(routes, "app_icon_png", fake_icon)
    fork = tmp_path / "Fork.app"
    fork.mkdir()
    settings = (await client.get("/api/setup")).json()["settings"]
    saved = await client.put("/api/settings", json={"settings": {**settings, "diffTool": str(fork)}})
    assert saved.status_code == 200
    response = await client.get("/api/setup/app-icon", params={"which": "diff"})
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    assert response.content == b"\x89PNG-fake"


async def test_open_editor_reports_when_the_mode_does_not_support_it(client):
    refused = await client.post("/api/defects/BUG-2481/open-editor")  # 开发模式没有真实的专属仓库
    assert refused.status_code == 400 and "当前模式不支持" in refused.json()["message"]
    assert (await client.post("/api/defects/NOPE-1/open-editor")).status_code in (400, 404)


async def test_pick_app_takes_a_kind_and_rejects_anything_else(real_client, monkeypatch, tmp_path):
    client = real_client
    import plistlib

    app = tmp_path / "Visual Studio Code.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.microsoft.VSCode"}))
    asked = []

    async def fake_pick(kind="diff"):
        asked.append(kind)
        return str(app)

    monkeypatch.setattr(routes, "pick_app", fake_pick)
    assert (await client.post("/api/setup/pick-app", json={"kind": "editor"})).json()["known"] is True
    assert (await client.post("/api/setup/pick-app")).json()["path"] == str(app)  # 不传 kind:默认是 diff,兼容旧调用
    assert asked == ["editor", "diff"]
    bad = await client.post("/api/setup/pick-app", json={"kind": 'x" & do shell script "evil'})
    assert bad.status_code == 422 and asked == ["editor", "diff"]  # 不认识的 kind 在校验时就拒绝,不会走到选择器


async def test_dev_pick_app_returns_a_fixed_fake_app_without_a_dialog(client, monkeypatch):
    async def boom(kind="diff"):
        raise AssertionError("开发模式不该弹系统窗口")

    monkeypatch.setattr(routes, "pick_app", boom)
    assert (await client.post("/api/setup/pick-app")).json() == {"path": "/Applications/Fork.app", "known": True}
    editor = await client.post("/api/setup/pick-app", json={"kind": "editor"})
    assert editor.json() == {"path": "/Applications/Visual Studio Code.app", "known": True}


async def test_dev_pick_app_sets_the_next_results_until_reset(client):
    unknown = {"path": "/Applications/Calculator.app", "known": False}
    assert (await client.post("/api/dev/pick-app", json=unknown)).json() == {"ok": True}
    for _ in range(2):  # 一直有效,不是只管一次
        assert (await client.post("/api/setup/pick-app")).json() == unknown
    await client.post("/api/dev/pick-app", json={"path": None, "known": True})  # 取消:path 为空时 known 一定是 false
    assert (await client.post("/api/setup/pick-app")).json() == {"path": None, "known": False}
    await client.post("/api/dev/reset")
    assert (await client.post("/api/setup/pick-app")).json()["path"] == "/Applications/Fork.app"


async def test_dev_mode_saves_the_fake_picked_app_even_if_it_is_not_installed(client):
    settings = (await client.get("/api/setup")).json()["settings"]
    settings["diffTool"] = "/Applications/NoSuchApp.app"
    assert (await client.put("/api/settings", json={"settings": settings})).status_code == 200


async def test_app_icon_is_chosen_by_a_whitelisted_which_not_by_a_path(client, monkeypatch, tmp_path):
    seen = []

    async def fake_icon(app_path):
        seen.append(app_path)
        return b"\x89PNG-" + app_path.encode()

    monkeypatch.setattr(routes, "app_icon_png", fake_icon)
    fork, vscode = tmp_path / "Fork.app", tmp_path / "VS.app"
    fork.mkdir(), vscode.mkdir()  # 保存时路径必须真的存在
    settings = (await client.get("/api/setup")).json()["settings"]
    saved = await client.put(
        "/api/settings", json={"settings": {**settings, "diffTool": str(fork), "editorApp": str(vscode)}}
    )
    assert saved.status_code == 200
    assert (await client.get("/api/setup/app-icon", params={"which": "diff"})).content.endswith(b"Fork.app")
    assert (await client.get("/api/setup/app-icon", params={"which": "editor"})).content.endswith(b"VS.app")
    assert seen == [str(fork), str(vscode)]  # 读的是已保存的设置,不是请求里的任何东西


async def test_app_icon_rejects_a_which_that_is_not_in_the_whitelist(client):
    for bad in ("../../etc/passwd", "/etc/passwd", "", "diff;ls"):
        response = await client.get("/api/setup/app-icon", params={"which": bad})
        assert response.status_code == 422, bad  # 不是路径,也不接受白名单之外的任何值
    assert (await client.get("/api/setup/app-icon")).status_code == 422  # 必须明确说要哪一个


# ---------------------------------------------------------------- 拒绝和跳过的原因类别


@pytest.mark.parametrize("path", ["reject", "pass"])
async def test_the_category_is_required(client, path):
    body = {"keepChanges": False} if path == "reject" else {"reason": "x"}
    r = await client.post(f"/api/defects/BUG-2481/{path}", json=body)
    assert r.status_code == 422 and "请求参数不正确" in r.json()["message"]
    assert (await client.get("/api/defects/BUG-2481")).json()["state"] == "review"


@pytest.mark.parametrize("category", ["ai_unfixable", "ask_exhausted", "timeout", "nope"])
async def test_pass_refuses_the_categories_only_the_system_uses(client, category):
    r = await client.post("/api/defects/BUG-2481/pass", json={"category": category})
    assert r.status_code == 422
    assert (await client.get("/api/defects/BUG-2481")).json()["state"] == "review"


async def test_reject_refuses_an_unknown_category(client):
    r = await client.post("/api/defects/BUG-2481/reject", json={"keepChanges": False, "category": "meh"})
    assert r.status_code == 422


async def test_the_reason_is_optional_and_a_skip_without_one_gets_the_label(client):
    assert (await client.post("/api/defects/BUG-2481/pass", json={"category": "duplicate_or_fixed"})).status_code == 200
    d = (await client.get("/api/defects/BUG-2481")).json()
    assert d["outcome"] == {
        "kind": "passed",
        "auto": False,
        "category": "duplicate_or_fixed",
        "reason": "重复缺陷或已修复",
    }


async def test_a_rejection_without_a_reason_keeps_the_category(client):
    r = await client.post("/api/defects/BUG-2481/reject", json={"keepChanges": False, "category": "style"})
    assert r.status_code == 200
    d = (await client.get("/api/defects/BUG-2481")).json()
    assert d["outcome"] == {"kind": "rejected", "category": "style", "keepChanges": False}


async def test_the_resolution_lands_in_the_stats(client):
    await client.post("/api/defects/BUG-2481/reject", json={"keepChanges": False, "category": "style"})
    await client.post("/api/defects/BUG-2462/pass", json={"category": "later"})
    # 演示数据的缺陷没有到达事件,不进统计;所以这里只确认接口可用,按类别的统计由 fold_events 的测试保证
    assert (await client.get("/api/stats")).status_code == 200


# ---------------------------------------------------------------- 统计


async def test_stats_defaults_to_90_days_and_returns_the_dev_history(client):
    r = await client.get("/api/stats")
    assert r.status_code == 200
    s = r.json()
    assert s["range"] == "90d" and "version" not in s
    assert s["versions"] == ["v3.8.0", "v3.7.2", "v3.7.1"]  # 开发模式的种子里有 90 天的历史
    assert s["totals"]["received"] > 40 and s["cost"]["total"] > 0
    assert s["cost"]["perAccepted"] is not None
    assert len(s["weekly"]) >= 12 and sum(w["received"] for w in s["weekly"]) == s["totals"]["received"]


async def test_stats_range_and_version_filters(client):
    all_ = (await client.get("/api/stats", params={"range": "all"})).json()
    week = (await client.get("/api/stats", params={"range": "7d"})).json()
    assert week["totals"]["received"] < all_["totals"]["received"] and week["range"] == "7d"
    one = (await client.get("/api/stats", params={"range": "all", "version": "v3.7.2"})).json()
    assert one["version"] == "v3.7.2" and one["totals"]["received"] == 30
    assert one["versions"] == all_["versions"]  # 版本列表不受筛选影响
    assert (await client.get("/api/stats", params={"version": ""})).json().get("version") is None


@pytest.mark.parametrize("range_", ["1y", "", "ALL"])
async def test_stats_rejects_an_unknown_range_with_a_chinese_message(client, range_):
    r = await client.get("/api/stats", params={"range": range_})
    assert r.status_code == 422 and "统计范围" in r.json()["message"]


async def test_stats_follow_the_event_log_as_defects_move(client):
    before = (await client.get("/api/stats", params={"range": "7d"})).json()["totals"]["received"]
    await client.post("/api/dev/new-defect")
    after = (await client.get("/api/stats", params={"range": "7d"})).json()
    assert after["totals"]["received"] == before + 1 and after["totals"]["inProgress"] >= 1


# ---------------------------------------------------------------- 开发调试:过一天


async def test_dev_next_day_moves_the_clock_and_resets_todays_numbers(tmp_path):
    from datetime import UTC, datetime

    from fix_mate.clock import FakeClock

    clock = FakeClock(datetime(2026, 12, 8, 10, 0, tzinfo=UTC), tz=UTC)
    app = create_app(
        Settings(data_dir=tmp_path, dev=True, seed=False),
        runner=StubExecutor(interval=None, speed=1000, seed=1),
        clock=clock,
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
            await c.post("/api/dev/new-defect")  # 自动开始一个:今天 1 个
            assert (await c.get("/api/setup")).json()["autoToday"] == 1
            assert (await c.post("/api/dev/next-day")).json() == {"ok": True}
            assert clock.now() == datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
            assert (await c.get("/api/setup")).json()["autoToday"] == 0


# ---------------------------------------------------------------- 等待补充:继续、催一下,和开发调试的四个入口


async def defect_of(client, defect_id):
    return (await client.get(f"/api/defects/{defect_id}")).json()


def dev_feishu(client):
    return client.app.state.runtime._dev_feishu


@pytest.fixture
async def empty_client(tmp_path):
    settings = Settings(data_dir=tmp_path, dev=True, seed=False)
    app = create_app(settings, runner=StubExecutor(interval=None, speed=1000, seed=1))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


async def test_nudging_mentions_the_creator_again_but_only_once_a_day(client):
    assert (await client.post("/api/defects/BUG-2486/nudge")).json() == {"ok": True}
    d = await defect_of(client, "BUG-2486")
    assert d["state"] == "waiting_reply" and d["wait"]["round"] == 1
    assert [m["who"] for m in d["wait"]["thread"]] == ["ai", "ai"]
    assert d["wait"]["thread"][-1]["text"].startswith("@张德宁 还在等你补充")
    assert dev_feishu(client).mentions[-1][2] == "u-zhangdening"  # @ 的是创建人的 userkey

    again = await client.post("/api/defects/BUG-2486/nudge")
    assert again.status_code == 400 and again.json() == {"message": "24 小时内只能催一次"}


async def test_a_nudge_never_uses_up_a_question_round_only_the_24_hour_gap_limits_it(client):
    # BUG-2488 已经问了两次;催一下不占提问次数,所以一天之后还能再催
    assert (await client.post("/api/defects/BUG-2488/nudge")).status_code == 200
    r = await client.post("/api/defects/BUG-2488/nudge")
    assert r.status_code == 400 and r.json() == {"message": "24 小时内只能催一次"}
    client.app.state.runtime._clock.advance_days(1)
    assert (await client.post("/api/defects/BUG-2488/nudge")).status_code == 200


async def test_not_waiting_any_more_requeues_it_and_it_is_assessed_again(client):
    assert (await client.post("/api/defects/BUG-2486/continue")).json() == {"ok": True}
    d = await defect_of(client, "BUG-2486")
    assert d["state"] in ("queued", "analyzing") and d["wait"]["thread"][0]["who"] == "ai"  # 对话留着


async def test_nudge_and_continue_only_apply_to_waiting_defects(client):
    for action in ("nudge", "continue"):
        r = await client.post(f"/api/defects/BUG-2455/{action}")
        assert r.status_code == 400 and r.json() == {"message": "BUG-2455 不在等待补充"}
        assert (await client.post(f"/api/defects/NOPE/{action}")).status_code == 404


async def test_dev_needs_info_stops_the_working_defect_and_mentions_its_creator(client):
    assert (await client.post("/api/dev/needs-info", json={})).json() == {"ok": True}
    d = await defect_of(client, "BUG-2476")  # 种子里正在处理的
    assert d["state"] == "waiting_reply" and d["wait"]["askedName"] == "赵一鸣" and d["wait"]["round"] == 1
    assert "pause" not in d and "step" not in d
    assert d["wait"]["questions"] == [
        "是在 Android 还是 iOS 上出现的?什么机型和系统版本?",
        "能稳定复现吗?具体的操作步骤是什么?",
    ]
    assert dev_feishu(client).mentions[0][0] == "BUG-2476"
    notes = (await client.get("/api/notifications")).json()
    assert notes[0]["kind"] == "ask" and notes[0]["title"] == "已 @ 赵一鸣 请补充信息"
    # AI 空出来了,接着处理下一个
    assert (await defect_of(client, "BUG-2469"))["state"] == "analyzing"


async def test_dev_needs_info_on_a_chosen_defect_uses_the_next_question_set_each_round(client):
    await client.post("/api/dev/needs-info", json={"id": "BUG-2469"})
    assert (await defect_of(client, "BUG-2469"))["wait"]["round"] == 1
    # 第二次判断信息不足(先让它回到处理中):问题换成下一组
    await client.post("/api/dev/reply", json={"id": "BUG-2469", "enough": False})
    await client.post("/api/dev/needs-info", json={"id": "BUG-2469"})
    d = await defect_of(client, "BUG-2469")
    assert d["wait"]["round"] == 2 and d["wait"]["questions"][0].startswith("谢谢,还差一点")


async def test_dev_needs_info_hands_off_when_the_creator_is_unknown(client, monkeypatch):
    import random

    from fix_mate import dev_data

    original = dev_data.fake_defects
    # 批量生成的类型和状态是随机的(类型决定编号前缀);固定种子,让生成的是排队中的 BUG-5000
    monkeypatch.setattr(dev_data, "fake_defects", lambda n: original(n, rng=random.Random(2)))
    await client.post("/api/dev/bulk", json={"count": 1})  # 批量生成的缺陷没有创建人
    bulk = next(d for d in (await client.get("/api/defects")).json() if d["id"] == "BUG-5000")
    assert "creatorKey" not in bulk
    await client.post("/api/dev/needs-info", json={"id": "BUG-5000"})
    d = await defect_of(client, "BUG-5000")
    assert d["state"] == "paused" and d["pause"]["cause"] == "user" and d["pause"]["reason"] == "needs_info"
    assert d["pause"]["note"].startswith("信息不足,需要你自己补充或确认后再继续")


async def test_dev_reply_enough_requeues_it_and_keeps_the_conversation(client):
    assert (await client.post("/api/dev/reply", json={"id": "BUG-2486", "enough": True})).json() == {"ok": True}
    d = await defect_of(client, "BUG-2486")
    assert d["state"] in ("queued", "analyzing")
    assert [m["who"] for m in d["wait"]["thread"]] == ["ai", "human"]
    assert d["wait"]["thread"][1]["name"] == "张德宁"
    notes = (await client.get("/api/notifications")).json()
    assert any(n["title"] == "张德宁 已回复,继续处理 BUG-2486" for n in notes)


async def test_dev_reply_without_an_id_picks_the_first_waiting_defect(client):
    await client.post("/api/dev/reply", json={"enough": True})
    states = {i: (await defect_of(client, i))["state"] for i in ("BUG-2486", "BUG-2488")}
    assert list(states.values()).count("waiting_reply") == 1  # 只回复了一个


async def test_dev_timeout_hands_it_to_you_with_the_reason(client):
    assert (await client.post("/api/dev/timeout", json={"id": "BUG-2488"})).json() == {"ok": True}
    d = await defect_of(client, "BUG-2488")
    assert d["state"] == "paused" and d["pause"]["cause"] == "user" and d["pause"]["reason"] == "needs_info"
    assert "3 天" in d["pause"]["note"]  # 不自动跳过,原因写在转给你的说明里


async def test_dev_not_code_hands_the_working_defect_to_you_with_the_ai_reason(client):
    assert (await client.post("/api/dev/not-code", json={})).json() == {"ok": True}
    d = await defect_of(client, "BUG-2476")
    assert d["state"] == "paused" and d["pause"]["cause"] == "user" and d["pause"]["reason"] == "not_code"
    assert d["pause"]["note"] and d.get("outcome") is None  # 不自动跳过,AI 的理由写着


async def test_dev_fail_hands_the_working_defect_to_you(client):
    assert (await client.post("/api/dev/fail", json={})).json() == {"ok": True}
    d = await defect_of(client, "BUG-2476")
    assert d["state"] == "paused" and d["pause"]["cause"] == "user" and d["pause"]["reason"] == "error"
    assert "处理出错" in d["pause"]["note"]
    assert (await defect_of(client, "BUG-2469"))["state"] == "analyzing"  # AI 接着做下一个


async def test_dev_routes_accept_an_empty_body_too(client):
    assert (await client.post("/api/dev/fail")).status_code == 200


async def test_dev_error_messages_when_there_is_nothing_to_act_on(empty_client):
    c = empty_client
    for path in ("fail", "needs-info"):
        r = await c.post(f"/api/dev/{path}", json={})
        assert r.status_code == 400 and r.json() == {"message": "现在没有正在处理的缺陷"}
    for path, body in (("reply", {"enough": True}), ("timeout", {})):
        r = await c.post(f"/api/dev/{path}", json=body)
        assert r.status_code == 400 and r.json() == {"message": "现在没有等待补充的缺陷"}


async def test_dev_routes_reject_defects_in_the_wrong_state(client):
    r = await client.post("/api/dev/reply", json={"id": "BUG-2455", "enough": True})
    assert r.status_code == 400 and r.json() == {"message": "BUG-2455 不在等待补充"}
    r = await client.post("/api/dev/timeout", json={"id": "BUG-2455"})
    assert r.status_code == 400 and r.json() == {"message": "BUG-2455 不在等待补充"}
    assert (await client.post("/api/dev/fail", json={"id": "BUG-2455"})).status_code == 400
    assert (await client.post("/api/dev/needs-info", json={"id": "BUG-2455"})).status_code == 400
    assert (await client.post("/api/dev/reply", json={"id": "NOPE", "enough": True})).status_code == 404
    assert (await client.post("/api/dev/reply", json={})).status_code == 422  # enough 是必填的


async def test_resetting_the_demo_data_also_forgets_the_fake_feishu_comments(client):
    await client.post("/api/dev/reply", json={"id": "BUG-2486", "enough": True})
    assert await dev_feishu(client).fetch_thread("BUG-2486")
    await client.post("/api/dev/reset")
    assert await dev_feishu(client).fetch_thread("BUG-2486") == []
    assert (await defect_of(client, "BUG-2486"))["state"] == "waiting_reply"  # 重新灌入的演示数据仍在等待


async def test_the_new_dev_routes_are_absent_outside_dev_mode(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, dev=False, seed=True), runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        for path in ("fail", "needs-info", "reply", "timeout"):
            assert (await c.post(f"/api/dev/{path}", json={"enough": True})).status_code in (404, 405)


async def test_continue_and_nudge_without_feishu_say_so(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, dev=False, seed=True), runner=StubExecutor(interval=None))
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as c,
    ):
        for action in ("continue", "nudge"):
            r = await c.post(f"/api/defects/BUG-2486/{action}")
            assert r.status_code == 400 and r.json() == {"message": "飞书还没有接入,没有等待补充的缺陷。"}


# ---------------------------------------------------------------- 补充信息


def png_file(name="a.png", data=None):
    from tests.png_samples import PNG

    return ("images", (name, PNG if data is None else data, "image/png"))


async def test_add_text_note_and_it_appears_on_the_defect(client):
    r = await client.post("/api/defects/BUG-2469/notes", data={"text": "补充一点"})
    assert r.status_code == 200
    note = r.json()
    assert note["text"] == "补充一点" and note["images"] == [] and note["used"] is False
    defect = (await client.get("/api/defects/BUG-2469")).json()
    assert [n["id"] for n in defect["notes"]] == [note["id"]]
    assert (await client.get("/api/defects/BUG-2455")).json()["notes"] == []


async def test_upload_image_and_serve_it_back_with_safe_headers(client):
    from tests.png_samples import PNG

    r = await client.post("/api/defects/BUG-2469/notes", data={"text": "截图"}, files=[png_file(), png_file("b.png")])
    note = r.json()
    assert [i["name"] for i in note["images"]] == [f"{note['id']}-1.png", f"{note['id']}-2.png"]
    got = await client.get(f"/api/defects/BUG-2469/notes/{note['id']}/images/{note['images'][0]['name']}")
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff" and got.headers["cache-control"] == "no-cache"


async def test_image_only_note_is_fine(client):
    r = await client.post("/api/defects/BUG-2469/notes", files=[png_file()])
    assert r.status_code == 200 and r.json()["text"] == ""


async def test_client_content_type_and_filename_are_ignored(client):
    from tests.png_samples import JPEG

    r = await client.post("/api/defects/BUG-2469/notes", files=[("images", ("../../evil.svg", JPEG, "image/svg+xml"))])
    name = r.json()["images"][0]["name"]
    assert name.endswith(".jpg") and "evil" not in name
    got = await client.get(f"/api/defects/BUG-2469/notes/{r.json()['id']}/images/{name}")
    assert got.headers["content-type"] == "image/jpeg"


async def test_non_image_file_is_rejected_with_a_chinese_message(client):
    r = await client.post("/api/defects/BUG-2469/notes", files=[("images", ("x.png", b"<html>hi</html>", "image/png"))])
    assert r.status_code == 422 and "不是支持的图片" in r.json()["message"]
    assert (await client.get("/api/defects/BUG-2469")).json()["notes"] == []


async def test_empty_note_is_rejected(client):
    r = await client.post("/api/defects/BUG-2469/notes", data={"text": "  "})
    assert r.status_code == 422 and r.json()["message"] == "请填写文字或添加图片"


async def test_too_many_images_is_rejected(client):
    r = await client.post("/api/defects/BUG-2469/notes", files=[png_file(f"{n}.png") for n in range(6)])
    assert r.status_code == 422 and "最多 5 张" in r.json()["message"]


async def test_oversized_image_is_rejected(client):
    from tests.png_samples import PNG

    big = PNG + b"0" * (5 * 1024 * 1024)
    r = await client.post("/api/defects/BUG-2469/notes", files=[png_file("big.png", big)])
    assert r.status_code == 422 and "5MB" in r.json()["message"]


async def test_oversized_request_is_413(client):
    r = await client.post(
        "/api/defects/BUG-2469/notes",
        content=b"0" * (27 * 1024 * 1024),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413 and "太大" in r.json()["message"]


async def test_accepted_defect_rejects_notes(client):
    r = await client.post("/api/defects/BUG-2455/notes", data={"text": "x"})
    assert r.status_code == 400 and "已接受" in r.json()["message"]


async def test_unknown_defect_note_and_image_are_404(client):
    assert (await client.post("/api/defects/NOPE-1/notes", data={"text": "x"})).status_code == 404
    assert (await client.delete("/api/defects/BUG-2469/notes/abc")).status_code == 404
    assert (await client.get("/api/defects/BUG-2469/notes/0123456789ab/images/0123456789ab-1.png")).status_code == 404
    r = await client.get("/api/defects/BUG-2469/notes/..%2f/images/x.png")
    assert r.status_code == 404


async def test_delete_note_removes_it_and_its_image(client):
    note = (await client.post("/api/defects/BUG-2469/notes", data={"text": "x"}, files=[png_file()])).json()
    url = f"/api/defects/BUG-2469/notes/{note['id']}"
    assert (await client.delete(url)).status_code == 200
    assert (await client.get("/api/defects/BUG-2469")).json()["notes"] == []
    assert (await client.get(f"{url}/images/{note['images'][0]['name']}")).status_code == 404


async def test_the_page_reports_its_presence_and_the_backend_remembers_it(client):
    runtime = client.app.state.runtime
    assert not runtime.presence.watching()
    res = await client.post("/api/presence", json={"foreground": True, "browserNotify": True})
    assert res.status_code == 200 and res.json() == {"ok": True}
    assert runtime.presence.watching() and runtime.presence.browser_can_notify()
    await client.post("/api/presence", json={"foreground": False})  # browserNotify 可以不写,当没授权
    assert not runtime.presence.watching() and not runtime.presence.browser_can_notify()
    assert (await client.post("/api/presence", json={})).status_code == 422


def test_the_web_app_manifest_is_served_with_its_own_type():
    import mimetypes

    from fix_mate.api import app  # noqa: F401  导入时注册类型

    assert mimetypes.guess_type("manifest.webmanifest")[0] == "application/manifest+json"


async def test_the_setup_state_carries_the_version_and_the_system(client):
    import platform

    from fix_mate import __version__

    state = (await client.get("/api/setup")).json()
    assert state["version"] == __version__ and state["version"][0].isdigit()
    assert platform.machine() in state["system"]  # 如 macOS 15.7.3 arm64
