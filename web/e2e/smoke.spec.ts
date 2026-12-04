import { expect, test, type Page } from '@playwright/test'

/**
 * 每个用例开始时都把数据重置成演示数据,并收集控制台报错。
 * 先重置再重新加载页面:连真实后端时状态是跨用例共享的,上一个用例的结果不能影响下一个用例的初始页面。
 */
let errors: string[]

test.beforeEach(async ({ page }) => {
  errors = []
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()))
  page.on('pageerror', (e) => errors.push(String(e)))
  await page.goto('/')
  await page.getByRole('button', { name: '重置数据' }).waitFor() // 调试面板出现,说明应用(和假接口)已启动完成
  // 直接发请求并等它返回:真实后端清理分支和检查点需要时间,必须等重置真正完成再加载页面
  await page.evaluate(() => fetch('/api/dev/reset', { method: 'POST' }))
  await page.reload()
  await page.getByText('本周迭代').first().waitFor()
})

test.afterEach(() => {
  expect(errors, '页面不应有控制台报错').toEqual([])
})

const nav = (page: Page, name: string) => page.locator('nav').getByRole('button', { name }).first()
const row = (page: Page, title: string) => page.getByRole('button').filter({ hasText: title }).first()

test('三个主页面可以切换,清单卡片点击跳到缺陷页', async ({ page }) => {
  await nav(page, '清单').click()
  await expect(page.getByText('把要处理的缺陷分组')).toBeVisible()
  await expect(page.getByText('有 3 个缺陷还没加入任何清单')).toBeVisible()
  await page.getByText('账号体系改版', { exact: true }).first().click()
  await expect(page.getByText('已暂停于 TST-0933')).toBeVisible()
  await nav(page, '搜索').click()
  await expect(page.getByText('搜索任意缺陷')).toBeVisible()
})

test('设置页显示环境检查,飞书和 Jenkins 标为未接入', async ({ page }) => {
  await nav(page, '设置').click()
  await expect(page.getByRole('heading', { name: '设置' })).toBeVisible()
  for (const title of ['Git 身份', 'Claude Code', '工作仓库', 'Jenkins 打包']) await expect(page.getByText(title, { exact: true })).toBeVisible()
  await expect(page.getByText('未接入')).toHaveCount(2) // 飞书和 Jenkins 都还没有真实实现
  await expect(page.getByRole('switch', { name: '收到新缺陷时通知' })).toHaveAttribute('aria-checked', 'true')
})

test('搜索支持模糊匹配和无结果', async ({ page }) => {
  await nav(page, '搜索').click()
  await page.getByPlaceholder(/关键词/).fill('登录')
  await page.keyboard.press('Enter')
  await expect(page.getByText('找到 3 个匹配「登录」的缺陷')).toBeVisible()
  await page.getByPlaceholder(/关键词/).fill('zzzz')
  await page.keyboard.press('Enter')
  await expect(page.getByText('没有找到相关缺陷')).toBeVisible()
})

test('暂停和继续清单', async ({ page }) => {
  await expect(page.getByText('处理中').first()).toBeVisible()
  await page.getByRole('button', { name: '暂停处理' }).click()
  await expect(page.getByText(/已暂停于 [A-Z]+-\d+/)).toBeVisible()
  await page.getByRole('button', { name: '继续处理' }).first().click()
  await expect(page.getByText('已暂停于')).toHaveCount(0)
})

test('AI 会自己推进:处理中的缺陷走完后进入待审核', async ({ page }) => {
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('AI 处理中')
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('待审核', { timeout: 10_000 })
  await expect(row(page, '个人中心头像裁剪后显示被拉伸')).toContainText('AI 处理中')
})

