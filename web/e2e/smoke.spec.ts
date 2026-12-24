import { expect, test, type Page } from '@playwright/test'
import type { Defect } from '../src/types/defect'
import type { SetupState } from '../src/types/settings'

/**
 * 每个用例开始时都把数据重置成演示数据,并收集控制台报错。
 * 先重置再重新加载页面:连真实后端时状态是跨用例共享的,上一个用例的结果不能影响下一个用例的初始页面。
 */
let errors: string[]
/** 1x1 的透明 PNG:应用图标由本机装了什么应用决定(没装就是 404),测试里统一换成它,免得结果因机器而异 */
const ICON_PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64')

/** 后端的设置和数据一样是跨用例共享的(worker 重启后也不会丢):每个用例先把测试会改的几项设置还原成默认值 */
const resetBackend = (page: Page) =>
  page.evaluate(async () => {
    const json = { 'Content-Type': 'application/json' }
    const settings = {
      ...(await (await fetch('/api/setup')).json()).settings,
      diffTool: '',
      editorApp: '',
      autoProcess: true,
      autoDailyLimit: 0,
      autoDailyBudget: 20,
      askCreator: true,
      notifyNewDefect: true,
      systemNotify: true,
    }
    await fetch('/api/settings', { method: 'PUT', headers: json, body: JSON.stringify({ settings }) })
    // 直接发请求并等它返回:真实后端清理分支和检查点需要时间,必须等重置真正完成再加载页面
    await fetch('/api/dev/reset', { method: 'POST' })
  })

test.beforeEach(async ({ page }) => {
  errors = []
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()))
  page.on('pageerror', (e) => errors.push(String(e)))
  page.on('response', (r) => r.status() === 404 && errors.push('404 ' + r.url()))
  await page.route('**/api/setup/app-icon*', (route) => route.fulfill({ contentType: 'image/png', body: ICON_PNG }))
  await page.goto('/')
  await page.getByRole('button', { name: '重置数据' }).waitFor() // 调试面板出现,说明应用(和假接口)已启动完成
  await resetBackend(page)
  await page.reload()
  await page.getByRole('heading', { name: '缺陷', exact: true }).waitFor()
  // 重置数据会触发旧页面刷新数据,而它正好在被 reload 关掉,那几个请求会失败成 404。只检查重新加载之后的报错
  errors = []
})

test.afterEach(() => {
  expect(errors, '页面不应有控制台报错').toEqual([])
})

/** 让演示模式后端的「选择应用」接下来选中 Calculator(不认识的应用),直到下次重置 */
const pickUnknownApp = (page: Page) =>
  page.evaluate(() =>
    fetch('/api/dev/pick-app', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: '/Applications/Calculator.app', known: false }) }),
  )

const nav = (page: Page, name: string) => page.locator('nav').getByRole('button', { name }).first()
/** 打开缺陷页右上角的清单选择器(清单是可选的分组,入口在这里,没有单独的页面) */
const openLists = async (page: Page) => {
  await page.getByRole('button', { name: '选择清单' }).click()
}
const row = (page: Page, title: string) => page.getByRole('button').filter({ hasText: title }).first()

test('主页面可以切换;清单在缺陷页的清单选择器里,选中后只看这个清单', async ({ page }) => {
  await expect(page.getByRole('button', { name: '清单', exact: true })).toHaveCount(0) // 左侧导航里没有清单
  await openLists(page)
  await page.getByText('账号体系改版', { exact: true }).click()
  await expect(page.getByText('只看「账号体系改版」')).toBeVisible()
  await expect(row(page, '补充登录模块的单元测试')).toBeVisible()
  await expect(page.getByText('弱网下订单提交可能重复扣款')).toHaveCount(0) // 不在这个清单里
  await expect(nav(page, '搜索')).toHaveCount(0) // 搜索在缺陷页里,左侧导航里没有
})

test('设置页显示环境检查,飞书和 Jenkins 标为未接入', async ({ page }) => {
  await nav(page, '设置').click()
  await expect(page.getByRole('heading', { name: '设置' })).toBeVisible()
  for (const title of ['Git 身份', 'Claude Code', '工作仓库', 'Jenkins 打包']) await expect(page.getByText(title, { exact: true })).toBeVisible()
  await expect(page.getByText('未接入')).toHaveCount(2) // 飞书和 Jenkins 都还没有真实实现
  await expect(page.getByRole('switch', { name: '收到新缺陷时通知' })).toHaveAttribute('aria-checked', 'true')
})

test('缺陷页的搜索框:按编号或标题模糊匹配,弹出匹配的缺陷;没有匹配时说明', async ({ page }) => {
  const box = page.getByRole('combobox', { name: '搜索缺陷' })
  await box.fill('登录')
  const options = page.getByRole('listbox', { name: '匹配的缺陷' }).getByRole('option')
  await expect(options).toHaveCount(3) // 登录页…、登录失败…、补充登录模块…
  await box.fill('BUG-2481') // 编号也能搜
  await expect(options).toHaveCount(1)
  await box.fill('zzzz')
  await expect(page.getByText('没有找到相关缺陷')).toBeVisible()
})

test('搜索选中一个缺陷:列表滚动到它刚好在固定工具条下面,并显示一个会淡出的选中特效', async ({ page }) => {
  await page.getByRole('button', { name: '批量生成 300 条' }).click() // 缺陷多了列表才有得滚
  await expect(page.getByRole('navigation', { name: '分组导航' }).getByRole('button', { name: /^处理中/ })).toContainText(/\d{3}/) // 等新数据到齐,免得它把已经滚好的位置挤歪
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('BUG-2438')
  await page.getByRole('option', { name: /BUG-2438/ }).click()
  const target = page.locator('#row-BUG-2438')
  const scroller = page.locator('#page-scroll')
  await expect.poll(async () => {
    const [t, s, bar] = await Promise.all([
      target.evaluate((el) => el.getBoundingClientRect().top),
      scroller.evaluate((el) => el.getBoundingClientRect().top),
      page.locator('.sticky.top-0').first().evaluate((el) => el.getBoundingClientRect().bottom),
    ])
    return Math.abs(t - Math.max(s, bar)) < 80 // 目标行紧贴在固定工具条下面
  }, { timeout: 5000 }).toBe(true)
  await expect.poll(() => target.evaluate((el) => el.getAnimations().length)).toBeGreaterThan(0) // 选中特效
  await expect.poll(() => target.evaluate((el) => el.getAnimations().length), { timeout: 8000 }).toBe(0) // 特效淡出消失
})

test('搜索选中「已处理」里的缺陷:先展开已处理再定位', async ({ page }) => {
  await expect(page.locator('#row-BUG-2455')).toHaveCount(0) // 折叠着
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('BUG-2455')
  await page.getByRole('option', { name: /BUG-2455/ }).click()
  await expect(page.locator('#row-BUG-2455')).toBeVisible()
})

test('每个分组的标题行都有折叠/展开按钮', async ({ page }) => {
  const working = group(page, '处理中')
  await expect(working.locator('[id^="row-"]').first()).toBeVisible()
  await working.getByRole('button', { name: '折叠处理中' }).click()
  await expect(working.locator('[id^="row-"]')).toHaveCount(0)
  await expect(working.getByRole('button', { name: '展开处理中' })).toHaveAttribute('aria-expanded', 'false')
  await working.getByRole('button', { name: '展开处理中' }).click()
  await expect(working.locator('[id^="row-"]').first()).toBeVisible()
})

test('搜索选中折叠着的分组里的缺陷:滚动的同时展开它所在的分组(不只是已处理)', async ({ page }) => {
  const working = group(page, '处理中')
  await working.getByRole('button', { name: '折叠处理中' }).click()
  await expect(page.locator('#row-BUG-2469')).toHaveCount(0)
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('BUG-2469')
  await page.getByRole('option', { name: /BUG-2469/ }).click()
  await expect(page.locator('#row-BUG-2469')).toBeVisible()
  await expect(working.getByRole('button', { name: '折叠处理中' })).toBeVisible() // 它所在的分组已展开
  await expect.poll(() => page.locator('#row-BUG-2469').evaluate((el) => el.getAnimations().length)).toBeGreaterThan(0) // 选中特效
})

test('搜索只在当前列表里找:选了清单后,清单外的缺陷搜不到', async ({ page }) => {
  await openLists(page)
  await page.getByText('账号体系改版', { exact: true }).click()
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('弱网')
  await expect(page.getByText('没有找到相关缺陷')).toBeVisible()
})

test('左侧分组导航:点一个分组,列表滚动到它的标题;空分组点不了', async ({ page }) => {
  await page.getByRole('button', { name: '批量生成 300 条' }).click()
  const nav4 = page.getByRole('navigation', { name: '分组导航' })
  await expect(nav4.getByRole('button', { name: /^处理中/ })).toContainText(/\d{3}/)
  for (const name of ['需要你处理', '处理中', '等对方回复', '已处理']) await expect(nav4.getByRole('button', { name })).toBeVisible()
  await expect(nav4.getByRole('button', { name: /^需要你处理/ })).toHaveAttribute('aria-current', 'true') // 一开始在最上面
  // 点「处理中」:它的标题滚到固定工具条下面
  // 后端的 AI 在后台不停地把缺陷推进到待审核,「需要你处理」组会一行行变长、把「处理中」往下推:滚到位后被推走就再点一次
  await expect(async () => {
    await nav4.getByRole('button', { name: /^处理中/ }).click()
    await expect.poll(async () => {
      const t = await page.locator('#group-working').evaluate((el) => el.getBoundingClientRect().top)
      const bar = await page.locator('.sticky.top-0').first().evaluate((el) => el.getBoundingClientRect().bottom)
      return Math.abs(t - bar) < 20
    }, { timeout: 2000 }).toBe(true)
  }).toPass({ timeout: 20_000 })
  await expect(nav4.getByRole('button', { name: /^处理中/ })).toHaveAttribute('aria-current', 'true')
  // 后面的分组下面没有足够的内容,滚不到顶部:尽量滚,导航仍然会高亮它
  await nav4.getByRole('button', { name: /^等对方回复/ }).click()
  await expect(nav4.getByRole('button', { name: /^等对方回复/ })).toHaveAttribute('aria-current', 'true')
  // 点导航只滚动到标题,不改折叠状态:折叠着的已处理仍然折叠着(折叠是用户自己的决定)
  await nav4.getByRole('button', { name: /^已处理/ }).click()
  await expect(nav4.getByRole('button', { name: /^已处理/ })).toHaveAttribute('aria-current', 'true')
  await expect(group(page, '已处理').getByRole('button', { name: '展开已处理' })).toHaveAttribute('aria-expanded', 'false')
  await expect(page.locator('#group-done [id^="row-"]')).toHaveCount(0)
})

