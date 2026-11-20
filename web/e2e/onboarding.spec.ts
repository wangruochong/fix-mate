import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

/**
 * 首次启动引导(只在真实后端下有意义):后端以「开发模式、不使用沙盒」启动,所以一开始是未就绪的。
 * 一个测试走完整条路:检查 → 填远端地址并克隆 → 开始使用 → 设置页保存 → 同步飞书。
 */
function createRemote() {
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
  return origin
}

test('从零开始:检查、克隆专用仓库、开始使用、保存设置、同步飞书', async ({ page }) => {
  const remote = createRemote()
  await page.goto('/')

  // 1. 还没有配置仓库:只显示首次启动页,不能开始使用
  await expect(page.getByRole('heading', { name: '欢迎使用 FixMate' })).toBeVisible()
  await expect(page.getByText('还没有设置工作仓库')).toBeVisible()
  await expect(page.getByRole('button', { name: '开始使用' })).toBeDisabled()
  await expect(page.locator('nav')).toHaveCount(0) // 没有侧边栏,也没有请求缺陷和清单

  // 2. 填远端地址,克隆专用仓库
  await page.getByLabel('项目远端地址').fill(remote)
  await page.getByRole('button', { name: '克隆专用仓库' }).click()
  await expect(page.getByRole('button', { name: '开始使用' })).toBeEnabled({ timeout: 30_000 })
  await expect(page.getByText(/repo · main · 工作区干净/)).toBeVisible()

  // 3. 开始使用:进入主界面。全新的数据库只有内置的「紧急」清单,没有缺陷
  await page.getByRole('button', { name: '开始使用' }).click()
  await expect(page.getByText('没有紧急缺陷')).toBeVisible()
  await expect(page.getByText(/repo\s+main/)).toBeVisible() // 缺陷页顶部显示真实的仓库名和主分支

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

  // 6. 飞书:开发模式里有假飞书。放进一个新缺陷,点「立即同步」拉取
  await page.evaluate(() => fetch('/api/dev/feishu-new-defect', { method: 'POST' }))
  await page.getByRole('button', { name: '立即同步' }).click()
  await expect(page.getByText(/同步到 \d+ 个新缺陷|已是最新/).first()).toBeVisible()
  await page.locator('nav').getByRole('button', { name: '搜索' }).click()
  await page.getByPlaceholder(/关键词/).fill('图片上传')
  await page.keyboard.press('Enter')
  await expect(page.getByText(/个匹配/)).toBeVisible()
})
