"""修复后的轻量检查:改了哪些行、coffee 语法、项目自带的检查(只看这次改动的行)、检查本身出问题时不挡路。"""

import pytest

from fix_mate.adapters.code_checks import Changed, CoffeeChecker, parse_changes, strip_ansi
from fix_mate.adapters.shell import CommandResult
from fix_mate.adapters.shell import run as real_run
from tests.git_helpers import Repos, run

DIFF = """diff --git a/client/A.coffee b/client/A.coffee
--- a/client/A.coffee
+++ b/client/A.coffee
@@ -3,0 +4,2 @@ foo
+x
+y
@@ -10 +12 @@ bar
-old
+new
@@ -20,2 +21,0 @@ baz
-gone1
-gone2
diff --git a/client/Del.coffee b/client/Del.coffee
--- a/client/Del.coffee
+++ /dev/null
@@ -1 +0,0 @@
-bye
"""


def test_changed_lines_come_from_the_diff_hunks():
    changes = parse_changes(DIFF)
    assert set(changes) == {"client/A.coffee"}  # 删除的文件不要
    a = changes["client/A.coffee"]
    assert a.lines == [(4, 5), (12, 12)]  # 只删除的行(新文件里 0 行)不算
    assert a.touches(5) and a.touches(12) and not a.touches(6)
    assert Changed("n.coffee", added=True).touches(999)  # 新文件整个都算


def test_ansi_colors_are_removed():
    assert strip_ansi("\x1b[33m警告\x1b[0m") == "警告"


class Fakes:
    """git 命令走真的,coffee、npm、python3 用假的:按预先设好的结果回答。"""

    def __init__(self):
        self.coffee_errors: dict[str, str] = {}  # 文件 -> 编译报错
        self.project_output = ""
        self.calls: list[list[str]] = []

    async def __call__(self, args, *, cwd=None, timeout=30):
        self.calls.append(list(args))
        if args[0] == "git":
            return await real_run(args, cwd=cwd, timeout=timeout)
        if args[0].endswith("coffee"):
            err = self.coffee_errors.get(args[-1])
            return CommandResult(1, "", err) if err else CommandResult(0, "js", "")
        if args[0] == "python3":
            return CommandResult(0, self.project_output, "")
        return CommandResult(1, "", "不认识的命令")


@pytest.fixture
async def workdir(tmp_path):
    repos = Repos(tmp_path)
    prepared = await repos.workspace.prepare("BUG-1")
    return prepared.path, prepared.base_commit


def checker(tmp_path, fakes, *, tools=("coffee",)):
    return CoffeeChecker(tmp_path / "tools", runner=fakes, which=lambda n: f"/bin/{n}" if n in tools else None)


def write(workdir, name, text):
    path = workdir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


async def test_no_coffee_changes_means_nothing_to_check(workdir, tmp_path):
    path, base = workdir
    write(path, "notes.md", "x\n")
    assert await checker(tmp_path, Fakes()).check(path, base) == []


async def test_changed_coffee_files_are_syntax_checked_including_new_untracked_ones(workdir, tmp_path):
    path, base = workdir
    write(path, "a.txt", "line1\nCHANGED\nline3\n")
    write(path, "client/New.coffee", "a = 1\n")  # 还没被 git 跟踪
    fakes = Fakes()
    items = await checker(tmp_path, fakes).check(path, base)
    assert [(i.name, i.status) for i in items] == [("coffee 语法", "ok")]
    compiled = [c[-1] for c in fakes.calls if c[0].endswith("coffee")]
    assert compiled == ["client/New.coffee"]  # 只检查 coffee 文件


async def test_temporary_coffee_files_are_not_checked(workdir, tmp_path):
    path, base = workdir
    write(path, ".fixmate-scratch/check.coffee", "temporary\n")
    write(path, ".fixmate-scratch/unstaged.coffee", "temporary\n")
    write(path, "tests/check.coffee", "a = 1\n")
    run(path, "add", "--", ".fixmate-scratch/check.coffee")
    fakes = Fakes()
    await checker(tmp_path, fakes).check(path, base)
    assert [c[-1] for c in fakes.calls if c[0].endswith("coffee")] == ["tests/check.coffee"]