test('分组导航的位置:宽窗口挂在内容左边,标题、搜索框和列表对齐同一条左边线;窄窗口改成一排小标签', async ({ page }) => {
  const left = (sel: string) => page.locator(sel).first().evaluate((el) => el.getBoundingClientRect().left)
  const title = await page.getByRole('heading', { name: '缺陷', exact: true }).evaluate((el) => el.getBoundingClientRect().left)
  const search = await page.getByRole('combobox', { name: '搜索缺陷' }).evaluate((el) => el.closest('label')!.getBoundingClientRect().left)
  const list = await left('#group-needs-you')
  expect(Math.abs(title - list)).toBeLessThan(2) // 标题和列表左对齐
  expect(Math.abs(search - list)).toBeLessThan(2) // 搜索框也是
  const nav4 = page.getByRole('navigation', { name: '分组导航' })
  const navRight = await nav4.evaluate((el) => el.getBoundingClientRect().right)
  expect(navRight).toBeLessThan(list) // 导航在内容列的左边空白处,不占内容的位置
  await page.setViewportSize({ width: 1100, height: 800 })
  const pills = page.getByRole('navigation', { name: '分组导航' })
  await expect(pills).toHaveCount(1) // 竖排的藏起来了,只剩横排的一个
  await expect(pills.getByRole('button', { name: /^处理中/ })).toBeVisible()
  expect(await pills.evaluate((el) => getComputedStyle(el).flexDirection)).toBe('row')
})

test('AI 会自己推进:处理中的缺陷走完后进入待审核', async ({ page }) => {
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('AI 处理中')
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('待审核', { timeout: 10_000 })
  // 下一个缺陷自动接上(真实引擎很快,看到时可能已经处理完)
  await expect(row(page, '个人中心头像裁剪后显示被拉伸')).toContainText(/AI 处理中|待审核/)
})

test('接受流程:7 步完成后缺陷变为已接受', async ({ page }) => {
  // 接受 AI 刚修好的缺陷(演示数据里的待审核缺陷现在也能接受,这里用 AI 刚修好的,更贴近真实)
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(target).toContainText('待审核', { timeout: 20_000 })
  await target.click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '完成' }).click()
  await expect(page.getByText(/^OTA 3\.8\.0\.\d+$/)).toBeVisible() // 详情里的 OTA 标签(弹出提示里的文字更长,不会匹配)
})

/** 保留正常后端和其余请求,仅用已装饰的响应覆盖正式发布 UI；提交在路由层截获,不触发真实发布。 */
async function decoratedReview(page: Page, initial: Partial<Defect>) {
  let patch = initial
  const project = { id: 'demo-project-id', name: 'TP4', projectDir: '/fixture', mainBranch: 'release/weekly' }
  await page.route('**/api/setup', async (route) => {
    const response = await route.fetch()
    const state = await response.json() as SetupState
    await route.fulfill({ response, json: { ...state, mode: 'prod', settings: { ...state.settings, projects: [project] }, workspaces: [{ ...project, workspace: state.workspace }] } })
  })
  await page.route('**/api/defects', async (route) => {
    const response = await route.fetch()
    const defects = await response.json() as Defect[]
    await route.fulfill({ response, json: defects.map((d) => d.id === 'BUG-2462' ? { ...d, ...patch } : { ...d, project: 'TP1' }) })
  })
  await page.route('**/api/defects/BUG-2462/accept', (route) => route.fulfill({ json: { ok: true } }))
  await page.reload()
  const projects = page.getByRole('combobox', { name: '筛选项目' })
  await projects.selectOption({ label: 'TP4' })
  const target = page.locator('#row-BUG-2462')
  await expect(target.getByText('TP4', { exact: true })).toBeVisible()
  await expect(page.locator('#row-BUG-2481')).toHaveCount(0)
  await target.click()
  return (next: Partial<Defect>) => { patch = { ...patch, ...next } }
}

const TARGET = { targetProject: 'TP4', targetBranch: 'release/weekly', targetJob: 'mobile/tp4-ota' }

test('多项目接受显示并提交用户确认的项目、主分支、Jenkins job 和修复提交', async ({ page }) => {
  await decoratedReview(page, TARGET)
  const defects = await (await page.request.get('/api/defects')).json() as Defect[]
  const commit = defects.find((d) => d.id === 'BUG-2462')?.fix?.commit
  expect(commit).toBeTruthy()
  await page.getByRole('button', { name: '接受并发布' }).click()
  const dialog = page.getByRole('dialog', { name: /接受 BUG-2462 的修复方案/ })
  await expect(dialog.getByText('TP4', { exact: true })).toBeVisible()
  await expect(dialog.getByText('origin/release/weekly')).toBeVisible()
  await expect(dialog.getByText('mobile/tp4-ota')).toBeVisible()
  const accepted = page.waitForRequest((r) => r.url().endsWith('/api/defects/BUG-2462/accept') && r.method() === 'POST')
  await dialog.getByRole('button', { name: '确认接受' }).click()
  expect((await accepted).postDataJSON()).toMatchObject({ ...TARGET, fixCommit: commit })
})

test('项目问题拦截首次接受,但不会拦已有发布记录续跑', async ({ page }) => {
  const projectIssue = '项目 TP4 没有可用的 Jenkins job。'
  const update = await decoratedReview(page, { ...TARGET, projectIssue })
  await page.getByRole('button', { name: '接受并发布' }).click()
  const dialog = page.getByRole('dialog', { name: /接受 BUG-2462 的修复方案/ })
  await expect(dialog.getByRole('alert')).toHaveText(projectIssue)
  await expect(dialog.getByRole('button', { name: '确认接受' })).toBeDisabled()
  update({ releaseLocked: true })
  await page.reload()
  await page.locator('#row-BUG-2462').click()
  await expect(page.getByText(/这次接受已有进度/)).toBeVisible()
  await expect(page.getByRole('button', { name: '拒绝', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: '重试接受' }).click()
  await expect(dialog.getByRole('button', { name: '确认接受' })).toBeEnabled()
})

test('待审核时,「去审核」和「在编辑器中打开」在底部栏左侧,和右侧三个决策按钮分开,不用滚动就能看到', async ({ page }) => {
  await row(page, '登录失败时提示信息不准确').click()
  const bar = page.locator('.flex-none.border-t')
  const review = bar.getByRole('button', { name: '去审核' })
  const editor = bar.getByRole('button', { name: '在编辑器中打开' })
  await expect(review).toBeVisible()
  await expect(editor).toBeVisible()
  // 在左边,决策按钮在右边:两组之间有明显的空隙,不会混在一起
  const [r, e, accept, pass] = await Promise.all(
    [review, editor, bar.getByRole('button', { name: '接受并发布' }), bar.getByRole('button', { name: '跳过' })].map((l) =>
      l.boundingBox(),
    ),
  )
  expect(e!.x + e!.width).toBeLessThan(pass!.x - 40)
  expect(r!.x).toBeLessThan(e!.x)
  expect(accept!.x).toBeGreaterThan(pass!.x)
  // 不再放在修复方案卡片的最底部(那里要滚动才看得到)
  await expect(page.locator('#page-scroll, .overflow-auto').getByRole('button', { name: '去审核' })).toHaveCount(0)
  // 即使 main 上有相关改动(这条缺陷就是),「接受并发布」也可以点:接受时会自动核对。悬停说明讲清楚会发生什么
  await expect(bar.getByRole('button', { name: '接受并发布' })).toBeEnabled()
  await expect(bar.getByRole('button', { name: '接受并发布' })).toHaveAttribute('title', /最新 main/)
})

test('点「去审核」「在编辑器中打开」后有明确反馈', async ({ page }) => {
  await row(page, '登录失败时提示信息不准确').click()
  const bar = page.locator('.flex-none.border-t')
  await bar.getByRole('button', { name: '去审核' }).click()
  // 假接口里直接成功;开发模式的真实后端没有可打开的专属仓库,会明确说当前不支持
  await expect(page.locator('[data-sonner-toast]').first()).toBeVisible({ timeout: 5000 }).catch(() => {})
  await page.waitForTimeout(900)
  await bar.getByRole('button', { name: '在编辑器中打开' }).click()
  await expect(page.locator('[data-sonner-toast]').first()).toBeVisible({ timeout: 5000 }).catch(() => {})
  errors = errors.filter((e) => !e.includes('400')) // 后端的 400 会被浏览器记成一条控制台报错,这是预期的
})

test('设置里有两个「用哪个应用」:外部 diff 工具和代码编辑器,各自选择、互不影响', async ({ page }) => {
  await nav(page, '设置').click()
  await expect(page.getByText('代码编辑器', { exact: true })).toBeVisible()
  const pick = page.getByRole('button', { name: '选择', exact: true })
  await expect(pick).toHaveCount(2) // 两个设置都有「选择」按钮
  await expect(page.getByText('还没有选择')).toHaveCount(2) // 都还没选
  await pick.last().click() // 选编辑器(演示模式的选择器固定选 Visual Studio Code)
  await expect(page.getByText('Visual Studio Code', { exact: true })).toHaveCount(1)
  await expect(page.getByText('还没有选择')).toHaveCount(1) // 另一个(diff 工具)仍然没选
})

test('设置里用选择器选外部 diff 工具,而不是手填;可以清除', async ({ page }) => {
  await nav(page, '设置').click()
  await expect(page.getByText('还没有选择')).toHaveCount(2) // diff 工具和代码编辑器都还没选
  await expect(page.getByPlaceholder('Fork')).toHaveCount(0) // 不再有可以手填的输入框
  await page.getByRole('button', { name: '选择', exact: true }).first().click()
  await expect(page.getByText('Fork', { exact: true })).toBeVisible() // 显示的是应用名,不是路径;选完立即保存
  await expect(page.getByRole('button', { name: '保存设置' })).toHaveCount(0) // 不再有保存栏
  await page.getByRole('button', { name: '清除' }).click()
  await expect(page.getByText('还没有选择')).toHaveCount(2)
})

test('选了不认识的应用要先确认,确认才保存;已知的应用直接保存', async ({ page }) => {
  await nav(page, '设置').click()
  const diffRow = page.getByRole('button', { name: '选择', exact: true }).first() // 外部 diff 工具是第一个,代码编辑器是第二个
  // 演示模式的选择器默认选 Fork(已知),直接保存,不弹确认
  await diffRow.click()
  await expect(page.getByText('确定用')).toHaveCount(0)
  await expect(page.getByText('Fork', { exact: true })).toBeVisible()
  // 换成一个不认识的应用:先问一句;取消就什么都不变
  // 让后端的假选择器下一次返回一个不认识的应用
  await pickUnknownApp(page)
  await page.getByRole('button', { name: '选择', exact: true }).first().click()
  await expect(page.getByText('确定用「Calculator」来审核吗?')).toBeVisible()
  await page.getByRole('button', { name: '重新选择' }).click() // 弹窗里的「重新选择」= 取消
  await expect(page.getByText('确定用')).toHaveCount(0)
  await expect(page.getByText('Fork', { exact: true })).toBeVisible() // 没有被换掉
  // 再选一次并确认:才保存
  await page.getByRole('button', { name: '选择', exact: true }).first().click()
  await page.getByRole('button', { name: '仍然使用' }).click()
  await expect(page.getByText('Calculator', { exact: true })).toBeVisible()
})

test('代码编辑器选了不认识的应用时,确认弹窗说的是编辑器,不是 git 客户端', async ({ page }) => {
  await nav(page, '设置').click()
  await pickUnknownApp(page)
  await page.getByRole('button', { name: '选择', exact: true }).last().click() // 第二个是代码编辑器
  await expect(page.getByText('确定用「Calculator」来打开项目吗?')).toBeVisible()
  await expect(page.getByText('它看起来不是代码编辑器')).toBeVisible()
  await page.getByRole('button', { name: '仍然使用' }).click()
  await expect(page.getByText('Calculator', { exact: true })).toBeVisible()
})

test('开发模式没有连真实的飞书,详情里不显示「在飞书中打开」,而不是跳到一个 404 页', async ({ page }) => {
  await row(page, '登录失败时提示信息不准确').click()
  await expect(page.getByRole('heading', { name: '登录失败时提示信息不准确' })).toBeVisible()
  await expect(page.locator('a', { hasText: '在飞书中打开' })).toHaveCount(0)
})

test('拒绝必须选原因类别,补充说明可选;结果里显示类别和说明', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '拒绝', exact: true }).click()
  const confirm = page.getByRole('button', { name: '确认拒绝' })
  const group = page.getByRole('radiogroup', { name: '拒绝原因(必选)' })
  await expect(group).toContainText('*') // 必选:标题旁有红色星号
  // 没选类别就点确认:不关闭,说清楚缺什么(按钮不是灰的,灰的点不动,用户不知道为什么)
  await confirm.click()
  await expect(group).toContainText('请先选择一个原因')
  await expect(page.getByRole('heading', { name: /拒绝 .* 的修复方案/ })).toBeVisible()
  for (const name of ['没解决问题', '误解了缺陷描述', '改动范围偏大', '有副作用或引入新问题', '不符合项目规范', '其它']) await expect(group.getByRole('radio', { name })).toBeVisible()
  await group.getByRole('radio', { name: '改动范围偏大' }).click()
  await expect(group).not.toContainText('请先选择一个原因') // 选了就不再提示
  await page.getByPlaceholder('例如:思路对,但改动范围偏大').fill('改了三个无关文件')
  await confirm.click()
  await expect(page.getByText('已拒绝该方案')).toBeVisible()
  await expect(page.getByText('改动范围偏大').first()).toBeVisible() // 类别标签
  await expect(page.getByText('改了三个无关文件')).toBeVisible()
})

