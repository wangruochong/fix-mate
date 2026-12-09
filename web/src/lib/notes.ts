/** 补充信息的限制,与后端一致(后端为准,这里只是提前提示,免得上传完才被拒绝)。 */
export const MAX_NOTE_IMAGES = 5
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024
export const MAX_NOTE_TEXT = 4000
export const MAX_NOTES = 30
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp']

/** 只用到文件的这三项,测试里可以用普通对象代替 File。 */
interface FileLike {
  type: string
  size: number
  name: string
}

/** 检查要添加的图片:类型、大小、总数(含已选的)。合格的放进 accepted,不合格的每张给一条中文原因。 */
export function validateFiles<T extends FileLike>(existing: readonly FileLike[], incoming: readonly T[]) {
  const accepted: T[] = []
  const errors: string[] = []
  for (const f of incoming) {
    if (!IMAGE_TYPES.includes(f.type)) errors.push(`「${f.name}」不是支持的图片(支持 PNG、JPEG、GIF、WebP)`)
    else if (f.size > MAX_IMAGE_BYTES) errors.push(`「${f.name}」超过 ${MAX_IMAGE_BYTES / 1024 / 1024}MB`)
    else if (existing.length + accepted.length >= MAX_NOTE_IMAGES) errors.push(`每条补充最多 ${MAX_NOTE_IMAGES} 张图片,「${f.name}」没有加入`)
    else accepted.push(f)
  }
  return { accepted, errors }
}

/** 从剪贴板条目里取出图片文件(没有图片时返回空数组,调用方据此决定要不要拦下默认粘贴)。 */
export function imagesFromClipboard(items: ArrayLike<{ kind: string; type: string; getAsFile(): File | null }>): File[] {
  return Array.from(items)
    .filter((it) => it.kind === 'file' && it.type.startsWith('image/'))
    .map((it) => it.getAsFile())
    .filter((f): f is File => f !== null)
}

/** 粘贴的截图没有文件名(浏览器给的是 image.png),按时间起一个,如「截图 14:05:09.png」。 */
export function pastedName(type: string, now = new Date()) {
  const ext = type.split('/')[1]?.replace('jpeg', 'jpg') || 'png'
  const t = [now.getHours(), now.getMinutes(), now.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':')
  return `截图 ${t}.${ext}`
}
