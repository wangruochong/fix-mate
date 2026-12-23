# FixMate 前端

React 19 + TypeScript + Vite + Tailwind 4 + shadcn/ui。设计见 `../docs/design.md`,界面原型见 `../prototype/index.html`(旧,以本目录的前端和设计文档为准)。

## 运行

前端只连真实的 Python 后端,有两种模式(都在仓库根目录用 `./fixmate` 启动,见根目录 `README.md`):

- **演示模式** `./fixmate run -d`(`--demo`):后端用开发模式(`FIXMATE_ENV=dev`),飞书、Jenkins、改代码都是假的,带演示数据;数据放在独立的 `~/.fixmate-demo`,可以随时删掉。
- **真实模式** `./fixmate`:真实的飞书、Jenkins、git 和 Claude。

```bash
npm install
./fixmate run -d        # 在仓库根目录:演示模式;前端源码有改动时启动会自动重新构建
npm run dev        # 只起 vite,/api 转发给后端(VITE_BACKEND_URL,默认 http://127.0.0.1:8787),后端要另外启动
npm test           # 单元测试(纯逻辑)
npm run e2e        # 端到端测试(自动启动 vite 和演示模式的后端,需先 npx playwright install chromium)
npm run build      # 正式构建
```

## 演示模式

处理顺序、置顶和立即处理、自动处理、等待补充、接受流程都由真实的后端引擎执行,AI 改代码用假的修复器(定时器推进)。
演示模式下页面左侧有「演示」标签,左下角有调试面板(首次启动、模拟新缺陷、批量生成 300 条、重置数据、让当前缺陷出错 / 信息不足、
对方已补充 / 回复但不够、等满 3 天、过一天),它们调用后端的 `/api/dev/*`,真实模式没有。

- 演示数据在 `backend/src/fix_mate/seed.py`、`seed_history.py` 和 `dev_data.py`。演示数据里待审核的缺陷带的是编造的提交号,**真实引擎接受不了它们**;要体验接受流程,请用「模拟新缺陷」,等 AI 修好再接受。
- 设置页的「选择」按钮不会弹 macOS 窗口:演示模式固定选 Fork(外部 diff 工具)和 Visual Studio Code(编辑器)。端到端测试可以用 `POST /api/dev/pick-app {path, known}` 指定接下来选中的应用(用来测不认识的应用),重置数据时恢复。
- 原型阶段曾用浏览器里的假接口(MSW),已移除,统一用演示模式。

## 目录

```
src/
  api/       请求封装、操作函数(actions)、数据查询(queries)、SSE 订阅(events)
  types/     缺陷、清单、事件、设置的类型,是前后端的数据约定
  lib/       纯函数(状态文案、分组、搜索、通知判断、清单编辑筛选、补充信息的图片校验和剪贴板取图 notes.ts 等),都有单测
  store/     纯界面状态(当前页、侧栏、弹窗),业务数据不放在这里
  components/ 通用组件;ui/ 是 shadcn 生成的基础组件
  layout/ pages/ drawers/ dialogs/   外壳、页面、右侧栏、弹窗
    drawers/detail/notes-section.tsx   详情里的「补充信息」卡片(输入框、粘贴/选择图片、已有补充列表);image-preview.tsx 是图片放大预览
    dialogs/reprocess-dialog.tsx       待审核时「重新处理」的确认框(其它状态直接做,按钮在 action-bar.tsx)
e2e/         端到端测试(Playwright):smoke、accept-failure 连演示模式后端,onboarding 连未就绪的后端,no-backend 连不上后端
              smoke 里覆盖补充信息(文字、选图、粘贴截图、预览、删除、已接受只读)和重新处理(待审核确认框、已跳过直接做)。
              重新处理要从飞书重读,演示数据里的缺陷不在假飞书里会被拒绝,所以这两条用 /api/dev/feishu-new-defect 造一条新缺陷
```

## 数据约定(`src/types/*`)

- **缺陷 `Defect`**:`GET /api/defects` 返回的列表里,**没处理完的缺陷已按处理顺序排好**(正在处理的最前,其次置顶的按置顶先后,最后其余按到达顺序),已处理的在后面;前端不重新排序。关键字段:`state`(含 `waiting_reply`)、`pinned`(在置顶列表里)、`pause`(`cause`: `preempted` 让位 / `user` 转给你,`reason`: `error` / `needs_info`)、`wait`(等待补充的轮次、提问和对话)、`cost`(累计费用,美元)、`creatorName`、`fix.repro`(复现路径,AI 推断,未实际运行)。
- **清单 `DefectList`**:只有 id、名称、创建时间、缺陷列表。**清单没有状态,也没有置顶字段**(置顶清单是对里面的缺陷各置顶一次)。
- **设置 `AppSettings` / `SetupState`**:新增 `autoProcess`、`autoDailyLimit`(0 不限制,默认)、`autoDailyBudget`(美元,0 不限制,默认 20)、`askCreator`、`systemNotify`;`SetupState` 带 `autoToday`(今天自动处理的个数)和 `costToday`(今天的费用,美元)。
- **统计 `Stats`**:见 `types/stats.ts`;后端从事件日志汇总(设计文档 7.5)。
- **事件 `ServerEvent`**:`toast` 事件可带 `system` 类别(`ready` / `needs_you` / `replied` / `new_defect`),有这个字段的才会发系统通知。

