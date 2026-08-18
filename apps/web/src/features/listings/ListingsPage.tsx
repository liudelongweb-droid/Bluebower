/**
 * 房源看板。design.md §9。
 *
 * §9.3 约束 2：按 feature 分目录，与未来路由结构对齐 ——
 * Next.js 的 `app/listings/page.tsx` 只需 import 并渲染本组件，页面本身不动。
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type CSSProperties } from "react";
import { api, type AssessmentRow, type ListingCard } from "../../lib/api";
import { ListingFeedback } from "./ListingFeedback";
import { FloorplanStrip, PhotoStrip, Thumbnail } from "./ListingPhotos";
import { ListingReview, ReviewDot } from "./ListingReview";
import { PriceComparison } from "./PriceComparison";
import { ScoreProvenance } from "./ScoreProvenance";

type Sort = "fit" | "value" | "newest";

const SORT_LABEL: Record<Sort, string> = {
  fit: "By fit",
  value: "By value",
  newest: "Newest",
};

export function ListingsPage() {
  const [sort, setSort] = useState<Sort>("fit");
  // 已成交的房源不可行动，所以默认不在列表里 —— 但录成交价的入口在卡片上，
  // 没有这个开关，value 轴唯一的地面真相就永远录不进来。
  const [includeClosed, setIncludeClosed] = useState(false);
  const { data, isLoading, error } = useQuery({
    queryKey: ["listings", sort, includeClosed],
    queryFn: () => api.listings({ sort, include_closed: includeClosed }),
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

        <button
          onClick={() => setIncludeClosed((v) => !v)}
          aria-pressed={includeClosed}
          title="Sold listings are where the value score finally gets checked"
          className={`ml-auto rounded-full px-4 py-1.5 text-[13px] transition-all duration-300 ease-fluid ${
            includeClosed
              ? "bg-ink text-white shadow-sm"
              : "bg-black/[0.04] text-ink-soft hover:bg-black/[0.07] hover:text-ink"
          }`}
        >
          Include sold
        </button>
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
      className="glow animate-rise relative overflow-hidden rounded-card border border-hairline/50 bg-white transition-all duration-500 ease-fluid hover:-translate-y-0.5 hover:border-hairline hover:shadow-[0_10px_36px_-12px_rgba(0,0,0,0.20)]"
      style={{ animationDelay: `${delayMs}ms` }}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="relative flex w-full items-start gap-4 p-5 text-left"
      >
        {/* 无图房源也占位，否则一列卡片的文字起始位置会参差不齐 */}
        <Thumbnail templates={listing.image_templates} />

        <div className="min-w-0 flex-1 space-y-1.5">
          <h3 className="flex items-center gap-2 text-[17px] font-medium tracking-[-0.01em]">
            {/* 收起状态下也要看得见「这条评没评过」—— 那是浏览时要一眼扫出来的 */}
            <ReviewDot state={listing.label_state} />
            <span className="truncate">{listing.address}</span>
            {listing.status !== "still_listed" && (
              <span className="shrink-0 rounded-full bg-black/[0.05] px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-ink-soft">
                {listing.status.replace("_", " ")}
              </span>
            )}
          </h3>
          <p className="text-[13px] text-ink-soft">
            {listing.suburb} · {listing.beds} bed · {listing.baths} bath
            {listing.asking_price
              ? ` · $${listing.asking_price.toLocaleString()}`
              : ""}
          </p>
          <Confidence listing={listing} />

          <p className="line-clamp-2 max-w-2xl pt-1 text-[13px] leading-relaxed text-ink-soft">
            {listing.fit_rationale}
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-5">
          <ScoreRing label="Fit" value={listing.fit_score} delayMs={delayMs + 180} accent />
          <ScoreRing label="Value" value={listing.value_score} delayMs={delayMs + 280} />
          <span
            className={`transition-transform duration-500 ease-fluid ${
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
          <div className="space-y-7 border-t border-hairline/50 px-5 py-5">
            {/* 图放最前 —— 展开卡片时最先想看的就是它。往下才是判定与依据，
                那才是 fit_score 的来源；图一张也不参与打分。

                户型图排在照片**之前**：翻照片是在找感觉，看户型图是在做判断，
                而后者的信息密度高得多。多数房源没有户型图，那时这一节整个不渲染，
                照片自然回到最前。 */}
            <FloorplanStrip
              templates={listing.floorplan_templates}
              address={listing.address}
            />
            <PhotoStrip templates={listing.image_templates} address={listing.address} />
            <Rationale listing={listing} />
            <CriteriaBreakdown rows={assessments} />
            <PriceComparison listing={listing} />
            {/* 反馈在标注**之前**：它是浏览时的顺手动作（留着 / 跳过），而标注是
                坐下来评分。两块挨着放是刻意的 —— 它们看起来像，实际上一个回流进
                下一轮评分、一个永远不回流，挨着才说得清这个区别。 */}
            <ListingFeedback listing={listing} />
            {/* 标注放最后 —— 它是你**看完之后**的判断。放在理由前面会让你先
                打分再读依据，而那正好把「独立于系统的标签」这件事做反了。 */}
            <ListingReview listing={listing} />
            {/* 归因与重评在最底下：它讲的是「这个分数本身」而不是这套房子，
                属于读完全部内容之后才会问的问题。 */}
            <ScoreProvenance listing={listing} />
          </div>
        </div>
      </div>
    </article>
  );
}

/**
 * 数字从 0 滚到目标值。
 *
 * 用 rAF 而不是 CSS：要滚的是**文本内容**，CSS 只能动画属性值。
 * （`@property` + counter 那套能做，但滚动的是整数，到不了这里要的一位小数。）
 *
 * 缓动是 easeOutCubic —— 起步快、末尾慢，读的人在数字停住之前就已经知道大概是多少了。
 * `prefers-reduced-motion` 下直接落终值：这是**信息**，不能因为关了动效就读不到。
 */
function useCountUp(target: number, delayMs: number): number {
  const [value, setValue] = useState(0);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setValue(target);
      return;
    }
    let frame = 0;
    let startedAt = 0;
    const timer = window.setTimeout(() => {
      const step = (now: number) => {
        if (!startedAt) startedAt = now;
        const progress = Math.min((now - startedAt) / 900, 1);
        setValue(target * (1 - (1 - progress) ** 3));
        if (progress < 1) frame = requestAnimationFrame(step);
      };
      frame = requestAnimationFrame(step);
    }, delayMs);

    return () => {
      window.clearTimeout(timer);
      cancelAnimationFrame(frame);
    };
  }, [target, delayMs]);

  return value;
}

const RING_RADIUS = 21;
const RING_CIRCUMFERENCE = 2 * Math.PI * RING_RADIUS;

/**
 * 环形分数。环是**量表**（meter）：满圈 = 100，所以未填充的轨道要用同色系的浅步，
 * 而不是中性灰 —— 状态要在整条轨道上都读得出来，不只是在填充的那一段。
 *
 * Fit 是主角、Value 是参照，所以只有 Fit 拿强调色（emphasis，不是分类配色）——
 * 两个环都上色会让人以为它们是两个并列的类别。
 */
function ScoreRing({
  label,
  value,
  delayMs,
  accent,
}: {
  label: string;
  value: number;
  delayMs: number;
  accent?: boolean;
}) {
  const shown = useCountUp(value, delayMs);
  const stroke = accent ? "#0071e3" : "#8e8e93";
  const track = accent ? "#cde2fb" : "rgba(0,0,0,0.07)";
  const clamped = Math.min(Math.max(value, 0), 100);

  return (
    <div className="flex flex-col items-center gap-1.5">
      <div className="relative size-[52px]">
        {/* -90° 让 0 点落在正上方 —— 环从 12 点开始画，而不是 3 点。 */}
        <svg width="52" height="52" viewBox="0 0 52 52" className="-rotate-90" aria-hidden>
          <circle cx="26" cy="26" r={RING_RADIUS} fill="none" stroke={track} strokeWidth="3" />
          <circle
            cx="26"
            cy="26"
            r={RING_RADIUS}
            fill="none"
            stroke={stroke}
            strokeWidth="3"
            strokeLinecap="round"
            strokeDasharray={RING_CIRCUMFERENCE}
            strokeDashoffset={RING_CIRCUMFERENCE * (1 - clamped / 100)}
            className="ring-draw"
            style={
              {
                "--ring-circumference": RING_CIRCUMFERENCE,
                animationDelay: `${delayMs}ms`,
              } as CSSProperties
            }
          />
        </svg>
        {/* 滚动中的数字用等宽字形 —— 比例字形下每帧宽度都在变，整个数字会左右抽搐。 */}
        <span className="tnum absolute inset-0 flex items-center justify-center text-[15px] font-semibold tracking-[-0.01em]">
          {shown.toFixed(1)}
        </span>
      </div>
      <span className="text-[10px] uppercase tracking-[0.06em] text-ink-soft">{label}</span>
    </div>
  );
}

/**
 * 分数的可信度标记。
 *
 * **这条信息此前一处都没显示**，而 `confidence` 字段一直在 `ListingCard` 里 ——
 * 与 value_rationale、red_flags 同一类遗漏：数据取到了，界面上没有入口。
 *
 * 它和准则覆盖率是**两个不同的量**，必须分开说：覆盖率回答「有多少条准则判出来了」，
 * 置信度回答「判出来的那些有多站得住」。一套 100% 覆盖但 confidence=low 的房源，
 * 意思是每条准则都判了、而模型认为支撑这些判定的证据偏薄。
 *
 * `research_degraded` 又是第三件事，也是最严重的一件：调研墙钟超时或撞了工具
 * 上限，这个分数是**拿部分数据算出来的**。`persist.py` 里它与 confidence=low
 * 任一成立都会让候选变成 `SCORED_DEGRADED`，但对读的人来说该做的事完全不同 ——
 * 一个是「再查查」，一个是「这个结论本身就弱」。所以这里分开呈现，不合并成
 * 一个「已降级」徽章。
 */
function Confidence({ listing }: { listing: ListingCard }) {
  const low = listing.confidence === "low";
  if (!low && !listing.research_degraded) return null;

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {listing.research_degraded && (
        <span
          className="rounded-full px-2 py-0.5 text-[10px] uppercase tracking-[0.06em]"
          style={{ background: "rgba(208,59,59,0.10)", color: "#d03b3b" }}
        >
          partial research
        </span>
      )}
      {low && (
        <span className="rounded-full bg-amber-500/12 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-amber-700">
          low confidence
        </span>
      )}
    </div>
  );
}

/** 展开区里那句说明 —— 徽章说「是什么」，这里说「所以呢」。 */
function ConfidenceNote({ listing }: { listing: ListingCard }) {
  const low = listing.confidence === "low";
  if (!low && !listing.research_degraded) return null;

  return (
    <p className="max-w-3xl text-[12px] leading-relaxed text-ink-soft">
      {listing.research_degraded
        ? "Research stopped early — it hit the time or tool-call limit, so this score was computed from partial findings. Worth a second look before acting on it."
        : "The model rated its own evidence as thin. Every criterion was still judged; it is the support behind those judgements that is weak, not the coverage."}
    </p>
  );
}

/**
 * 两段散文理由 + 红旗。
 *
 * **卡片头部的 `line-clamp-2` 是摘要，不是全文。** fit_rationale 实测五六百字
 * ——「哪条准则拉高了、哪条判不出来、为什么」全在里面，两行装不下也不该装：
 * 收起态的卡片是用来扫的，理由的完整版属于展开态。
 *
 * value_rationale 与 red_flags 此前**从未渲染过** —— 字段一直在 `ListingCard` 里
 * 拿着，界面上没有任何入口。Value 有环形分数却没有理由，等于给了个数字不给依据；
 * 红旗更是最不该被藏起来的那一类信息。
 */
function Rationale({ listing }: { listing: ListingCard }) {
  return (
    <section className="space-y-4">
      <ConfidenceNote listing={listing} />

      <div className="space-y-1.5">
        <h4 className="text-[13px] font-medium">Why it fits</h4>
        <p className="max-w-3xl text-[13px] leading-relaxed text-ink-soft">
          {listing.fit_rationale}
        </p>
      </div>

      {listing.value_rationale && (
        <div className="space-y-1.5">
          <h4 className="text-[13px] font-medium">On value</h4>
          <p className="max-w-3xl text-[13px] leading-relaxed text-ink-soft">
            {listing.value_rationale}
          </p>
        </div>
      )}

      {listing.red_flags.length > 0 && (
        <div className="space-y-1.5">
          {/* 状态色配图标与文字一起出现，颜色从不单独承担含义。 */}
          <h4
            className="flex items-center gap-1.5 text-[13px] font-medium"
            style={{ color: "#d03b3b" }}
          >
            <svg width="13" height="13" viewBox="0 0 16 16" aria-hidden>
              <path
                d="M8 1.5L15 14H1L8 1.5Z"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinejoin="round"
              />
              <path d="M8 6v3.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
              <circle cx="8" cy="11.6" r="0.8" fill="currentColor" />
            </svg>
            Red flags
          </h4>
          <ul className="max-w-3xl list-disc space-y-1 pl-4 marker:text-ink-soft/45">
            {listing.red_flags.map((flag) => (
              <li key={flag} className="text-[13px] leading-relaxed text-ink-soft">
                {flag}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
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
        {rows.map((r, i) => {
          const unknown = r.verdict === "unknown";
          // 逐条错开，和列表卡片同一套节奏（只是更快 —— 这里是展开后的细节，
          // 不该让人再等一遍入场）。判不出来的那条本就淡，不参与叠加。
          const rowDelay = i * 45;
          return (
            <li
              key={r.criterion_key}
              className={`animate-rise grid grid-cols-[1fr_auto] items-baseline gap-x-4 rounded-lg px-3 py-2.5 transition-colors duration-300 hover:bg-black/[0.02] ${
                unknown ? "opacity-55" : ""
              }`}
              style={{ animationDelay: `${rowDelay}ms` }}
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
                    className={`meter-grow h-full rounded-full ${
                      unknown ? "bg-transparent" : "bg-accent"
                    }`}
                    style={{
                      width: `${(r.score ?? 0) * 100}%`,
                      animationDelay: `${rowDelay + 120}ms`,
                    }}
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
