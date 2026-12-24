"""多项目用真实临时 Git 仓库,飞书、Jenkins、AI 都用替身。"""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from fix_mate.api.app import create_app
from fix_mate.config import Settings
from fix_mate.domain.models import AcceptRecord
from fix_mate.store.db import OldDatabase, reject_old_database
from tests.conftest import make_defect
from tests.git_helpers import Repos, run
from tests.test_runtime import put, running


def project(name, directory, branch):
    return {"name": name, "projectDir": str(directory), "mainBranch": branch}


async def wait_for(client, defect_id, predicate):
    defect = None
    try:
        async with asyncio.timeout(12):
            while True:
                defect = (await client.get(f"/api/defects/{defect_id}")).json()
                if predicate(defect):
                    return defect
                await asyncio.sleep(0.025)
    except TimeoutError as e:
        raise AssertionError(f"等不到 {defect_id},最后读到:{defect}") from e


def confirm(defect):
    return {
        **{key: defect.get(key) for key in ("targetProject", "targetJob", "targetBranch")},
        "fixCommit": defect["fix"]["commit"],
    }


@pytest.fixture
def repos(tmp_path):
    source = tmp_path / "first"
    source.mkdir()
    repos = Repos(source)
    run(repos.colleague, "push", "origin", "main:tp4")
    return repos


def old_database(path: Path):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 6")
        conn.execute("CREATE TABLE marker (value TEXT)")
        conn.execute("INSERT INTO marker VALUES ('旧数据')")


def test_old_database_is_not_migrated(tmp_path):
    db = tmp_path / "fixmate.db"
    old_database(db)
    before = db.read_bytes()
    with pytest.raises(OldDatabase, match="旧版"):
        reject_old_database(db)
    assert db.read_bytes() == before


async def test_production_launch_refuses_explicit_old_directory(tmp_path):
    path = tmp_path / "fixmate.db"
    old_database(path)
    before = path.read_bytes()
    app = create_app(Settings(data_dir=tmp_path, multi_project_only=True))
    with pytest.raises(OldDatabase, match="旧版"):
        async with app.router.lifespan_context(app):
            pytest.fail("不该启动旧数据库里的引擎")
    assert path.read_bytes() == before
    assert not (tmp_path / "checkpoints.db").exists()


def test_default_modes_use_separate_directories(monkeypatch):
    monkeypatch.delenv("FIXMATE_DATA_DIR", raising=False)
    monkeypatch.setenv("FIXMATE_ENV", "prod")
    settings = Settings.from_env()
    assert settings.data_dir.name == ".fixmate-projects"
    assert settings.initial_app_settings().auto_process is True
    monkeypatch.setenv("FIXMATE_ENV", "dev")
    assert Settings.from_env().data_dir.name == ".fixmate-demo"


