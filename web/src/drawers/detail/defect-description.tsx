import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { getDescriptionImage, getDescriptionImages } from '@/api/client'
import { ImagePreview } from './image-preview'

interface Cell {
  heading: boolean
  text: string
  colSpan?: number
  rowSpan?: number
}

type Row = Cell[]
type Part = string | { rows: Row[] }

const HIDDEN_TAGS = new Set(['SCRIPT', 'STYLE', 'IFRAME', 'OBJECT', 'EMBED', 'TEMPLATE', 'NOSCRIPT', 'SVG', 'MATH'])
const BLOCK_TAGS = new Set(['P', 'DIV', 'LI', 'UL', 'OL', 'PRE', 'BLOCKQUOTE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6'])

function textOf(node: Node): string {
  if (node.nodeType === Node.TEXT_NODE) return node.textContent ?? ''
  if (!(node instanceof Element) || HIDDEN_TAGS.has(node.tagName)) return ''
  if (node.tagName === 'BR') return '\n'
  const text = Array.from(node.childNodes, textOf).join('')
  return BLOCK_TAGS.has(node.tagName) ? `\n${text}\n` : text
}

function span(value: string | null): number | undefined {
  if (!value || !/^\d{1,3}$/.test(value)) return undefined
  const n = Number(value)
  return n > 1 ? Math.min(n, 100) : undefined
}

function readTable(table: HTMLTableElement): Part {
  const rows = Array.from(table.rows, (row) => Array.from(row.cells, (cell) => ({
    heading: cell.tagName === 'TH',
    text: Array.from(cell.childNodes, textOf).join('').trim(),
    colSpan: span(cell.getAttribute('colspan')),
    rowSpan: span(cell.getAttribute('rowspan')),
  }))).filter((row) => row.length > 0)
  return rows.length > 0 ? { rows } : textOf(table).trim()
}

/** 只解析飞书的表格片段。模板及其中的节点永远不挂入页面，解析不会加载外部资源。 */
function partsOf(description: string): Part[] {
  const parts: Part[] = []
  // 表格前后的文字保持原样(包括换行及字面上的 < 等符号),不交给 HTML 解析器。
  const tables = /<table\b[^>]*>[\s\S]*?<\/table\s*>/gi
  let end = 0
  for (const match of description.matchAll(tables)) {
    const template = document.createElement('template')
    template.innerHTML = match[0]
    const table = template.content.querySelector('table')
    if (!table) continue
    const part = readTable(table)
    if (!part) continue
    if (match.index > end) parts.push(description.slice(end, match.index))
    parts.push(part)
    end = match.index + match[0].length
  }
  if (end < description.length) parts.push(description.slice(end))
  return parts
}

const IMAGE_MARKER = /\[\[fixmate-image:([a-f0-9]{32})\]\]/g
const DOWNLOAD_LINK = /https:\/\/project\.feishu\.cn(?::443)?\/goapi\/(?:v5\/platform\/file\/stream\/download|v1\/tos\/file\/meego-business\/checklist)\/[^\s<>"')]+/gi

/** 飞书描述是外部输入:只输出固定的表格、文字和服务端确认的本机图片。 */
export function DefectDescription({ defectId, description, openUrl }: {
  defectId: string; description: string; openUrl: string | null
}) {
  const manifest = useQuery({
    queryKey: ['description-images', defectId, description],
    queryFn: ({ signal }) => getDescriptionImages(defectId, signal),
    staleTime: 'static', // 详情重新打开或描述变化才重新取图,不跟随无关的全局刷新
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
  const images = manifest.data?.images
  const text = manifest.data?.text ?? description
  const parts = useMemo(() => partsOf(text), [text])
  const placed = new Set<string>()
  const render = (content: string) => content.split(IMAGE_MARKER).map((value, i) => {
    if (i % 2 === 0) return value.replace(DOWNLOAD_LINK, '[飞书文件链接]')
    const image = images?.find(({ id }) => id === value)
    if (!image) return `[[fixmate-image:${value}]]`
    placed.add(image.id)
    return <DescriptionImage key={`${i}:${image.id}`} defectId={defectId} {...image} />
  })
  return (
    <div className="min-w-0 space-y-2 opacity-90" data-testid="defect-description">
      {parts.map((part, i) => typeof part === 'string' ? (
        <p key={i} className="whitespace-pre-wrap wrap-anywhere">{render(part)}</p>
      ) : (
        <div key={i} className="max-w-full overflow-x-auto rounded-md border">
          <table className="min-w-full border-collapse text-left text-[13px]">
            <tbody>
              {part.rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {row.map((cell, cellIndex) => {
                    const Tag = cell.heading ? 'th' : 'td'
                    return (
                      <Tag
                        key={cellIndex}
                        colSpan={cell.colSpan}
                        rowSpan={cell.rowSpan}
                        className="min-w-16 border border-border px-2.5 py-2 align-top whitespace-pre-wrap wrap-anywhere [&:is(th)]:bg-subtle"
                      >
                        {render(cell.text)}
                      </Tag>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
      {images?.some(({ id }) => !placed.has(id)) && (
        <div className="flex flex-wrap gap-2" aria-label="描述截图" data-testid="description-images-at-end">
          {images.filter(({ id }) => !placed.has(id)).map((image) => (
            <DescriptionImage key={image.id} defectId={defectId} {...image} />
          ))}
        </div>
      )}
      {!!manifest.data?.omitted && <p className="text-xs text-faint">另有 {manifest.data.omitted} 张截图，请在飞书查看。</p>}
      {(manifest.isError || manifest.data?.unavailable) && (
        <p className="text-xs text-faint">
          暂时无法获取飞书截图。{openUrl && <a href={openUrl} target="_blank" rel="noreferrer" className="underline">在飞书查看</a>}
        </p>
      )}
    </div>
  )
}

function DescriptionImage({ defectId, id, label }: { defectId: string; id: string; label: string }) {
  const host = useRef<HTMLSpanElement>(null)
  const [visible, setVisible] = useState(false)
  const [src, setSrc] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [preview, setPreview] = useState(false)

  useEffect(() => {
    if (visible || !host.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setVisible(true)
    }, { rootMargin: '160px' })
    observer.observe(host.current)
    return () => observer.disconnect()
  }, [visible])

  const image = useQuery({
    queryKey: ['description-image', defectId, id],
    queryFn: ({ signal }) => getDescriptionImage(defectId, id, signal),
    enabled: visible,
    staleTime: 'static',
    gcTime: 0,
    retry: false,
  })
  useEffect(() => {
    if (!image.data) return
    const url = URL.createObjectURL(image.data)
    setSrc(url)
    return () => URL.revokeObjectURL(url)
  }, [image.data])

  return (
    <span ref={host} className="my-1 block max-w-full" data-testid="description-image">
      {image.isError || failed ? <span className="text-xs text-faint">{label}暂不可用，可在飞书查看。</span> : src ? (
        <button type="button" aria-label={`放大${label}`} onClick={() => setPreview(true)} className="block max-w-full cursor-zoom-in">
          <img src={src} alt={label} loading="lazy" onError={() => setFailed(true)} className="max-h-72 max-w-full rounded-md border object-contain" />
        </button>
      ) : <span className="text-xs text-faint">{label}加载中…</span>}
      {preview && <ImagePreview src={src} name={label} onClose={() => setPreview(false)} />}
    </span>
  )
}
