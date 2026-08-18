/**
 * 这个分数是什么时候、按哪一版算出来的 —— 以及重算它。
 *
 * ## 为什么归因和按钮在一起
 *
 * 「要不要重评」这个决定需要的全部信息就是归因：分数多久以前算的、当时的偏好和
 * rubric 是哪一版。把按钮放在别处，人就得先去别处查一遍再回来点。
 *
 * `scored_at` / `preference_version` / `rubric_version` / `days_on_market` 四个字段
 * 每张卡片都取了，但**此前一处都没渲染**（与 PR 19 之前的 red_flags、confidence
 * 同一类遗漏：数据取到了，界面上没有入口）。
 *
 * ## 这个按钮只入队，不执行
 *
 * `POST /api/runs/trigger` 往队列里塞一条消息就返回。**worker 是唯一执行入口**
 * （§8.2 统一执行路径：定时触发、界面触发、增量触发全走同一条队列），所以没有
 * worker 在跑的时候，点了它什么都不会发生 —— 文案必须说清这一点，否则「点了没反应」
 * 会被读成坏了。
 *
 * ## 为什么成功之后禁用
 *
 * 队列的唯一约束是 `(run_id, listing_id)`，而每次点击都会生成新的 `run_id` ——
 * 连点两下就是两条消息、两次评分、两份钱。这里禁用比在后端去重简单，也更诚实：
 * 真想再排一次，刷新页面就行。
 */

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ListingCard } from "../../lib/api";
import { RunProgressDialog } from "./RunProgressDialog";

/** 一次评分的实测成本（2026-08 单套重评：triage $0.003 + valuation $0.087）。
 *  写死一个数字比写「a few cents」有用 —— 它让「点十下」这件事有具体的量级。 */
const APPROX_COST_USD = 0.09;

function scoredWhen(iso: string): string {
  const scored = new Date(iso);
  const days = Math.floor((Date.now() - scored.getTime()) / 86_400_000);
  const date = scored.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  if (days <= 0) return `Scored today (${date})`;
  return `Scored ${days} day${days === 1 ? "" : "s"} ago (${date})`;
}

export function ScoreProvenance({ listing }: { listing: ListingCard }) {
  // 入队那一刻的时间戳 —— 弹窗用它判断「排太久了，多半没有 worker 在跑」
  const [openedAt, setOpenedAt] = useState<number | null>(null);
  const queue = useMutation({
    mutationFn: () => api.triggerRun([listing.listing_id]),
    onSuccess: () => setOpenedAt(Date.now()),
  });

  const queued = queue.data;

  return (
    <section className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-hairline/50 pt-4 text-[11.5px] text-ink-soft">
      <span className="tnum">
        {scoredWhen(listing.scored_at)} · preference v{listing.preference_version} ·{" "}
        rubric {listing.rubric_version.replace(/^sha256:/, "")} · {listing.days_on_market} days
        on market
      </span>

      <div className="ml-auto flex items-center gap-2.5">
        {queued ? (
          <span className="tnum text-[11px]">
            Queued as <span className="font-mono">{queued.run_id}</span> — nothing changes until
            a worker picks it up.
          </span>
        ) : (
          <span className="text-[11px]">
            Re-scoring costs about ${APPROX_COST_USD.toFixed(2)} in model calls.
          </span>
        )}

        <button
          type="button"
          // 成功之后不再可点 —— 见文件头「为什么成功之后禁用」
          disabled={queue.isPending || queued !== undefined}
          onClick={() => queue.mutate()}
          className="shrink-0 rounded-full bg-black/[0.04] px-3.5 py-1.5 text-[12px] text-ink-soft transition-all duration-300 ease-fluid hover:bg-black/[0.07] hover:text-ink disabled:opacity-40 disabled:hover:bg-black/[0.04] disabled:hover:text-ink-soft"
        >
          {queue.isPending ? "Queuing…" : queued ? "Queued" : "Re-score"}
        </button>

        {queued && openedAt === null && (
          // 关掉弹窗之后还能再打开 —— 排队中的东西不该只有一次查看机会
          <button
            type="button"
            onClick={() => setOpenedAt(Date.now())}
            className="shrink-0 text-[12px] text-accent underline-offset-2 hover:underline"
          >
            Show progress
          </button>
        )}
      </div>

      {openedAt !== null && (
        <RunProgressDialog
          listing={listing}
          startedAt={openedAt}
          onClose={() => setOpenedAt(null)}
        />
      )}

      {queue.error && (
        <p className="w-full text-[12px] text-red-600">{String(queue.error)}</p>
      )}
    </section>
  );
}
