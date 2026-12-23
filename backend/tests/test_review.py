"""「去审核」:切到修复分支,再用外部 git 客户端打开专属仓库。用假的运行器,不会真的启动任何程序。"""

from pathlib import Path

import pytest

from fix_mate.adapters.git import GitError, ReviewTarget
from fix_mate.adapters.review import ReviewOpener
from fix_mate.adapters.shell import CommandNotFound, CommandResult
from fix_mate.domain.settings import AppSettings
from fix_mate.services.errors import DomainError

REPO = Path("/data/projects/app-1/repo")


class FakeWorkspace:
    def __init__(self, error: Exception | None = None):
        self.error, self.checked_out = error, []

    async def checkout_for_review(self, defect_id: str) -> Path:
        if self.error:
            raise self.error
        self.checked_out.append(defect_id)
        return REPO


OK = CommandResult(0, "", "")


class FakeRun:
    def __init__(self, result: CommandResult | Exception = OK):
        self.result, self.calls = result, []

    async def __call__(self, args, **kw):
        self.calls.append(args)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def opener(tool="Fork", *, workspace=None, runner=None, platform="darwin"):
    workspace = workspace or FakeWorkspace()
    runner = runner or FakeRun()
    return (
        ReviewOpener(
            workspace, lambda: AppSettings(diff_tool=tool), runner=runner, platform=platform, exists=lambda p: False
        ),  # exists 固定为「都不存在」:不能被这台机器上真装了 Fork 或 VS Code 影响
        workspace,
        runner,
    )


async def test_switches_to_the_fix_branch_then_opens_the_repo_with_the_tool():
    o, workspace, runner = opener("Fork")
    await o.open("BUG-1")
    assert workspace.checked_out == ["BUG-1"]
    assert runner.calls == [["open", "-a", "Fork", str(REPO)]]  # 参数数组,路径是服务端自己算的


async def test_the_tool_is_read_every_time_so_settings_changes_apply_without_a_restart():
    tool = {"name": "Fork"}
    runner = FakeRun()
    o = ReviewOpener(
        FakeWorkspace(),
        lambda: AppSettings(diff_tool=tool["name"]),
        runner=runner,
        platform="darwin",
        exists=lambda p: False,
    )
    await o.open("BUG-1")
    tool["name"] = "Sublime Merge"
    await o.open("BUG-1")
    assert [c[2] for c in runner.calls] == ["Fork", "Sublime Merge"]


@pytest.mark.parametrize("tool", ["", "   "])
async def test_no_tool_configured_says_where_to_set_it_and_touches_nothing(tool):
    o, workspace, runner = opener(tool)
    with pytest.raises(DomainError, match="还没有设置外部 diff 工具"):
        await o.open("BUG-1")
    assert workspace.checked_out == [] and runner.calls == []


async def test_other_platforms_are_refused_before_switching_branches():
    o, workspace, runner = opener(platform="linux")
    with pytest.raises(DomainError, match="只支持在 macOS"):
        await o.open("BUG-1")
    assert workspace.checked_out == [] and runner.calls == []


async def test_a_missing_fix_branch_is_explained_and_nothing_is_opened():
    o, _, runner = opener(workspace=FakeWorkspace(GitError("修复分支不存在:fixmate/BUG-1。可能已经被接受或丢弃了。")))
    with pytest.raises(DomainError, match="修复分支不存在"):
        await o.open("BUG-1")
    assert runner.calls == []


async def test_an_unknown_app_names_the_setting_to_fix():
    err = "Unable to find application named 'Forkk'"
    o, _, _ = opener("Forkk", runner=FakeRun(CommandResult(1, "", err)))
    with pytest.raises(DomainError, match="找不到应用「Forkk」"):
        await o.open("BUG-1")


async def test_other_launch_failures_include_the_reason():
    o, _, _ = opener(runner=FakeRun(CommandResult(1, "", "boom")))
    with pytest.raises(DomainError, match="打开「Fork」失败:boom"):
        await o.open("BUG-1")


