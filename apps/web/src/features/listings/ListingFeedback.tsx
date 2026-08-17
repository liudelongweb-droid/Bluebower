/**
 * 反馈回路的入口。design.md §5.5。
 *
 * ## 它和上面那块「Your verdict」不是一回事
 *
 * 后端与客户端函数（`api.submitFeedback`）早就写好了，界面上一直没有入口 ——
 * 于是 §5.5 这条回路在代码里存在、在使用中不存在。这个组件补的是那个口子。
 *
 *   标签（ListingReview）   1–10 分 + 成交价   eval 的地面真相，**永不回流进分数**
 *   反馈（这里）            liked / skipped     偏好信号，**将来会影响下一轮评分**
 *
 * 两者必须分开，否则「这个分数被什么影响过」这个问题答不上来：拿会回流的信号
 * 去当地面真相，指标测的就是模型与自己一致。
 *
 * ## 真正值钱的是那句话，不是那个按钮
 *
 * `reason` 是 §5.6 方案 C 的 embedding 输入。一个 skipped 只说明这一套不行；
 * 「太靠主干道」能在下一批里匹配到另一套临街的房子，并变成 Valuation 手里的
 * 一条 `similar_to_skipped` 对比。所以理由框不是可选的附属品，它是这条路的目的 ——
 * 界面上也就不该把它藏在二级操作里。
 *
 * ## ⚠️ 现在还没有任何东西读它
 *
 * `feedback` 表只有写入方（本组件 → `POST /api/feedback`），检索是阶段 8。
 * 界面上直说这件事，而不是让人以为自己点的每一下都在改分数 —— 攒数据本来就
 * 要时间，把入口做出来是攒数据的前提，假装它已经生效则是另一回事。
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type ListingCard } from "../../lib/api";

type Verdict = "liked" | "skipped";

const VERDICT_COPY: Record<Verdict, { label: string; recorded: string; placeholder: string }> = {
  liked: {
    label: "Keep",
    recorded: "Kept",
    placeholder: "What made this one worth keeping? Any language.",
  },
  skipped: {
    label: "Pass",
    recorded: "Passed",
    // 拒绝的理由比喜欢的理由更可复用 —— 它描述的是一个可以再次出现的属性
    placeholder: "Why not? The reason is what gets matched against future listings.",
  },
};

export function ListingFeedback({ listing }: { listing: ListingCard }) {
  const qc = useQueryClient();
  const [reason, setReason] = useState(listing.feedback_reason ?? "");
  const current = listing.feedback_verdict;

  const send = useMutation({
    mutationFn: (verdict: Verdict) =>
      api.submitFeedback(listing.listing_id, verdict, reason.trim() || undefined),
    // 卡片上的 feedback_* 由服务端从表里读回来，所以刷新列表而不是本地拼状态
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["listings"] }),
  });

  return (
    <section className="space-y-3 rounded-card border border-hairline/60 bg-white p-4">
      <div className="flex items-baseline justify-between gap-3">
        <h4 className="text-[13px] font-medium">Keep or pass</h4>
        {current && (
          <span className="text-[11px] text-ink-soft">
            {VERDICT_COPY[current].recorded}
            {listing.feedback_at &&
              ` · ${new Date(listing.feedback_at).toLocaleDateString()}`}
          </span>
        )}
      </div>

      <p className="text-[11px] leading-relaxed text-ink-soft">
        This one feeds back. Unlike your rating below, it is a preference signal — the
        reason you give is what future listings get compared against, so a sentence is
        worth more here than the button.
      </p>

      <textarea
        value={reason}
        rows={2}
        placeholder={VERDICT_COPY[current ?? "skipped"].placeholder}
        aria-label={`Reason for ${listing.address}`}
        onChange={(e) => setReason(e.target.value)}
        className="w-full resize-y rounded-lg border border-hairline/70 bg-white px-2.5 py-1.5 text-[13px] leading-relaxed transition-colors duration-200 focus:border-accent focus:outline-none"
      />

      <div className="flex flex-wrap items-center gap-2">
        {(Object.keys(VERDICT_COPY) as Verdict[]).map((verdict) => (
          <button
            key={verdict}
            type="button"
            disabled={send.isPending}
            aria-pressed={current === verdict}
            onClick={() => send.mutate(verdict)}
            className={`rounded-full px-4 py-1.5 text-[13px] transition-all duration-300 ease-fluid disabled:opacity-40 ${
              current === verdict
                ? "bg-ink text-white"
                : "bg-black/[0.04] text-ink-soft hover:bg-black/[0.07] hover:text-ink"
            }`}
          >
            {VERDICT_COPY[verdict].label}
          </button>
        ))}

        {/* 改主意是追加一条新记录，不是改写旧的 —— 说清楚，否则「再点一次会不会
            把上次的覆盖掉」是个每次都要犹豫的问题。 */}
        <span className="text-[11px] text-ink-soft">
          {current
            ? "Changing your mind records a new entry; the old reason is kept."
            : "Recorded as a new entry each time."}
        </span>
      </div>

      <p className="text-[11px] leading-relaxed text-ink-soft">
        Nothing reads this yet — the retrieval that turns these reasons into comparisons
        is not built. It accrues from now on, which is the part that cannot be done
        retroactively.
      </p>

      {send.error && <p className="text-[12px] text-red-600">{String(send.error)}</p>}
    </section>
  );
}
