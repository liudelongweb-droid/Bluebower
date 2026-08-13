/**
 * 三源价格对比图。design.md §9 房源看板 —— 「产品价值」那一栏的核心。
 *
 * 三个源（§2.3）：
 *   1. 挂牌要价               Domain API
 *   2. 区域成交基线            维州政府 VPSR（已核实可得）
 *   3. Domain AVM 算法估价      ⚠️ 独立 package，可能不可得
 *
 * AVM 缺失时退化为两源 —— 但核心亮点仍成立：第三个「意见」变成
 * Research Agent 主动调研出的事实（在理由文本里），比一个 API 字段更有 agent 属性。
 */

import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis } from "recharts";
import type { ListingCard } from "../../lib/api";

const COLORS = {
  asking: "#334155",
  median: "#0284c7",
  avm: "#10b981",
};

/** 名字避开 recharts 的 `Bar` 组件。 */
interface PriceBar {
  name: string;
  value: number;
  fill: string;
}

export function PriceComparison({ listing }: { listing: ListingCard }) {
  const bars: PriceBar[] = (
    [
      { name: "Asking", value: listing.asking_price, fill: COLORS.asking },
      { name: "Suburb median", value: listing.vic_median_price, fill: COLORS.median },
      { name: "Domain AVM", value: listing.domain_avm_estimate, fill: COLORS.avm },
    ] satisfies Array<{ name: string; value: number | null; fill: string }>
  ).flatMap((b) => (b.value == null ? [] : [{ ...b, value: b.value }]));

  if (bars.length < 2) {
    return (
      <p className="mt-2 text-xs text-neutral-400">
        Not enough price data to compare (at least two sources needed)
      </p>
    );
  }

  const delta = listing.asking_vs_median_pct;

  return (
    <div className="mt-3">
      <div className="flex items-baseline gap-2 text-xs text-neutral-600">
        <span>Three-source price comparison</span>
        {delta != null && (
          <span
            className={
              delta > 0 ? "font-mono text-amber-700" : "font-mono text-emerald-700"
            }
          >
            Asking vs median {delta > 0 ? "+" : ""}
            {delta.toFixed(1)}%
          </span>
        )}
        {listing.domain_avm_estimate == null && (
          <span className="text-neutral-400">· AVM unavailable</span>
        )}
      </div>

      {/* 宽内容必须在自己的 overflow 容器里滚动，页面 body 绝不横向滚动 */}
      <div className="mt-1 h-24 w-full overflow-x-auto">
        <ResponsiveContainer width="100%" height="100%" minWidth={280}>
          <BarChart data={bars} margin={{ top: 4, right: 8, bottom: 4, left: 8 }}>
            <XAxis dataKey="name" tick={{ fontSize: 11 }} axisLine={false} tickLine={false} />
            <Tooltip
              formatter={(v: number) => `AUD ${v.toLocaleString()}`}
              contentStyle={{ fontSize: 12 }}
            />
            <Bar dataKey="value" radius={[3, 3, 0, 0]}>
              {bars.map((b) => (
                <Cell key={b.name} fill={b.fill} />
              ))}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
