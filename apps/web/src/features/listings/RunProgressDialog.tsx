/**
 * 一套房源的运行进度。design.md §9。
 *
 * ## 为什么是轮询，而不是复用 Runs 页那条 SSE
 *
 * SSE（`/api/runs/progress`）走 Redis pub/sub。`REDIS_URL` 为空时**永远不会有事件** ——
 * 一个只等 SSE 的弹窗会一直转圈，而看起来像卡住了。
 *
 * span 本身是落 Postgres 的（§6.1：主存储与领域表同库，因为预算熔断要在控制路径上
 * 读它），所以轮询 `/api/listings/{id}/progress` 拿到的是**同一份真相**，只是慢几秒。
 * 有 Redis 时 SSE 更实时，没有时这条仍然可用 —— 两条通道，一份数据。
 *
 * ## 它必须能表达「没有 worker 在跑」
 *
 * 队列是信箱，worker 才是取信的人。开发机上通常没有 worker 在跑，此时消息会一直
 * 躺着 —— 那正是「点了没反应」的真实原因。弹窗排队超过几秒就直说，并给出那条命令；
 * 只显示一个转圈会把「没人取」误传成「正在处理」。
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { createPortal } from "react-dom";
import { api, type ListingProgress } from "../../lib/api";

/** 排这么久还没被取走，就基本可以断定没有 worker 在跑（一轮候选也就几十秒）。 */
const NO_WORKER_AFTER_MS = 8_000;

const TERMINAL = new Set(["SCORED", "SCORED_DEGRADED", "FAILED", "SKIPPED_HARD_FILTER"]);

/** 图上的五个节点，按执行顺序。缺席本身是信息，所以整排都画出来。 */
const STAGES = ["divergence", "triage", "research", "valuation", "persist"] as const;

/**
 * §5.1.4 那张映射表，翻译成一句人话。
 *
 * **每条都说清「跳过了什么」**，因为跳过正是这些原因唯一可见的后果 ——
 * 时间线上少两个节点，而少了什么、为什么少，都写在这里。
 */
const REUSE_REASON: Record<string, string> = {
  new: "First time this listing has been scored — everything ran.",
  listing_changed: "The listing itself changed, so nothing was reused.",
  preference_change: "Your preferences changed. The listing facts did not, so divergence and research were reused.",
  criteria_change: "Your criteria changed. The listing facts did not, so divergence and research were reused.",
  rubric_change: "The valuation rubric changed. Divergence and research were reused.",
  quarterly_baseline: "New government medians landed. Divergence was recomputed; research was reused.",
  ttl_expired: "Nothing changed for 30 days, so it was re-scored from scratch.",
  forced: "You asked for this one explicitly, so nothing was reused.",
};

function phase(progress: ListingProgress | undefined, startedAt: number) {
  if (!progress) return { label: "Checking…", done: false, stalled: false };
  if (progress.queued) {
    return {
      label: "Queued",
      done: false,
      stalled: Date.now() - startedAt > NO_WORKER_AFTER_MS,
    };
  }
  // 不在队列里且这一轮有 span ⇒ 已经被取走了，正在跑或刚跑完
  const state = progress.state;
  if (state && TERMINAL.has(state)) return { label: state, done: true, stalled: false };
  if (state === "DEFERRED_BUDGET") return { label: "Deferred — budget cap", done: true, stalled: false };
  return { label: "Running", done: false, stalled: false };
}