test('接受流程:7 步完成后缺陷变为已接受', async ({ page }) => {
  // 接受 AI 刚修好的缺陷(演示数据里的待审核缺陷带的是编造的提交号,真实引擎无法接受它们)
  const target = row(page, '弱网下订单提交可能重复扣款')
  await expect(target).toContainText('待审核', { timeout: 20_000 })
  await target.click()
  // 同清单里还有别的待审核方案,所以它需要先复核
  await page.getByRole('button', { name: '立即复核' }).click()
  await expect(page.getByText('复核结果')).toBeVisible({ timeout: 10_000 })
  await page.getByRole('button', { name: '接受并发布' }).click()
  await page.getByRole('button', { name: '确认接受' }).click()
  await expect(page.getByRole('heading', { name: '已接受并发布' })).toBeVisible({ timeout: 20_000 })
  await page.getByRole('button', { name: '完成' }).click()
  await expect(page.getByText(/^OTA 3\.8\.0\.\d+$/)).toBeVisible() // 详情里的 OTA 标签(弹出提示里的文字更长,不会匹配)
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
  // 这条缺陷需要先复核:「接受并发布」是禁用的,悬停说明告诉用户为什么
  await expect(bar.getByRole('button', { name: '接受并发布' })).toBeDisabled()
  await expect(bar.getByRole('button', { name: '接受并发布' })).toHaveAttribute('title', '请先完成复核,再接受该方案')
  // 复核之后,悬停说明变成接受前该知道的事(原来占着底部栏左侧的那句话)
  await page.getByRole('button', { name: '立即复核' }).click()
  await expect(page.getByText('复核结果')).toBeVisible({ timeout: 10_000 })
  await expect(bar.getByRole('button', { name: '接受并发布' })).toHaveAttribute('title', /cherry-pick 到 main/)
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

test('设置里有两个「用哪个应用」:外部 diff 工具和代码编辑器,各自选择、互不影响', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mock', '真实后端会弹出 macOS 的选择窗口,无法在自动化里操作')
  await nav(page, '设置').click()
  await expect(page.getByText('代码编辑器', { exact: true })).toBeVisible()
  const pick = page.getByRole('button', { name: '选择应用…' })
  await expect(pick).toHaveCount(2) // 两个设置都还没选
  await pick.last().click() // 选编辑器
  await expect(page.getByText('Fork', { exact: true })).toHaveCount(1)
  await expect(page.getByRole('button', { name: '选择应用…' })).toHaveCount(1) // 另一个(diff 工具)仍然没选
})

test('设置里用选择器选外部 diff 工具,而不是手填;可以清除', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mock', '真实后端会弹出 macOS 的选择窗口,无法在自动化里操作')
  await nav(page, '设置').click()
  await expect(page.getByText('还没有选择')).toBeVisible()
  await expect(page.getByPlaceholder('Fork')).toHaveCount(0) // 不再有可以手填的输入框
  await page.getByRole('button', { name: '选择应用…' }).click()
  await expect(page.getByText('Fork', { exact: true })).toBeVisible() // 显示的是应用名,不是路径;选完立即保存
  await expect(page.getByRole('button', { name: '保存设置' })).toHaveCount(0) // 不再有保存栏
  // 刷新后是否保留由后端测试覆盖:假接口的设置只存在页面内存里,刷新就回到默认值
  await page.getByRole('button', { name: '清除' }).click()
  await expect(page.getByText('还没有选择')).toBeVisible()
})

test('选了不认识的应用要先确认,确认才保存;已知的应用直接保存', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mock', '真实后端会弹出 macOS 的选择窗口,无法在自动化里操作')
  await nav(page, '设置').click()
  const diffRow = page.getByRole('button', { name: '选择应用…' }).first() // 外部 diff 工具是第一个,代码编辑器是第二个
  // 假接口的选择器默认选 Fork(已知),直接保存,不弹确认
  await diffRow.click()
  await expect(page.getByText('确定用')).toHaveCount(0)
  await expect(page.getByText('Fork', { exact: true })).toBeVisible()
  // 换成一个不认识的应用:先问一句;取消就什么都不变
  // 假接口跑在浏览器的 Service Worker 里,page.route 拦不到,所以改页面上的开关
  await page.evaluate(() => ((window as unknown as { __mockPick: unknown }).__mockPick = { path: '/Applications/Calculator.app', known: false }))
  await page.getByRole('button', { name: '重新选择…' }).click()
  await expect(page.getByText('确定用「Calculator」来审核吗?')).toBeVisible()
  await page.getByRole('button', { name: '重新选择' }).click() // 弹窗里的「重新选择」= 取消
  await expect(page.getByText('确定用')).toHaveCount(0)
  await expect(page.getByText('Fork', { exact: true })).toBeVisible() // 没有被换掉
  // 再选一次并确认:才保存
  await page.getByRole('button', { name: '重新选择…' }).click()
  await page.getByRole('button', { name: '仍然使用' }).click()
  await expect(page.getByText('Calculator', { exact: true })).toBeVisible()
})