@pytest.mark.parametrize("same_remote", [True, False], ids=["branches", "repos"])
async def test_two_projects_repair_and_publish_to_their_own_targets(tmp_path, repos, same_remote):
    right = tmp_path / "second"
    right.mkdir()
    if same_remote:
        other_origin = repos.origin
        branch = "tp4"
        right_source = right / repos.clone.name  # 同 basename 也不能共用专属目录
        run(right, "clone", str(other_origin), str(right_source))  # 日常目录在 main,不在 tp4
    else:
        other = Repos(right)
        other_origin, branch, right_source = other.origin, "main", other.clone
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        state = (
            await put(
                client,
                projects=[project("TP1", repos.clone, "main"), project("TP4", right_source, branch)],
                jenkinsProjects=[{"key": "TP1", "job": "package-A"}, {"key": "TP4", "job": "package-B"}],
            )
        ).json()
        assert state["engineRunning"], state["workspaces"]
        assert len({w["workspace"]["repoPath"] for w in state["workspaces"]}) == 2
        runtime = client.runtime
        defects = [make_defect("BUG-801", project="TP1"), make_defect("BUG-802", project="TP4")]
        runtime._dev_feishu.inbox.extend(defects)
        builds = []
        real_build = runtime._dev_jenkins.build_ota

        async def build(name, commit):
            builds.append((name, commit))
            return await real_build(name, commit)

        runtime._dev_jenkins.build_ota = build
        assert (await client.post("/api/sync")).status_code == 200
        for d, expected_branch, job in zip(defects, ["main", branch], ["package-A", "package-B"], strict=True):
            ready = await wait_for(client, d.id, lambda r: r["state"] == "review")
            assert ready["targetProject"] == d.project and ready["targetBranch"] == expected_branch
            assert ready["targetJob"] == job
            # 缺失或错误的确认快照绝不发布。
            assert (
                await client.post(f"/api/defects/{d.id}/accept", json={**confirm(ready), "targetBranch": "bad"})
            ).status_code == 400
            response = await client.post(f"/api/defects/{d.id}/accept", json=confirm(ready))
            assert response.status_code == 200, response.text
            await wait_for(client, d.id, lambda r: r["state"] == "accepted")
        left = run(repos.origin, "ls-tree", "-r", "--name-only", "refs/heads/main")
        right_files = run(other_origin, "ls-tree", "-r", "--name-only", f"refs/heads/{branch}")
        assert "BUG-801" in left and "BUG-802" not in left
        assert "BUG-802" in right_files and "BUG-801" not in right_files
        assert builds == [("TP1", repos.origin_main()), ("TP4", run(other_origin, "rev-parse", branch))]
        assert runtime._dev_feishu.resolved == ["BUG-801", "BUG-802"]
        for src in (repos.clone, right_source):
            assert run(src, "status", "--porcelain") == ""
            assert run(src, "branch", "--show-current") == "main"