async def test_a_syntax_error_is_reported_as_a_failure_with_the_compiler_message(workdir, tmp_path):
    path, base = workdir
    write(path, "client/Bad.coffee", "x = (\n")
    fakes = Fakes()
    fakes.coffee_errors["client/Bad.coffee"] = "client/Bad.coffee:1:5: error: missing )\nx = (\n    ^"
    [item] = await checker(tmp_path, fakes).check(path, base)
    assert item.status == "fail" and "missing )" in item.detail


async def test_project_warnings_only_count_on_lines_the_ai_changed(workdir, tmp_path):
    path, base = workdir
    # 老文件:第 1 行本来就有警告;AI 只在第 3 行加了东西
    write(path, "client/Old.coffee", "if a = 1\n  x\ny = 2\n")
    run(path, "add", "-A")
    run(path, "commit", "-m", "old")
    base = run(path, "rev-parse", "HEAD")
    write(path, "client/Old.coffee", "if a = 1\n  x\ny = 3\nif b = 2\n  z\n")
    write(path, "tools/checkCode.py", "# 假的")
    fakes = Fakes()
    old, other = str(path / "client/Old.coffee"), str(path / "client/Other.coffee")
    warning = "\x1b[33m检测到文件{}的第{}行在if判断中使用了=号,容易导致错误赋值!!!\x1b[0m\n"
    fakes.project_output = (
        warning.format(old, 1)  # 老警告,不是这次改的
        + warning.format(old, 4)  # AI 新加的
        + warning.format(other, 9)  # 别的文件
    )
    items = await checker(tmp_path, fakes).check(path, base)
    project = next(i for i in items if i.name == "项目自带检查")
    assert project.status == "warn"
    assert "client/Old.coffee 第 4 行" in project.detail and "第 1 行" not in project.detail
    assert "Other" not in project.detail


async def test_missing_module_exports_only_matters_for_new_files(workdir, tmp_path):
    path, base = workdir
    write(path, "client/Brand.coffee", "a = 1\n")
    write(path, "tools/checkCode.py", "# 假的")
    fakes = Fakes()
    fakes.project_output = "检测到文件%s没有module.exports，每次require都需要多次执行!!!\n" % (
        path / "client/Brand.coffee"
    )
    items = await checker(tmp_path, fakes).check(path, base)
    project = next(i for i in items if i.name == "项目自带检查")
    assert project.status == "warn" and "没有 module.exports" in project.detail


async def test_a_clean_project_check_passes(workdir, tmp_path):
    path, base = workdir
    write(path, "client/Fine.coffee", "a = 1\n")
    write(path, "tools/checkCode.py", "# 假的")
    items = await checker(tmp_path, Fakes()).check(path, base)
    assert [(i.name, i.status) for i in items] == [("coffee 语法", "ok"), ("项目自带检查", "ok")]


async def test_without_a_compiler_or_npm_the_syntax_check_is_skipped_not_failed(workdir, tmp_path):
    path, base = workdir
    write(path, "client/Fine.coffee", "a = 1\n")
    [item] = await checker(tmp_path, Fakes(), tools=()).check(path, base)
    assert item.status == "skipped" and "npm" in item.detail


async def test_a_failed_install_is_not_retried_every_time(workdir, tmp_path):
    path, base = workdir
    write(path, "client/Fine.coffee", "a = 1\n")
    fakes = Fakes()  # npm 命令会得到「不认识的命令」,安装失败
    c = checker(tmp_path, fakes, tools=("npm",))
    await c.check(path, base)
    await c.check(path, base)
    assert len([call for call in fakes.calls if call[0] == "npm"]) == 1


async def test_a_broken_workdir_never_raises(tmp_path):
    [item] = await checker(tmp_path, Fakes()).check(tmp_path / "不存在", "abc")
    assert item.status == "skipped"
