"""演示数据里待审核缺陷的修复提交:编造的 7 位提交号要补成沙盒仓库里真实存在的提交,才能走通接受流程。"""

import pytest

from fix_mate.seed import apply_seed
from fix_mate.services.devtools import DevTools
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository
from tests.conftest import NOW
from tests.git_helpers import Repos, run


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "git").mkdir()
    repos = Repos(tmp_path / "git")
    repo = Repository(open_database(":memory:"))
    with repo.transaction():
        apply_seed(repo, NOW)
    dev = DevTools(repo, None, None, None, None, workspace=repos.workspace)  # type: ignore[arg-type]
    return repos, repo, dev


def seeded_review_ids(repo):
    return [d.id for d in repo.all_defects() if d.state == "review" and d.fix and len(d.fix.commit) < 40]


async def test_the_made_up_commits_become_real_commits_that_can_be_cherry_picked(setup):
    repos, repo, dev = setup
    ids = seeded_review_ids(repo)
    assert ids  # 演示数据里确实有待审核的缺陷
    assert await dev.materialize_demo_fixes() == len(ids)

    defect = repo.get_defect(ids[0])
    commit = defect.fix.commit
    assert len(commit) == 40 and defect.fix.branch == f"fixmate/{ids[0]}"
    assert run(repos.clone, "cat-file", "-t", commit) == "commit"  # 沙盒仓库里真的有这个提交
    assert repo.get_fix_base(ids[0])
    await repos.workspace.cherry_pick(commit)  # 接受的第 2 步能成功
    assert (repos.clone / "fixmate-demo" / f"{ids[0]}.md").exists()


async def test_it_is_idempotent_and_leaves_real_commits_alone(setup):
    _, repo, dev = setup
    await dev.materialize_demo_fixes()
    before = {d.id: d.fix.commit for d in repo.all_defects() if d.fix}
    assert await dev.materialize_demo_fixes() == 0  # 已经是真的了,不再动
    assert {d.id: d.fix.commit for d in repo.all_defects() if d.fix} == before


async def test_only_pending_review_defects_are_touched(setup):
    _, repo, dev = setup
    others = {d.id: d.fix.commit for d in repo.all_defects() if d.fix and d.state != "review"}
    await dev.materialize_demo_fixes()
    assert {d.id: d.fix.commit for d in repo.all_defects() if d.fix and d.state != "review"} == others


async def test_without_a_workspace_it_does_nothing(setup):
    _, repo, _ = setup
    dev = DevTools(repo, None, None, None, None)  # type: ignore[arg-type]
    assert await dev.materialize_demo_fixes() == 0


async def test_a_demo_file_that_main_already_has_does_not_stop_the_startup(setup):
    """真实故障:演示数据重新种下后,沙盒 main 上已经有上次接受时放进去的同名文件,
    写一样的内容就「没有任何修改」(NothingChanged),整个引擎启动失败,页面一直加载不出来。"""
    repos, repo, dev = setup
    ids = seeded_review_ids(repo)
    original = {i: repo.get_defect(i).fix.commit for i in ids}
    await dev.materialize_demo_fixes()
    for i in ids:  # 上一次:接受了,文件进了 main
        commit = repo.get_defect(i).fix.commit
        await repos.workspace.cherry_pick(commit)
        await repos.workspace.push_main(commit)
    for i, commit in original.items():  # 这一次:演示数据重置,提交号又是编造的
        d = repo.get_defect(i)
        repo.save_defect(d.model_copy(update={"fix": d.fix.model_copy(update={"commit": commit})}))
    assert await dev.materialize_demo_fixes() == len(ids)  # 不抛出
