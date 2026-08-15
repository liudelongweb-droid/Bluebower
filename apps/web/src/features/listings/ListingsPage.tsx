/**
 * 房源看板。design.md §9。
 *
 * §9.3 约束 2：按 feature 分目录，与未来路由结构对齐 ——
 * Next.js 的 `app/listings/page.tsx` 只需 import 并渲染本组件，页面本身不动。
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type AssessmentRow, type ListingCard } from "../../lib/api";
import { PriceComparison } from "./PriceComparison";

type Sort = "fit" | "value" | "newest";

const SORT_LABEL: Record<Sort, string> = {
  fit: "By fit",
  value: "By value",
  newest: "Newest",
};

export function ListingsPage() {
  const [sort, setSort] = useState<Sort>("fit");
  const { data, isLoading, error } = useQuery({
    queryKey: ["listings", sort],
    queryFn: () => api.listings({ sort }),
  });

  return (
    <div className="space-y-8">
      <header className="animate-rise space-y-3">
        <h1 className="text-[40px] font-semibold leading-[1.08] tracking-[-0.022em]">
          Listings
        </h1>
        <p className="max-w-xl text-[15px] leading-relaxed text-ink-soft">
          Every fit score below is a weighted sum of your criteria, computed in code.
          Open a listing to see which criterion earned it and which could not be judged.
        </p>
      </header>

      <div
        className="animate-rise flex gap-1.5"
        style={{ animationDelay: "60ms" }}
      >
        {(Object.keys(SORT_LABEL) as Sort[]).map((s) => (
          <button
            key={s}
            onClick={() => setSort(s)}
            className={`rounded-full px-4 py-1.5 text-[13px] transition-all duration-300 ease-fluid ${
              sort === s
                ? "bg-ink text-white shadow-sm"
                : "bg-black/[0.04] text-ink-soft hover:bg-black/[0.07] hover:text-ink"
            }`}
          >
            {SORT_LABEL[s]}
          </button>
        ))}
      </div>

      {isLoading && <p className="text-[13px] text-ink-soft">Loading…</p>}
      {error && <p className="text-[13px] text-red-600">{String(error)}</p>}

      <div className="space-y-3">
        {(data ?? []).map((listing, i) => (
          <ListingRow
            key={listing.listing_id}
            listing={listing}
            // 逐条错开入场。80ms 是个刻意的值：再快就成了「一起出现」，
            // 再慢用户会察觉到在等待。上限 6 条之后不再累加，否则长列表末尾要等半秒。
            delayMs={Math.min(i, 6) * 80 + 120}
          />
        ))}
      </div>
    </div>
  );
}

function ListingRow({ listing, delayMs }: { listing: ListingCard; delayMs: number }) {
  const [open, setOpen] = useState(false);

  // 展开时才拉判定明细，且只拉一次（TanStack 缓存）—— 收起再展开不重复请求。
  const { data: assessments } = useQuery({
    queryKey: ["assessments", listing.listing_id],
    queryFn: () => api.assessments(listing.listing_id),
    enabled: open,
  });

  return (
    <article
      className="animate-rise overflow-hidden rounded-card border border-hairline/50 bg-white transition-all duration-500 ease-fluid hover:-translate-y-0.5 hover:border-hairline hover:shadow-[0_8px_28px_-12px_rgba(0,0,0,0.18)]"
      style={{ animationDelay: `${delayMs}ms` }}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-start gap-6 p-5 text-left"
      >
        <div className="min-w-0 flex-1 space-y-1.5">
          <h3 className="truncate text-[17px] font-medium tracking-[-0.01em]">
            {listing.address}
          </h3>
          <p className="text-[13px] text-ink-soft">
            {listing.suburb} · {listing.beds} bed · {listing.baths} bath
            {listing.asking_price
              ? ` · $${listing.asking_price.toLocaleString()}`
              : ""}
          </p>
          <p className="line-clamp-2 max-w-2xl pt-1 text-[13px] leading-relaxed text-ink-soft">
            {listing.fit_rationale}
          </p>
        </div>

        <div className="flex shrink-0 items-start gap-6">
          <Score label="Fit" value={listing.fit_score} accent />
          <Score label="Value" value={listing.value_score} />
          <span
            className={`mt-1.5 transition-transform duration-500 ease-fluid ${
              open ? "rotate-180" : ""
            }`}
            aria-hidden
          >
            <svg width="12" height="12" viewBox="0 0 12 12" className="text-ink-soft">
              <path
                d="M2 4.5L6 8.5L10 4.5"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
            </svg>
          </span>
        </div>
      </button>

      {/* grid 0fr→1fr：对自动高度做过渡，不需要测量或猜 max-height。 */}
      <div className="collapsible" data-open={open}>
        <div>
          <div className="space-y-6 border-t border-hairline/50 px-5 py-5">
            <CriteriaBreakdown rows={assessments} />
            <PriceComparison listing={listing} />
          </div>
        </div>
      </div>
    </article>
  );
}

