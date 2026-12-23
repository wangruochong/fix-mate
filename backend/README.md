# FixMate 后端

Python 3.12 + FastAPI + LangGraph + Claude Code。设计见 `../docs/design.md`,前端见 `../web/README.md`。

## 运行

需要 [uv](https://docs.astral.sh/uv/)(它会自己准备 Python 3.12)。

```bash
cd backend
uv sync                      # 安装依赖
uv run pytest                # 测试(不调用 AI,不花钱)
uv run ruff check .          # 代码检查
```

**第一次打开**:后端启动后,浏览器里会出现首次启动页,逐项检查 Git 身份、Claude Code 是否已登录。
「项目」一栏只需要填两项:**项目根目录**(你日常开发的那份,FixMate 只读取它)和**主分支**,点「保存并准备」。
FixMate 会在 `~/.fixmate-projects/projects/<项目 ID>/<目标标识>/` 下自己准备一份专属工作仓库(各项目独立的 `repo/`、`assess/`、`review/`、`worktrees/`,位置界面里只读显示):
不存在就从你的项目 `git clone` 一份并把 origin 改回真实远端,已存在就 fetch 并整理成「在主分支、最新、干净」。准备在后台进行,状态是未初始化 / 准备中 / 已就绪 / 失败(可重新准备)。
都通过之后点「开始使用」。以后可以在设置页改这些(项目、Claude 参数、Jenkins、通知),保存后立即生效,不需要重启。
Jenkins 的 Token 保存在系统钥匙串里,不进业务库,也不会出现在任何接口返回里。

**开发模式**(假的飞书和 Jenkins,AI 改代码默认也是假的;自动创建一个沙盒 git 仓库,不碰任何真实项目,所以不需要首次设置):

```bash
uv run fixmate run -d          # http://127.0.0.1:8787
# 另开一个终端启动前端,连这个后端:
cd ../web && npm run dev
```

先在 `web/` 里 `npm run build` 的话,后端会直接提供页面,**一个进程就够了**:打开 http://127.0.0.1:8787。

**用真正的 Claude Code 在真实项目上试用**(会花钱,每个缺陷有费用上限):不加 `FIXMATE_ENV=dev` 直接启动,按首次启动页的引导完成设置即可。

```bash
uv run fixmate run
```

> 专属工作仓库**不是**你日常开发的目录,你的项目目录不会被改动。接受方案时会在专属仓库里切 main、cherry-pick 并 **push 到真实的 origin**。
> 飞书通过官方命令行 `meegle` 接入:需要先装 Node.js,再在终端运行一次 `npx @lark-project/meegle@latest install`、`meegle auth login --host project.feishu.cn`。
> 没装或没登录时,点「接受」会在 push 之前失败并说明原因,不会 push。
> 所以现在可以安全地让 AI 修复真实项目的缺陷、看 diff、审核,只是还不能接受。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `FIXMATE_ENV` | `prod` | `dev` 时提供 `/api/dev/*` 调试接口、使用假的飞书和 Jenkins、可自动创建沙盒仓库 |
| `FIXMATE_DATA_DIR` | 正式 `~/.fixmate-projects`，`-d` 为 `~/.fixmate-demo` | 数据目录:业务库 `fixmate.db`、检查点库 `checkpoints.db`、工作目录 `worktrees/` |
| `FIXMATE_ENGINE` | `graph` | `graph` 是真正的引擎;`stub` 是定时器模拟(只用于早期演示和测试) |
| `FIXMATE_FIXER` | dev 下 `fake`,否则 `claude` | `fake` 假的改代码(不花钱);`claude` 真正的 Claude Code |
| `FIXMATE_PROJECT` | 无 | 仅单仓库演示/测试使用的初始目录；正式版在设置中按项目配置。dev 模式不设置就用自动创建的沙盒项目(`sandbox/project`,带一个裸 origin) |
| `FIXMATE_SANDBOX` | `1` | 设为 `0` 时开发模式也不用沙盒,可以体验首次设置的流程 |
| `FIXMATE_POLL_SECONDS` | dev 下 3,否则 60 | 从飞书拉取新缺陷的间隔(秒) |
| `FIXMATE_SEED` | dev 下为 1 | 数据库为空时是否灌入演示数据 |
| `FIXMATE_HOST` / `FIXMATE_PORT` | `127.0.0.1` / `8787` | 监听地址。**只监听本机,不要改成 0.0.0.0** |
| `FIXMATE_WEB_DIR` | `../web/dist` | 前端构建产物目录 |
| `FIXMATE_CLAUDE_MODEL` | 默认模型 | 例如 `haiku`(便宜,适合试用) |
| `FIXMATE_CLAUDE_ASSESS_BUDGET` / `_FIX_BUDGET` | `0.5` / `3.0` | 判断、改代码各自的费用上限(美元) |
| `FIXMATE_CLAUDE_TIMEOUT` | `1200` | 单次改代码的整体超时(秒) |
| `FIXMATE_FAKE_JENKINS` | `0` | 设为 `1`:真实模式下只把 Jenkins 换成假的,接受时不打真包,版本号是 `999001` 这样的假号;飞书、git、Claude 仍是真实的 |
| `FIXMATE_STUB_SPEED` | `1` | 假执行器的速度倍数,测试里调大 |

> 仓库、改代码方式、Claude 参数、同步间隔、Jenkins、通知偏好这些**使用中的设置**现在在界面里改,存在业务库里
> (密钥存系统钥匙串),保存后立即生效。上面带这些名字的环境变量只提供**初始默认值**。

## 代码地图

```
src/fix_mate/
  domain/     纯业务规则,没有任何 IO。models.py 是和前端 web/src/types 一一对应的数据结构;
              schedule.py 回答「现在该暂停谁、该开始谁」
  engine/     ★ AI 引擎(LangGraph)。逐行 review 建议按下面的顺序读
  adapters/   外部系统的具体实现:git、Claude Code、飞书(meegle)、Jenkins、开发用的假实现和沙盒仓库
  runtime.py  装配引擎,并能在设置改变后重新装配;首次设置没完成时没有引擎
  services/   调度器和用户操作的入口(锁、消息队列在这里);setup.py 是环境检查和设置的保存;workspace.py 准备专属工作仓库;poller.py 是飞书轮询
  store/      SQLite 仓储,所有 SQL 都在这里
  api/        FastAPI 路由、事件流、本地访问保护
```

### 阅读 AI 引擎的顺序(`engine/`)

1. `external.py`:引擎依赖的外部系统有哪些(改代码、git、飞书、Jenkins),都只是接口。
2. `fix_graph.py`:**修复图**。文件开头有流程图,四个节点各做一件事;「暂停和恢复」「节点必须能安全重跑」的规则都写在开头。
3. `runner.py`:怎么启动、暂停、恢复一个图,怎么把进度汇报给调度器。
4. `accept_graph.py`:**接受图**。7 步固定流程;开头写了为什么进度存业务库、哪些步骤不能重做。
5. `accepter.py`:驱动接受图,失败时说清楚卡在哪一步。
6. `ports.py`:调度器和执行器之间的边界;`stub.py` 是早期的定时器模拟,可以不看。

需要重点把关的几处:`fix_graph.py` 的暂停规则、`accept_graph.py` 的 `REPEAT_SAFE`(哪些步骤不能重做)、
`adapters/git.py`(所有 git 操作)、`adapters/claude_guard.py`(限制 AI 能碰什么,因为缺陷内容不可信)。

## 测试

- `uv run pytest`:约 200 条,不调用真实 AI。包含用**真实 git 仓库**的测试(临时目录里建 origin、项目克隆和同事的克隆)。
- `tests/test_contract.py`:自动比对 Python 模型和前端 TypeScript 类型,任何一边改了字段就会失败。
- 真实的 Claude Code 集成测试默认跳过:
  `FIXMATE_RUN_CLAUDE_TESTS=1 FIXMATE_CLAUDE_MODEL=haiku uv run pytest tests/test_claude_integration.py -s`
  (花费很小,每个测试有费用上限)。
- 前后端联调:`cd ../web && npm run e2e`,浏览器测试连演示模式的后端(开发模式,临时数据目录)。

## 还没做的

- 飞书还没有用真实空间联调过:`meegle` 的输出结构和字段名是按官方资料推断的,见设计文档第 14 节末尾。
- 「拒绝并保留修改」:把改动放进你日常的工作区(目前保留分支,没有写进工作区)。
- 复核的真实做法(目前是占位实现,不改动方案)、失败状态的完整设计(目前接受失败保持待审核并显示卡在哪一步)。
