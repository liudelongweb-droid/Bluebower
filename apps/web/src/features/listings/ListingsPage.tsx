/**
 * 房源看板。design.md §9。
 *
 * §9.3 约束 2：按 feature 分目录，与未来路由结构对齐 ——
 * Next.js 的 `app/listings/page.tsx` 只需 import 并渲染本组件，页面本身不动。
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ListingCard } from "../../lib/api";
import { PriceComparison } from "./PriceComparison";

type Sort = "fit" | "value" | "newest";

export function ListingsPage() {
  const [sort, setSort] = useState<Sort>("fit");
  const { data, isLoading, error } = useQuery({
    queryKey: ["listings", sort],
    queryFn: () => api.listings({ sort }),
  });

  if (isLoading) return <p className="text-sm text-neutral-500">Loading…</p>;
  if (error) return <p className="text-sm text-red-600">{String(error)}</p>;

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        {(["fit", "value", "newest"] as const).map((s) => (
          <button
            key={s}
            onClick={() => setSort(s)}
            className={`rounded px-3 py-1 text-sm ${
              sort === s
                ? "bg-slate-800 text-white"
                : "bg-neutral-100 text-neutral-700 hover:bg-neutral-200"
            }`}
          >
            {{ fit: "By fit", value: "By value", newest: "Newest" }[s]}
          </button>
        ))}
      </div>

      <div className="grid gap-3">
        {(data ?? []).map((listing) => (
          <ListingRow key={listing.listing_id} listing={listing} />
        ))}
      </div>
    </div>
  );
}

function ListingRow({ listing }: { listing: ListingCard }) {
  const [open, setOpen] = useState(false);

  return (
    <article className="rounded-lg border border-neutral-200 bg-white p-4">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="font-medium">
          {listing.address}
          <span className="ml-2 text-sm font-normal text-neutral-500">
            {listing.beds} bed · {listing.baths} bath · {listing.property_type}
          </span>
        </h3>
        {/* 两个分数正交，必须分开展示 —— 一套房可以「很划算但户型一般」 */}
        <div className="flex gap-2 text-sm">
          <ScoreBadge label="fit" value={listing.fit_score} />
          <ScoreBadge label="value" value={listing.value_score} />
        </div>
      </header>

      <PriceComparison listing={listing} />

      {listing.red_flags.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-1">
          {listing.red_flags.map((flag) => (
            <li
              key={flag}
              className="rounded bg-amber-50 px-2 py-0.5 text-xs text-amber-800"
            >
              {flag}
            </li>
          ))}
        </ul>
      )}

      <button
        onClick={() => setOpen((v) => !v)}
        className="mt-2 text-xs text-slate-600 underline"
      >
        {open ? "Hide rationale" : "Show rationale"}
      </button>

      {open && (
        <div className="mt-2 space-y-2 text-sm text-neutral-700">
          <p>
            <strong>Fit: </strong>
            {listing.fit_rationale}
          </p>
          <p>
            <strong>Value: </strong>
            {listing.value_rationale}
          </p>
          <footer className="text-xs text-neutral-400">
            {/* 归因字段 —— 让用户知道这个分数是按哪一版偏好/rubric 算的 */}
            Preference v{listing.preference_version} · rubric{" "}
            {listing.rubric_version.slice(0, 8)} · confidence {listing.confidence} ·{" "}
            {listing.days_on_market} days on market
          </footer>
        </div>
      )}
    </article>
  );
}

function ScoreBadge({ label, value }: { label: string; value: number }) {
  const tone =
    value >= 85 ? "bg-emerald-100 text-emerald-900" : value >= 70 ? "bg-sky-100 text-sky-900" : "bg-neutral-100 text-neutral-700";
  return (
    <span className={`rounded px-2 py-0.5 font-mono ${tone}`}>
      {label} {value.toFixed(0)}
    </span>
  );
}
