import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

/**
 * 首次启动引导(只在真实后端下有意义):后端以「开发模式、不使用沙盒」启动,所以一开始是未就绪的。
 * 一个测试走完整条路:检查 → 配置两个 Git 项目并检查各自的工作仓库 → 开始使用 → 设置页保存 → 同步飞书。
 */
/** 造一个「用户的项目」:本地克隆,带一个真实的 origin。返回项目根目录。 */
function createProject() {
  const root = mkdtempSync(join(tmpdir(), 'fixmate-e2e-'))
  const origin = join(root, 'origin.git')
  const seed = join(root, 'seed')
  const git = (cwd: string, ...args: string[]) => execFileSync('git', args, { cwd, stdio: 'pipe' })
  git(root, 'init', '--bare', '-b', 'main', origin)
  git(root, 'clone', origin, seed)
  git(seed, 'config', 'user.name', 'E2E')
  git(seed, 'config', 'user.email', 'e2e@example.com')
  git(seed, 'config', 'commit.gpgsign', 'false')
  writeFileSync(join(seed, 'README.md'), '# 测试项目\n')
  git(seed, 'add', '-A')
  git(seed, 'commit', '-m', 'init')
  git(seed, 'push', 'origin', 'main')
  const project = join(root, 'project')
  git(root, 'clone', origin, project)
  return { project, root, addReleaseBranch: () => git(seed, 'push', 'origin', 'main:refs/heads/release/weekly') }
}

let projectRoot: string | undefined