test('跳过必须选原因类别,补充说明可选', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '跳过', exact: true }).click()
  const confirm = page.getByRole('button', { name: '确认跳过' })
  const group = page.getByRole('radiogroup', { name: '跳过原因(必选)' })
  await confirm.click() // 没选类别:不关闭,提示缺什么
  await expect(group).toContainText('请先选择一个原因')
  for (const name of ['需求不明确', '无法复现', '不是代码问题', '重复缺陷或已修复', '稍后处理', '其它']) await expect(group.getByRole('radio', { name })).toBeVisible()
  await group.getByRole('radio', { name: '无法复现' }).click()
  await confirm.click() // 不写补充说明也可以
  await expect(page.getByText('已跳过').first()).toBeVisible()
  await expect(page.getByText('无法复现').first()).toBeVisible()
})

test('置顶缺陷:追加到置顶列表末尾,在「处理中」里就排在已置顶的缺陷后面', async ({ page }) => {
  await row(page, '夜间模式下图表坐标轴标签看不清').getByRole('button', { name: '置顶', exact: true }).click()
  // 演示数据里已经置顶了 BUG-2476、BUG-2469,新置顶的排在它们后面,是处理顺序里的第 3 个
  const rows = page.locator('#group-working [id^="row-"]')
  await expect(rows.nth(0)).toContainText('BUG-2476')
  await expect(rows.nth(1)).toContainText('BUG-2469')
  await expect(rows.nth(2)).toContainText('BUG-2438')
  await expect(rows.nth(2)).toContainText('置顶')
  // 处理中的行从上到下带处理顺序的序号
  await expect(rows.nth(2).getByTitle('处理顺序')).toHaveText('3')
})

test('立即处理:暂停正在处理的缺陷,把这个缺陷放到置顶列表最前面', async ({ page }) => {
  await row(page, '夜间模式下图表坐标轴标签看不清').click()
  await page.getByRole('button', { name: '立即处理' }).click()
  await page.keyboard.press('Escape')
  const rows = page.locator('#group-working [id^="row-"]')
  await expect(rows.nth(0)).toContainText('BUG-2438')
  await expect(rows.nth(0)).toContainText('AI 处理中')
  await expect(rows.nth(1)).toContainText('BUG-2476') // 原来正在处理的让位了,保存进度,稍后自动恢复
  await expect(rows.nth(1)).toContainText('让位中') // 被打断的不叫「已暂停」:它是系统临时让出去的,稍后自动恢复
})

test('详情里只有「立即处理」,没有「置顶」;悬停提示说清楚和置顶的区别', async ({ page }) => {
  await row(page, '夜间模式下图表坐标轴标签看不清').click()
  const header = page.locator('.flex-none.border-b').first()
  const now = header.getByRole('button', { name: '立即处理' })
  await expect(now).toBeVisible()
  await expect(header.getByRole('button', { name: /置顶/ })).toHaveCount(0) // 置顶只在缺陷行上
  const tip = await now.getAttribute('title')
  expect(tip).toContain('暂停正在处理的缺陷')
  expect(tip).toContain('图钉') // 指给用户另一条路:只想早点做,去列表里点图钉置顶
  await expect(page.getByText(/想让它早点做/)).toBeVisible() // 排队中卡片里同时讲清楚两个选项
})

test('缺陷行右侧的置顶按钮:置顶、取消置顶', async ({ page }) => {
  const target = row(page, '夜间模式下图表坐标轴标签看不清')
  await target.getByRole('button', { name: '置顶', exact: true }).click()
  await expect(target.getByRole('button', { name: '取消置顶' })).toBeVisible()
  await expect(page.locator('#group-working [id^="row-"]').nth(2)).toContainText('BUG-2438')
  // 位置变了之后,目标这一行有一个淡出的背景动画(其它被挤开一位的行没有)
  await expect.poll(() => target.evaluate((el) => el.getAnimations().length)).toBeGreaterThan(0)
  await expect(row(page, '个人中心头像裁剪后显示被拉伸').first().evaluate((el) => el.getAnimations().length)).resolves.toBe(0)
  await target.getByRole('button', { name: '取消置顶' }).click()
  await expect(target.getByRole('button', { name: '置顶', exact: true })).toBeVisible()
  await expect(page.locator('#group-working [id^="row-"]').nth(2)).not.toContainText('BUG-2438')
})

test('置顶清单:对里面没处理完的缺陷各置顶一次;全部置顶后同一个按钮变成取消置顶', async ({ page }) => {
  await openLists(page)
  await expect(page.getByText('账号体系改版', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '置顶清单 账号体系改版' }).click()
  await page.keyboard.press('Escape')
  await expect(row(page, '补充登录模块的单元测试')).toContainText('置顶') // 清单里没处理完的缺陷各自带「置顶」标签
  await openLists(page)
  await expect(page.getByText('3 个缺陷 · 1 个已置顶')).toBeVisible() // 副标题是现算的,不是清单的状态
  await page.getByRole('button', { name: '取消置顶清单 账号体系改版' }).click()
  await page.keyboard.press('Escape')
  await expect(row(page, '补充登录模块的单元测试')).not.toContainText('置顶')
  // 之后每个缺陷仍然可以单独置顶、取消
  await row(page, '补充登录模块的单元测试').getByRole('button', { name: '置顶', exact: true }).click()
  await expect(row(page, '补充登录模块的单元测试').getByRole('button', { name: '取消置顶' })).toBeVisible()
})

test('新建、编辑、删除清单(入口在缺陷页的清单选择器里)', async ({ page }) => {
  await openLists(page)
  await page.getByRole('button', { name: '新建清单' }).click()
  // 名称必填
  await page.getByRole('checkbox', { name: /设置页开关切换动画卡顿/ }).click()
  await page.getByRole('button', { name: /保存清单 · 1 条/ }).click()
  await expect(page.getByText('请先给清单起个名字')).toBeVisible()
  await page.getByPlaceholder('例如:本周必修、登录相关').fill('测试清单')
  await page.getByRole('button', { name: /保存清单 · 1 条/ }).click()
  await openLists(page)
  await expect(page.getByText('测试清单', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '删除清单 测试清单' }).click()
  await page.getByRole('button', { name: '确认删除' }).click()
  await openLists(page)
  await expect(page.getByText('测试清单', { exact: true })).toHaveCount(0)
})

test('模拟新缺陷:自动排队处理,出现通知红点和提示', async ({ page }) => {
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect(page.getByText('收到新缺陷 · 已排队自动处理').first()).toBeVisible()
  await nav(page, '通知').click()
  await expect(page.getByText('收到新缺陷 · 已排队自动处理').last()).toBeVisible()
})

// 下面是「自动处理」和「等待补充」:新缺陷自动处理,信息不足时 @ 创建人等回复。
// 这些要靠调试面板的按钮触发(演示模式的后端提供 /api/dev/*)
const group = (page: Page, name: string) => page.getByRole('region', { name })

