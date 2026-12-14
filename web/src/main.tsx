import { QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { connectEvents } from './api/events'
import { queryClient } from './api/queryClient'
import { startPresence } from './lib/presence'

/** 界面主题跟随系统的深浅色设置。 */
function followSystemTheme() {
  const media = window.matchMedia('(prefers-color-scheme: dark)')
  const apply = () => document.documentElement.classList.toggle('dark', media.matches)
  apply()
  media.addEventListener('change', apply)
}

async function bootstrap() {
  followSystemTheme()
  connectEvents()
  startPresence() // 报告窗口前后台和浏览器授权,后端据此决定要不要自己发系统通知
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <App />
      </QueryClientProvider>
    </StrictMode>,
  )
}

void bootstrap()
