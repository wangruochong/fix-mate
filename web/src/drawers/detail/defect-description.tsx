import { useMemo } from 'react'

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

/** 飞书描述是外部输入：只输出固定的表格元素及 React 转义后的文字，不传递源 HTML 属性。 */
export function DefectDescription({ description }: { description: string }) {
  const parts = useMemo(() => partsOf(description), [description])
  return (
    <div className="min-w-0 space-y-2 opacity-90" data-testid="defect-description">
      {parts.map((part, i) => typeof part === 'string' ? (
        <p key={i} className="whitespace-pre-wrap wrap-anywhere">{part}</p>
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
                        {cell.text}
                      </Tag>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  )
}
