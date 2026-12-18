import { cn } from 'cn'

/**
 * 原因类别:一排可选的小标签,单选。用在拒绝和跳过的对话框里;必选。
 * (原因要选类别而不是只写文字,是为了统计页能汇总,看出主要是因为什么被拒绝、该改进哪里。)
 *
 * 必选项标题旁有红色星号。没选就点确认时(attempts 变大),标题下面用红字说明「请先选择一个原因」,标签区抖一下:
 * 以前确认按钮是灰的,用户不知道为什么点不了(用户反馈),所以改成按钮可点、点了告诉他缺什么。
 */
export function CategoryChips<K extends string>({
  label,
  options,
  value,
  onChange,
  required = false,
  attempts = 0,
}: {
  /** 读屏用的完整名字(如「拒绝原因(必选)」);界面上显示的是去掉括号说明的名字加红色星号 */
  label: string
  options: { key: K; label: string; hint?: string }[]
  value?: K
  onChange: (key: K) => void
  required?: boolean
  /** 没选原因就点确认的次数。大于 0 且还没选时显示提示并抖动 */
  attempts?: number
}) {
  const missing = required && attempts > 0 && value === undefined
  const shown = label.replace(/[((].*[))]$/, '')
  return (
    <div role="radiogroup" aria-label={label} aria-required={required || undefined} aria-invalid={missing || undefined} className="mb-3">
      <div className="mb-2 text-[14px] font-medium text-foreground">
        {shown}
        {required && (
          <span className="ml-0.5 text-danger" aria-hidden>
            *
          </span>
        )}
        {missing && <span className="ml-2 font-medium text-danger">请先选择一个原因</span>}
      </div>
      {/* 每次没选就点确认,用 key 重建这一行,让抖动重新播放 */}
      <div key={missing ? attempts : 0} className={cn('flex flex-wrap gap-[7px]', missing && 'animate-shake')}>
        {options.map((o) => (
          <button
            key={o.key}
            type="button"
            role="radio"
            aria-checked={value === o.key}
            title={o.hint}
            onClick={() => onChange(o.key)}
            className={cn(
              'inline-flex h-7 items-center rounded-full border bg-card px-[11px] text-[12.5px] text-muted-foreground transition-colors outline-none hover:border-faint focus-visible:ring-2 focus-visible:ring-primary/30',
              missing && 'border-danger/50',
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
