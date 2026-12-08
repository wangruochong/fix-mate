# FixMate 前端

React 19 + TypeScript + Vite + Tailwind 4 + shadcn/ui。设计见 `../docs/design.md`,界面原型见 `../prototype/index.html`(旧,以本目录的前端和设计文档为准)。

## 运行

```bash
npm install
npm run dev        # 开发,默认使用假接口,打开终端里打印的地址(通常是 http://localhost:5173)
npm test           # 单元测试(模拟引擎、纯逻辑)
npm run e2e        # 端到端测试(会自动启动开发服务,需先 npx playwright install chromium)
npx playwright test --project=mock   # 只跑假接口那一组(后端模型还没跟上时用这个)
npm run build      # 正式构建,产物里不含假数据
```

## 假接口

开发时默认由 **MSW** 在浏览器里拦截 `/api/...`,背后是 `src/mock/engine.ts` 里的模拟引擎:
处理顺序(置顶列表 + 到达顺序)、置顶和立即处理(让位与自动恢复)、自动处理(总开关、每日额度、费用)、
信息不足时等待补充(多轮、超时)、接受流程都在里面,AI 处理用定时器推进。页面左下角有调试面板
(首次启动、模拟新缺陷、批量生成 300 条、重置数据、让当前缺陷出错 / 信息不足、对方已补充 / 回复但不够、等满 3 天、过一天),正式构建不会出现。

- 关闭假接口,连真实后端:`VITE_USE_MOCK=false npm run dev`,后端地址用 `VITE_API_BASE` 指定(默认同源)。
- 种子数据在 `src/mock/seed.ts`,批量数据在 `src/mock/bulk.ts`(faker)。
- **这个前端是按「新模型」做的,后端还没实现**:连真实后端时,置顶、立即处理、自动处理、等待补充这些接口都还没有,`backend/tests/test_contract.py` 的类型契约测试也会失败,直到后端按下面的约定实现。

## 目录

```
src/
  api/       请求封装、操作函数(actions)、数据查询(queries)、SSE 订阅(events)
  types/     缺陷、清单、事件、设置的类型,是前后端的数据约定
  mock/      假接口:handlers、引擎 engine、种子数据 seed
  lib/       纯函数(状态文案、分组、搜索、通知判断、清单编辑筛选等),都有单测
  store/     纯界面状态(当前页、侧栏、弹窗),业务数据不放在这里
  components/ 通用组件;ui/ 是 shadcn 生成的基础组件
  layout/ pages/ drawers/ dialogs/   外壳、页面、右侧栏、弹窗
```

## 数据约定(`src/types/*`)

- **缺陷 `Defect`**:`GET /api/defects` 返回的列表里,**没处理完的缺陷已按处理顺序排好**(正在处理的最前,其次置顶的按置顶先后,最后其余按到达顺序),已处理的在后面;前端不重新排序。关键字段:`state`(含 `waiting_reply`)、`pinned`(在置顶列表里)、`pause`(`cause`: `preempted` 让位 / `user` 转给你,`reason`: `error` / `needs_info`)、`wait`(等待补充的轮次、提问和对话)、`cost`(累计费用,美元)、`creatorName`、`fix.repro`(复现路径,AI 推断,未实际运行)。
- **清单 `DefectList`**:只有 id、名称、创建时间、缺陷列表。**清单没有状态,也没有置顶字段**(置顶清单是对里面的缺陷各置顶一次)。
- **设置 `AppSettings` / `SetupState`**:新增 `autoProcess`、`autoDailyLimit`(0 不限制,默认)、`autoDailyBudget`(美元,0 不限制,默认 20)、`askCreator`、`systemNotify`;`SetupState` 带 `autoToday`(今天自动处理的个数)和 `costToday`(今天的费用,美元)。
- **统计 `Stats`**:见 `types/stats.ts`;后端需要事件日志才能汇总(设计文档 7.5)。
- **事件 `ServerEvent`**:`toast` 事件可带 `system` 类别(`ready` / `needs_you` / `replied` / `new_defect`),有这个字段的才会发系统通知。