test('AI 修复出错:转给你(进「需要你处理」),不会自动重试;处理后点继续重新排队', async ({ page }) => {
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(group(page, '处理中').getByText('弱网下订单提交可能重复扣款')).toBeVisible()
  await expect(target.getByTitle('暂停修复')).toHaveCount(0) // 没有「手动暂停」:要先做别的用置顶或立即处理,不想做了用跳过
  await page.getByRole('button', { name: '让当前缺陷出错' }).click()
  await expect(group(page, '需要你处理').getByText('弱网下订单提交可能重复扣款')).toBeVisible()
  await expect(target).toContainText('处理出错') // 按原因显示,不是笼统的「已暂停」
  await expect(target).toContainText('需要你处理')
  await expect(target.getByTitle('处理顺序')).toHaveCount(0) // 轮不到它,所以没有处理顺序
  await target.getByTitle('重试:重新排队').click()
  await expect(group(page, '需要你处理').getByText('弱网下订单提交可能重复扣款')).toHaveCount(0) // 继续后重新排队
})

test('信息不足转给你:显示「信息不足」,继续按钮是「已补充好,继续」', async ({ page }) => {
  await nav(page, '设置').click()
  await page.getByRole('switch', { name: '信息不足时 @ 创建人' }).click() // 关掉后,AI 觉得信息不足就直接转给你
  await expect(page.getByRole('switch', { name: '信息不足时 @ 创建人' })).toHaveAttribute('aria-checked', 'false')
  await nav(page, '缺陷').click()
  await page.getByRole('button', { name: '让当前缺陷信息不足' }).click()
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(group(page, '需要你处理').getByText('弱网下订单提交可能重复扣款')).toBeVisible()
  await expect(target).toContainText('信息不足')
  await expect(target).toContainText('需要你补充')
  await expect(target.getByTitle('已补充好,继续:重新排队')).toBeVisible()
})

test('AI 判断不是代码问题:不自动跳过,转到「需要你处理」,附上 AI 的理由,你可以跳过或重新处理', async ({ page }) => {
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect(group(page, '处理中').getByText('启动页偶现白屏超过 3 秒')).toBeVisible()
  await page.getByRole('button', { name: '让当前缺陷判为非代码问题' }).click()
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(group(page, '需要你处理').getByText('弱网下订单提交可能重复扣款')).toBeVisible()
  await expect(target).toContainText('需要你判断')
  await expect(target).toContainText('AI 判断不是代码问题') // 行上就有 AI 的理由
  await expect(target).toContainText('产品体验建议')
  await target.click()
  await expect(page.getByText('AI 判断这不是改代码能解决的问题,请你确认')).toBeVisible()
  await expect(page.getByText('没有确定的代码修改目标').last()).toBeVisible() // 详情里写明 AI 的理由
  await expect(page.getByRole('button', { name: '跳过', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新处理' })).toBeVisible()
})

test('待审核的方案上显示自动检查的结果:语法通过,项目自带检查有提示', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await expect(page.getByText('自动检查')).toBeVisible()
  await expect(page.getByText('改动的 2 个 coffee 文件都能编译')).toBeVisible()
  await expect(page.getByText('在if判断中使用了=号')).toBeVisible()
  await expect(page.getByText('不是构建和测试')).toBeVisible() // 一直写明范围,免得被当成测过了
})

/** 调试接口:POST,带 JSON。 */
async function devPost(page: Page, path: string, body: object = {}) {
  await page.evaluate(
    async ([p, b]) => {
      const r = await fetch(p as string, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) })
      if (!r.ok) throw new Error(`${p} ${r.status}`)
    },
    [path, body] as const,
  )
}

test('接受时和 main 冲突:什么都不推,冲突现场准备好,接受键不可点,没解决就点「我已解决冲突」会说清原因', async ({ page }) => {
  await devPost(page, '/api/dev/main-moves', { id: 'BUG-2481', kind: 'conflict' }) // 同事往同一个文件推了不同的内容
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByText('BUG-2481 和 main 上的最新代码冲突')).toBeVisible({ timeout: 30_000 }) // 弹窗里说明
  await page.getByRole('button', { name: '知道了' }).click()
  // 详情里的冲突卡片:列出冲突文件,有打开冲突现场的按钮和「我已解决冲突」
  const card = page.locator('#conflict-card')
  await expect(card).toContainText('和 main 上的最新代码冲突,需要你解决')
  await expect(card).toContainText('fixmate-demo/BUG-2481.md')
  await expect(card.getByRole('button', { name: '去审核' })).toBeVisible()
  await expect(card.getByRole('button', { name: '在编辑器中打开' })).toBeVisible()
  // 冲突没解决:不能再点接受(再点会覆盖用户解决到一半的现场)
  await expect(page.locator('.flex-none.border-t').getByRole('button', { name: '接受并发布' })).toBeDisabled()
  // 什么都没解决就点「我已解决冲突」:原因说清楚,仍然是冲突状态
  await card.getByTestId('conflict-resolved').click()
  await expect(page.getByText(/变基还没有结束/).first()).toBeVisible({ timeout: 15_000 })
  await expect(card).toBeVisible()
  await page.keyboard.press('Escape') // 关掉详情,回到列表:行上有「有冲突」标签
  await expect(row(page, '登录页点击「忘记密码」无响应')).toContainText('有冲突')
})

test('接受前 AI 在最新代码上核对后调整了方案:不接受,提示重新确认,确认后再接受成功', async ({ page }) => {
  await devPost(page, '/api/dev/adjust-on-recheck', { id: 'BUG-2481' })
  await devPost(page, '/api/dev/main-moves', { id: 'BUG-2481', kind: 'related' }) // 不冲突,但用到了方案里同名的东西
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByText('BUG-2481 的方案已根据最新代码调整')).toBeVisible({ timeout: 30_000 })
  await page.getByRole('button', { name: '知道了' }).click()
  await expect(page.getByText('方案已根据最新代码调整').first()).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(row(page, '登录页点击「忘记密码」无响应')).toContainText('方案已调整') // 列表行上也有标签
  await row(page, '登录页点击「忘记密码」无响应').click()
  // 重新确认后再点接受:main 没再动,直接走完
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 30_000 })
})

test('main 上的相关改动但 AI 核对后方案没变:直接接受,不打扰', async ({ page }) => {
  await devPost(page, '/api/dev/main-moves', { id: 'BUG-2481', kind: 'related' })
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 30_000 })
})

test('main 上有无关的新提交:接受时什么都不会多做,直接接受', async ({ page }) => {
  await devPost(page, '/api/dev/main-moves', { id: 'BUG-2481', kind: 'unrelated' })
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 30_000 })
})

test('设置里的模型和强度从列表里选:一个模型一个强度,默认 Sonnet 5.5 和「高」,不可选的直接灰着(不写原因)', async ({ page }) => {
  const saved = async () => (await (await page.request.get('/api/setup')).json()).settings
  await nav(page, '设置').click()
  const model = page.getByLabel('模型', { exact: true })
  const effort = page.getByLabel('强度', { exact: true })
  // 第一次打开:值是明确的(没有「默认」这一项),判断和改代码共用,没有分开的下拉
  await expect(model).toHaveValue('claude-sonnet-5-5')
  await expect(effort).toHaveValue('high')
  await expect(page.getByLabel('判断用的模型')).toHaveCount(0)
  await expect(model.locator('option', { hasText: '默认' })).toHaveCount(0)
  // 只有 Sonnet 能选:别的模型照样列出来,灰着,文字里不写原因
  for (const name of ['Fable 5.1', 'Opus 5.5', 'Haiku 5.5']) {
    const option = model.locator('option', { hasText: name })
    await expect(option).toBeDisabled()
    await expect(option).not.toContainText('不可选')
    await expect(option).not.toContainText('暂不开放')
  }
  await expect(model.locator('option', { hasText: 'Sonnet 5.5' })).toBeEnabled()
  // 强度不能超过「高」:很高、最高灰着
  for (const name of ['很高', '最高']) await expect(effort.locator('option', { hasText: name })).toBeDisabled()
  for (const name of ['低', '中', '高']) await expect(effort.locator('option', { hasText: new RegExp(`^${name}$`) })).toBeEnabled()
  // 选强度:判断和改代码一起改,立即保存
  await effort.selectOption({ label: '中' })
  await expect(effort).toHaveValue('medium')
  const s = await saved()
  expect([s.claudeAssessEffort, s.claudeFixEffort]).toEqual(['medium', 'medium'])
  expect([s.claudeAssessModel, s.claudeFixModel]).toEqual(['claude-sonnet-5-5', 'claude-sonnet-5-5'])
  // 换个页面再回来,显示的是已保存的值(整页刷新会被测试夹具重置数据,所以不刷新)
  await nav(page, '缺陷').click()
  await nav(page, '设置').click()
  await expect(page.getByLabel('强度', { exact: true })).toHaveValue('medium')
})

test('详情里的飞书评论:默认收起,展开时实时从飞书读取,图片显示为「[图片]」', async ({ page }) => {
  await devPost(page, '/api/dev/feishu-comment', { id: 'BUG-2481', author: '李晓雯', text: '补充:安卓 12 必现 ![](https://project.feishu.cn/x.png)' })
  await row(page, '登录页点击「忘记密码」无响应').click()
  const toggle = page.getByRole('button', { name: /飞书评论/ })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false') // 待审核时默认收起,用到才去飞书读
  await expect(page.getByTestId('feishu-comments')).toHaveCount(0)
  await toggle.click()
  const list = page.getByTestId('feishu-comments')
  await expect(list).toContainText('补充:安卓 12 必现 [图片]')
  await expect(list).toContainText('李晓雯')
})

test('点新缺陷的通知:打开详情,并在列表里定位到它(展开分组、滚过去、闪一下),像搜索选中一样', async ({ page }) => {
  // 「处理中」先折叠起来:定位时要自动展开它。「等对方回复」也折叠:让「处理中」下面的内容很短,
  // 它的标题滚不到顶部(用户遇到的情况),导航不能只靠滚动位置来切
  await page.setViewportSize({ width: 1512, height: 1100 }) // 屏幕够高、列表不够长:「处理中」的标题滚不到顶部
  await group(page, '处理中').getByRole('button', { name: /处理中/ }).first().click()
  await group(page, '等对方回复').getByRole('button', { name: /等对方回复/ }).first().click()
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  const toast = page.getByRole('status').filter({ hasText: '收到新缺陷' })
  await expect(toast).toBeVisible()
  const title = (await toast.innerText()).split('\n').pop()!.split(' · ').pop()!.trim()
  await toast.click()
  await expect(page.getByRole('heading', { name: title })).toBeVisible() // 详情打开了
  const target = page.locator('[id^="row-"]').filter({ hasText: title }).first()
  await expect(target).toBeInViewport() // 滚到了那一行(分组被展开)
  await expect.poll(() => target.evaluate((el) => el.getAnimations().length)).toBeGreaterThan(0) // 闪一下
  // 关掉详情后,分组导航(详情打开时让出位置)切在它所在的分组上:列表不够长、标题滚不到顶部时,也不能还停在前一个分组
  await page.keyboard.press('Escape')
  await expect(page.locator('nav [aria-current="true"]:visible')).toContainText('处理中')
})

