"""运行配置。全部来自环境变量,都有适合本地使用的默认值。"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from fix_mate.domain.settings import AppSettings

PRODUCTION_DATA_DIR = Path.home() / ".fixmate-projects"
DEMO_DATA_DIR = Path.home() / ".fixmate-demo"


@dataclass(frozen=True)
class Settings:
    #: 数据目录:业务数据库、检查点库、工作目录都放在这里
    data_dir: Path = PRODUCTION_DATA_DIR
    #: 正式 CLI 不自动接管旧单仓库数据;旧入口只保留给演示和测试夹具
    multi_project_only: bool = False
    #: dev 模式下提供 /api/dev/* 调试接口,并使用假的飞书、Jenkins 和改代码
    dev: bool = False
    #: 启动时数据库为空是否灌入演示数据
    seed: bool = False
    #: 监听地址。只监听本机,不要改成 0.0.0.0
    host: str = "127.0.0.1"
    port: int = 8787
    #: 执行器:graph 是真正的 LangGraph 引擎;stub 是定时器模拟(不碰 git,只用于早期演示和测试)
    engine: str = "graph"
    #: 前端构建产物所在目录。存在时由后端直接提供页面,一个进程就能用
    web_dir: Path | None = None
    #: 用户的项目根目录(初始默认值)。dev 模式下不设置就用自动创建的沙盒项目
    project_dir: Path | None = None
    #: 改代码用谁:fake 是假的(不花钱),claude 是真正的 Claude Code。不设置时开发模式用 fake,否则用 claude
    fixer: str | None = None
    #: 开发模式下没有配置仓库时,是否自动创建沙盒仓库。设为 0 可以体验「首次设置」的流程
    sandbox: bool = True
    #: 从飞书拉取新缺陷的间隔(秒)。不设置时开发模式 3 秒,否则 60 秒
    poll_seconds: int | None = None
    #: 真正的 Claude Code 的参数:模型(为空用默认;判断和改代码共用的初始值,界面里可以分开改)、
    #: 判断和改代码各自的费用上限(美元)、整体超时(秒)
    claude_model: str | None = None
    claude_assess_budget: float = 0.5
    claude_fix_budget: float = 3.0
    claude_timeout: float = 1200
    #: 真实模式下只把 Jenkins 换成假的(不触发真实打包,版本号是一眼能看出的假号 999xxx),飞书、git、Claude 仍是真实的。
    #: 用于不想真的打 OTA 时联调接受流程。开发模式本来就用假的 Jenkins,不受这个开关影响
    fake_jenkins: bool = False
    #: 模拟执行器和假改代码的速度倍数,测试里调大让它瞬间完成
    stub_speed: float = 1.0

    def initial_app_settings(self) -> AppSettings:
        """界面里还没保存过设置时的默认值:来自环境变量,没有就用内置的默认。"""
        return AppSettings(
            project_dir=str(self.project_dir) if self.project_dir else "",
            auto_process=not self.multi_project_only,  # 正式版首次配置完先核对导入结果,不立刻跑 AI
            fixer=self.fixer if self.fixer in ("claude", "fake") else ("fake" if self.dev else "claude"),  # type: ignore[arg-type]
            claude_assess_model=self.claude_model or "",  # 环境变量里的模型是判断和改代码共用的初始值
            claude_fix_model=self.claude_model or "",
            claude_assess_budget=self.claude_assess_budget,
            claude_fix_budget=self.claude_fix_budget,
            claude_timeout=int(self.claude_timeout),
            poll_seconds=self.poll_seconds or (3 if self.dev else 60),
        )

    @property
    def web_root(self) -> Path | None:
        """前端构建产物目录:显式指定的;打包成独立程序时是包里的 web_dist;否则取仓库里的 web/dist(存在才算)。"""
        if self.web_dir:
            candidate = self.web_dir
        elif getattr(sys, "frozen", False):
            candidate = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "web_dist"
        else:
            candidate = Path(__file__).resolve().parents[3] / "web" / "dist"
        return candidate if (candidate / "index.html").is_file() else None

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        dev = env.get("FIXMATE_ENV", "prod") == "dev"
        default_dir = DEMO_DATA_DIR if dev else cls.data_dir
        return cls(
            data_dir=Path(env.get("FIXMATE_DATA_DIR", str(default_dir))).expanduser(),
            dev=dev,
            multi_project_only=not dev,
            seed=env.get("FIXMATE_SEED", "1" if dev else "0") == "1",
            host=env.get("FIXMATE_HOST", cls.host),
            port=int(env.get("FIXMATE_PORT", cls.port)),
            engine=env.get("FIXMATE_ENGINE", cls.engine),
            web_dir=Path(env["FIXMATE_WEB_DIR"]) if "FIXMATE_WEB_DIR" in env else None,
            project_dir=Path(env["FIXMATE_PROJECT"]) if "FIXMATE_PROJECT" in env else None,
            fixer=env.get("FIXMATE_FIXER") or None,
            sandbox=env.get("FIXMATE_SANDBOX", "1") == "1",
            poll_seconds=int(env["FIXMATE_POLL_SECONDS"]) if "FIXMATE_POLL_SECONDS" in env else None,
            claude_model=env.get("FIXMATE_CLAUDE_MODEL") or None,
            claude_assess_budget=float(env.get("FIXMATE_CLAUDE_ASSESS_BUDGET", cls.claude_assess_budget)),
            claude_fix_budget=float(env.get("FIXMATE_CLAUDE_FIX_BUDGET", cls.claude_fix_budget)),
            claude_timeout=float(env.get("FIXMATE_CLAUDE_TIMEOUT", cls.claude_timeout)),
            fake_jenkins=env.get("FIXMATE_FAKE_JENKINS", "0") == "1",
            stub_speed=float(env.get("FIXMATE_STUB_SPEED", cls.stub_speed)),
        )
