/**
 * 人工标注 —— eval 的地面真相，就标在卡片上。design.md §7。
 *
 * ## 为什么在这里，而不是一个 TOML 文件
 *
 * 上一版把 golden set 放在 `eval/golden/valuation.toml` 里手填。那个形状注定
 * 没人会去用：标注和「看房源」是两件分开的事，于是标注永远排在别的事后面。
 * 放在卡片上，它就成了浏览过程的一部分 —— 这也正是 §7 里那两条自动标签源
 * （反馈行为、成交价）之所以值钱的原因：它们不需要你专门腾出时间。
 *
 * ## 两轴的输入形状不同，这不是不对称
 *
 *   fit         1–10 主观评分     只有你知道「多符合我的偏好」
 *   sold_price  真实成交价       市场裁决「这个价合不合理」
 *
 * value 轴刻意**不是**一个 1–10 的评分。凭感觉给价格打分是把它当成偏好，而它
 * 不是 —— 那是你手里私有信息最少的一轴。让模型打分更糟：`value_score` 本来就是
 * 模型产出的，标签也归模型的话，指标测的就是模型与自己一致。
 *
 * ⚠️ 成交价目前只能手工录：维州政府只发布 suburb 中位价，不发布逐笔成交。
 *
 * ## 三态，不是一个「已 review」的勾
 *
 * fit 标签评的是「多符合**当时的**我」。你调了预算或改了准则之后，旧标签未必
 * 还成立。一个布尔值表达不了这件事，而它恰好是 eval 里最容易静默出错的地方 ——
 * 拿旧标签去评新准则算出来的分，指标看起来完全正常。
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ListingCard } from "../../lib/api";

/** 与 `contracts/evaluation.py` 的 `FIT_MIN`/`FIT_MAX` 一致。 */
const FIT_SCALE = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;

/**
 * 锚点只放在偶数档，奇数档是「介于两者之间」。
 *
 * **不给每一档都编一句话**是刻意的：十句互相分不清的描述比五句清楚的更难用，
 * 而人本来就是先落到锚点、再微调一格。
 */
const FIT_MEANING: Record<number, string> = {
  2: "Would not look",
  4: "Probably not",
  6: "Might glance",
  8: "Want to see it",
  10: "Definitely seeing it",
};

/** 奇数档借上下两个锚点说话。 */
function fitMeaning(score: number): string {
  return FIT_MEANING[score] ?? `Between ${FIT_MEANING[score - 1]} and ${FIT_MEANING[score + 1]}`;
}

/** ≥8 算「相关」——  precision@k 的分子数的就是它。与 `FIT_RELEVANT` 一致。 */
const FIT_RELEVANT = 8;

/**
 * value 轴五态的**显示**。判定不在这里 —— 它在 `contracts/evaluation.py` 的
 * `value_state()`，由服务端算好随卡片下发。
 *
 * 这里只剩措辞与配色，也就是真正属于界面的那部分。判定规则曾经是这个文件里的
 * 四个 if，而那让「这个分数验证了没有」变成了一个界面细节 —— 它是领域事实。
 *
 * ⚠️ **成交价输入框在五档里都渲染**，哪怕状态说房子还在市场上。
 *
 * 曾经它只在 `awaiting_price` / `verified` 出现，理由听起来很对（「还没卖就
 * 没有可填的东西」）——但它与 `value_state()` 里那条「录进来的价格压过爬来的
 * 状态」直接打架，而那条才是对的：`listing.status` 来自采集，会滞后、会漏，
 * 本仓库当下更是**没有任何东西会把它置成 `sold`**（数据来自手工另存的页面）。
 * 于是那个框永远够不着，value 轴的地面真相永远录不进来。
 *
 * 你知道它卖了多少，就该能填 —— 填进去之后 `value_state()` 自己会把这条
 * 翻成 `verified`。状态的作用退回它该在的地方：**措辞与紧迫度**，而不是权限。
 */
const VALUE_REGIME: Record<
  ListingCard["value_state"],
  { tag: string; tone: string; explain: string; prompt: string }
