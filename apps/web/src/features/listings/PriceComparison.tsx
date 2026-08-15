/**
 * 三源价格对比 —— 一条价格数轴上的点图。design.md §9 房源看板。
 *
 * 三个源（§2.3）：
 *   1. 挂牌要价               Domain API / REA 另存页
 *   2. 区域成交基线            维州政府 VPSR（已核实可得）
 *   3. Domain AVM 算法估价      ⚠️ 独立 package，可能不可得
 *
 * AVM 缺失时退化为两源 —— 但核心亮点仍成立：第三个「意见」变成
 * Research Agent 主动调研出的事实（在理由文本里），比一个 API 字段更有 agent 属性。
 *
 * **为什么不是柱状图。** 柱子从 0 起，而这几个价格全挤在 $2M 上下 ——
 * 三根等高柱子里那 8% 的差价目视为零，可那 8% 正是整张图要说的事。
 * 换成共享一条轴的点图，坐标轴只覆盖数据实际张开的区间，同样的差价占满半屏。
 *
 * **区间带是这次改动的另一半。** EOI / 拍卖房源给的是
 * "Indicative price: $2,100,000 - $2,300,000"，`asking_price` 是 collector 压出来的
 * 中值。把它画成一个点等于假装我们知道得比实际更精确 —— 带子画出真实的不确定度，
 * 圆点仍标在中值上（排序与硬过滤用的就是它）。
 *
 * 配色走 dataviz skill 的分类槽位 1/2/3（blue / orange / aqua），
 * 在**白色卡面**上跑过 `validate_palette.js --pairs all`：
 * 亮度带、彩度、CVD 全对分离 ΔE 9.2、常视 ΔE 26.9 全部 PASS；
 * aqua 对比度 2.82 触发 relief 规则 —— 图例里那行**可见数值**就是它的兑现，
 * 而形状（实心圆 / 菱形 / 空心圆）让身份在完全色盲下也不丢。
 */

import { useState } from "react";
import type { ListingCard } from "../../lib/api";

type SeriesKey = "asking" | "median" | "avm";

const SERIES: Record<SeriesKey, { color: string; label: string }> = {
  asking: { color: "#0071e3", label: "Asking" },
  median: { color: "#eb6834", label: "Suburb median" },
  avm: { color: "#1baf7a", label: "Domain AVM" },
};

interface Point {
  key: SeriesKey;
  value: number;
}

/** 轴上取「好看」的刻度步长：1 / 2 / 5 × 10ⁿ 里第一个不小于 x 的。 */
function niceStep(x: number): number {
  const magnitude = 10 ** Math.floor(Math.log10(x));
  for (const m of [1, 2, 5, 10]) {
    if (magnitude * m >= x) return magnitude * m;
  }
  return magnitude * 10;
}

/** 图例与 tooltip 用的精度：百万给两位小数，否则整千。 */
function money(v: number): string {
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${Math.round(v / 1_000)}K`;
  return `$${v}`;
}

/**
 * 轴端刻度。精度**跟着刻度步长走**，不能写死。
 *
 * 写死一位小数会让刻度说谎：步长 $50K 时轴端可能落在 $1,450,000，
 * 而 `$1.5M` 与右端的 `$1.6M` 一起读出来是「跨度 100K」—— 实际是 150K。
 * 轴端是全图唯一的绝对参照，它必须精确到能还原自己那个刻度。
 */
function tickLabel(v: number, step: number): string {
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(step >= 200_000 ? 1 : 2)}M`;
  if (v >= 1_000) return `$${Math.round(v / 1_000)}K`;
  return `$${v}`;
}

/** 形状是**第二编码通道** —— 色盲、灰度打印、forced-colors 下身份仍在。 */
function Mark({ series, className = "" }: { series: SeriesKey; className?: string }) {
  const { color } = SERIES[series];
  if (series === "median") {
    return (
      <span
        className={`inline-block size-2.5 rotate-45 ${className}`}
        style={{ background: color }}
        aria-hidden
      />
    );
  }
  if (series === "avm") {
    return (
      <span
        className={`inline-block size-2.5 rounded-full border-2 bg-white ${className}`}
        style={{ borderColor: color }}
        aria-hidden
      />
    );
  }
  return (
    <span
      className={`inline-block size-2.5 rounded-full ${className}`}
      style={{ background: color }}
      aria-hidden
    />
  );
}