export function RunProgressDialog({
  listing,
  startedAt,
  onClose,
}: {
  listing: { listing_id: string; address: string };
  startedAt: number;
  onClose: () => void;
}) {
  const { data, error } = useQuery({
    queryKey: ["progress", listing.listing_id],
    queryFn: () => api.progress(listing.listing_id),
    // 2 秒一次：worker 一轮几十秒，再快只是多打 API；再慢就不像「实时」了
    refetchInterval: 2_000,
  });

  const current = phase(data, startedAt);

  // Esc 关闭 —— 弹窗必须能用键盘退出
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  // 打开期间锁住背景滚动 —— 否则滚轮会穿透到下面那列卡片上
  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);

  /**
   * ⚠️ **必须 portal 到 body，`fixed inset-0` 本身不够。**
   *
   * `position: fixed` 的包含块是视口 —— 除非某个祖先设了 `transform` / `filter` /
   * `backdrop-filter` / `perspective` / `contain`，那时它改成相对那个祖先定位。
   * 房源卡片三条都占：`animate-rise` 的关键帧是 `translate3d`、hover 有
   * `-translate-y-0.5`、外层还有 `overflow-hidden` 会把超出的部分直接裁掉。
   *
   * 结果就是蒙层只盖住卡片而不是整个浏览器窗口。改 z-index 没用（那是层叠顺序，
   * 不是定位基准），去掉卡片的动画又会牺牲入场效果 —— portal 让弹窗根本不在
   * 那棵子树里，与祖先怎么写彻底无关。
   */
  return createPortal(
    <div
      className="fixed inset-0 z-[60] flex items-end justify-center bg-black/25 p-4 backdrop-blur-[2px] sm:items-center"
      role="dialog"
      aria-modal="true"
      aria-label={`Run progress for ${listing.address}`}
      onClick={onClose}
    >
      <div
        className="animate-rise w-full max-w-2xl overflow-hidden rounded-card border border-hairline/60 bg-white shadow-[0_24px_70px_-24px_rgba(0,0,0,0.45)]"
        // 点弹窗内部不该关掉它
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-start justify-between gap-4 border-b border-hairline/50 px-5 py-4">
          <div className="min-w-0 space-y-1">
            <h3 className="truncate text-[15px] font-medium">{listing.address}</h3>
            <p className="text-[12px] text-ink-soft">
              {current.done
                ? "Finished — close this and the card will show the new score."
                : "The worker is the only thing that runs this; the page polls for its spans."}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="shrink-0 rounded-full px-3 py-1 text-[13px] text-ink-soft transition-colors hover:bg-black/[0.06] hover:text-ink"
          >
            Close
          </button>
        </header>

        <div className="space-y-4 px-5 py-4">
          <div className="flex flex-wrap items-center gap-3">
            <span
              className={`rounded-full px-2.5 py-1 text-[11px] uppercase tracking-[0.06em] ${
                current.done
                  ? "bg-accent/10 text-accent"
                  : current.stalled
                    ? "bg-amber-500/12 text-amber-700"
                    : "bg-black/[0.05] text-ink-soft"
              }`}
            >
              {current.label}
            </span>
            {data && data.cost_usd > 0 && (
              <span className="tnum text-[12px] text-ink-soft">
                ${data.cost_usd.toFixed(4)} spent on this listing&rsquo;s last run
              </span>
            )}
            {data?.run_id && (
              <span className="ml-auto truncate font-mono text-[11px] text-ink-soft">
                {data.run_id}
              </span>
            )}
          </div>

          {data && data.spans.length > 0 && (
            // 节点条：跑过的实心，没跑的虚线。**缺席是信息**，所以不跑的也画出来 ——
            // 「怎么没有 divergence」不该靠人从一列时间戳里发现。
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {STAGES.map((stage) => {
                  const ran = data.spans.some((s) => s.name === stage);
                  const times = data.spans.filter((s) => s.name === stage).length;
                  return (
                    <span
                      key={stage}
                      className={`rounded-md px-2 py-1 font-mono text-[11px] ${
                        ran
                          ? "bg-accent/10 text-accent"
                          : "border border-dashed border-hairline text-ink-soft/70"
                      }`}
                      title={ran ? `ran ${times}×` : "skipped this run"}
                    >
                      {stage}
                      {times > 1 && <span className="ml-1 opacity-70">×{times}</span>}
                    </span>
                  );
                })}
              </div>
              {data.reuse_reason && (
                <p className="text-[12px] leading-relaxed text-ink-soft">
                  <span className="font-mono text-[11px] text-ink">{data.reuse_reason}</span>
                  {data.lane && (
                    <span className="font-mono text-[11px] text-ink-soft"> · {data.lane}</span>
                  )}
                  {" — "}
                  {REUSE_REASON[data.reuse_reason] ?? "Reason recorded on the candidate span."}
                </p>
              )}
            </div>
          )}

          {current.stalled && (
            // 这条是这个弹窗最有用的一句话 —— 它把「点了没反应」翻译成一条可执行的命令
            <p className="rounded-lg bg-amber-500/[0.08] px-3 py-2.5 text-[12px] leading-relaxed text-amber-800">
              Still queued. Nothing consumes the queue unless a worker is running — start one
              with <code className="font-mono">uv run bluebower-worker</code>. It costs about
              $0.09 per listing.
            </p>
          )}

          <div className="h-56 overflow-auto rounded-lg bg-neutral-950 p-3 font-mono text-[11.5px] text-neutral-200">
            {(data?.spans ?? []).length === 0 && (
              <p className="text-neutral-500">
                No spans for this listing yet — they appear once a worker picks it up.
              </p>
            )}
            {(data?.spans ?? []).map((span, i) => (
              <div key={`${span.name}-${i}`} className="whitespace-nowrap">
                <span className="text-neutral-500">
                  {new Date(span.started_at).toLocaleTimeString()}
                </span>{" "}
                <span className={span.status === "ERROR" ? "text-red-400" : "text-sky-300"}>
                  {span.name}
                </span>
                {span.latency_ms != null && (
                  <span className="text-neutral-500"> {span.latency_ms.toFixed(0)}ms</span>
                )}
                {span.cost_usd != null && span.cost_usd > 0 && (
                  <span className="text-emerald-400"> ${span.cost_usd.toFixed(5)}</span>
                )}
              </div>
            ))}
          </div>

          {data?.state_detail && (
            <p className="text-[12px] text-ink-soft">{data.state_detail}</p>
          )}
          {error && <p className="text-[12px] text-red-600">{String(error)}</p>}

          <p className="text-[11px] leading-relaxed text-ink-soft">
            {/* 说清楚这些 span 属于哪一轮 —— 否则「上一轮的记录」会被当成「这一轮的进度」 */}
            The timeline shows the most recent run that touched this listing, so before a worker
            picks up your request it still shows the previous one.
          </p>
        </div>
      </div>
    </div>,
    document.body,
  );
}