> = {
  conjecture: {
    tag: "conjecture",
    tone: "bg-black/[0.05] text-ink-soft",
    explain:
      "Still on the market, so nothing has tested this score yet. It is the model's claim about the asking price — its own confidence is all you have to weigh it by until it sells.",
    prompt: "If you know it sold, put the price here",
  },
  under_offer: {
    tag: "under offer",
    tone: "bg-black/[0.05] text-ink-soft",
    explain:
      "A price has been agreed but not published. The value score is still an unverified claim.",
    prompt: "Price once it is published",
  },
  awaiting_price: {
    tag: "awaiting price",
    // 琥珀：**五档里唯一在等你动手的一档**，别让它和其余四档看起来一样
    tone: "bg-amber-500/12 text-amber-700",
    explain:
      "It sold, and what it went for is the only thing that can check the value score. Agents often publish the price a few days later — open the listing again and it gets picked up on its own. Type it in when the price is never published, or when you heard it elsewhere.",
    prompt: "What it sold for",
  },
  verified: {
    tag: "verified",
    tone: "bg-accent/10 text-accent",
    explain: "It sold and you recorded the price — this one is ground truth now.",
    prompt: "What it sold for",
  },
  unverifiable: {
    tag: "never settled",
    tone: "bg-black/[0.05] text-ink-soft",
    explain:
      "Withdrawn without selling, so this score will never be checked against anything. Not the same as waiting — there is no verdict coming. Unless it went through off-market, in which case the price below settles it after all.",
    prompt: "Price, if it sold off-market",
  },
};

const STATE_CHIP: Record<ListingCard["label_state"], { label: string; tone: string }> = {
  unlabelled: { label: "not reviewed", tone: "bg-black/[0.05] text-ink-soft" },
  current: { label: "reviewed", tone: "bg-accent/10 text-accent" },
  // 琥珀而不是红：这不是错误，是「该再看一眼了」。
  stale: { label: "needs re-review", tone: "bg-amber-500/12 text-amber-700" },
};

/**
 * 卡片头部的小圆点。**收起状态下也要看得见** —— 「哪些还没评」是浏览时要一眼
 * 扫出来的东西，藏在展开区里就等于没有。
 */
export function ReviewDot({ state }: { state: ListingCard["label_state"] }) {
  const tone =
    state === "current"
      ? "bg-accent"
      : state === "stale"
        ? "bg-amber-500"
        : "bg-black/15";
  return (
    <span
      className={`inline-block size-1.5 shrink-0 rounded-full ${tone}`}
      // 颜色不能是唯一的信息载体 —— 色觉障碍下三态会塌成一态
      role="img"
      aria-label={STATE_CHIP[state].label}
      title={STATE_CHIP[state].label}
    />
  );
}