test('从零开始:检查、准备多个项目、开始使用、保存设置、同步飞书', async ({ page }) => {
  const { project, root, addReleaseBranch } = createProject()
  projectRoot = root
  // CI 不弹真实系统窗口:模拟系统选择器的返回,仓库保存和准备仍走真实后端。
  let picked: string | null = project
  await page.route('**/api/setup/pick-project-dir', (route) => route.fulfill({ json: { path: picked } }))
  await page.goto('/')

  // 1. 还没有设置项目:只显示首次启动页,不能开始使用
  await expect(page.getByRole('heading', { name: '欢迎使用 FixMate' })).toBeVisible()
  await expect(page.getByText(/还没有配置 Git 项目/)).toBeVisible()
  await expect(page.getByLabel('项目根目录')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '开始使用' })).toBeDisabled()
  await expect(page.locator('nav')).toHaveCount(0) // 没有侧边栏,也没有请求缺陷和清单

  await expect(page.getByText(/还需要:.*项目/)).toBeVisible() // 灰着的按钮说明还缺什么

  // 1b. 飞书和 Jenkins 在引导页就能填,不用先开始使用;填完立即保存
  await page.getByLabel('飞书空间(名称或 key)').fill('TP项目管理测试')
  await page.getByLabel('飞书空间(名称或 key)').blur()
  await expect(page.getByLabel('已保存', { exact: true })).toBeVisible()
  await page.getByPlaceholder('https://jenkins.example.com').fill('https://onboard.example.com')
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT' && r.ok()),
    page.getByPlaceholder('https://jenkins.example.com').blur(),
  ])
  await page.reload()
  await expect(page.getByPlaceholder('https://jenkins.example.com')).toHaveValue('https://onboard.example.com')
  await expect(page.getByLabel('飞书空间(名称或 key)')).toHaveValue('TP项目管理测试')

  // 2. 配置第一个项目。三项填完才能保存;之后按项目显示后台准备结果。
  const addGit = page.getByRole('button', { name: '添加 Git 项目' })
  await addGit.click()
  const draft = page.getByRole('form', { name: '新增 Git 项目' })
  const draftSave = draft.getByRole('button', { name: '保存并准备' })
  await draft.getByLabel('项目名称').fill('android')
  const directory = draft.getByRole('textbox', { name: '项目根目录' })
  await expect(directory).not.toBeEditable()
  const choose = draft.getByRole('button', { name: '选择目录…' })
  await choose.click()
  await expect(directory).toHaveValue(project)
  picked = null
  await choose.click()
  await expect(choose).toBeEnabled() // 取消不覆盖已选草稿
  await expect(directory).toHaveValue(project)
  const beforeSave = await (await page.request.get('/api/setup')).json()
  expect(beforeSave.settings.projects).toEqual([]) // 选择后不自动保存
  picked = project
  await expect(draftSave).toBeDisabled()
  await draft.getByLabel('主分支').fill('main')
  await draftSave.click()
  await expect(page.getByRole('button', { name: '开始使用' })).toBeEnabled({ timeout: 30_000 })
  const android = page.getByRole('form', { name: 'Git 项目 android', exact: true })
  const androidStatus = android.getByLabel('工作仓库状态')
  const repoPath = (row: typeof android) => row.getByLabel('工作仓库状态').locator('dd').first()
  await expect(androidStatus.getByText('已就绪', { exact: true })).toBeVisible()
  await expect(androidStatus.getByText(/project · main/)).toBeVisible()
  await expect(repoPath(android)).toContainText(/projects\/.+\/repo$/)

  // 2b. 已保存的项目临时清空一个字段,不会把这个项目从存储中移除。
  await android.getByLabel('主分支').fill('')
  await expect(android.getByRole('button', { name: '保存并准备' })).toBeDisabled()
  await addGit.click()
  await draft.getByLabel('项目名称').fill('android-release')
  await choose.click()
  await expect(directory).toHaveValue(project)
  await draft.getByLabel('主分支').fill('release/weekly')
  await draftSave.click()
  const release = page.getByRole('form', { name: 'Git 项目 android-release', exact: true })
  const releaseStatus = release.getByLabel('工作仓库状态')
  await expect(releaseStatus.getByText('准备失败', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(releaseStatus.getByText(/release\/weekly/).first()).toBeVisible()
  await expect(androidStatus.getByText('已就绪', { exact: true })).toBeVisible()
  await expect(android.getByLabel('主分支')).toHaveValue('') // 别行保存不覆盖当前草稿
  await expect(page.getByRole('button', { name: '开始使用' })).toBeEnabled() // 有一个就绪即可

  // 3. 开始使用:进入主界面。全新的数据库没有缺陷,只计就绪的项目。
  await page.getByRole('button', { name: '开始使用' }).click()
  await expect(page.getByText('没有待处理的缺陷')).toBeVisible()
  await expect(page.getByText('1 个 Git 项目已就绪')).toBeVisible()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(android.getByLabel('主分支')).toHaveValue('main') // 草稿未保存
  addReleaseBranch()
  const prepared = page.waitForRequest((r) => r.url().endsWith('/api/setup/workspace/prepare') && r.method() === 'POST')
  await release.getByRole('button', { name: '重试准备' }).click()
  const prepBody = (await prepared).postDataJSON() as { projectId: string }
  const setup = await (await page.request.get('/api/setup')).json() as { settings: { projects: { id: string; name: string }[] } }
  expect(prepBody).toEqual({ projectId: setup.settings.projects.find((p) => p.name === 'android-release')?.id })
  await expect(releaseStatus.getByText('已就绪', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(repoPath(android)).not.toHaveText(await repoPath(release).innerText()) // 同仓库的不同分支不是同一个工作仓库

  // 4. 设置页:通知开关即时生效,刷新后仍然保持
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByRole('heading', { name: '设置' })).toBeVisible()
  const newDefectSwitch = page.getByRole('switch', { name: '收到新缺陷时通知' })
  await expect(newDefectSwitch).toHaveAttribute('aria-checked', 'true')
  await newDefectSwitch.click()
  await expect(newDefectSwitch).toHaveAttribute('aria-checked', 'false')
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByRole('switch', { name: '收到新缺陷时通知' })).toHaveAttribute('aria-checked', 'false')

  // 4b. 自动保存失败时:输入框标红、显示原因,用户输入的值保持不变;改对后回车保存
  const budget = page.getByRole('spinbutton', { name: '判断费用上限(美元)' })
  await budget.fill('0') // 后端:费用上限必须大于 0
  await budget.blur()
  await expect(page.getByText('费用上限必须大于 0')).toBeVisible()
  await expect(budget).toHaveAttribute('aria-invalid', 'true')
  await expect(budget).toHaveValue('0') // 值保持用户输入的,不回退,方便接着改
  await budget.fill('0.7')
  await budget.press('Enter') // 回车和失焦走同一条路
  await expect(page.getByLabel('已保存', { exact: true })).toBeVisible()
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByRole('spinbutton', { name: '判断费用上限(美元)' })).toHaveValue('0.7')

  // 5. Jenkins:填完离开输入框就自动保存,没有「保存」按钮;Token 进钥匙串,刷新后只显示「已保存」,看不到内容
  await expect(page.getByRole('button', { name: '保存设置' })).toHaveCount(0)
  await page.getByPlaceholder('https://jenkins.example.com').fill('https://ci.example.com')
  await page.getByPlaceholder('https://jenkins.example.com').blur()
  await expect(page.getByLabel('已保存', { exact: true })).toBeVisible() // 输入框旁边的对勾
  await page.getByLabel(/API Token/).fill('super-secret-token')
  await page.getByLabel(/API Token/).blur()
  await expect(page.getByLabel(/已保存到系统钥匙串/)).toBeVisible()
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByPlaceholder('https://jenkins.example.com')).toHaveValue('https://ci.example.com')
  await expect(page.getByLabel(/已保存到系统钥匙串/)).toBeVisible()
  expect(await page.content()).not.toContain('super-secret-token')

  // 5b. 不同项目对应不同的 Jenkins job:添加两个项目,刷新后仍在。
  //     新加的空行只在页面上,标识和 job 都填完才保存(后端要求两项都有);填到一半时不能报错
  await page.getByRole('button', { name: '添加项目' }).click()
  await page.getByLabel('项目标识').last().fill('android')
  await page.getByLabel('项目标识').last().blur() // 只填了标识:不保存,也不报错
  await expect(page.getByText('每个 Jenkins 项目都要填写')).toHaveCount(0)
  await page.getByLabel('Job 名称').last().fill('android-ota')
  const savedJob = (job: string) => page.waitForResponse((r) => r.url().endsWith('/api/settings') && r.request().method() === 'PUT'
    && r.ok() && JSON.stringify(r.request().postDataJSON().settings.jenkinsProjects).includes(job))
  await Promise.all([savedJob('android-ota'), page.getByLabel('Job 名称').last().blur()]) // 两项都填了:保存
  await expect(page.getByLabel('已保存', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '添加项目' }).click()
  await page.getByLabel('项目标识').last().fill('ios')
  await page.getByLabel('项目标识').last().blur()
  await page.getByLabel('Job 名称').last().fill('mobile/ios-ota')
  await Promise.all([
    savedJob('mobile/ios-ota'),
    page.getByLabel('Job 名称').last().blur(),
  ])
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByLabel('Job 名称')).toHaveCount(2)
  await expect(page.getByLabel('Job 名称').last()).toHaveValue('mobile/ios-ota')
  await expect(page.getByLabel('提交号参数').first()).toHaveValue('') // 默认留空:不传参数,由 job 自己拉最新代码

  // 6. 飞书:开发模式里有假飞书。放进一个新缺陷,点「立即同步」拉取
  await page.evaluate(() => fetch('/api/dev/feishu-new-defect', { method: 'POST' }))
  await page.getByRole('button', { name: '立即同步' }).click()
  await expect(page.getByText(/同步到 \d+ 个新缺陷|已是最新/).first()).toBeVisible()
  await page.locator('nav').getByRole('button', { name: '缺陷' }).click()
  await page.getByRole('combobox', { name: '搜索缺陷' }).fill('图片上传')
  await expect(page.getByRole('listbox', { name: '匹配的缺陷' }).getByRole('option').first()).toBeVisible()
  await page.getByRole('combobox', { name: '搜索缺陷' }).press('Escape')
  const projects = page.getByRole('combobox', { name: '筛选项目' })
  await projects.selectOption({ label: 'android-release' })
  await expect(page.getByText('没有符合项目筛选的缺陷')).toBeVisible()
  await projects.selectOption({ label: '未标明项目' })
  await expect(page.getByText('没有符合项目筛选的缺陷')).toHaveCount(0)
  await expect(page.getByText('2 个 Git 项目已就绪')).toBeVisible()

  // 7. 修改一行保留项目 ID；移除需明确确认，仍保留另一项目。
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await release.getByLabel('项目名称').fill('android-weekly')
  await release.getByRole('button', { name: '保存并准备' }).click()
  const weekly = page.getByRole('form', { name: 'Git 项目 android-weekly', exact: true })
  await expect(weekly.getByLabel('工作仓库状态').getByText('已就绪', { exact: true })).toBeVisible()
  const afterEdit = await (await page.request.get('/api/setup')).json() as typeof setup
  expect(afterEdit.settings.projects.find((p) => p.name === 'android-weekly')?.id).toBe(prepBody.projectId)

  await weekly.getByRole('button', { name: '移除项目' }).click()
  const remove = page.getByRole('dialog', { name: '移除 Git 项目「android-weekly」？' })
  await remove.getByRole('button', { name: '取消' }).click()
  await expect(weekly).toBeVisible()
  await weekly.getByRole('button', { name: '移除项目' }).click()
  await remove.getByRole('button', { name: '确认移除' }).click()
  await expect(weekly).toHaveCount(0)
  await expect(androidStatus.getByText('已就绪', { exact: true })).toBeVisible()
})

test.afterEach(() => {
  if (projectRoot) rmSync(projectRoot, { recursive: true, force: true })
})