async def test_a_missing_open_command_is_reported():
    o, _, _ = opener(runner=FakeRun(CommandNotFound("open")))
    with pytest.raises(DomainError, match="无法启动外部工具"):
        await o.open("BUG-1")


class TestPickProjectDirectory:
    @pytest.mark.parametrize(("output", "path"), [("/tmp/项目 目录/\n", "/tmp/项目 目录"), ("/\n", "/")])
    async def test_uses_the_fixed_system_folder_picker(self, output, path):
        from fix_mate.adapters.desktop_picker import pick_project_dir

        runner = FakeRun(CommandResult(0, output, ""))
        assert await pick_project_dir(runner=runner, platform="darwin") == path
        assert runner.calls == [[
            "osascript", "-e", 'POSIX path of (choose folder with prompt "请选择你日常开发用的 Git 项目根目录")',
        ]]  # fmt: skip

    async def test_cancelling_the_picker_is_not_an_error(self):
        from fix_mate.adapters.desktop_picker import pick_project_dir

        runner = FakeRun(CommandResult(1, "", "execution error: User canceled. (-128)"))
        assert await pick_project_dir(runner=runner, platform="darwin") is None


class TestPickApp:
    """让用户在 macOS 的选择窗口里选应用。测试里用假的运行器,不会真的弹出窗口。"""

    async def test_returns_the_chosen_app_without_the_trailing_slash(self):
        from fix_mate.adapters.review import pick_app

        runner = FakeRun(CommandResult(0, "/Applications/Fork.app/\n", ""))
        assert await pick_app(runner=runner, platform="darwin") == "/Applications/Fork.app"
        assert runner.calls[0][:2] == ["osascript", "-e"]  # 参数数组,脚本是固定的

    async def test_cancelling_is_not_an_error(self):
        from fix_mate.adapters.review import pick_app

        err = "execution error: User canceled. (-128)"
        assert await pick_app(runner=FakeRun(CommandResult(1, "", err)), platform="darwin") is None

    async def test_other_failures_are_reported(self):
        from fix_mate.adapters.review import pick_app

        with pytest.raises(DomainError, match="无法打开选择窗口:boom"):
            await pick_app(runner=FakeRun(CommandResult(1, "", "boom")), platform="darwin")

    async def test_other_platforms_are_refused(self):
        from fix_mate.adapters.review import pick_app

        runner = FakeRun()
        with pytest.raises(DomainError, match="只支持在 macOS"):
            await pick_app(runner=runner, platform="linux")
        assert runner.calls == []

    async def test_giving_up_waiting_is_treated_as_cancelling(self):
        from fix_mate.adapters.review import pick_app
        from fix_mate.adapters.shell import CommandTimeout

        assert await pick_app(runner=FakeRun(CommandTimeout("osascript")), platform="darwin") is None

    @pytest.mark.parametrize("kind", ["diff", "editor"])
    async def test_the_script_for_each_kind_is_fixed_text_with_no_external_input_in_it(self, kind):
        """脚本只来自按 kind 查的固定表:不拼接任何来自请求或设置的内容,所以没有注入面。"""
        from fix_mate.adapters.review import _pick_script

        script = _pick_script(kind)
        assert "choose file" in script and "com.apple.application-bundle" in script
        assert script.count('"') == 6  # 只有我们自己写的几对引号:提示语、类型、默认位置