function Score({
  label,
  value,
  accent,
}: {
  label: string;
  value: number;
  accent?: boolean;
}) {
  return (
    <div className="text-right">
      <div
        className={`tnum text-[26px] font-semibold leading-none tracking-[-0.02em] ${
          accent ? "text-ink" : "text-ink-soft"
        }`}
      >
        {value.toFixed(1)}
      </div>
      <div className="pt-1 text-[11px] uppercase tracking-[0.06em] text-ink-soft">
        {label}
      </div>
    </div>
  );
}

/**
 * fit_score 的分解。**覆盖率与分数同等重要** —— 84.7 建立在 100% 的准则上还是
 * 40% 上是完全不同的两件事，而光看数字分不出来（`aggregate_fit` 把判不了的准则
 * 从归一化分母里剔除，所以缺数据的房源分数看起来完全正常）。
 */
function CriteriaBreakdown({ rows }: { rows: AssessmentRow[] | undefined }) {
  if (!rows) return <p className="text-[13px] text-ink-soft">Loading criteria…</p>;
  if (rows.length === 0)
    return <p className="text-[13px] text-ink-soft">No criteria recorded for this listing.</p>;

  const total = rows.reduce((sum, r) => sum + r.weight, 0);
  const judged = rows
    .filter((r) => r.verdict !== "unknown")
    .reduce((sum, r) => sum + r.weight, 0);
  const coverage = total > 0 ? judged / total : 0;

  return (
    <section className="space-y-3">
      <div className="flex items-baseline justify-between">
        <h4 className="text-[13px] font-medium">Criteria</h4>
        <span className="tnum text-[12px] text-ink-soft">
          {(coverage * 100).toFixed(0)}% of weight judged
        </span>
      </div>

      <ul className="space-y-px">
        {rows.map((r) => {
          const unknown = r.verdict === "unknown";
          return (
            <li
              key={r.criterion_key}
              className={`grid grid-cols-[1fr_auto] items-baseline gap-x-4 rounded-lg px-3 py-2.5 transition-colors duration-300 hover:bg-black/[0.02] ${
                unknown ? "opacity-55" : ""
              }`}
            >
              <div className="min-w-0 space-y-1">
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-medium">{r.label}</span>
                  <span className="tnum text-[11px] text-ink-soft">
                    w {r.weight.toFixed(2)}
                  </span>
                </div>
                <p className="text-[12px] leading-relaxed text-ink-soft">{r.evidence}</p>
              </div>

              <div className="flex items-center gap-3">
                {/* 权重条：宽度按权重，填充按得分 —— 一眼看出「这条准则有多重要」
                    和「它拿到了多少」，两个量在同一个图形里。 */}
                <div
                  className="h-1 overflow-hidden rounded-full bg-black/[0.07]"
                  style={{ width: `${Math.max(r.weight * 120, 14)}px` }}
                >
                  <div
                    className={`h-full rounded-full transition-all duration-700 ease-fluid ${
                      unknown ? "bg-transparent" : "bg-accent"
                    }`}
                    style={{ width: `${(r.score ?? 0) * 100}%` }}
                  />
                </div>
                <span className="tnum w-9 text-right text-[12px]">
                  {unknown ? "—" : r.score?.toFixed(2)}
                </span>
              </div>
            </li>
          );
        })}
      </ul>

      {coverage < 1 && (
        <p className="text-[12px] leading-relaxed text-ink-soft">
          Criteria that could not be judged leave the weighting entirely — they are not
          scored as zero. This score reflects the {(coverage * 100).toFixed(0)}% that
          could be.
        </p>
      )}
    </section>
  );
}
