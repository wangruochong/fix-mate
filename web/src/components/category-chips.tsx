import { cn } from 'cn'

/**
 * 原因类别:一排可选的小标签,单选。用在拒绝和跳过的对话框里;必选,所以没选时对话框的确认按钮是灰的。
 * (原因要选类别而不是只写文字,是为了统计页能汇总,看出主要是因为什么被拒绝、该改进哪里。)
 */
export function CategoryChips<K extends string>({ label, options, value, onChange }: { label: string; options: { key: K; label: string; hint?: string }[]; value?: K; onChange: (key: K) => void }) {
  return (
    <div role="radiogroup" aria-label={label} className="mb-3">
      <div className="mb-1.5 text-[12.5px] text-muted-foreground">{label}</div>
      <div className="flex flex-wrap gap-[7px]">
        {options.map((o) => (
          <button
            key={o.key}
            type="button"
            role="radio"
            aria-checked={value === o.key}
            title={o.hint}
            onClick={() => onChange(o.key)}
            className={cn(
              'inline-flex h-7 items-center rounded-full border bg-card px-[11px] text-[12.5px] text-muted-foreground transition-colors hover:border-faint',
              value === o.key && 'border-primary bg-primary-soft font-medium text-primary-text hover:border-primary',
            )}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  )
}