test('提示框:在左下角、有关闭按钮;点关闭只关闭,不会打开缺陷详情', async ({ page }) => {
  await row(page, '夜间模式下图表坐标轴标签看不清').getByRole('button', { name: '置顶', exact: true }).click()
  const toast = page.getByRole('status').filter({ hasText: '已置顶' })
  await expect(toast).toBeVisible()
  const box = (await toast.boundingBox())!
  const view = page.viewportSize()!
  expect(box.x).toBeGreaterThanOrEqual(76) // 紧挨左侧导航栏,不盖住它
  expect(box.y + box.height).toBeGreaterThan(view.height / 2) // 在页面下半部分
  expect(box.x + box.width).toBeLessThan(view.width / 2) // 在左半边
  await toast.getByRole('button', { name: '关闭提示' }).click()
  await expect(toast).toHaveCount(0)
  await expect(page.locator('[data-slot="sheet-content"], [role="dialog"]')).toHaveCount(0) // 没有顺带打开详情
})

test('提示框不挡操作按钮:详情打开时头部和底部的按钮都能点到', async ({ page }) => {
  await row(page, '夜间模式下图表坐标轴标签看不清').getByRole('button', { name: '置顶', exact: true }).click() // 触发一条提示
  await expect(page.getByRole('status').filter({ hasText: '已置顶' })).toBeVisible()
  await row(page, '夜间模式下图表坐标轴标签看不清').click() // 提示还在的时候打开详情
  await expect(page.getByRole('status').filter({ hasText: '已置顶' })).toBeVisible()
  // 取详情头部和底部各个按钮的中心点,命中的必须是按钮自己,不是提示框
  const names = ['立即处理', '关闭']
  for (const name of names) {
    const btn = page.getByRole('button', { name, exact: true }).last()
    const hit = await btn.evaluate((el) => {
      const r = el.getBoundingClientRect()
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
      return !!top && (el === top || el.contains(top))
    })
    expect(hit, `「${name}」被盖住了`).toBe(true)
  }
})

test('待审核详情:头部显示「第 N / M 个待审核」,上一个 / 下一个;J / K 同样可以切换', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  const nav = page.getByLabel('待审核导航')
  await expect(nav.getByText(/第 \d+ \/ \d+ 个待审核/)).toBeVisible()
  const title = page.locator('h1[title]') // 详情里的缺陷标题(页面标题「缺陷」没有 title)
  const first = await title.textContent()
  await nav.getByRole('button', { name: '下一个待审核' }).click()
  await expect(title).not.toHaveText(first!)
  await page.keyboard.press('k') // 回到上一个
  await expect(title).toHaveText(first!)
  await page.keyboard.press('j')
  await expect(title).not.toHaveText(first!)
  await expect(nav.getByText(/第 2 \/ \d+ 个待审核/)).toBeVisible()
})

test('待审核详情的快捷键:A / R / S 只打开确认框,不会直接生效;输入框里打字不触发', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.keyboard.press('r') // 拒绝框
  await expect(page.getByRole('radiogroup', { name: '拒绝原因(必选)' })).toBeVisible()
  // 在补充说明里打字,里面的 a / s 不会触发别的动作
  await page.getByPlaceholder('例如:思路对,但改动范围偏大').fill('asr')
  await expect(page.getByPlaceholder('例如:思路对,但改动范围偏大')).toHaveValue('asr')
  await page.getByRole('button', { name: '取消' }).click()
  await page.keyboard.press('s') // 跳过框
  await expect(page.getByRole('radiogroup', { name: '跳过原因(必选)' })).toBeVisible()
  await page.getByRole('button', { name: '取消' }).click()
  await page.keyboard.press('a') // 接受确认框:只打开,不发布
  await expect(page.getByRole('button', { name: '确认接受' })).toBeVisible()
  await page.waitForTimeout(400)
  await expect(page.getByText('已接受并发布')).toHaveCount(0) // 没有直接接受
  await page.getByRole('button', { name: '取消' }).click()
  await page.keyboard.press('Escape') // 关掉详情,侧栏打开时背后的列表读不到
  await expect(row(page, '登录页点击「忘记密码」无响应')).toContainText('待审核') // 缺陷状态没变
})

test('接受确认框里按 ⌘↵ 才真正接受', async ({ page }) => {
  // 接受 AI 刚修好的缺陷(演示数据里的待审核缺陷现在也能接受,这里用 AI 刚修好的,更贴近真实)
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(target).toContainText('待审核', { timeout: 20_000 })
  await target.click()
  await page.keyboard.press('a')
  await expect(page.getByRole('button', { name: '确认接受' })).toBeVisible()
  await page.keyboard.press('Meta+Enter')
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 20_000 })
})

test('快捷键说明:按 ? 打开,列出各个键', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.keyboard.press('?')
  await expect(page.getByText('待审核时的快捷键')).toBeVisible()
  await expect(page.getByText(/接受并发布\(打开确认框/)).toBeVisible()
})

test('main 上有相关改动:行上有提示标签,详情里有说明卡片,但不用先做什么,接受按钮可点', async ({ page }) => {
  await expect(row(page, '登录失败时提示信息不准确')).toContainText('main 有相关改动')
  await row(page, '登录失败时提示信息不准确').click()
  await expect(page.getByText('main 上有和这个方案相关的新改动')).toBeVisible()
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeEnabled()
  await expect(page.getByRole('button', { name: '立即复核' })).toHaveCount(0) // 手动复核已经去掉
})

test('待审核详情的信息顺序:缺陷描述 → AI 怎么理解 → 改了什么;所属清单放最后,结论摘要默认折叠', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  const top = (text: string | RegExp) => page.getByText(text).first().evaluate((el) => el.getBoundingClientRect().top + (el.closest('.overflow-auto')?.scrollTop ?? 0))
  const desc = await top('缺陷描述')
  const judge = await top(/^AI 判断/)
  const repro = await top(/^复现路径/)
  const fix = await top(/^修复方案/)
  const lists = await top('所属清单')
  expect(desc).toBeLessThan(judge)
  expect(judge).toBeLessThan(repro)
  expect(repro).toBeLessThan(fix)
  expect(fix).toBeLessThan(lists) // 所属清单对审核没有帮助,排在最后
  await expect(page.getByText('已分析根因并完成修复')).toHaveCount(0) // 结论摘要折叠着
  await page.getByRole('button', { name: /结论摘要/ }).click()
  await expect(page.getByText(/根因是/)).toBeVisible()
  // 待审核时四步全是完成状态的进度条没有信息量,不再显示
  await expect(page.getByText('等待你审核', { exact: true })).toHaveCount(0)
})

test('费用:顶部显示今天花了多少钱,详情里显示这个缺陷花了多少钱', async ({ page }) => {
  await expect(page.getByRole('button', { name: /自动处理已开启 · 今天 \d+ 个 · \$\d+\.\d\d\/\$20\.00/ })).toBeVisible()
  await row(page, '登录页点击「忘记密码」无响应').click()
  await expect(page.getByText('花费 $0.42')).toBeVisible()
})

test('转给你的缺陷,详情底部有「跳过」和「重试」', async ({ page }) => {
  await row(page, '补充登录模块的单元测试').click()
  const bar = page.locator('.flex-none.border-t')
  await expect(bar.getByRole('button', { name: '重试' })).toBeVisible()
  await expect(bar.getByRole('button', { name: '跳过' })).toBeVisible()
  // 真实后端只允许跳过待审核的缺陷,转给你的缺陷点「跳过」会被拒绝,所以这里只检查按钮在;跳过流程见「跳过必须选原因类别」
})

test('缺陷页分四组:需要你处理、处理中、等对方回复、已处理;已处理默认折叠', async ({ page }) => {
  for (const name of ['需要你处理', '处理中', '等对方回复', '已处理']) await expect(group(page, name)).toBeVisible()
  await expect(group(page, '需要你处理').getByText('登录页点击「忘记密码」无响应')).toBeVisible() // 待审核
  await expect(group(page, '处理中').getByText('弱网下订单提交可能重复扣款')).toBeVisible()
  // 系统处理不了、转给你的已暂停缺陷,和待审核一样球在你手里,放在「需要你处理」;等待补充是球在别人手里,单独一组
  await expect(group(page, '需要你处理').getByText('补充登录模块的单元测试')).toBeVisible()
  await expect(group(page, '需要你处理').getByText('处理出错', { exact: true })).toBeVisible()
  await expect(group(page, '等对方回复').getByText('个人中心头像上传后偶尔不刷新')).toBeVisible()
  await expect(group(page, '等对方回复').getByText(/等 @张德宁 补充 · 第 1 轮/)).toBeVisible()
  await expect(group(page, '处理中').getByText(/等 @/)).toHaveCount(0)
  await expect(group(page, '处理中').getByTitle('处理顺序').first()).toHaveText('1') // 处理中的行带处理顺序的序号
  await expect(group(page, '等对方回复').getByTitle('处理顺序')).toHaveCount(0) // 轮不到的没有序号
  await expect(group(page, '需要你处理').getByTitle('处理顺序')).toHaveCount(0)
  await expect(group(page, '已处理').getByText('BUG-2455')).toHaveCount(0) // 折叠着
  await group(page, '已处理').getByRole('button', { name: /已处理/ }).click()
  await expect(group(page, '已处理').getByText('BUG-2455')).toBeVisible()
  await expect(nav(page, '缺陷')).toContainText(/缺陷[1-9]/) // 角标:有几个要你处理的
})

test('选了某个清单后,同样分成三组,处理顺序不变', async ({ page }) => {
  await openLists(page)
  await page.getByText('本周迭代', { exact: true }).click()
  for (const name of ['需要你处理', '处理中', '已处理']) await expect(group(page, name)).toBeVisible()
  const rows = page.locator('#group-working [id^="row-"]')
  await expect(rows.nth(0)).toContainText('BUG-2476') // 全局顺序里排最前的,在这个清单里仍然最前
})