export function ListingReview({ listing }: { listing: ListingCard }) {
  const qc = useQueryClient();
  const [note, setNote] = useState(listing.label_note ?? "");
  const [soldPrice, setSoldPrice] = useState(
    listing.label_sold_price === null ? "" : String(listing.label_sold_price),
  );

  const save = useMutation({
    mutationFn: (body: { fit?: number | null; sold_price?: number | null; note?: string | null }) =>
      api.putLabel(listing.listing_id, {
        // 三个字段每次都整体提交：后端是覆盖式写入，只发改动的那个会把
        // 其余两个清空。这是 PUT 的语义，不是遗漏。
        fit: listing.label_fit,
        sold_price: listing.label_sold_price,
        note: listing.label_note,
        ...body,
      }),
    // 服务端会重算 label_state（它依赖当前偏好版本），所以刷新整个列表而不是
    // 在本地拼一个乐观更新 —— 本地拼等于把那条判定规则又实现一遍。
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["listings"] }),
  });

  const chip = STATE_CHIP[listing.label_state];
  const regime = VALUE_REGIME[listing.value_state];
  const premium =
    listing.label_sold_price && listing.asking_price
      ? (listing.label_sold_price - listing.asking_price) / listing.asking_price
      : null;

  return (
    <section className="space-y-3 rounded-card border border-dashed border-hairline bg-black/[0.015] p-4">
      <div className="flex items-baseline justify-between gap-3">
        <h4 className="text-[13px] font-medium">Your verdict</h4>
        <span
          className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] ${chip.tone}`}
        >
          {chip.label}
        </span>
      </div>

      {listing.label_state === "stale" && (
        <p className="text-[11px] leading-relaxed text-amber-700">
          Your preferences or criteria changed after you rated this. The rating describes
          what you wanted then, so the evaluation treats it as due for another look.
        </p>
      )}

      <p className="text-[11px] leading-relaxed text-ink-soft">
        This is the ground truth the scores get measured against — it never feeds back into
        them. Rate how well it fits <em>you</em>; the price is judged separately, by what it
        eventually sells for.
      </p>

      {/* ── fit：1–10 */}
      <div className="space-y-1.5">
        <span className="block text-[11px] uppercase tracking-[0.06em] text-ink-soft">
          Fit — how well it matches what you want
        </span>
        <div className="flex flex-wrap gap-1">
          {FIT_SCALE.map((score) => (
            <button
              key={score}
              type="button"
              disabled={save.isPending}
              title={fitMeaning(score)}
              aria-pressed={listing.label_fit === score}
              // 再点一次取消 —— 标错了要能退回「没标」，而不是被迫留一个分数
              onClick={() => save.mutate({ fit: listing.label_fit === score ? null : score })}
              className={`tnum size-8 rounded-lg text-[13px] transition-all duration-300 ease-fluid disabled:opacity-40 ${
                listing.label_fit === score
                  ? "bg-ink text-white"
                  : // ≥8 的档位给一点底色：相关线的位置是 precision@k 的定义，
                    // 让它在按钮上就看得见，而不是藏在文档里
                    score >= FIT_RELEVANT
                    ? "bg-accent/[0.07] text-ink-soft hover:bg-accent/15 hover:text-ink"
                    : "bg-white text-ink-soft hover:bg-black/[0.06] hover:text-ink"
              }`}
            >
              {score}
            </button>
          ))}
        </div>
        {listing.label_fit && (
          <span className="block text-[11px] text-ink-soft">
            {fitMeaning(listing.label_fit)}
            {listing.label_fit >= FIT_RELEVANT && " — counts as a hit for precision@10"}
          </span>
        )}
      </div>

      {/* ── value：成交价，不是评分。四种状态，见 valueRegime */}
      <div className="space-y-1.5">
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-[11px] uppercase tracking-[0.06em] text-ink-soft">
            Value — settled by what it sells for
          </span>
          <span
            className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] ${regime.tone}`}
          >
            {/* 没有地面真相时，模型自己的 confidence 是关于这个数字可靠性的
                全部信息 —— 所以只在那两档把它并进标签，有了真相之后它就无关了。 */}
            {regime.tag}
            {(listing.value_state === "conjecture" ||
              listing.value_state === "under_offer") &&
              ` · ${listing.confidence} confidence`}
          </span>
        </div>

        <p className="text-[11px] leading-relaxed text-ink-soft">{regime.explain}</p>

        <input
          type="number"
          inputMode="numeric"
          value={soldPrice}
          // placeholder 随状态变 —— 状态管的是措辞与紧迫度，不是权限。
          placeholder={regime.prompt}
          aria-label={`${listing.address} sold price`}
          onChange={(e) => setSoldPrice(e.target.value)}
          // blur 时才提交：边打字边发会给一个七位数发出七次请求，而每次都是
          // 一版新的标签行。
          onBlur={() => {
            const raw = soldPrice.trim();
            const next = raw === "" ? null : Number(raw);
            if (next !== null && (!Number.isFinite(next) || next <= 0)) return;
            if (next === listing.label_sold_price) return;
            save.mutate({ sold_price: next });
          }}
          className="tnum w-full rounded-lg border border-hairline/70 bg-white px-2.5 py-1.5 text-[13px] transition-colors duration-200 focus:border-accent focus:outline-none"
        />

        {premium !== null && (
          // 溢价率就是 value 轴的地面真相本身（见 harness.realised_premium），
          // 所以把它算出来显示 —— 它比成交价本身更能说明「这个挂牌价定得对不对」，
          // 也让「模型说 78 分」与「实际 +9%」能并排读。
          <span className="tnum block text-[12px]">
            <strong className={premium >= 0 ? "text-accent" : "text-amber-700"}>
              {premium >= 0 ? "+" : ""}
              {(premium * 100).toFixed(1)}%
            </strong>{" "}
            <span className="text-ink-soft">
              vs asking — the model said {listing.value_score.toFixed(0)}
            </span>
          </span>
        )}
      </div>

      {/* ── note */}
      <textarea
        value={note}
        rows={2}
        placeholder="Why — for your own recall. Any language."
        onChange={(e) => setNote(e.target.value)}
        onBlur={() => {
          if (note === (listing.label_note ?? "")) return;
          save.mutate({ note: note.trim() || null });
        }}
        className="w-full resize-y rounded-lg border border-hairline/70 bg-white px-2.5 py-1.5 text-[13px] leading-relaxed transition-colors duration-200 focus:border-accent focus:outline-none"
      />

      {save.error && <p className="text-[12px] text-red-600">{String(save.error)}</p>}
    </section>
  );
}
