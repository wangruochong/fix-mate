# FixMate

自动拉取分配给你的飞书缺陷,让 AI 通过修改代码来修复,你只负责审核。

```
docs/design.md   设计文档(产品规则、状态流转、技术方向、风险),所有结论以它为准
prototype/       最初的界面原型(单文件 HTML),只作参考
web/             前端:React + TypeScript + Vite + shadcn/ui,见 web/README.md
backend/         后端和 AI 引擎:Python + FastAPI + LangGraph + Claude Code,见 backend/README.md
```

## 启动

一个命令,两种模式:

```bash
./fixmate            # 真实模式:真实的飞书、Jenkins、git 和 Claude(会花钱、会真的评论和打包)
./fixmate -d         # 演示模式(--demo):假的飞书、Jenkins 和改代码,带演示数据,不碰真实的系统
```

- **长期使用建议装成后台服务**:`./fixmate --install` 会装一个用户级的 macOS 后台服务,登录后自动启动、崩溃自动重启,不用一直开着终端;`./fixmate --status` 看运行情况,`./fixmate --uninstall` 卸载。电脑休眠时服务也会暂停,唤醒后自动继续。
- **日志**在 `~/.fixmate/logs/fixmate.log`,自动轮转(单个 5MB、最多 5 个旧文件)并清理 30 天前的,总共不超过约 30MB。出问题先看它。
- 打开 http://127.0.0.1:8787(第一次会自动安装前端依赖并构建,前端源码有改动时也会自动重新构建)。
- 带 `-d`(`--demo`)就是演示模式,不带就是真实模式。演示模式的页面左侧有「演示」标签和左下角的调试面板,真实模式没有。
- 演示模式的假 AI 做得很慢(每个缺陷约十几秒)以便看清过程;想要更快或更慢,用环境变量,如 `FIXMATE_STUB_SPEED=1 ./fixmate -d`(数字越大越快,1 是原来的速度)。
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