class TestAppIcon:
    """设置页显示选中应用的图标。路径只来自已保存的设置,不从请求里来;找不到图标就返回 None,前端退化成通用图标。"""

    @staticmethod
    def make_app(tmp_path, *, icon_name="AppIcon", with_icon=True, plist=True):
        import plistlib

        app = tmp_path / "Fake.app"
        (app / "Contents" / "Resources").mkdir(parents=True)
        if plist:
            (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIconFile": icon_name}))
        if with_icon:
            (app / "Contents" / "Resources" / "AppIcon.icns").write_bytes(b"icns")
        return app

    @staticmethod
    def sips_writing(png: bytes):
        """假的 sips:把 PNG 写到 --out 指定的位置。"""
        calls = []

        async def run_(args, **kw):
            calls.append(args)
            Path(args[args.index("--out") + 1]).write_bytes(png)
            return CommandResult(0, "", "")

        run_.calls = calls
        return run_

    async def test_converts_the_apps_icon_to_png_with_a_fixed_argument_list(self, tmp_path):
        from fix_mate.adapters.review import app_icon_png

        app = self.make_app(tmp_path)
        runner = self.sips_writing(b"\x89PNG-data")
        assert await app_icon_png(str(app), runner=runner) == b"\x89PNG-data"
        assert runner.calls[0][:5] == ["sips", "-s", "format", "png", str(app / "Contents/Resources/AppIcon.icns")]

    async def test_the_result_is_cached_so_each_app_is_converted_once(self, tmp_path):
        from fix_mate.adapters.review import app_icon_png

        app = self.make_app(tmp_path)
        runner = self.sips_writing(b"\x89PNG")
        await app_icon_png(str(app), runner=runner)
        await app_icon_png(str(app), runner=runner)
        assert len(runner.calls) == 1

    @pytest.mark.parametrize("path", ["", "Fork", "/etc/passwd", "/no/such/Thing.app"])
    async def test_things_that_are_not_an_existing_app_have_no_icon(self, path):
        from fix_mate.adapters.review import app_icon_png

        runner = FakeRun()
        assert await app_icon_png(path, runner=runner) is None
        assert runner.calls == []  # 没有去运行任何命令

    async def test_an_app_without_an_info_plist_or_icon_has_no_icon(self, tmp_path):
        from fix_mate.adapters.review import app_icon_png

        assert await app_icon_png(str(self.make_app(tmp_path / "a", plist=False)), runner=FakeRun()) is None
        assert await app_icon_png(str(self.make_app(tmp_path / "b", with_icon=False)), runner=FakeRun()) is None

    async def test_an_icon_name_pointing_outside_the_app_is_refused(self, tmp_path):
        """图标文件名来自应用自己的 Info.plist,不能借它读到应用目录之外的文件。"""
        from fix_mate.adapters.review import app_icon_png

        (tmp_path / "secret.icns").write_bytes(b"secret")
        app = self.make_app(tmp_path / "x", icon_name="../../../secret")
        runner = FakeRun()
        assert await app_icon_png(str(app), runner=runner) is None
        assert runner.calls == []

    async def test_a_conversion_failure_means_no_icon_and_is_not_cached(self, tmp_path):
        from fix_mate.adapters.review import _icon_cache, app_icon_png

        app = self.make_app(tmp_path)
        assert await app_icon_png(str(app), runner=FakeRun(CommandResult(1, "", "bad"))) is None
        assert str(app) not in _icon_cache


class TestKnownReviewApps:
    """只用来决定「选完要不要问一句」,不拦截。无法可靠判断一个应用能不能当 diff 工具,所以宁可多问一句。"""

    @staticmethod
    def make_app(tmp_path, name, bundle_id):
        import plistlib

        app = tmp_path / f"{name}.app"
        (app / "Contents").mkdir(parents=True)
        if bundle_id is not None:
            (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bundle_id}))
        return str(app)

    @pytest.mark.parametrize(
        "bundle_id",
        ["com.DanPristupov.Fork", "com.sublimemerge", "com.ScooterSoftware.BeyondCompare", "com.microsoft.VSCode"],
    )
    def test_known_tools_are_recognised_by_bundle_id_whatever_the_app_is_named(self, tmp_path, bundle_id):
        from fix_mate.adapters.review import is_known_review_app

        assert is_known_review_app(self.make_app(tmp_path, "Renamed By The User", bundle_id)) is True

    @pytest.mark.parametrize(
        "name,bundle_id",
        [("Calculator", "com.apple.calculator"), ("Terminal", "com.apple.Terminal"), ("Safari", "com.apple.Safari")],
    )
    def test_unrelated_apps_are_unknown(self, tmp_path, name, bundle_id):
        from fix_mate.adapters.review import is_known_review_app

        assert is_known_review_app(self.make_app(tmp_path, name, bundle_id)) is False

    @pytest.mark.parametrize("name", ["Tower", "GitKraken", "Sourcetree", "Some Merge Tool", "My Git Client"])
    def test_common_git_clients_are_recognised_by_name_when_the_bundle_id_is_not_known(self, tmp_path, name):
        from fix_mate.adapters.review import is_known_review_app

        assert is_known_review_app(self.make_app(tmp_path, name, "com.example.unknown")) is True

    def test_an_app_without_an_info_plist_is_unknown_not_an_error(self, tmp_path):
        from fix_mate.adapters.review import is_known_review_app

        assert is_known_review_app(self.make_app(tmp_path, "Mystery", None)) is False
        assert is_known_review_app(str(tmp_path / "NoSuchApp.app")) is False