export function PriceComparison({ listing }: { listing: ListingCard }) {
  const [hovered, setHovered] = useState<SeriesKey | null>(null);

  const points: Point[] = (
    [
      { key: "asking", value: listing.asking_price },
      { key: "median", value: listing.vic_median_price },
      { key: "avm", value: listing.domain_avm_estimate },
    ] satisfies Array<{ key: SeriesKey; value: number | null }>
  ).flatMap((p) => (p.value == null ? [] : [{ key: p.key, value: p.value }]));

  // 区间要两端齐全才画 —— 只有一端说明解析出的是单个金额，不是区间。
  const band =
    listing.price_low != null && listing.price_high != null
      ? { low: listing.price_low, high: listing.price_high }
      : null;

  // 一个点又没有区间 = 轴上什么都比不了，退化成文案。
  if (points.length < 2 && !band) {
    return (
      <p className="mt-2 text-[12px] text-ink-soft">
        Not enough price data to compare (at least two sources, or a guide range, needed)
      </p>
    );
  }

  // ── 轴的定义域：只覆盖数据实际张开的范围，两端留白后对齐到整刻度。
  const spread = [...points.map((p) => p.value), ...(band ? [band.low, band.high] : [])];
  const rawLo = Math.min(...spread);
  const rawHi = Math.max(...spread);
  // 所有值撞在一点时人为张开 ±5%，否则除以零。
  const span = rawHi - rawLo || rawHi * 0.1;
  const step = niceStep(span / 2);
  const lo = Math.floor((rawLo - span * 0.15) / step) * step;
  const hi = Math.ceil((rawHi + span * 0.15) / step) * step;
  const pct = (v: number) => ((v - lo) / (hi - lo)) * 100;

  const delta = listing.asking_vs_median_pct;

  return (
    <section className="mt-1">
      <div className="flex items-baseline justify-between gap-3">
        <h4 className="text-[13px] font-medium">Price</h4>
        {delta != null && (
          // 方向不靠颜色单独承担 —— 箭头 + 文字先说清，颜色只是强化。
          <span
            className="tnum text-[12px]"
            style={{ color: delta > 0 ? "#b45309" : "#006300" }}
          >
            {delta > 0 ? "↑" : "↓"} {Math.abs(delta).toFixed(1)}% vs suburb median
          </span>
        )}
      </div>

      {/* 数轴。宽内容在自己的容器里，页面 body 绝不横向滚动。 */}
      <div className="relative mt-5 h-14 select-none">
        {/* 区间带：真实的不确定度。10% wash —— 是底色不是色块。 */}
        {band && (
          <div
            className="absolute top-2 h-6 rounded-md transition-all duration-700 ease-fluid"
            style={{
              left: `${pct(band.low)}%`,
              width: `${pct(band.high) - pct(band.low)}%`,
              background: `color-mix(in srgb, ${SERIES.asking.color} 12%, transparent)`,
              boxShadow: `inset 1px 0 0 color-mix(in srgb, ${SERIES.asking.color} 45%, transparent),
                          inset -1px 0 0 color-mix(in srgb, ${SERIES.asking.color} 45%, transparent)`,
            }}
            aria-hidden
          />
        )}

        {/* 轴线：一步之遥的灰、1px 实线、退到背景里去。 */}
        <div className="absolute inset-x-0 top-[19px] h-px bg-hairline" aria-hidden />

        {points.map((p) => {
          const active = hovered === p.key;
          return (
            <div
              key={p.key}
              className="absolute top-0 h-10 w-8 -translate-x-1/2 cursor-default"
              style={{ left: `${pct(p.value)}%` }}
              onMouseEnter={() => setHovered(p.key)}
              onMouseLeave={() => setHovered(null)}
              onFocus={() => setHovered(p.key)}
              onBlur={() => setHovered(null)}
              tabIndex={0}
              role="img"
              aria-label={`${SERIES[p.key].label} ${money(p.value)}`}
            >
              {/* 命中区比标记大得多（32×40）—— 10px 的点直接当热区太难点中。 */}
              <Mark
                series={p.key}
                className={`absolute left-1/2 top-[14px] -translate-x-1/2 transition-transform duration-300 ease-fluid ${
                  active ? "scale-150" : ""
                }`}
              />
              {/* 2px 白色描边环：点与点、点与轴线重叠时仍分得开。 */}
              <span
                className="pointer-events-none absolute left-1/2 top-[14px] size-2.5 -translate-x-1/2 rounded-full"
                style={{ boxShadow: "0 0 0 2px #fff" }}
                aria-hidden
              />
            </div>
          );
        })}

        {/* tooltip 单独渲染在标记层之上，避免被相邻热区盖住。 */}
        {hovered &&
          (() => {
            const point = points.find((p) => p.key === hovered)!;
            const at = pct(point.value);
            return (
              <div
                className="pointer-events-none absolute -top-1 z-10 whitespace-nowrap rounded-md bg-ink px-2 py-1 text-[11px] text-white shadow-lg"
                style={{
                  left: `${at}%`,
                  // 横向锚点随位置从「左对齐」滑到「右对齐」：轴最左端时 0%、
                  // 最右端时 -100%，中间线性。卡片是 overflow-hidden，固定
                  // -50% 会让两端的 tooltip 被裁掉半句话。
                  transform: `translate(-${at}%, -100%)`,
                }}
              >
                {SERIES[hovered].label} ·{" "}
                <span className="tnum">${point.value.toLocaleString()}</span>
              </div>
            );
          })()}

        {/* 轴端刻度：只标两端，中间的值由图例和 tooltip 承担。 */}
        <div className="tnum absolute inset-x-0 top-[30px] flex justify-between text-[11px] text-ink-soft">
          <span>{tickLabel(lo, step)}</span>
          <span>{tickLabel(hi, step)}</span>
        </div>
      </div>

      {/* 图例 = 身份 + 数值。两个源以上图例必须在；数值就地给出，
          同时兑现 aqua 那条对比度 relief（可见标签）。 */}
      <ul className="mt-1 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-[12px]">
        {(Object.keys(SERIES) as SeriesKey[]).map((key) => {
          const point = points.find((p) => p.key === key);
          const range = key === "asking" && band ? band : null;
          return (
            <li
              key={key}
              className={`flex items-center gap-2 ${point || range ? "" : "opacity-45"}`}
            >
              <Mark series={key} />
              <span className="text-ink-soft">{SERIES[key].label}</span>
              <span className="tnum">
                {range
                  ? `${money(range.low)} – ${money(range.high)}`
                  : point
                    ? money(point.value)
                    : "unavailable"}
              </span>
            </li>
          );
        })}
      </ul>

      {/* 中介原文。区间带是我们解析出来的，这行是依据本身 ——
          而且它常带着 EOI 截止时间，那是价格之外真正要看的信息。 */}
      {listing.price_guide_text && (
        <p className="mt-2 text-[11px] leading-relaxed text-ink-soft">
          {listing.price_guide_text}
        </p>
      )}
    </section>
  );
}
