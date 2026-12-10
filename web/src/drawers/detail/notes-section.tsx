import { ImagePlus, StickyNote, Trash2, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { actions } from '@/api/actions'
import { noteImageUrl } from '@/api/client'
import { Card, CardTitle, Spinner } from '@/components/common/feedback'
import { Tag } from '@/components/common/tag'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { timeAgo } from '@/lib/format'
import { imagesFromClipboard, MAX_NOTE_TEXT, pastedName, validateFiles } from '@/lib/notes'
import type { Defect, DefectNote } from '@/types/defect'
import { ImagePreview } from './image-preview'

/** 待添加的图片和它的预览地址(对象地址,不用时要释放) */
interface Pending {
  file: File
  url: string
}

/** 待添加的图片缩略图 */
function PendingThumb({ item, onRemove }: { item: Pending; onRemove: () => void }) {
  return (
    <div className="relative size-16 flex-none">
      <img src={item.url} alt={item.file.name} title={item.file.name} className="size-full rounded-md border object-cover" />
      <button
        type="button"
        aria-label={`移除 ${item.file.name}`}
        onClick={onRemove}
        className="absolute -top-1.5 -right-1.5 grid size-5 place-items-center rounded-full border bg-card text-muted-foreground hover:text-foreground"
      >
        <X className="size-3" />
      </button>
    </div>
  )
}

/** 输入框:文字加图片(粘贴或选择),⌘/Ctrl+Enter 提交。失败原因就地显示。 */
function Composer({ defect }: { defect: Defect }) {
  const [text, setText] = useState('')
  const [pending, setPending] = useState<Pending[]>([])
  const [errors, setErrors] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState('')
  const picker = useRef<HTMLInputElement>(null)
  const files = pending.map((p) => p.file)
  const empty = !text.trim() && files.length === 0
  const latest = useRef(pending)
  useEffect(() => {
    latest.current = pending
  })
  useEffect(() => () => latest.current.forEach((p) => URL.revokeObjectURL(p.url)), []) // 关掉时释放

  const addFiles = (incoming: File[]) => {
    const r = validateFiles(files, incoming)
    setErrors(r.errors)
    if (r.accepted.length) setPending((prev) => [...prev, ...r.accepted.map((file) => ({ file, url: URL.createObjectURL(file) }))])
  }

  const releaseAll = () => pending.forEach((p) => URL.revokeObjectURL(p.url))
  const clearPending = () => {
    releaseAll()
    setPending([])
  }

  const submit = async () => {
    if (empty || busy) return
    setBusy(true)
    setFailure('')
    try {
      await actions.addNote(defect.id, text.trim(), files)
      setText('')
      clearPending()
      setErrors([])
    } catch (e) {
      setFailure(e instanceof Error ? e.message : '添加失败')
    } finally {
      setBusy(false)
    }
  }

  const hint =
    defect.state === 'analyzing'
      ? '添加后会打断当前这一轮,带着补充接着处理'
      : ['review', 'passed', 'rejected'].includes(defect.state)
        ? '点「重新处理」后才会用上这条补充'
        : ''

  return (
    <div className="flex flex-col gap-2">
      <Textarea
        value={text}
        maxLength={MAX_NOTE_TEXT}
        disabled={busy}
        onChange={(e) => setText(e.target.value)}
        onPaste={(e) => {
          const pasted = imagesFromClipboard(e.clipboardData.items)
          if (!pasted.length) return // 普通文字照常粘贴
          e.preventDefault()
          addFiles(pasted.map((f) => new File([f], pastedName(f.type), { type: f.type })))
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
            e.preventDefault()
            void submit()
          }
        }}
        placeholder="补充给 AI 的信息,可以粘贴截图"
        aria-label="补充信息"
        className="min-h-[72px] resize-none text-[13.5px]"
      />
      {pending.length > 0 && (
        <div className="flex flex-wrap gap-2.5 pt-1">
          {pending.map((p) => (
            <PendingThumb
              key={p.url}
              item={p}
              onRemove={() => {
                URL.revokeObjectURL(p.url)
                setPending((prev) => prev.filter((x) => x !== p))
              }}
            />
          ))}
        </div>
      )}
      <div className="flex items-center gap-2">
        <input
          ref={picker}
          type="file"
          accept="image/*"
          multiple
          hidden
          data-testid="note-file-input"
          onChange={(e) => {
            addFiles(Array.from(e.target.files ?? []))
            e.target.value = '' // 允许再次选同一张
          }}
        />
        <Button variant="outline" size="sm" disabled={busy} onClick={() => picker.current?.click()}>
          <ImagePlus />
          添加图片
        </Button>
        <span className="flex-1" />
        <Button size="sm" disabled={empty || busy} onClick={() => void submit()} title="⌘/Ctrl + Enter">
          {busy && <Spinner className="size-3.5" />}
          添加
        </Button>
      </div>
      {[...errors, failure].filter(Boolean).map((m) => (
        <p key={m} role="alert" className="text-xs text-danger">
          {m}
        </p>
      ))}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  )
}

function NoteItem({ defect, note, readOnly, onPreview }: { defect: Defect; note: DefectNote; readOnly: boolean; onPreview: (src: string, name: string) => void }) {
  return (
    <li className="flex gap-2.5 rounded-lg border bg-panel-2 px-3 py-2.5">
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex items-center gap-2 text-xs text-faint">
          {timeAgo(note.createdAt)}
          {note.used ? (
            <Tag tone="good" title="AI 在处理时已经带上了这条补充">
              已参考
            </Tag>
          ) : (
            <Tag tone="warn" title="AI 还没有带上这条补充,下次处理或「重新处理」时才会用上">
              还没参考
            </Tag>
          )}
        </div>
        {note.text && <p className="text-[13.5px] leading-normal whitespace-pre-wrap">{note.text}</p>}
        {note.images.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-2">
            {note.images.map((img) => {
              const src = noteImageUrl(defect.id, note.id, img.name)
              return (
                <button key={img.name} type="button" title="点击放大" aria-label={`放大图片 ${img.name}`} onClick={() => onPreview(src, img.name)} className="cursor-zoom-in">
                  <img src={src} alt={img.name} className="size-16 rounded-md border object-cover" />
                </button>
              )
            })}
          </div>
        )}
      </div>
      {!readOnly && (
        <Button variant="ghost" size="icon-sm" title="删除这条补充" aria-label="删除这条补充" onClick={() => void actions.deleteNote(defect.id, note.id).catch(() => {})}>
          <Trash2 />
        </Button>
      )}
    </li>
  )
}

/** 补充信息:处理人自己补充给 AI 的文字和截图,只存在本地。已接受后只读。 */
export function NotesSection({ defect }: { defect: Defect }) {
  const [preview, setPreview] = useState<{ src: string; name: string } | null>(null)
  const readOnly = defect.state === 'accepted'
  return (
    <Card>
      <CardTitle icon={StickyNote} sub="只保存在本机,不会发到飞书">
        补充信息
      </CardTitle>
      {defect.notes.length > 0 && (
        <ul className="mb-3 flex flex-col gap-2">
          {defect.notes.map((n) => (
            <NoteItem key={n.id} defect={defect} note={n} readOnly={readOnly} onPreview={(src, name) => setPreview({ src, name })} />
          ))}
        </ul>
      )}
      {readOnly ? defect.notes.length === 0 && <p className="text-xs text-muted-foreground">没有补充信息</p> : <Composer defect={defect} />}
      <ImagePreview src={preview?.src ?? null} name={preview?.name ?? ''} onClose={() => setPreview(null)} />
    </Card>
  )
}