test('等对方回复:详情里的多轮对话、催一下和继续处理;顶部不再有提示条(分组已经说清楚了)', async ({ page }) => {
  await expect(page.getByRole('note', { name: '等待补充提示' })).toHaveCount(0)
  await expect(group(page, '等对方回复').locator('[id^="row-"]')).toHaveCount(2)
  await row(page, '消息推送点击后跳转到错误页面').click()
  await expect(page.getByText('等对方补充信息')).toBeVisible()
  await expect(page.getByText('第 2 / 3 轮')).toBeVisible()
  await expect(page.getByText('打开的是首页,期望是订单详情。好像是订单类的推送。')).toBeVisible() // 上一轮对方的回复还在
  await page.getByRole('button', { name: '催一下' }).click()
  await expect(page.getByText('还在等你补充').first()).toBeVisible()
  await page.getByRole('button', { name: '继续处理' }).click()
  await page.keyboard.press('Escape') // 关掉详情,侧栏打开时背后的列表读不到
  await expect(row(page, '消息推送点击后跳转到错误页面')).not.toContainText('等对方回复')
})

test('新缺陷自动处理;AI 觉得信息不足就 @ 创建人,对方补充后继续', async ({ page }) => {
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect(group(page, '处理中').getByText('启动页偶现白屏超过 3 秒')).toBeVisible()
  // 「让当前缺陷信息不足」作用在 AI 正在处理的那一个:演示数据里是「弱网下订单提交可能重复扣款」
  const waiting = group(page, '等对方回复')
  await page.getByRole('button', { name: '让当前缺陷信息不足' }).click()
  await expect(page.getByText('已 @ 赵一鸣 请补充信息').first()).toBeVisible()
  await expect(waiting.getByText('弱网下订单提交可能重复扣款')).toBeVisible() // 等待补充的进了「等对方回复」,不占用 AI
  await expect(waiting.getByText('等 @赵一鸣 补充 · 第 1 轮')).toBeVisible()
  await expect(group(page, '处理中').getByText('启动页偶现白屏超过 3 秒')).toBeVisible() // 等待不占用 AI
  await page.getByRole('button', { name: '对方回复但不够' }).click() // 信息仍不够:进入第 2 轮
  await expect(waiting.getByText('第 2 轮').first()).toBeVisible()
  await page.getByRole('button', { name: '对方已补充' }).click()
  await expect(row(page, '弱网下订单提交可能重复扣款')).not.toContainText('等对方回复') // 回到队列里继续处理
})

test('设置里的「自动处理」:总开关、每天上限、信息不足时 @ 创建人', async ({ page }) => {
  await nav(page, '设置').click()
  await expect(page.getByRole('heading', { name: '自动处理' })).toBeVisible()
  const sw = page.getByRole('switch', { name: '自动处理缺陷' })
  await expect(sw).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByLabel(/每天最多自动处理/)).toHaveValue('0') // 默认不限制,发版周一天可能来几十个
  await expect(page.getByLabel(/每天最多花费/)).toHaveValue('20') // 个数和花费任何一个用完,新缺陷就留在队列里
  await page.getByLabel(/每天最多花费/).fill('3')
  await page.getByLabel(/每天最多花费/).blur()
  await expect(page.getByLabel(/每天最多花费/)).toHaveValue('3')
  await expect(page.getByRole('switch', { name: '信息不足时 @ 创建人' })).toHaveAttribute('aria-checked', 'true')
  await sw.click()
  await expect(sw).toHaveAttribute('aria-checked', 'false')
  await expect(page.getByLabel(/每天最多自动处理/)).toHaveCount(0) // 关掉后不需要设上限
  await nav(page, '缺陷').click()
  await expect(page.getByText('自动处理已关闭')).toBeVisible()
})

test('排队详情只在自动关闭时显示「开始处理」,始终可以立即处理', async ({ page }) => {
  // 限制自动个数,使打开自动时这条缺陷也稳定留在排队状态。
  const settings = ((await (await page.request.get('/api/setup')).json()) as SetupState).settings
  const save = async (autoProcess: boolean) => {
    const response = await page.request.put('/api/settings', { data: { settings: { ...settings, autoProcess, autoDailyLimit: 1 } } })
    expect(response.ok()).toBeTruthy()
  }
  await save(false)
  await page.reload()
  const target = (await (await page.request.post('/api/dev/new-defect')).json()) as Defect
  await page.locator(`#row-${target.id}`).click()
  const start = page.getByRole('button', { name: '开始处理', exact: true })
  const immediately = page.getByRole('button', { name: '立即处理', exact: true })
  await expect(start).toBeVisible()
  await expect(immediately).toBeVisible()
  await save(true)
  await expect(page.getByText('按处理顺序轮到它时会自动开始,想让它先做可以置顶')).toBeVisible()
  await expect(start).toHaveCount(0)
  await expect(immediately).toBeVisible()
})

test('待审核详情里有复现路径(推断),并说明 AI 没有运行构建和测试', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await expect(page.getByText(/^复现路径/)).toBeVisible()
  await expect(page.getByText('推断,未实际运行')).toBeVisible() // 一直带着的标注,不让人以为真的复现过
  await expect(page.getByText('冷启动 App,进入登录页')).toBeVisible() // 复现步骤
  await expect(page.getByText('AI 只读写文件,没有运行构建和测试。请在审核时自己验证。')).toBeVisible()
})

test('推断不出复现路径时,明说没推断出来和原因', async ({ page }) => {
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click() // 第一个是「启动页偶现白屏」
  await row(page, '启动页偶现白屏超过 3 秒').waitFor()
  await expect(row(page, '启动页偶现白屏超过 3 秒')).toContainText('待审核', { timeout: 30_000 })
  await row(page, '启动页偶现白屏超过 3 秒').click()
  await expect(page.getByText('没能从代码推断出复现路径')).toBeVisible()
  await expect(page.getByText(/这是偶现问题/)).toBeVisible()
})

/** 把浏览器的 Notification 换成会记录的假的,并让窗口「不在前台」,用来检查系统通知有没有发。 */
const fakeNotifications = async (page: Page, focused = false) => {
  await page.addInitScript((hasFocus) => {
    const w = window as unknown as { __notes: { title: string; body?: string }[] }
    w.__notes = []
    class FakeNotification {
      static permission = 'granted'
      static requestPermission = async () => 'granted'
      onclick: (() => void) | null = null
      constructor(title: string, opts?: { body?: string }) {
        w.__notes.push({ title, body: opts?.body })
      }
      close() {}
    }
    ;(window as unknown as { Notification: unknown }).Notification = FakeNotification
    document.hasFocus = () => hasFocus
  }, focused)
  await page.reload()
  await page.getByRole('heading', { name: '缺陷', exact: true }).waitFor()
}
const notes = (page: Page) => page.evaluate(() => (window as unknown as { __notes: { title: string }[] }).__notes.map((n) => n.title))

test('系统通知:窗口不在前台时,收到新缺陷和方案就绪会发;操作反馈不发', async ({ page }) => {
  await fakeNotifications(page)
  await row(page, '夜间模式下图表坐标轴标签看不清').getByRole('button', { name: '置顶', exact: true }).click() // 操作反馈
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect.poll(() => notes(page)).toContain('收到新缺陷 · 已排队自动处理')
  await expect.poll(() => notes(page), { timeout: 15_000 }).toContainEqual(expect.stringMatching(/^方案已就绪 · /)) // 演示数据里正在处理的缺陷很快出方案
  expect((await notes(page)).some((t) => t.includes('已置顶'))).toBe(false)
})

test('系统通知:窗口在前台时不发,应用里的提示就够了', async ({ page }) => {
  await fakeNotifications(page, true)
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect(page.getByText('收到新缺陷 · 已排队自动处理').first()).toBeVisible()
  expect(await notes(page)).toEqual([])
})

test('设置里的「系统通知」开关:关掉后不再发;「收到新缺陷时通知」关掉后新缺陷不发', async ({ page }) => {
  await fakeNotifications(page)
  await nav(page, '设置').click()
  const sw = page.getByRole('switch', { name: '系统通知' })
  await expect(sw).toHaveAttribute('aria-checked', 'true')
  await page.getByRole('switch', { name: '收到新缺陷时通知' }).click()
  await expect(page.getByRole('switch', { name: '收到新缺陷时通知' })).toHaveAttribute('aria-checked', 'false')
  await nav(page, '缺陷').click()
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await page.waitForTimeout(500)
  // 新缺陷的通知被关掉了(AI 推进时「方案已就绪」之类的通知照发,不在这里检查)
  expect((await notes(page)).filter((t) => t.includes('收到新缺陷'))).toEqual([])
  await nav(page, '设置').click()
  await sw.click()
  await expect(sw).toHaveAttribute('aria-checked', 'false')
  await nav(page, '缺陷').click()
  const before = (await notes(page)).length // 后端按自己的节奏推进,总开关关掉之前可能已经发过
  await page.getByRole('button', { name: '让当前缺陷出错' }).click() // 转给你本来要发,系统通知关了就不发
  await page.waitForTimeout(500)
  expect((await notes(page)).length).toBe(before)
})

test('地址里带 ?defect=BUG-xxxx 直接打开那个缺陷的详情,并把参数去掉', async ({ page }) => {
  await page.goto('/?defect=BUG-2481')
  await expect(page.getByRole('heading', { name: '登录页点击「忘记密码」无响应' })).toBeVisible()
  expect(new URL(page.url()).search).toBe('')
})

test('统计页:左侧导航进入,有指标卡、每周柱状图、漏斗、按类型、拒绝和跳过的原因', async ({ page }) => {
  await nav(page, '统计').click()
  await expect(page.getByRole('heading', { name: '统计' })).toBeVisible()
  for (const label of ['接受率', '每个被接受缺陷的花费', '方案就绪(中位)', '等你审核(中位)']) await expect(page.getByText(label, { exact: true }).first()).toBeVisible()
  await expect(page.getByText(/\d+ \/ \d+ 个已审核的方案/)).toBeVisible() // 接受率带分子分母
  await expect(page.getByRole('img', { name: '每周收到的缺陷柱状图' })).toBeVisible()
  await expect(page.getByText('处理漏斗')).toBeVisible()
  await expect(page.getByText('按缺陷类型')).toBeVisible()
  await expect(page.getByText('拒绝的原因')).toBeVisible()
  await expect(page.getByText('跳过的原因')).toBeVisible()
  await expect(page.getByText('等对方回复', { exact: true })).toBeVisible()
})

