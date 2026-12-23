import type { SourceMediaInfo } from '@/types/defect'

const MIN = 60_000

/** 相对时间:刚刚、N 分钟前、N 小时前、昨天、N 天前。 */
/**
 * 缺陷在飞书项目里的页面地址。飞书的缺陷类型是 issue,编号是纯数字(FixMate 里叫 BUG-<数字>)。
 * 不是从飞书导入的缺陷(比如开发模式的演示数据)、或者还没连上飞书(拿不到网址前缀)时返回 null,
 * 界面就不显示「在飞书中打开」,而不是跳到一个 404 页。
 */
export function feishuDefectUrl(feishuUrl: string, defectId: string): string | null {
  const m = /^BUG-(\d+)$/.exec(defectId)
  if (!feishuUrl || !m) return null
  return `${feishuUrl.replace(/\/+$/, '')}/issue/detail/${m[1]}`
}

/**
 * 飞书缺陷里的图片和视频的一行说明(缺陷描述下面)。没有图片、视频,也没有失败、超限的就返回 null(什么都不显示)。
 * 图片已获取,不代表 AI 逐张看过;视频 AI 看不了,提醒处理人需要时在「补充信息」里写几句。
 */
export function sourceMediaText(info: SourceMediaInfo | undefined): string | null {
  if (!info) return null
  const found: string[] = []
  if (info.images > 0) found.push(`${info.images} 张图片(已获取，供 AI 参考)`)
  if (info.videos.length > 0) {
    found.push(`${info.videos.length} 个视频 ${info.videos.join('、')}(AI 无法查看,需要时请在「补充信息」里写几句)`)
  }
  const notes: string[] = []
  if (info.failed > 0) notes.push(`${info.failed} 张下载失败`)
  if (info.skipped > 0) notes.push(`已有 ${info.skipped} 张超出数量上限未读取`)
  const parts = [found.length > 0 ? `飞书里有 ${found.join('、')}` : '', ...notes].filter(Boolean)
  if (parts.length === 0) return null
  return found.length > 0 ? parts.join('。') : `飞书里的图片:${parts.join('。')}`
}

/** 是不是一个 .app 路径。只有这种才有图标可读;旧设置里手填的应用名没有,不用去请求。 */
export const isAppPath = (path: string) => /^\/.+\.app\/?$/i.test(path)

/** 应用的显示名:`/Applications/Fork.app` 显示成 `Fork`。不是 .app 路径(旧设置里手填的应用名)就原样显示。 */
export function appName(path: string): string {
  const last = path.replace(/\/+$/, '').split('/').pop() ?? ''
  return last.replace(/\.app$/i, '') || path
}

export function timeAgo(iso: string, now = Date.now()) {
  const diff = now - new Date(iso).getTime()
  if (diff < MIN) return '刚刚'
  if (diff < 60 * MIN) return `${Math.floor(diff / MIN)} 分钟前`
  if (diff < 24 * 60 * MIN) return `${Math.floor(diff / (60 * MIN))} 小时前`
  if (diff < 48 * 60 * MIN) return '昨天'
  return `${Math.floor(diff / (24 * 60 * MIN))} 天前`
}

/** 时分,如 14:05。 */
/** 时长(分钟)说成人话:不到 1 分钟、12 分钟、3 小时 20 分钟、2 天 4 小时。null 显示一个横线。 */
export function formatDuration(minutes: number | null): string {
  if (minutes === null) return '—'
  const m = Math.round(minutes)
  if (m < 1) return '不到 1 分钟'
  if (m < 60) return `${m} 分钟`
  const h = Math.floor(m / 60)
  if (h < 24) return m % 60 ? `${h} 小时 ${m % 60} 分钟` : `${h} 小时`
  const d = Math.floor(h / 24)
  return h % 24 ? `${d} 天 ${h % 24} 小时` : `${d} 天`
}

/** 费用(美元)显示成 $0.42;不到一分钱显示 <$0.01。 */
export const formatCost = (usd: number) => (usd > 0 && usd < 0.005 ? '<$0.01' : `$${usd.toFixed(2)}`)

export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })

/** 月-日,如 11-02。 */
export const shortDate = (iso: string) => {
  const d = new Date(iso)
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/**
 * 等 `task` 完成,但至少过 `minMs` 毫秒才返回。用于点击后的「正在打开…」转圈:
 * 操作本身常常不到半秒,转圈一闪而过会像界面抖了一下,用户来不及看清「点到了」。
 * task 失败时立刻抛出,不再多等(用户要尽快看到错误)。
 */
export async function atLeast<T>(task: Promise<T>, minMs: number): Promise<T> {
  const [result] = await Promise.all([task, new Promise((resolve) => setTimeout(resolve, minMs))])
  return result
}
