/** 后端地址。留空表示同源,换成真实后端时只需要改这里或用环境变量。 */
const BASE_URL = import.meta.env.VITE_API_BASE ?? ''

/** 设置里选中的外部 diff 工具的图标地址。带上应用路径只是为了换了应用后浏览器不再用旧图标,后端并不读它。 */
export const diffToolIconUrl = (appPath: string) => `${BASE_URL}/api/setup/diff-tool-icon?v=${encodeURIComponent(appPath)}`

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { message?: string } | null
    throw new ApiError(res.status, body?.message ?? `请求失败(${res.status})`)
  }
  return (await res.json()) as T
}