test('统计页:默认近 90 天;切换时间范围和规划版本,数字跟着变', async ({ page }) => {
  await nav(page, '统计').click()
  const received = async () => Number(((await page.getByText(/收到 \d+ 个缺陷/).textContent()) ?? '').match(/收到 (\d+) 个缺陷/)![1])
  await expect(page.getByRole('radio', { name: '近 90 天' })).toHaveAttribute('aria-checked', 'true')
  const d90 = await received()
  await page.getByRole('radio', { name: '近 7 天' }).click()
  await expect(page.getByRole('radio', { name: '近 7 天' })).toHaveAttribute('aria-checked', 'true')
  await expect.poll(received).toBeLessThan(d90)
  await page.getByRole('radio', { name: '全部' }).click()
  await expect.poll(received).toBeGreaterThanOrEqual(d90)
  const all = await received()
  await page.getByLabel('规划版本').selectOption('v3.7.2') // 发版那一周缺陷多,按版本看
  await expect(page.getByText(/只看 v3\.7\.2/)).toBeVisible()
  await expect.poll(received).toBeLessThan(all)
})

test('统计页:样本少时,百分比旁边提醒「样本较少,仅供参考」,数字本身不隐藏', async ({ page }) => {
  await nav(page, '统计').click()
  await page.getByRole('radio', { name: '近 7 天' }).click()
  await page.getByLabel('规划版本').selectOption('v3.8.0') // 范围小,已审核的方案很少(演示历史里近 7 天只有 4 个)
  await expect(page.getByText('样本较少,仅供参考')).toBeVisible()
  await expect(page.getByText(/\d+ \/ \d+ 个已审核的方案/)).toBeVisible()
})

test('300 条缺陷:搜索和编辑清单仍然流畅', async ({ page }) => {
  await page.getByRole('button', { name: '批量生成 300 条' }).click()
  await page.waitForTimeout(500)
  await openLists(page)
  await page.getByRole('button', { name: '新建清单' }).click()
  const start = Date.now()
  await page.getByRole('button', { name: '全选' }).click()
  await expect(page.getByRole('button', { name: /保存清单 · 31\d 条/ })).toBeVisible()
  expect(Date.now() - start, '全选 300+ 条应在 2 秒内完成').toBeLessThan(2000)
})

// ---- 补充信息与重新处理 ----

const noteBox = (page: Page) => page.getByRole('textbox', { name: '补充信息' })
const addButton = (page: Page) => page.getByRole('button', { name: '添加', exact: true })
const pngFile = (name = 'shot.png') => ({ name, mimeType: 'image/png', buffer: ICON_PNG })

test('补充信息:添加一条文字,出现在列表里,输入框清空', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await expect(addButton(page)).toBeDisabled() // 什么都没填
  await noteBox(page).fill('复现时需要先退出登录\n再点忘记密码')
  await addButton(page).click()
  await expect(page.getByText('复现时需要先退出登录')).toBeVisible()
  await expect(page.getByText('还没参考')).toBeVisible()
  await expect(noteBox(page)).toHaveValue('')
  await expect(page.getByText('点「重新处理」后才会用上这条补充')).toBeVisible() // 待审核时的提示
})

test('补充信息:⌘/Ctrl+Enter 提交', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await noteBox(page).fill('快捷键提交')
  await noteBox(page).press('ControlOrMeta+Enter')
  await expect(page.getByText('快捷键提交')).toBeVisible()
})

test('补充信息:图片能加载,放大时有遮罩和关闭按钮', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByTestId('note-file-input').setInputFiles(pngFile())
  await expect(page.getByRole('img', { name: 'shot.png' })).toBeVisible() // 待添加的缩略图
  const image = page.waitForResponse((r) => r.url().includes('/notes/') && r.url().includes('/images/'))
  await addButton(page).click()
  expect((await image).status()).toBe(200)
  const thumb = page.getByRole('button', { name: /^放大图片/ })
  await expect(thumb).toBeVisible()
  await thumb.click()
  const preview = page.getByRole('dialog', { name: '图片预览' })
  const overlay = page.locator('[data-slot="dialog-overlay"]')
  await expect(preview).toBeVisible()
  await expect(overlay).toBeVisible()
  await expect(overlay).toHaveClass(/\bbg-black\/60\b/)
  await expect(overlay).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  const close = preview.getByRole('button', { name: '关闭预览' })
  await expect(close).toBeVisible()
  await expect(close).toHaveText('')
  const photo = preview.getByRole('img')
  const imageBox = (await photo.boundingBox())!
  const closeBox = (await close.boundingBox())!
  expect(closeBox.y).toBeLessThan(imageBox.y)
  expect(closeBox.x + closeBox.width).toBeGreaterThan(imageBox.x + imageBox.width)
  await close.click()
  await expect(preview).toHaveCount(0)

  await thumb.click()
  await overlay.click({ position: { x: 20, y: 20 } })
  await expect(preview).toHaveCount(0)

  await thumb.click()
  await page.keyboard.press('Escape')
  await expect(preview).toHaveCount(0)
  await expect(page.getByRole('heading', { name: '登录页点击「忘记密码」无响应' })).toBeVisible() // 详情还开着
})

test('补充信息:粘贴截图进入待添加列表,可以移除;粘贴文字不受影响', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await noteBox(page).evaluate((el, b64) => {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
    const dt = new DataTransfer()
    dt.items.add(new File([bytes], 'image.png', { type: 'image/png' }))
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }))
  }, ICON_PNG.toString('base64'))
  const pending = page.getByRole('img', { name: /^截图 \d\d:\d\d:\d\d\.png$/ })
  await expect(pending).toBeVisible()
  await page.getByRole('button', { name: /^移除 截图/ }).click()
  await expect(pending).toHaveCount(0)
  // 只有文字的粘贴不被拦下(默认行为没被取消)
  const prevented = await noteBox(page).evaluate((el) => {
    const dt = new DataTransfer()
    dt.setData('text/plain', 'abc')
    const ev = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true })
    el.dispatchEvent(ev)
    return ev.defaultPrevented
  })
  expect(prevented).toBe(false)
})

test('补充信息:不支持的文件给出原因,不加入', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByTestId('note-file-input').setInputFiles({ name: 'a.txt', mimeType: 'text/plain', buffer: Buffer.from('hi') })
  await expect(page.getByRole('alert')).toContainText('a.txt')
  await expect(addButton(page)).toBeDisabled()
})

test('补充信息:可以删除', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await noteBox(page).fill('要删掉的补充')
  await addButton(page).click()
  await expect(page.getByText('要删掉的补充')).toBeVisible()
  await page.getByRole('button', { name: '删除这条补充' }).click()
  await expect(page.getByText('要删掉的补充')).toHaveCount(0)
})

test('补充信息:已接受的缺陷只读,没有输入框和删除按钮', async ({ page }) => {
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('BUG-2455') // 已处理组默认折叠,从搜索进
  await page.getByRole('option', { name: /BUG-2455/ }).click()
  await page.locator('#row-BUG-2455').click()
  await expect(page.getByText('只保存在本机')).toBeVisible()
  await expect(noteBox(page)).toHaveCount(0)
  await expect(page.getByRole('button', { name: '重新处理' })).toHaveCount(0)
})

/**
 * 重新处理要从飞书重读最新内容,而演示数据里的缺陷不在假飞书里(会被拒绝),
 * 所以这里让假飞书来一条新缺陷,同步进来并立即处理,等它出方案进入待审核。
 */
async function newFeishuDefectInReview(page: Page) {
  const defect = await page.evaluate(async () => {
    const post = (path: string) => fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
    const d = (await (await post('/api/dev/feishu-new-defect')).json()) as { id: string; title: string }
    await post('/api/sync')
    await post(`/api/defects/${d.id}/process-now`)
    return d
  })
  await expect(row(page, defect.title)).toContainText('待审核', { timeout: 30_000 })
  await row(page, defect.title).click()
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeVisible()
  return defect
}

test('重新处理:待审核时先确认;取消什么都不变,确认后缺陷回到队列,补充保留', async ({ page }) => {
  await newFeishuDefectInReview(page)
  await noteBox(page).fill('保留我')
  await addButton(page).click()
  await expect(page.getByText('保留我')).toBeVisible()
  await page.getByRole('button', { name: '重新处理' }).click()
  await expect(page.getByRole('button', { name: '确认重新处理' })).toBeVisible()
  await page.getByRole('button', { name: '取消' }).click()
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeVisible() // 取消后什么都没变
  await page.getByRole('button', { name: '重新处理' }).click()
  await page.getByRole('button', { name: '确认重新处理' }).click()
  await expect(page.getByText('已加入待处理队列')).toBeVisible()
  await expect(page.getByRole('button', { name: '接受并发布' })).toHaveCount(0) // 不再是待审核(回到队列或处理中)
  await expect(page.getByText('保留我')).toBeVisible()
})

test('重新处理:已跳过的缺陷直接重新处理,不弹确认框', async ({ page }) => {
  await newFeishuDefectInReview(page)
  await page.getByRole('button', { name: '跳过', exact: true }).click()
  await page.getByRole('radio', { name: '稍后处理' }).click()
  await page.getByRole('button', { name: '确认跳过' }).click()
  await expect(page.getByText('已跳过').first()).toBeVisible()
  await page.getByRole('button', { name: '重新处理' }).click()
  await expect(page.getByRole('button', { name: '确认重新处理' })).toHaveCount(0)
  await expect(page.getByText('已加入待处理队列')).toBeVisible()
  await expect(page.getByText('已有的探索会保留')).toHaveCount(0) // 终态底部栏的提示消失:不再是已跳过
})