def opener_with(*, diff_tool="", editor_app="", workspace=None, runner=None, platform="darwin"):
    workspace = workspace or FakeWorkspace()
    runner = runner or FakeRun()
    return (
        ReviewOpener(
            workspace,
            lambda: AppSettings(diff_tool=diff_tool, editor_app=editor_app),
            runner=runner,
            platform=platform,
            exists=lambda p: False,
        ),
        workspace,
        runner,
    )


class TestOpenInEditor:
    """「在编辑器中打开」:用代码编辑器打开审核目录,看整个项目。和「去审核」共用同一个审核目录,只是换一个应用。

    缺陷自己的 worktree 在待审核时已经删除了(只留分支),所以打开的是审核目录:它是一个完整的 worktree,
    停在这个缺陷的修复提交上。
    """

    async def test_opens_the_review_directory_with_the_editor_not_the_diff_tool(self):
        o, workspace, runner = opener_with(diff_tool="Fork", editor_app="Visual Studio Code")
        await o.open_in_editor("BUG-1")
        assert workspace.checked_out == ["BUG-1"]  # 先让审核目录停在这个缺陷的修复提交上
        assert runner.calls == [["open", "-a", "Visual Studio Code", str(REPO)]]

    async def test_the_two_tools_are_independent_settings_over_the_same_directory(self):
        o, workspace, runner = opener_with(diff_tool="Fork", editor_app="Cursor")
        await o.open("BUG-1")
        await o.open_in_editor("BUG-1")
        assert [c[2] for c in runner.calls] == ["Fork", "Cursor"]
        assert workspace.checked_out == ["BUG-1", "BUG-1"]  # 同一个审核目录,同一个提交,互不影响

    async def test_no_editor_configured_says_where_to_set_it_and_touches_nothing(self):
        o, workspace, runner = opener_with(diff_tool="Fork", editor_app="")
        with pytest.raises(DomainError, match=r"还没有设置代码编辑器.*设置"):
            await o.open_in_editor("BUG-1")
        assert workspace.checked_out == [] and runner.calls == []

    async def test_no_diff_tool_still_says_diff_tool_not_editor(self):
        o, _, _ = opener_with(diff_tool="", editor_app="Cursor")
        with pytest.raises(DomainError, match="还没有设置外部 diff 工具"):
            await o.open("BUG-1")

    async def test_an_unknown_editor_names_the_setting_to_fix(self):
        err = "Unable to find application named 'Codee'"
        o, _, _ = opener_with(editor_app="Codee", runner=FakeRun(CommandResult(1, "", err)))
        with pytest.raises(DomainError, match="找不到应用「Codee」"):
            await o.open_in_editor("BUG-1")

    async def test_other_platforms_are_refused_before_switching_anything(self):
        o, workspace, runner = opener_with(editor_app="Cursor", platform="linux")
        with pytest.raises(DomainError, match="只支持在 macOS"):
            await o.open_in_editor("BUG-1")
        assert workspace.checked_out == [] and runner.calls == []

    async def test_a_missing_fix_branch_is_explained_and_no_editor_is_started(self):
        o, _, runner = opener_with(
            editor_app="Cursor", workspace=FakeWorkspace(GitError("修复分支不存在:fixmate/BUG-1。"))
        )
        with pytest.raises(DomainError, match="修复分支不存在"):
            await o.open_in_editor("BUG-1")
        assert runner.calls == []


