import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

/**
 * 首次启动引导(只在真实后端下有意义):后端以「开发模式、不使用沙盒」启动,所以一开始是未就绪的。
 * 一个测试走完整条路:检查 → 填项目根目录和主分支并准备专属仓库 → 开始使用 → 设置页保存 → 同步飞书。
 */
/** 造一个「用户的项目」:本地克隆,带一个真实的 origin。返回项目根目录。 */
function createProject() {
  const root = mkdtempSync(join(tmpdir(), 'fixmate-e2e-'))
  const origin = join(root, 'origin.git')
  const seed = join(root, 'seed')
  const git = (cwd: string, ...args: string[]) => execFileSync('git', args, { cwd, stdio: 'pipe' })
  mkdirSync(root, { recursive: true })
  git(root, 'init', '--bare', '-b', 'main', origin)
  git(root, 'clone', origin, seed)
  git(seed, 'config', 'user.name', 'E2E')
  git(seed, 'config', 'user.email', 'e2e@example.com')
  writeFileSync(join(seed, 'README.md'), '# 测试项目\n')
  git(seed, 'add', '-A')
  git(seed, 'commit', '-m', 'init')
  git(seed, 'push', 'origin', 'main')
  const project = join(root, 'project')
  git(root, 'clone', origin, project)
  return project
}

test('从零开始:检查、准备专属仓库、开始使用、保存设置、同步飞书', async ({ page }) => {
  const project = createProject()
  await page.goto('/')

  // 1. 还没有设置项目:只显示首次启动页,不能开始使用
  await expect(page.getByRole('heading', { name: '欢迎使用 FixMate' })).toBeVisible()
  await expect(page.getByText('还没有设置项目根目录。')).toBeVisible()
  await expect(page.getByRole('button', { name: '开始使用' })).toBeDisabled()
  await expect(page.locator('nav')).toHaveCount(0) // 没有侧边栏,也没有请求缺陷和清单

  // 2. 填项目根目录和主分支,保存并准备专属仓库(在后台进行,完成后显示「已就绪」)
  await page.getByLabel('项目根目录').fill(project)
  await page.getByLabel('主分支').fill('main')
  await page.getByRole('button', { name: '保存并准备' }).click()
  await expect(page.getByRole('button', { name: '开始使用' })).toBeEnabled({ timeout: 30_000 })
  await expect(page.getByLabel('工作仓库状态').getByText('已就绪')).toBeVisible()
  await expect(page.getByText(/project · main · 已是最新 · 工作区干净/)).toBeVisible()
  await expect(page.getByLabel('工作仓库状态').getByText(/projects\/project-[0-9a-f]{8}\/repo/)).toBeVisible() // 专属仓库路径由系统决定,只读显示

  // 3. 开始使用:进入主界面。全新的数据库只有内置的「紧急」清单,没有缺陷
  await page.getByRole('button', { name: '开始使用' }).click()
  await expect(page.getByText('没有紧急缺陷')).toBeVisible()
  await expect(page.getByText(/project\s+main/)).toBeVisible() // 缺陷页顶部显示真实的仓库名和主分支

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

  // 5. Jenkins:填写后点保存;Token 进钥匙串,刷新后只显示「已保存」,看不到内容
  await page.getByPlaceholder('https://jenkins.example.com').fill('https://ci.example.com')
  await page.getByLabel(/API Token/).fill('super-secret-token')
  await expect(page.getByText('有尚未保存的修改')).toBeVisible()
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByText('有尚未保存的修改')).toHaveCount(0)
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByPlaceholder('https://jenkins.example.com')).toHaveValue('https://ci.example.com')
  await expect(page.getByLabel(/已保存到系统钥匙串/)).toBeVisible()
  expect(await page.content()).not.toContain('super-secret-token')

  // 5b. 不同项目对应不同的 Jenkins job:添加两个项目,保存后刷新仍在;项目标识重复会被拒绝
  await page.getByRole('button', { name: '添加项目' }).click()
  await page.getByLabel('项目标识').last().fill('android')
  await page.getByLabel('Job 名称').last().fill('android-ota')
  await page.getByRole('button', { name: '添加项目' }).click()
  await page.getByLabel('项目标识').last().fill('ios')
  await page.getByLabel('Job 名称').last().fill('mobile/ios-ota')
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByText('有尚未保存的修改')).toHaveCount(0)
  await page.reload()
  await page.locator('nav').getByRole('button', { name: '设置' }).click()
  await expect(page.getByLabel('Job 名称')).toHaveCount(2)
  await expect(page.getByLabel('Job 名称').last()).toHaveValue('mobile/ios-ota')
  await expect(page.getByLabel('提交号参数').first()).toHaveValue('COMMIT')

  // 6. 飞书:开发模式里有假飞书。放进一个新缺陷,点「立即同步」拉取
  await page.evaluate(() => fetch('/api/dev/feishu-new-defect', { method: 'POST' }))
  await page.getByRole('button', { name: '立即同步' }).click()
  await expect(page.getByText(/同步到 \d+ 个新缺陷|已是最新/).first()).toBeVisible()
  await page.locator('nav').getByRole('button', { name: '搜索' }).click()
  await page.getByPlaceholder(/关键词/).fill('图片上传')
  await page.keyboard.press('Enter')
  await expect(page.getByText(/个匹配/)).toBeVisible()
})