async def test_assignment_drift_and_unavailable_projects_do_not_affect_other_work(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        state = (
            await put(client, projects=[project("TP1", repos.clone, "main"), project("TP4", repos.clone, "missing")])
        ).json()
        assert state["engineRunning"]
        assert {w["name"]: w["workspace"]["status"] for w in state["workspaces"]} == {"TP1": "ready", "TP4": "failed"}
        runtime = client.runtime
        fake = runtime._dev_feishu
        fake.inbox.extend(
            [
                make_defect("BUG-811", project="TP1"),
                make_defect("BUG-812", project="TP4"),
                make_defect("BUG-813", project="unknown"),
            ]
        )
        await client.post("/api/sync")
        ready = await wait_for(client, "BUG-811", lambda r: r["state"] == "review")
        for i in ("BUG-812", "BUG-813"):
            waiting = await wait_for(client, i, lambda r: r["state"] == "paused")
            assert waiting["projectIssue"] and waiting["pause"]["reason"] == "blocked"
        fake.edits["BUG-811"] = {"project": "TP4"}
        await client.post("/api/sync")
        drifted = (await client.get("/api/defects/BUG-811")).json()
        assert drifted["project"] == "TP4" and drifted["targetProject"] == "TP1" and drifted["projectIssue"]
        response = await client.post("/api/defects/BUG-811/accept", json=confirm(ready))
        assert response.status_code == 400 and "项目已变更" in response.json()["message"]
        old_target = runtime._repo.get_work_target("BUG-811")
        old_repo = runtime.projects.bound(old_target).workspace
        assert await old_repo.has_branch("BUG-811")
        assert (await client.post("/api/defects/BUG-811/reprocess")).status_code == 200
        assert not await old_repo.has_branch("BUG-811")
        assert runtime._repo.get_work_target("BUG-811") is None


async def test_recovers_original_target_after_a_push_and_blocks_config_change(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        state = (
            await put(client, projects=[project("TP1", repos.clone, "main"), project("TP4", repos.clone, "tp4")])
        ).json()
        runtime = client.runtime
        d = make_defect("BUG-821", project="TP4")
        runtime._dev_feishu.inbox.append(d)
        await client.post("/api/sync")
        ready = await wait_for(client, d.id, lambda r: r["state"] == "review")
        bound = runtime.projects.for_defect(d.id)
        await bound.workspace.sync_main()
        commit = await bound.workspace.cherry_pick(ready["fix"]["commit"], "[BUG-821] restart fixture")
        await bound.workspace.delete_branch(d.id)
        await bound.workspace.push_main(ready["fix"]["commit"])
        runtime._repo.save_accept_record(
            d.id,
            AcceptRecord(
                done=3, running=3, picked_commit=commit, work_target=bound.target, fix_commit=ready["fix"]["commit"]
            ),
        )  # 推送已经到达临时远端,模拟尚未来得及落盘就退出。
        await runtime._stop_engine()
        changed = [dict(p, mainBranch="other") if p["name"] == "TP4" else p for p in state["settings"]["projects"]]
        assert (await put(client, projects=changed)).status_code == 400
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        client.runtime._dev_feishu.inbox.append(d)
        record = (await client.get(f"/api/defects/{d.id}")).json()
        assert record["releaseLocked"] and record["targetBranch"] == "tp4"
        assert (await client.post(f"/api/defects/{d.id}/reprocess")).status_code == 400
        assert (await client.post(f"/api/defects/{d.id}/accept", json=confirm(record))).status_code == 200
        await wait_for(client, d.id, lambda r: r["state"] == "accepted")
        assert run(repos.origin, "rev-parse", "tp4") == commit
        assert client.runtime._dev_jenkins.builds == [commit]


async def test_duplicate_targets_do_not_share_a_clone(tmp_path, repos):
    async with running(tmp_path, stub_speed=100) as client:
        result = await put(client, projects=[project("TP1", repos.clone, "main"), project("TP4", repos.clone, "main")])
        assert result.status_code == 200
        entries = [p["workspace"] for p in result.json()["workspaces"]]
        assert sorted(p["status"] for p in entries) == ["failed", "ready"]
        assert "同一个 Git 远端和主分支" in next(p["detail"] for p in entries if p["status"] == "failed")


async def test_changed_push_destination_is_refused_and_does_not_block_another_project(tmp_path, repos):
    directory = tmp_path / "other"
    directory.mkdir()
    other = Repos(directory)
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        await put(client, projects=[project("TP1", repos.clone, "main"), project("TP4", other.clone, "main")])
        runtime = client.runtime
        runtime._dev_feishu.inbox.extend([make_defect("BUG-831", project="TP1"), make_defect("BUG-832", project="TP4")])
        await client.post("/api/sync")
        a = await wait_for(client, "BUG-831", lambda d: d["state"] == "review")
        b = await wait_for(client, "BUG-832", lambda d: d["state"] == "review")
        # 改写临时专属克隆的 push URL;远端都是 pytest 临时目录,没有真实请求。
        managed = runtime.projects.for_defect("BUG-831").workspace._repo
        run(managed, "remote", "set-url", "--push", "origin", str(other.origin))
        left, right = repos.origin_main(), other.origin_main()
        response = await client.post("/api/defects/BUG-831/accept", json=confirm(a))
        assert response.status_code == 200
        stopped = await wait_for(client, "BUG-831", lambda d: "acceptError" in d)
        assert "推送地址" in stopped["acceptError"]["message"]
        assert repos.origin_main() == left and other.origin_main() == right
        assert stopped["releaseLocked"]
        assert (await client.post("/api/defects/BUG-832/accept", json=confirm(b))).status_code == 200
        await wait_for(client, "BUG-832", lambda d: d["state"] == "accepted")
        assert repos.origin_main() == left and other.origin_main() != right
        assert runtime._dev_feishu.resolved == ["BUG-832"]


async def test_jenkins_tokens_are_scoped_to_server(tmp_path):
    async with running(tmp_path, multi_project_only=True) as client:

        async def change(url, token=None):
            response = await client.put("/api/settings", json={"settings": {"jenkinsUrl": url}, "jenkinsToken": token})
            assert response.status_code == 200, response.text
            return response.json()

        assert (await change("https://old.test", "fake-token-A"))["hasJenkinsToken"]
        assert not (await change("https://new.test"))["hasJenkinsToken"]
        assert client.runtime.setup.jenkins_token() is None
        assert (await change("https://new.test/", "fake-token-B"))["hasJenkinsToken"]
        assert client.runtime.setup.jenkins_token() == "fake-token-B"
        assert (await change("https://old.test/"))["hasJenkinsToken"]
        assert client.runtime.setup.jenkins_token() == "fake-token-A"


async def test_conflict_stays_in_its_project_and_inactive_project_remains_usable(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        configured = (
            await put(client, projects=[project("TP1", repos.clone, "main"), project("TP4", repos.clone, "tp4")])
        ).json()
        runtime = client.runtime
        runtime._dev_feishu.inbox.extend([make_defect("BUG-841", project="TP1"), make_defect("BUG-842", project="TP4")])
        await client.post("/api/sync")
        a = await wait_for(client, "BUG-841", lambda d: d["state"] == "review")
        b = await wait_for(client, "BUG-842", lambda d: d["state"] == "review")
        root = Path(next(p["workspace"]["repoPath"] for p in configured["workspaces"] if p["name"] == "TP1")).parent
        modified = a["fix"]["files"][0]["name"]
        repos.colleague_commit(modified, "同事独立添加的内容\n", "git conflict fixture")
        a_before = repos.origin_main()
        assert (await client.post("/api/defects/BUG-841/accept", json=confirm(a))).status_code == 200
        await wait_for(client, "BUG-841", lambda d: d.get("acceptError", {}).get("kind") == "conflict")
        worktree = root / "worktrees" / "BUG-841"
        markers = (worktree / modified).read_text()
        assert "<<<<<<<" in markers
        assert (await client.post("/api/defects/BUG-842/accept", json=confirm(b))).status_code == 200
        await wait_for(client, "BUG-842", lambda d: d["state"] == "accepted")
        assert repos.origin_main() == a_before
        assert (worktree / modified).read_text() == markers


async def review_push_fixture(client, repos, defect_id="BUG-851"):
    await put(client, projects=[project("TP1", repos.clone, "main")])
    runtime = client.runtime
    runtime._dev_feishu.inbox.append(make_defect(defect_id, project="TP1"))
    assert (await client.post("/api/sync")).status_code == 200
    reviewed = await wait_for(client, defect_id, lambda d: d["state"] == "review")
    return reviewed, runtime.projects.for_defect(defect_id)


@pytest.mark.parametrize("retry", [False, True], ids=["first-push", "existing-failure"])
async def test_remote_advance_replays_only_the_reviewed_fix(tmp_path, repos, retry):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        defect, bound = await review_push_fixture(client, repos)
        git, runtime = bound.workspace, client.runtime
        checked_tip = repos.origin_main()
        if retry:
            await git.sync_main()
            picked = await git.cherry_pick(defect["fix"]["commit"], "[old][BUG-851] recovered")
            await git.delete_branch("BUG-851")
            runtime._repo.save_accept_record("BUG-851", AcceptRecord(
                done=3, running=3, picked_commit=picked, work_target=bound.target,
                fix_commit=defect["fix"]["commit"],
            ))  # fmt: skip
            repos.colleague_commit("unrelated.txt", "another change\n", "remote advances")
        else:
            publish_tip = git.publish_tip

            async def advance_then_fetch():
                repos.colleague_commit("unrelated.txt", "another change\n", "remote advances")
                return await publish_tip()

            git.publish_tip = advance_then_fetch
        assert (await client.post("/api/defects/BUG-851/accept", json=confirm(defect))).status_code == 200
        await wait_for(client, "BUG-851", lambda d: d["state"] == "accepted")
        if not retry:
            git.publish_tip = publish_tip
        published = repos.origin_main()
        assert runtime._dev_jenkins.builds == [published]
        assert runtime._dev_feishu.resolved == ["BUG-851"]
        assert run(repos.origin, "rev-list", "--count", f"{checked_tip}..main") == "2"
        assert run(repos.origin, "show", "main:unrelated.txt") == "another change"
        assert "BUG-851" in run(repos.origin, "log", "-1", "--format=%s")
        if retry:
            assert run(repos.origin, "log", "-1", "--format=%s") == "[old][BUG-851] recovered"
        # 已处理的恢复，不阻挡同项目下一条正常发布。
        runtime._dev_feishu.inbox.append(make_defect("BUG-852", project="TP1"))
        await client.post("/api/sync")
        next_defect = await wait_for(client, "BUG-852", lambda d: d["state"] == "review")
        assert (await client.post("/api/defects/BUG-852/accept", json=confirm(next_defect))).status_code == 200
        await wait_for(client, "BUG-852", lambda d: d["state"] == "accepted")


async def test_push_replay_conflict_returns_to_review_without_publishing(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        git = bound.workspace
        publish_tip = git.publish_tip
        filename = d["fix"]["files"][0]["name"]

        async def advance_then_fetch():
            repos.colleague_commit(filename, "别人的内容\n", "conflicting update")
            return await publish_tip()

        git.publish_tip = advance_then_fetch
        assert (await client.post("/api/defects/BUG-851/accept", json=confirm(d))).status_code == 200
        conflict = await wait_for(client, "BUG-851", lambda d: d.get("acceptError", {}).get("kind") == "conflict")
        assert not conflict["releaseLocked"]
        path = git._repo.parent / "worktrees" / "BUG-851"
        assert "<<<<<<<" in (path / filename).read_text()
        assert client.runtime._dev_jenkins.builds == [] and client.runtime._dev_feishu.resolved == []
        assert repos.origin_file(filename) == "别人的内容"


@pytest.mark.parametrize("advances", [2, 3], ids=["third-attempt-succeeds", "stop-after-third-attempt"])
async def test_remote_advances_share_a_three_attempt_limit(tmp_path, repos, advances):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        runtime, git = client.runtime, bound.workspace
        push_reviewed = git.push_reviewed
        candidates = []
        original = repos.origin_main()

        async def advance_before_push(commit, tip):
            candidates.append(commit)
            attempt = len(candidates)
            if attempt <= advances:
                repos.colleague_commit("unrelated.txt", f"update {attempt}\n", f"update {attempt}")
            return await push_reviewed(commit, tip)

        git.push_reviewed = advance_before_push
        assert (await client.post("/api/defects/BUG-851/accept", json=confirm(d))).status_code == 200
        if advances == 3:
            stopped = await wait_for(client, "BUG-851", lambda d: "acceptError" in d)
            error = stopped["acceptError"]
            assert error["step"] == 3 and "已尝试 3 次" in error["message"] and "基线" in error["message"]
            assert runtime._dev_jenkins.builds == [] and runtime._dev_feishu.resolved == []
            assert runtime._repo.get_accept_record("BUG-851").push_replay.candidate == candidates[-1]
            assert run(repos.origin, "rev-list", "--count", f"{original}..main") == "3"
        else:
            await wait_for(client, "BUG-851", lambda d: d["state"] == "accepted")
            assert runtime._dev_jenkins.builds == [candidates[-1]]
            assert run(repos.origin, "rev-list", "--count", f"{original}..main") == "3"
        assert len(set(candidates)) == len(candidates) == 3
        assert repos.origin_file("unrelated.txt") == f"update {advances}"


@pytest.mark.parametrize("adjust", [False, True], ids=["same-patch", "adjusted"])
async def test_push_replay_rechecks_related_symbols(tmp_path, repos, adjust):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        from fix_mate.engine.external import FixReport

        await put(client, projects=[project("TP1", repos.clone, "main")])
        runtime = client.runtime
        fixer = runtime._fake_fixer
        assert fixer is not None
        defect_id = "BUG-851"
        if adjust:
            fixer.adjust_on_recheck(defect_id)
        hits = []
        real_fix = fixer.fix

        async def observe(defect, workdir, **kwargs):
            if kwargs.get("recheck"):
                hits.append(defect.id)
                return await real_fix(defect, workdir, **kwargs)
            (workdir / "ui.js").write_text("ZimForeignFunction();\n")
            return FixReport(summary=[["调用辅助函数"]], conclusion=["复用辅助函数。"])

        fixer.fix = observe
        runtime._dev_feishu.inbox.append(make_defect(defect_id, project="TP1"))
        assert (await client.post("/api/sync")).status_code == 200
        d = await wait_for(client, defect_id, lambda row: row["state"] == "review")
        git = runtime.projects.for_defect(defect_id).workspace
        real_tip = git.publish_tip
        latest = None

        async def advance():
            nonlocal latest
            repos.colleague_commit("different.js", "function ZimForeignFunction() {}\n", "related symbol")
            latest = repos.origin_main()
            return await real_tip()

        git.publish_tip = advance
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        if adjust:
            adjusted = await wait_for(client, d["id"], lambda r: r.get("acceptError", {}).get("kind") == "adjusted")
            assert not adjusted["releaseLocked"] and "adjusted.md" in str(adjusted["fix"]["files"])
            assert repos.origin_main() == latest and runtime._dev_jenkins.builds == []
            assert runtime._dev_feishu.resolved == []
            assert await git.has_branch(d["id"])
        else:
            await wait_for(client, d["id"], lambda r: r["state"] == "accepted")
            assert runtime._dev_jenkins.builds == [repos.origin_main()]
        assert hits == [d["id"]]


@pytest.mark.parametrize("received", [True, False], ids=["found-exact-sha", "no-repeat-when-sha-not-found"])
async def test_push_result_unknown_is_reconciled_using_exact_candidate(tmp_path, repos, received):
    from fix_mate.adapters.git import GitError

    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        runtime, git = client.runtime, bound.workspace
        real_tip, real_push = git.publish_tip, git.push_reviewed
        candidates = []
        checked = 0

        async def advance():
            nonlocal checked
            checked += 1
            if checked == 1:
                repos.colleague_commit("unrelated.txt", "remote change\n", "remote advances")
            return await real_tip()

        async def lose_reply(commit, tip):
            candidates.append(commit)
            if received:
                assert await real_push(commit, tip) == commit
                # 打包必须用实际推送的 SHA,而不是后来推进的 tip。
                repos.colleague_commit("later.txt", "later\n", "advance after push")
            raise GitError("模拟推送后连接中断")

        git.publish_tip, git.push_reviewed = advance, lose_reply
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        if received:
            await wait_for(client, d["id"], lambda r: r["state"] == "accepted")
            assert len(candidates) == 1 and checked == 2
            assert runtime._dev_jenkins.builds == candidates and candidates[0] != repos.origin_main()
        else:
            failed = await wait_for(client, d["id"], lambda r: "acceptError" in r)
            assert failed["releaseLocked"] and len(candidates) == 1 and checked == 4
            assert "模拟推送后连接中断" in failed["acceptError"]["message"]
            assert "不会重复推送" in failed["acceptError"]["message"]
            stored = runtime._repo.get_accept_record(d["id"])
            assert stored.push_sha == candidates[0] and stored.picked_commit != stored.push_sha
            assert runtime._dev_jenkins.builds == [] and runtime._dev_feishu.resolved == []


async def test_restart_keeps_the_failure_and_confirms_exact_sha_before_building(tmp_path, repos):
    from fix_mate.adapters.git import GitError, PushRemoteUnavailable

    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        git = bound.workspace
        real_tip, real_push = git.publish_tip, git.push_reviewed
        candidate = None

        async def block_confirmation():
            if candidate:
                raise PushRemoteUnavailable("Git 远端查询暂时不可用。")
            repos.colleague_commit("unrelated.txt", "remote change\n", "remote advances")
            return await real_tip()

        async def lose_reply(commit, tip):
            nonlocal candidate
            candidate = await real_push(commit, tip)
            raise GitError("模拟推送后连接中断")

        git.publish_tip, git.push_reviewed = block_confirmation, lose_reply
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        failed = await wait_for(client, d["id"], lambda r: "acceptError" in r)
        assert "模拟推送后连接中断" in failed["acceptError"]["message"]
        assert candidate == repos.origin_main() and client.runtime._dev_jenkins.builds == []
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        runtime = client.runtime
        runtime._dev_feishu.inbox.append(make_defect(d["id"], project="TP1"))
        persisted = (await client.get(f"/api/defects/{d['id']}")).json()
        assert persisted["acceptError"] == failed["acceptError"]
        repos.colleague_commit("later.txt", "later\n", "advance after push")
        later = repos.origin_main()
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(persisted))).status_code == 200
        await wait_for(client, d["id"], lambda r: r["state"] == "accepted")
        assert runtime._dev_jenkins.builds == [candidate] and repos.origin_main() == later


@pytest.mark.parametrize("permanent", [False, True], ids=["temporary-ls-remote-error", "permission-denied"])
async def test_only_temporary_preflight_failures_are_retried(tmp_path, repos, permanent):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        runtime, git = client.runtime, bound.workspace
        run_git = git._git_result
        attempts = 0
        queue = runtime._bus.subscribe()

        async def fail_preflight(*args, **kwargs):
            nonlocal attempts
            if args[0] == "ls-remote":
                attempts += 1
                if attempts <= 2:
                    error = b"Permission denied" if permanent else b"connection timed out"
                    return 128, b"", error + b" https://bot:private@example.com/repo"
            return await run_git(*args, **kwargs)

        git._git_result = fail_preflight
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        if permanent:
            failed = await wait_for(client, d["id"], lambda r: "acceptError" in r)
            assert attempts == 1 and runtime._dev_jenkins.builds == []
            message = failed["acceptError"]["message"]
            assert "权限" in message and "private" not in message
        else:
            await wait_for(client, d["id"], lambda r: r["state"] == "accepted")
            assert attempts == 3 and runtime._dev_jenkins.builds == [repos.origin_main()]
        errors = []
        while not queue.empty():
            event = queue.get_nowait()
            if event.type == "accept-progress" and event.error:
                errors.append(event.error)
        assert len(errors) == int(permanent)


async def test_git_rejection_after_ls_remote_still_recovers(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        git = bound.workspace
        run_git = git._git_result
        attempts = []

        async def move_after_remote_check(*args, **kwargs):
            if args[0] != "push":
                return await run_git(*args, **kwargs)
            if not attempts:
                repos.colleague_commit("other.txt", "new content\n", "advance after ls-remote")
            result = await run_git(*args, **kwargs)
            attempts.append(result)
            return result

        git._git_result = move_after_remote_check
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        await wait_for(client, d["id"], lambda row: row["state"] == "accepted")
        assert len(attempts) == 2 and attempts[0][0] != 0 and attempts[1][0] == 0
        assert b"(fetch first)" in attempts[0][1] or b"(non-fast-forward)" in attempts[0][1]
        assert repos.origin_file("other.txt") == "new content"
        assert client.runtime._dev_jenkins.builds == [repos.origin_main()]


async def test_push_replay_will_not_touch_unknown_local_edits(tmp_path, repos):
    async with running(tmp_path, stub_speed=100, poll_seconds=1000) as client:
        d, bound = await review_push_fixture(client, repos)
        runtime, git = client.runtime, bound.workspace
        real_tip = git.publish_tip
        filename = git._repo / "a.txt"
        latest = None

        async def advance():
            nonlocal latest
            repos.colleague_commit("unrelated.txt", "other change\n", "remote advances")
            latest = repos.origin_main()
            filename.write_text("unknown local edit\n")
            return await real_tip()

        git.publish_tip = advance
        assert (await client.post(f"/api/defects/{d['id']}/accept", json=confirm(d))).status_code == 200
        error = await wait_for(client, d["id"], lambda row: "acceptError" in row)
        assert "未提交" in error["acceptError"]["message"]
        assert filename.read_text() == "unknown local edit\n"
        assert repos.origin_main() == latest and runtime._dev_jenkins.builds == []