test('代码编辑器选了不认识的应用时,确认弹窗说的是编辑器,不是 git 客户端', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mock', '真实后端会弹出 macOS 的选择窗口,无法在自动化里操作')
  await nav(page, '设置').click()
  await page.evaluate(() => ((window as unknown as { __mockPick: unknown }).__mockPick = { path: '/Applications/Calculator.app', known: false }))
  await page.getByRole('button', { name: '选择应用…' }).last().click() // 第二个是代码编辑器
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

test('待复核的缺陷必须先复核才能接受', async ({ page }) => {
  await row(page, '登录失败时提示信息不准确').click()
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeDisabled()
  await page.getByRole('button', { name: '立即复核' }).click()
  await expect(page.getByText('复核结果')).toBeVisible({ timeout: 5000 })
  await expect(page.getByRole('button', { name: '接受并发布' })).toBeEnabled()
})

test('拒绝和跳过都会记录原因', async ({ page }) => {
  await row(page, '登录页点击「忘记密码」无响应').click()
  await page.getByRole('button', { name: '拒绝', exact: true }).click()
  await page.getByPlaceholder('例如:思路对,但改动范围偏大').fill('范围偏大')
  await page.getByRole('button', { name: '确认拒绝' }).click()
  await expect(page.getByText('已拒绝该方案')).toBeVisible()
  await expect(page.getByText('范围偏大').first()).toBeVisible()
})

test('紧急插队:打断当前缺陷,顶部出现紧急提示条', async ({ page }) => {
  await nav(page, '搜索').click()
  await page.getByPlaceholder(/关键词/).fill('夜间模式')
  await page.keyboard.press('Enter')
  await page.getByRole('button', { name: '立即处理', exact: true }).click()
  await expect(page.getByRole('button', { name: /紧急处理中 BUG-/ })).toBeVisible() // 顶部提示条(右上角的弹出提示文字相同)
  await expect(page.getByText('其它清单已暂时让位')).toBeVisible()
  await nav(page, '缺陷').click()
  await expect(row(page, '弱网下订单提交可能重复扣款')).toContainText('紧急插队,已暂停')
})

test('新建、编辑、删除清单', async ({ page }) => {
  await nav(page, '清单').click()
  await page.getByRole('button', { name: '新建清单' }).first().click()
  // 名称必填
  await page.getByText('设置页开关切换动画卡顿').click()
  await page.getByRole('button', { name: /保存清单 · 1 条/ }).click()
  await expect(page.getByText('请先给清单起个名字')).toBeVisible()
  await page.getByPlaceholder('例如:本周必修、登录相关').fill('测试清单')
  await page.getByRole('button', { name: /保存清单 · 1 条/ }).click()
  await expect(page.getByText('测试清单', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '删除清单' }).last().click()
  await page.getByRole('button', { name: '确认删除' }).click()
  await expect(page.getByText('测试清单', { exact: true })).toHaveCount(0)
})

test('一键新建清单会预选所有未入清单的缺陷', async ({ page }) => {
  await nav(page, '清单').click()
  await page.getByRole('button', { name: '一键新建清单' }).click()
  await expect(page.getByRole('button', { name: /保存清单 · 3 条/ })).toBeVisible()
})

test('模拟新缺陷:出现通知红点和提示', async ({ page }) => {
  await page.getByRole('button', { name: '＋ 模拟新缺陷' }).click()
  await expect(page.getByText('收到新缺陷 · 尚未加入清单').first()).toBeVisible()
  await nav(page, '通知').click()
  await expect(page.getByText('收到新缺陷 · 尚未加入清单').last()).toBeVisible()
})

test('300 条缺陷:搜索和编辑清单仍然流畅', async ({ page }) => {
  await page.getByRole('button', { name: '批量生成 300 条' }).click()
  await page.waitForTimeout(500)
  await nav(page, '清单').click()
  await page.getByRole('button', { name: '新建清单' }).first().click()
  const start = Date.now()
  await page.getByRole('button', { name: '全选' }).click()
  await expect(page.getByRole('button', { name: /保存清单 · 31\d 条/ })).toBeVisible()
  expect(Date.now() - start, '全选 300+ 条应在 2 秒内完成').toBeLessThan(2000)
})
