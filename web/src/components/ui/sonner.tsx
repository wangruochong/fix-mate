"use client"

import { Toaster as Sonner, type ToasterProps } from "sonner"

/**
 * 提示框的外观由 lib/toast.tsx 里的自定义内容决定,这里只负责位置。主题跟随系统。
 *
 * 放在左下角、紧挨着左侧导航栏:这里只有列表的空白,没有任何按钮。
 * 右上角会挡住详情侧栏头部的「立即处理」「置顶」「关闭」和页面顶部的工具条,右下角会挡住详情底部的「接受并发布」等操作栏。
 */
const Toaster = ({ ...props }: ToasterProps) => (
  <Sonner
    theme="system"
    position="bottom-left"
    offset={{ left: 'calc(var(--rail-w) + 16px)', bottom: 16 }}
    className="toaster group"
    toastOptions={{ unstyled: true }}
    {...props}
  />
)

export { Toaster }
