# FixMate

自动拉取分配给你的飞书缺陷,让 AI 通过修改代码来修复,你只负责审核。

```
docs/design.md   设计文档(产品规则、状态流转、技术方向、风险),所有结论以它为准
prototype/       最初的界面原型(单文件 HTML),只作参考
web/             前端:React + TypeScript + Vite + shadcn/ui,见 web/README.md
backend/         后端和 AI 引擎:Python + FastAPI + LangGraph + Claude Code,见 backend/README.md
```

## 启动

命令是 `fixmate`(Python 写的子命令,在 `backend/src/fix_mate/cli.py`)。在源码仓库里用根目录的 `./fixmate`,它会先在前端源码有改动时重新构建前端,再交给 `fixmate`:

```bash
./fixmate                 # = ./fixmate run:前台运行真实模式:真实的飞书、Jenkins、git 和 Claude(会花钱、会真的评论和打包),Ctrl+C 停止
./fixmate run -d          # 演示模式(--demo,也可以写成 ./fixmate -d):假的飞书、Jenkins 和改代码,带演示数据,不碰真实的系统
./fixmate status          # 服务有没有在响应,后台服务装没装
./fixmate logs [-f]       # 看日志(-f 持续跟随,-n 50 指定行数)
./fixmate install         # (实验性,还没充分验证)装成 macOS 后台服务;./fixmate uninstall 卸载
```

- **想在任何目录直接用 `fixmate`**:`cd backend && uv tool install --editable .`(之后改了后端代码不用重装;前端仍靠 `./fixmate` 构建)。
- **同一时间只能有一个**:端口被占用时 `fixmate run` 会提示「已经有程序在监听」,不会重复启动。
- **后台服务(实验性)**:`fixmate install` 让 macOS 的 launchd 在后台替你执行 `fixmate run`,登录后自动启动、崩溃 15 秒后自动重启,不占终端;它和前台运行是同一个程序、同一份数据,但要先停掉前台的再装。电脑休眠时服务也会暂停。node、claude、meegle 换了位置要重新 install(安装时把当时的 PATH 记进了配置)。目前日常还是建议前台运行。
- **日志**在 `~/.fixmate/logs/fixmate.log`,自动轮转(单个 5MB、最多 5 个旧文件)并清理 30 天前的,总共不超过约 30MB。出问题先看它。
- 打开 http://127.0.0.1:8787(第一次会自动安装前端依赖并构建,前端源码有改动时也会自动重新构建)。
- `run -d`(`--demo`)是演示模式,不带就是真实模式。演示模式的页面左侧有「演示」标签和左下角的调试面板,真实模式没有。
- 演示模式的假 AI 做得很慢(每个缺陷约十几秒)以便看清过程;想要更快或更慢,用环境变量,如 `FIXMATE_STUB_SPEED=1 ./fixmate run -d`(数字越大越快,1 是原来的速度)。
- 演示数据只在目录里没有数据时灌入一次,重启和刷新页面都不会重置;要回到初始状态,点调试面板的「重置数据」,或删掉 `~/.fixmate-demo`。
- 演示模式的数据放在独立的 `~/.fixmate-demo`(可以随时删掉),真实数据在 `~/.fixmate`,两者不会混在一起。

## 现状

- 已完成:前端全部界面;后端的清单调度、紧急插队、暂停恢复;AI 引擎的修复流程和接受流程;
  真实的 git worktree 操作;真实的 Claude Code 集成(带安全限制);首次启动引导(环境检查、准备专属工作仓库)、
  设置页(密钥存系统钥匙串)、飞书轮询的接入。
- Jenkins 已接入(缺陷按项目用各自的 OTA job)。
- 飞书已接入(经官方命令行 meegle),**但还没有用真实空间联调过**。
- 还没有:「拒绝并保留修改」、真实的复核。
  详见 `backend/README.md` 末尾和设计文档第 11 节。