## 接口约定

前端只依赖下面这些接口(实现在 `backend/src/fix_mate/api/routes.py`)。业务规则全部在后端,前端只发请求、渲染结果。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/defects` `/api/defects/:id` | 缺陷列表(没处理完的已按处理顺序排好)、详情 |
| GET | `/api/defects/:id/description-images[/:imageId]` | 缺陷描述截图清单和单图，限本机同源预览请求；图片使用清单发放的短时 ID，不接收飞书 URL |
| GET | `/api/lists` | 清单列表 |
| POST | `/api/lists` | 新建清单 `{name, defectIds}`,返回 `{id}` |
| PATCH / DELETE | `/api/lists/:id` | 编辑、删除清单(删除不影响缺陷和它们的置顶) |
| POST / DELETE | `/api/lists/:id/defects[/:defectId]` | 把缺陷加入、移出清单 |
| POST / DELETE | `/api/lists/:id/pin` | 对清单里没处理完、还没置顶的缺陷批量置顶 / 对里面的缺陷批量取消置顶,返回 `{count}`(实际改了几个) |
| POST / DELETE | `/api/defects/:id/pin` | 置顶(追加到置顶列表末尾)/ 取消置顶 |
| POST | `/api/defects/:id/start` | 自动处理关闭时，手动安排已排队的缺陷，不置顶、不打断当前任务 |
| POST | `/api/defects/:id/process-now` | 立即处理:暂停正在处理的缺陷(让位,稍后自动恢复),把这个放到置顶列表最前面并马上开始 |
| POST | `/api/defects/:id/resume` | 转给你的缺陷(处理出错 / 信息不足)处理好后继续:重新排队,不受额度限制 |
| POST | `/api/defects/:id/continue` | 等待补充时不等了,用现有信息重新判断 |
| POST | `/api/defects/:id/nudge` | 等待补充时催一下:再 @ 一次,不增加轮次,24 小时内限一次 |
| POST | `/api/defects/:id/recheck` `accept` | 复核、接受(`accept` 带 `{prefix}`) |
| POST | `/api/defects/:id/reject` `pass` `reprocess` | 拒绝 `{keepChanges, category, reason?}`、跳过 `{category, reason?}`(**category 必填**,类别见 `types/defect.ts`)、重新处理(除已接受外都可以,保留会话/分支/费用/补充,只丢结论,回到队列) |
| POST | `/api/defects/:id/notes` | 添加补充信息(multipart:`text` + 多个 `images`,至多 5 张、每张 ≤5MB);已接受的拒绝。`DELETE .../notes/:noteId` 删除;`GET .../notes/:noteId/images/:name` 取图 |
| POST | `/api/defects/:id/open-review` `open-editor` | 用外部 git 客户端 / 代码编辑器打开审核目录 |
| GET | `/api/stats` | 统计页数据 `?range=7d\|30d\|90d\|all&version=…`,后端按口径汇总后返回 `Stats`(`types/stats.ts`,口径见设计文档 7.5) |
| GET | `/api/notifications` | 通知列表 |
| POST | `/api/notifications/read` | 全部标为已读 |
| GET | `/api/setup` | 首次设置和设置页需要的全部状态(检查结果、设置、工作仓库、今日个数和费用等) |
| PUT | `/api/settings` | 保存设置(自动保存,每改一项发一次) |
| POST | `/api/setup/check` `workspace/prepare` `pick-app` `pick-project-dir`、GET `/api/setup/app-icon` | 环境检查、准备专属仓库、选择应用、本机项目目录选择、应用图标 |
| POST | `/api/sync` | 立即从飞书同步 |
| GET (SSE) | `/api/events` | 事件流,类型见 `types/events.ts`:`changed`(数据变了,前端重新获取)、`toast`(提示,可带 `system` 类别)、`accept-progress`(接受流程进度) |
| POST | `/api/dev/*` | 开发调试,只在演示模式(开发模式后端)提供:`new-defect`、`bulk`、`reset`、`fail`、`needs-info`、`reply`、`timeout`、`next-day`、`pick-app` |

出错时返回非 2xx 和 `{message}`,前端会弹出这条中文提示。

**已经取消的接口**(旧的清单状态模型):`/api/lists/:id/start` `pause` `prioritize`、`/api/defects/:id/urgent`、`/api/defects/:id/pause`(没有手动暂停)。