## 接口约定

前端只依赖下面这些接口(`src/mock/handlers.ts` 是参考实现)。业务规则全部在后端,前端只发请求、渲染结果。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/defects` `/api/defects/:id` | 缺陷列表(没处理完的已按处理顺序排好)、详情 |
| GET | `/api/lists` | 清单列表 |
| POST | `/api/lists` | 新建清单 `{name, defectIds}`,返回 `{id}` |
| PATCH / DELETE | `/api/lists/:id` | 编辑、删除清单(删除不影响缺陷和它们的置顶) |
| POST / DELETE | `/api/lists/:id/defects[/:defectId]` | 把缺陷加入、移出清单 |
| POST / DELETE | `/api/lists/:id/pin` | 对清单里没处理完、还没置顶的缺陷批量置顶 / 对里面的缺陷批量取消置顶,返回 `{count}`(实际改了几个) |
| POST / DELETE | `/api/defects/:id/pin` | 置顶(追加到置顶列表末尾)/ 取消置顶 |
| POST | `/api/defects/:id/process-now` | 立即处理:暂停正在处理的缺陷(让位,稍后自动恢复),把这个放到置顶列表最前面并马上开始 |
| POST | `/api/defects/:id/resume` | 转给你的缺陷(处理出错 / 信息不足)处理好后继续:重新排队,不受额度限制 |
| POST | `/api/defects/:id/continue` | 等待补充时不等了,用现有信息重新判断 |
| POST | `/api/defects/:id/nudge` | 等待补充时催一下:再 @ 一次,不增加轮次,24 小时内限一次 |
| POST | `/api/defects/:id/recheck` `accept` | 复核、接受(`accept` 带 `{prefix}`) |
| POST | `/api/defects/:id/reject` `pass` `reprocess` | 拒绝 `{keepChanges, category, reason?}`、跳过 `{category, reason?}`(**category 必填**,类别见 `types/defect.ts`)、重新处理 |
| POST | `/api/defects/:id/open-review` `open-editor` | 用外部 git 客户端 / 代码编辑器打开审核目录 |
| GET | `/api/stats` | 统计页数据 `?range=7d\|30d\|90d\|all&version=…`,后端按口径汇总后返回 `Stats`(`types/stats.ts`,口径见设计文档 7.5) |
| GET | `/api/notifications` | 通知列表 |
| POST | `/api/notifications/read` | 全部标为已读 |
| GET | `/api/setup` | 首次设置和设置页需要的全部状态(检查结果、设置、工作仓库、今日个数和费用等) |
| PUT | `/api/settings` | 保存设置(自动保存,每改一项发一次) |
| POST | `/api/setup/check` `workspace/prepare` `pick-app`、GET `/api/setup/app-icon` | 环境检查、准备专属仓库、选择应用、应用图标 |
| POST | `/api/sync` | 立即从飞书同步 |
| GET (SSE) | `/api/events` | 事件流,类型见 `types/events.ts`:`changed`(数据变了,前端重新获取)、`toast`(提示,可带 `system` 类别)、`accept-progress`(接受流程进度,第 5 步带 `otaState`:`building` / `waiting` / `merged`,见设计文档第 6 节的 OTA 排队规则) |
| POST | `/api/dev/*` | 开发调试,只在假接口和开发模式后端提供:`new-defect`、`bulk`、`reset`、`fail`、`needs-info`、`reply`、`timeout`、`next-day` |

出错时返回非 2xx 和 `{message}`,前端会弹出这条中文提示。

**已经取消的接口**(旧的清单状态模型):`/api/lists/:id/start` `pause` `prioritize`、`/api/defects/:id/urgent`、`/api/defects/:id/pause`(没有手动暂停)。