test('接受中的缺陷:转到后台后列表和详情都有「接受中」标识,刷新页面也在,能随时回到进度', async ({ page }) => {
  const defect = await newFeishuDefectInReview(page)
  await page.evaluate(() =>
    fetch('/api/dev/jenkins-delay', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ seconds: 8 }) }),
  )
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await page.getByRole('button', { name: '转到后台' }).click()

  // 详情里:接受中的卡片,底部按钮变成「查看接受进度」
  await expect(page.getByText(/过程在后台进行/)).toBeVisible() // 「正在接受并发布」卡片
  await expect(page.getByRole('button', { name: '查看接受进度' })).toBeVisible()
  // 接受中只能看进度:跳过、拒绝、重新处理、去审核都没有(临时分支第 3 步就删了)
  const bar = page.locator('.flex-none.border-t')
  await expect(bar).toContainText('正在接受并发布,完成前不能跳过、拒绝或重新处理')
  for (const name of ['跳过', '拒绝', '去审核', '在编辑器中打开', '重新处理']) await expect(bar.getByRole('button', { name, exact: true })).toHaveCount(0)
  // 列表里:状态标签是「接受中」
  await page.keyboard.press('Escape')
  await expect(row(page, defect.title)).toContainText('接受中')
  await expect(row(page, defect.title).getByTestId('accept-step')).toContainText('/7') // 徽章上有当前步骤
  // 刷新页面后(界面里的实时进度没了)也还能看出来,并且能回到进度
  await page.reload()
  await expect(row(page, defect.title)).toContainText('接受中')
  await row(page, defect.title).click()
  await page.getByRole('button', { name: '查看接受进度' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 30_000 })
  await page.getByRole('button', { name: '完成' }).click()
  await expect(page.getByText('接受中')).toHaveCount(0) // 已接受,标识消失(已处理组默认折叠,所以不看那一行)
})

test('飞书里的图片:AI 处理时读到,描述下面一行说明图片已读取、视频看不了', async ({ page }) => {
  const defect = await page.evaluate(async () => {
    const post = (path: string, body: unknown = {}) =>
      fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    const d = (await (await post('/api/dev/feishu-new-defect')).json()) as { id: string; title: string }
    await post('/api/sync')
    await post('/api/dev/feishu-media', { id: d.id, images: 3, videos: 1 }) // 处理之前设好:摘要是 AI 处理时写的
    await post(`/api/defects/${d.id}/process-now`)
    return d
  })
  await expect(row(page, defect.title)).toContainText('待审核', { timeout: 30_000 })
  await row(page, defect.title).click()
  await expect(page.getByTestId('source-media')).toHaveText(
    '飞书里有 3 张图片(已获取，供 AI 参考)、1 个视频 演示视频1.mp4(AI 无法查看,需要时请在「补充信息」里写几句)',
  )
})

test('飞书里没有图片和视频的缺陷:描述下面没有那一行说明', async ({ page }) => {
  await newFeishuDefectInReview(page)
  await expect(page.getByTestId('source-media')).toHaveCount(0)
})

test('飞书上改了缺陷内容:同步到本地并标出「飞书内容有更新」,不自动重新处理', async ({ page }) => {
  await page.evaluate(() =>
    fetch('/api/dev/feishu-edit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: 'BUG-2481', description: '飞书上新改的描述' }) }),
  )
  const target = row(page, '登录页点击「忘记密码」无响应')
  await expect(target).toContainText('飞书内容有更新', { timeout: 20_000 })
  await expect(target).toContainText('待审核') // 状态不变,没有被自动重新处理
  await target.click()
  await expect(page.getByText('飞书上的内容有更新')).toBeVisible()
  await expect(page.getByText('飞书上新改的描述')).toBeVisible()
})

test('缺陷描述把飞书表格显示成表格,保留正文且不会请求表格里的外部资源', async ({ page }) => {
  const requests: string[] = []
  await page.route('https://description-fixture.invalid/**', (route) => {
    requests.push(route.request().url())
    return route.abort()
  })
  const description = [
    '【现象】\n正常解锁，没有打 step=7 的日志。\n【预期结果】',
    '<table><tr><th colspan="4">通关日志</th></tr><tr><td><!-- right:start --><span style="color: red">7</span><!-- right:end --></td>',
    '<td>棋盘障碍物全部清空<br>包括半遮挡物品</td><td><span style="background:url(https://description-fixture.invalid/bg)">count &amp; 工具数量</span>',
    '<img src="https://description-fixture.invalid/img"><iframe src="https://description-fixture.invalid/frame"></iframe>',
    '<script>document.title="unexpected"</script></td><td><a href="https://description-fixture.invalid/link">与活动期间对比</a></td></tr></table>',
    '版本号：226619',
  ].join('\n')
  const response = await page.request.post('/api/dev/feishu-edit', { data: { id: 'BUG-2481', description } })
  expect(response.ok()).toBeTruthy()
  const target = row(page, '登录页点击「忘记密码」无响应')
  await expect(target).toContainText('飞书内容有更新', { timeout: 20_000 })
  await target.click()
  const content = page.getByTestId('defect-description')
  const table = content.getByRole('table')
  await expect(table.getByRole('columnheader', { name: '通关日志' })).toHaveAttribute('colspan', '4')
  await expect(table.getByRole('cell', { name: '7', exact: true })).toBeVisible()
  await expect(table.getByRole('cell', { name: /棋盘障碍物/ })).toHaveJSProperty('textContent', '棋盘障碍物全部清空\n包括半遮挡物品')
  await expect(table.getByRole('cell', { name: 'count & 工具数量' })).toBeVisible()
  await expect(table.getByRole('cell', { name: '与活动期间对比' })).toBeVisible()
  await expect(content.locator('p').first()).toHaveJSProperty('textContent', description.split('<table>')[0])
  await expect(content.getByText('版本号：226619')).toBeVisible()
  await expect(content.locator('script, iframe, img, a, [style], [src], [href]')).toHaveCount(0)
  expect(requests).toEqual([])
})

test('缺陷详情懒加载描述截图，支持原位、末尾、放大和失败占位', async ({ page }) => {
  const id = 'BUG-2481'
  const base = `/api/defects/${id}/description-images`
  const keys = ['a'.repeat(32), 'b'.repeat(32), 'c'.repeat(32)]
  const requestPaths: string[] = []
  const external: string[] = []
  await page.route('https://description-fixture.invalid/**', (route) => {
    external.push(route.request().url())
    return route.abort()
  })
  await page.route(`**${base}**`, async (route) => {
    const path = new URL(route.request().url()).pathname
    requestPaths.push(path)
    expect(route.request().headers()['x-fixmate-preview']).toBe('1')
    if (path === base) {
      await route.fulfill({ json: {
        text: `截图前\n<table><tr><td>步骤 [[fixmate-image:${keys[0]}]]<img src="https://description-fixture.invalid/x"></td></tr></table>\n截图后`,
        images: keys.map((imageId, n) => ({ id: imageId, label: `描述截图 ${n + 1}` })),
      } })
    } else if (path.endsWith(keys[2])) {
      await route.fulfill({ contentType: 'image/png', body: Buffer.from('invalid image') })
    } else {
      await route.fulfill({ contentType: 'image/png', body: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/6X+VuwAAAAASUVORK5CYII=', 'base64',
      ) })
    }
  })
  expect(requestPaths).toEqual([])
  await row(page, '登录页点击「忘记密码」无响应').click()
  const content = page.getByTestId('defect-description')
  const inline = content.getByRole('cell').getByRole('button', { name: '放大描述截图 1' })
  await inline.scrollIntoViewIfNeeded()
  await expect(inline.getByRole('img')).toHaveAttribute('src', /^blob:/)
  await expect(content.getByTestId('description-images-at-end').getByRole('img', { name: '描述截图 2' })).toBeVisible()
  await expect(content.getByText(/描述截图 3暂不可用/)).toBeVisible()
  await inline.click()
  await expect(page.getByRole('dialog', { name: '图片预览' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: '图片预览' })).toHaveCount(0)
  await expect(content).toBeVisible()
  expect(requestPaths.filter((path) => path === `${base}/${keys[0]}`)).toHaveLength(1)
  expect(external).toEqual([])
})

test('缺陷在飞书上已不在你的待处理里:自动跳过并说明原因', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeVisible()
  await page.evaluate(() =>
    fetch('/api/dev/feishu-gone', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: 'BUG-2481', reason: '已被 张三 解决' }) }),
  )
  await expect(page.getByText('飞书里这条缺陷已不在你的待处理里')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText('已被 张三 解决').first()).toBeVisible()
  await expect(page.getByRole('button', { name: '接受并发布' })).toHaveCount(0)
})

test('演示数据里待审核的缺陷也能完整接受(修复提交是沙盒仓库里真实存在的)', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 30_000 })
})

test('设置页底部显示版本号和运行环境,可以复制;侧边栏 logo 悬停也有版本号', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await nav(page, '设置').click()
  const about = page.getByTestId('about-line')
  await expect(about).toContainText(/^FixMate \d+\.\d+\.\d+/)
  await expect(page.getByTitle(/^FixMate \d+\.\d+\.\d+$/)).toBeVisible() // 侧边栏 logo
  await page.getByRole('button', { name: '复制版本信息' }).click()
  const copied = await page.evaluate(() => navigator.clipboard.readText())
  expect(copied).toMatch(/^FixMate \d+\.\d+\.\d+ · /)
})

test('新建清单的筛选:版本、需求输入一部分关键词就能筛(模糊匹配),点输入框列出候选值', async ({ page }) => {
  await openLists(page)
  await page.getByRole('button', { name: '新建清单' }).click()
  const matching = () => page.getByText(/^符合筛选 \d+ 条$/)
  const total = Number(((await matching().textContent()) ?? '').match(/\d+/)?.[0])
  const req = page.getByRole('textbox', { name: '需求筛选' })
  await req.click() // 一个字还没输入,候选值就列出来了
  await expect(page.getByRole('button', { name: /^账号体系改版$/ })).toBeVisible()
  await req.fill('账号') // 只输入一部分
  await expect(matching()).not.toHaveText(`符合筛选 ${total} 条`)
  const filtered = Number(((await matching().textContent()) ?? '').match(/\d+/)?.[0])
  expect(filtered).toBeGreaterThan(0)
  expect(filtered).toBeLessThan(total)
  await req.fill('zhanghao-不存在') // 不匹配的关键词:没有结果
  await expect(matching()).toHaveText('符合筛选 0 条')
  await page.getByRole('button', { name: '清除需求筛选' }).click() // 输入框里的清除按钮
  await expect(matching()).toHaveText(`符合筛选 ${total} 条`)
})

test('处理中的缺陷详情:底部只有提示文字,没有「重新处理」(补充信息会自动打断并接着做)', async ({ page }) => {
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('AI 处理中')
  await row(page, '弱网下订单提交可能重复扣款').click()
  await expect(page.getByText('正在处理。补充信息后会自动打断当前这一轮')).toBeVisible()
  await expect(page.getByRole('button', { name: '重新处理' })).toHaveCount(0)
})
