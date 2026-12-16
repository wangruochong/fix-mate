import { actions } from "@/api/actions";
import { useUi } from "@/store/ui";

/** 调试面板,只在演示模式显示(演示模式的后端提供 /api/dev/*),真实模式不会出现。 */
export function DebugPanel() {
  const go = useUi((s) => s.go);
  const btn =
    "h-7 rounded-md px-3 text-[12.5px] text-[#c9ced8] hover:bg-white/10 hover:text-white";
  const panel =
    "fixed z-60 flex gap-0.5 rounded-lg bg-[rgb(23_26_33/0.88)] p-1 opacity-60 shadow-[0_6px_24px_rgb(0_0_0/0.25)] backdrop-blur-md transition-opacity hover:opacity-100";
  return (
    <>
      {/* 模拟「信息不足、等对方回复」的按钮放在左侧、底部栏上方,免得盖住详情底部的操作栏 */}
      <div className={`${panel} bottom-16 left-[calc(var(--rail-w)+14px)] flex-col`}>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.fail().catch(() => {})}
        >
          让当前缺陷出错
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.notCode().catch(() => {})}
        >
          让当前缺陷判为非代码问题
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.mainMoves('conflict').catch(() => {})}
        >
          同事推了冲突的提交
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.mainMoves('related').catch(() => {})}
        >
          同事推了相关的提交
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.adjustOnRecheck().catch(() => {})}
        >
          接受核对时调整方案
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.needsInfo().catch(() => {})}
        >
          让当前缺陷信息不足
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.reply(true).catch(() => {})}
        >
          对方已补充
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.reply(false).catch(() => {})}
        >
          对方回复但不够
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.timeout().catch(() => {})}
        >
          等满 3 天
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.nextDay()}
        >
          过一天
        </button>
      </div>
      <div className="fixed bottom-3 left-[calc(var(--rail-w)+14px)] z-60 flex gap-0.5 rounded-lg bg-[rgb(23_26_33/0.88)] p-1 opacity-60 shadow-[0_6px_24px_rgb(0_0_0/0.25)] backdrop-blur-md transition-opacity hover:opacity-100">
        <button type="button" className={btn} onClick={() => go("onboard")}>
          首次启动
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.newDefect()}
        >
          ＋ 模拟新缺陷
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.bulk(300)}
        >
          批量生成 300 条
        </button>
        <button
          type="button"
          className={btn}
          onClick={() => void actions.dev.reset()}
        >
          重置数据
        </button>
      </div>
    </>
  );
}