class TestKnownEditors:
    """代码编辑器的「已知」判断,和 git 客户端用的是两份不同的列表:VS Code 是好编辑器,却不是 diff 工具。"""

    @staticmethod
    def make_app(tmp_path, name, bundle_id):
        import plistlib

        app = tmp_path / f"{name}.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": bundle_id}))
        return str(app)

    @pytest.mark.parametrize(
        "bundle_id",
        ["com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92", "com.sublimetext.4", "com.apple.dt.Xcode",
         "com.google.android.studio", "com.jetbrains.WebStorm"],
    )  # fmt: skip
    def test_known_editors_are_recognised_by_bundle_id_whatever_the_app_is_named(self, tmp_path, bundle_id):
        from fix_mate.adapters.review import is_known_app

        assert is_known_app(self.make_app(tmp_path, "Renamed", bundle_id), "editor") is True

    @pytest.mark.parametrize("name", ["PyCharm", "IntelliJ IDEA", "Zed", "Nova", "Visual Studio Code - Insiders"])
    def test_common_editors_are_recognised_by_name_when_the_bundle_id_is_not_known(self, tmp_path, name):
        from fix_mate.adapters.review import is_known_app

        assert is_known_app(self.make_app(tmp_path, name, "com.example.unknown"), "editor") is True

    @pytest.mark.parametrize("name,bundle_id", [("Calculator", "com.apple.calculator"), ("Safari", "com.apple.Safari")])
    def test_unrelated_apps_are_unknown_editors(self, tmp_path, name, bundle_id):
        from fix_mate.adapters.review import is_known_app

        assert is_known_app(self.make_app(tmp_path, name, bundle_id), "editor") is False

    def test_the_two_lists_are_separate(self, tmp_path):
        from fix_mate.adapters.review import is_known_app

        fork = self.make_app(tmp_path, "Fork", "com.DanPristupov.Fork")
        vscode = self.make_app(tmp_path, "Visual Studio Code", "com.microsoft.VSCode")
        assert is_known_app(fork, "diff") is True and is_known_app(fork, "editor") is False
        assert is_known_app(vscode, "diff") is True and is_known_app(vscode, "editor") is True  # 它也能看 diff

    def test_an_unknown_kind_is_refused(self, tmp_path):
        from fix_mate.adapters.review import is_known_app

        with pytest.raises(ValueError, match="kind"):
            is_known_app(self.make_app(tmp_path, "Fork", "com.DanPristupov.Fork"), "whatever")


class TestPickAppPrompt:
    async def test_the_picker_prompt_says_which_tool_is_being_chosen(self):
        from fix_mate.adapters.review import pick_app

        diff, editor = FakeRun(CommandResult(0, "/A/B.app/\n", "")), FakeRun(CommandResult(0, "/A/B.app/\n", ""))
        await pick_app("diff", runner=diff, platform="darwin")
        await pick_app("editor", runner=editor, platform="darwin")
        assert "git 客户端" in diff.calls[0][2] and "代码编辑器" in editor.calls[0][2]
        assert diff.calls[0][2] != editor.calls[0][2]

    async def test_the_prompt_is_a_fixed_text_per_kind_nothing_from_outside_is_spliced_in(self):
        from fix_mate.adapters.review import pick_app

        with pytest.raises(ValueError, match="kind"):
            await pick_app('a" & do shell script "evil', runner=FakeRun(), platform="darwin")


APP = Path("/Applications/Visual Studio Code.app")
FORK = Path("/Applications/Fork.app")
TARGETS = [ReviewTarget("client/a.coffee", 26), ReviewTarget("client/b.coffee", 3)]


class TargetsWorkspace(FakeWorkspace):
    def __init__(self, targets, error=None):
        super().__init__()
        self.targets, self.target_error = targets, error

    async def review_targets(self, defect_id):
        if self.target_error:
            raise self.target_error
        return self.targets


