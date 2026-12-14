import { defineConfig } from '@playwright/test'

const BACKEND_PORT = 8123
const ONBOARDING_BACKEND_PORT = 8124

/**
 * 端到端测试都连真实的 Python 后端:
 * - backend:演示模式(开发模式:真实的 AI 引擎和 git 沙盒仓库,飞书、Jenkins、改代码是假的,有演示数据),验证前后端接口契约
 * - onboarding:未就绪的后端,测首次启动引导
 * - no-backend:指向不存在的后端,确认连不上时界面如实报告,没有偷偷依赖假数据
 */
export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  workers: 1,
  use: { viewport: { width: 1440, height: 900 } },
  projects: [
    { name: 'backend', testMatch: ['smoke.spec.ts', 'accept-failure.spec.ts'], use: { baseURL: 'http://localhost:5197' } },
    { name: 'no-backend', testMatch: 'no-backend.spec.ts', use: { baseURL: 'http://localhost:5198' } },
    // 未就绪的后端(开发模式、不用沙盒):用来测首次启动引导
    { name: 'onboarding', testMatch: 'onboarding.spec.ts', use: { baseURL: 'http://localhost:5196' } },
  ],
  webServer: [
    {
      command: 'npm run dev -- --port 5196 --strictPort',
      url: 'http://localhost:5196',
      reuseExistingServer: true,
      env: { VITE_BACKEND_URL: `http://127.0.0.1:${ONBOARDING_BACKEND_PORT}` },
    },
    {
      // 没有沙盒,所以一开始是未就绪的;每次启动都是全新的数据目录
      command: 'cd ../backend && FIXMATE_DATA_DIR=$(mktemp -d) uv run fixmate run',
      url: `http://127.0.0.1:${ONBOARDING_BACKEND_PORT}/api/setup`,
      reuseExistingServer: false,
      env: {
        FIXMATE_ENV: 'dev',
        FIXMATE_ENGINE: 'graph',
        FIXMATE_SANDBOX: '0',
        FIXMATE_SEED: '0', // 全新的数据库,没有演示数据
        FIXMATE_PORT: String(ONBOARDING_BACKEND_PORT),
      },
    },
    {
      command: 'npm run dev -- --port 5198 --strictPort',
      url: 'http://localhost:5198',
      reuseExistingServer: true,
      env: { VITE_BACKEND_URL: 'http://127.0.0.1:9' },
    },
    {
      command: 'npm run dev -- --port 5197 --strictPort',
      url: 'http://localhost:5197',
      reuseExistingServer: true,
      env: { VITE_BACKEND_URL: `http://127.0.0.1:${BACKEND_PORT}` },
    },
    {
      // 每次启动用全新的临时数据目录,保证从演示数据开始
      command: 'cd ../backend && FIXMATE_DATA_DIR=$(mktemp -d) uv run fixmate run',
      url: `http://127.0.0.1:${BACKEND_PORT}/api/lists`,
      // 后端带着状态,不复用上次遗留的进程,否则可能连到旧代码
      reuseExistingServer: false,
      env: { FIXMATE_ENV: 'dev', FIXMATE_ENGINE: 'graph', FIXMATE_PORT: String(BACKEND_PORT) },
    },
  ],
})