def targeted_opener(tool, *, existing, targets=TARGETS, target_error=None, kind="editor"):
    runner = FakeRun()
    workspace = TargetsWorkspace(targets, target_error)
    settings = AppSettings(editor_app=tool) if kind == "editor" else AppSettings(diff_tool=tool)
    o = ReviewOpener(workspace, lambda: settings, runner=runner, platform="darwin", exists=lambda p: p in existing)
    return o, runner


async def test_vs_code_opens_the_folder_and_the_changed_files_at_the_changed_lines():
    cli = APP / "Contents/Resources/app/bin/code"
    o, runner = targeted_opener("/Applications/Visual Studio Code.app", existing={APP, cli})
    await o.open_in_editor("BUG-1")
    assert runner.calls == [
        [str(cli), str(REPO), "-g", f"{REPO}/client/a.coffee:26", "-g", f"{REPO}/client/b.coffee:3"]
    ]


async def test_an_editor_given_by_name_is_found_in_applications():
    cli = APP / "Contents/Resources/app/bin/code"
    o, runner = targeted_opener("Visual Studio Code", existing={APP, cli})
    await o.open_in_editor("BUG-1")
    assert runner.calls[0][0] == str(cli)


async def test_at_most_eight_files_are_opened():
    cli = APP / "Contents/Resources/app/bin/code"
    many = [ReviewTarget(f"f{i}.coffee", i + 1) for i in range(20)]
    o, runner = targeted_opener("/Applications/Visual Studio Code.app", existing={APP, cli}, targets=many)
    await o.open_in_editor("BUG-1")
    assert runner.calls[0].count("-g") == 8


async def test_sublime_gets_plain_file_arguments():
    app = Path("/Applications/Sublime Text.app")
    cli = app / "Contents/SharedSupport/bin/subl"
    o, runner = targeted_opener("/Applications/Sublime Text.app", existing={app, cli})
    await o.open_in_editor("BUG-1")
    assert runner.calls == [[str(cli), str(REPO), f"{REPO}/client/a.coffee:26", f"{REPO}/client/b.coffee:3"]]


async def test_an_editor_without_a_known_cli_just_opens_the_folder():
    app = Path("/Applications/Zed.app")
    o, runner = targeted_opener("/Applications/Zed.app", existing={app})
    await o.open_in_editor("BUG-1")
    assert runner.calls == [["open", "-a", "/Applications/Zed.app", str(REPO)]]


async def test_when_the_changed_files_are_unknown_the_folder_is_still_opened():
    cli = APP / "Contents/Resources/app/bin/code"
    for kw in ({"targets": []}, {"target_error": GitError("坏了")}):
        o, runner = targeted_opener("/Applications/Visual Studio Code.app", existing={APP, cli}, **kw)
        await o.open_in_editor("BUG-1")
        assert runner.calls == [["open", "-a", "/Applications/Visual Studio Code.app", str(REPO)]]


async def test_fork_opens_the_commit_list_not_a_file_history():
    cli = FORK / "Contents/Resources/fork_cli"
    for targets in (TARGETS, []):  # 知不知道改了哪些文件都一样:文件历史很慢,也看不到整次修复改了什么
        o, runner = targeted_opener("/Applications/Fork.app", existing={FORK, cli}, kind="diff", targets=targets)
        await o.open("BUG-1")
        assert runner.calls == [[str(cli), "-C", str(REPO), "log"]]


async def test_other_git_clients_are_opened_the_old_way():
    app = Path("/Applications/Sublime Merge.app")
    o, runner = targeted_opener("/Applications/Sublime Merge.app", existing={app}, kind="diff")
    await o.open("BUG-1")
    assert runner.calls == [["open", "-a", "/Applications/Sublime Merge.app", str(REPO)]]


async def test_a_failing_cli_is_reported():
    cli = APP / "Contents/Resources/app/bin/code"
    o, runner = targeted_opener("/Applications/Visual Studio Code.app", existing={APP, cli})
    runner.result = CommandResult(1, "", "boom")
    with pytest.raises(DomainError, match=r"打开「/Applications/Visual Studio Code\.app」失败"):
        await o.open_in_editor("BUG-1")
