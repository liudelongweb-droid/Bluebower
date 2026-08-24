/**
 * 从反馈里归纳出的提案。design.md §5.5。
 *
 * ## 它在准则页顶部，不在看房的路上
 *
 * 「系统学到了一件关于你的事」是一句需要坐下来读的话。放在看房源的流程里
 * （弹窗、卡片角标、评分旁边的小提示）会有两个后果：看房时被打断，以及在没
 * 心思读的时候被反复问「要不要改准则」—— 那种问题问上三次就会被永久性地忽略。
 *
 * 所以它待在这里：**你来改准则的时候，它才出现**。
 *
 * ## 每个按钮都写清楚后果和成本
 *
 * 接受一条提案改变的是**所有**房源的分数，而这件事在一个写着「Add」的按钮上
 * 完全看不出来。加一条 semantic 准则还要每套房都过一遍模型（约 $0.01/套）。
 * 这些话必须印在按钮旁边，而不是藏在文档里。
 *
 * ## 归纳要花钱，所以不自动拉
 *
 * `GET /criteria/suggestions` 是一次归纳调用 + 最多三次解构调用。挂在页面加载上
 * 就是「每次打开准则页都付一次钱」，而准则页是会被反复打开的。所以这里是一个
 * 按钮，按钮上写着这次要花多少。
 *
 * ⚠️ 排序回测那一部分**不花钱**（权重来自顺序，重算一遍已有的判定就行），但它和
 * 主题拼在同一个响应里 —— 分成两个端点会让这两张并排的卡片多一次往返。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Criterion, type RankingProposal, type ThemeProposal } from "../../lib/api";

/**
 * 加一条准则要花多少 —— **按判定者分档，这是准则最重要的属性**。
 *
 * `threshold` / `proximity` / `within_zone` / `zone_quality` 由代码判（`JUDGE`
 * 那张表的另一面），加多少条都不产生模型调用。`semantic` 每套房都要模型读一遍
 * 描述。$0.01 是 valuation 路由（Opus）单套成本的量级，写成约数是因为它随
 * 描述长度浮动 —— 精确到分反而会被当成承诺。
 */
function costLabel(kind: string): string {
  return kind === "semantic"
    ? "judged by the model — about $0.01 per listing, every run"
    : "judged in code — no model cost";
}

/** 接受一条提案之后会发生什么。**写在按钮旁边，不写在文档里。** */
const CONSEQUENCE =
  "Adding this re-scores every listing you have: criteria weights come from the order of the list, so one more row changes all of them.";

export function Suggestions({
  onAccept,
  onReorder,
}: {
  /** 把一条准则放进编辑器的草稿里（未保存）。 */
  onAccept: (criterion: Criterion) => void;
  /** 把草稿按新顺序重排。回测提案接受后走这条。 */
  onReorder: (order: string[]) => void;
}) {
  const qc = useQueryClient();
  // enabled: false —— **这一次查询要花钱，所以由 refetch 显式触发**，
  // 不在挂载时自动跑。见模块 docstring。
  const { data, isFetching, error, refetch } = useQuery({
    queryKey: ["criteria-suggestions"],
    queryFn: api.suggestions,
    enabled: false,
    staleTime: Infinity,
    gcTime: Infinity,
  });

  const dismiss = useMutation({
    mutationFn: (key: string) => api.dismissSuggestion(key),
    // 忽略之后就地把那张卡从缓存里去掉 —— 重新拉一次要再付一次归纳的钱，
    // 而服务端下一次本来也会把它滤掉。
    onSuccess: (_, key) =>
      qc.setQueryData(["criteria-suggestions"], (old: typeof data) =>
        old ? { ...old, themes: old.themes.filter((t) => t.key !== key) } : old,
      ),
  });

  return (
    <section className="space-y-3 rounded-card border border-hairline/50 bg-white p-4">
      <div className="flex items-baseline justify-between gap-4">
        <h3 className="text-[14px] font-medium">Suggestions</h3>
        <button
          onClick={() => void refetch()}
          disabled={isFetching}
          className="rounded-full border border-hairline px-3 py-1 text-[12px] text-ink-soft transition-colors duration-300 hover:border-ink hover:text-ink disabled:opacity-40"
        >
          {isFetching ? "Reading your notes…" : data ? "Look again" : "Look for patterns"}
        </button>
      </div>

      <p className="text-[12px] leading-relaxed text-ink-soft">
        Reads the reasons you wrote when you liked or skipped a listing, and looks for
        things you keep saying. {/* 成本说在按钮旁边，因为按下去的是这个按钮 */}
        <span className="text-ink-soft/80">
          Costs about a cent each time it runs — nothing is stored, and nothing changes
          until you accept something below.
        </span>
      </p>

      {error && <p className="text-[12px] text-red-600">{String(error)}</p>}

      {data && (
        <div className="animate-rise space-y-2">
          {data.ranking && (
            <RankingCard proposal={data.ranking} onAccept={() => onReorder(data.ranking!.order)} />
          )}

          {data.themes.map((item) => (
            <ThemeCard
              key={item.key}
              item={item}
              onAccept={onAccept}
              onDismiss={() => dismiss.mutate(item.key)}
            />
          ))}

          <p className="pt-1 text-[11px] leading-relaxed text-ink-soft/80">
            Based on {data.considered} note{data.considered === 1 ? "" : "s"} you wrote.
            {/* 回测拒绝的三种理由里，只有「标注太少」是用户能动手解决的，
                所以只有它值得在界面上说出来 —— 另外两种说了也没有下一步。 */}
            {!data.ranking && data.labelled < 10 && (
              <>
                {" "}
                Ranking is not backtested yet: {data.labelled} listing
                {data.labelled === 1 ? "" : "s"} carry both a fit label and a scored
                verdict, and a rank correlation on fewer than 10 moves more when one
                listing changes places than any reordering would.
              </>
            )}
          </p>

          {data.themes.length === 0 && data.ranking === null && (
            <p className="text-[12px] leading-relaxed text-ink-soft">
              Nothing to suggest yet. Themes need the same thing said three times, so the
              way to get one is to keep writing a reason when you skip or like a listing.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

/**
 * 一条主题。**三种状态，长得必须不一样**：
 *
 *   可以点     模型给出了一条准则 —— 两个按钮（软 / 硬），各写后果
 *   有结论     模型说这条判不了，或者你已经有一条在判它 —— 一段说明，没有按钮
 *   还不够     说的次数不到三次，服务端根本没去问 —— 说清再写一条就能解锁
 *
 * 第二种与第三种最容易被混成一句「暂无建议」，而它们的下一步完全相反：
 * 一个是「这条路走不通」，另一个是「再写一条理由」。
 */
function ThemeCard({
  item,
  onAccept,
  onDismiss,
}: {
  item: ThemeProposal;
  onAccept: (criterion: Criterion) => void;
  onDismiss: () => void;
}) {
  const { theme, proposal } = item;
  const liked = theme.verdict === "liked";

  return (
    <div className="space-y-2 rounded-lg bg-black/[0.02] p-3">
      <div className="flex items-baseline justify-between gap-3">
        <div className="flex items-center gap-2">
          <span
            className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] ${
              liked ? "bg-emerald-500/12 text-emerald-700" : "bg-amber-500/12 text-amber-700"
            }`}
          >
            {theme.verdict}
          </span>
          <span className="text-[13px] font-medium">
            {/* liked 的标题点破的是**缺失的维度**：你反复在说的这件事，
                你的准则里可能压根没有一条在判它。skipped 的标题指向的是
                一条门槛 —— 两个方向问的是两个问题，标题就该不一样。 */}
            {liked ? `${theme.theme} keeps pulling you in` : `${theme.theme} keeps ruling listings out`}
          </span>
        </div>
        <span className="tnum shrink-0 text-[12px] text-ink-soft">×{theme.occurrences}</span>
      </div>

      {/* 原话是这张卡全部的说服力 —— 「你说过三次地太小」比「你似乎在意土地
          面积」强得多，而它必须是原话才成立（服务端逐字核对过）。 */}
      <ul className="space-y-0.5">
        {theme.quotes.map((quote) => (
          <li key={quote} className="text-[12px] leading-relaxed text-ink-soft">
            “{quote}”
          </li>
        ))}
      </ul>

      {proposal === null && (
        <p className="text-[11px] leading-relaxed text-ink-soft/80">
          Said once more, this becomes a suggestion — three separate notes is the point
          where it stops looking like a remark about one house.
        </p>
      )}

      {proposal?.rejection_reason && (
        <div className="space-y-1 rounded-lg bg-white p-2.5">
          <span className="text-[12px] font-medium">No criterion for this</span>
          <p className="text-[12px] leading-relaxed text-ink-soft">{proposal.rejection_reason}</p>
        </div>
      )}

      {proposal?.criterion && (
        <div className="space-y-2 rounded-lg bg-white p-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-medium">{proposal.criterion.label}</span>
            <span className="rounded-full bg-black/5 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-ink-soft">
              {proposal.criterion.kind}
            </span>
            <span className="text-[11px] text-ink-soft/80">
              {costLabel(proposal.criterion.kind)}
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-ink-soft/80">{CONSEQUENCE}</p>

          <div className="flex flex-wrap gap-2 pt-0.5">
            <button
              onClick={() => onAccept({ ...proposal.criterion!, veto: false })}
              className="rounded-full bg-ink px-3.5 py-1 text-[12px] text-white transition-all duration-300 ease-fluid hover:opacity-85"
            >
              Add as criterion
            </button>
            {/* 硬的那个只给 skipped 主题。「这一条把我拉过来」变不成一条否决 ——
                否决说的是「没有它就出局」，而那不是用户表达过的意思。 */}
            {!liked && (
              <button
                onClick={() => onAccept({ ...proposal.criterion!, veto: true, weight: 0 })}
                className="rounded-full border border-red-500/40 px-3.5 py-1 text-[12px] text-red-700 transition-colors duration-300 hover:bg-red-500/5"
              >
                Add as a hard filter
              </button>
            )}
            <button
              onClick={onDismiss}
              className="ml-auto rounded-full px-3 py-1 text-[12px] text-ink-soft transition-colors duration-300 hover:bg-black/5 hover:text-ink"
            >
              Don't suggest this again
            </button>
          </div>
          {!liked && (
            <p className="text-[11px] leading-relaxed text-red-700/80">
              A hard filter <strong>removes listings outright</strong> instead of scoring
              them down, and it costs nothing to run — but a listing it eliminates never
              reaches the board, so you never see what you turned away.
            </p>
          )}
        </div>
      )}

      {!proposal?.criterion && (
        <button
          onClick={onDismiss}
          className="text-[12px] text-ink-soft transition-colors duration-300 hover:text-ink"
        >
          Don't suggest this again
        </button>
      )}
    </div>
  );
}

/**
 * 排序回测。**这张卡与其它两张的区别是它有真实的前后对比** ——
 * 权重来自顺序，而顺序变了不改变任何一条判定，所以整件事就是拿库里已有的判定
 * 重算一遍。不花钱，也不是猜测。
 */
function RankingCard({
  proposal,
  onAccept,
}: {
  proposal: RankingProposal;
  onAccept: () => void;
}) {
  const before = proposal.before.spearman_fit;
  const after = proposal.after.spearman_fit;

  return (
    <div className="space-y-2 rounded-lg bg-black/[0.02] p-3">
      <div className="flex items-baseline justify-between gap-3">
        <div className="flex items-center gap-2">
          <span className="rounded-full bg-accent/10 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-accent">
            backtested
          </span>
          <span className="text-[13px] font-medium">
            Rank {proposal.moved_label} above {proposal.over_label}
          </span>
        </div>
        <span className="text-[11px] text-ink-soft/80">free — no model calls</span>
      </div>

      <p className="text-[12px] leading-relaxed text-ink-soft">
        Against the {proposal.after.scored} listings you have both scored and labelled,
        that order matches your own ranking more closely:{" "}
        <span className="tnum font-medium text-ink">
          {before?.toFixed(2)} → {after?.toFixed(2)}
        </span>{" "}
        rank correlation.
      </p>

      {/* precision@10 在 n ≤ 10 时完全不看排序 —— top-10 就是全部候选。
          照常显示，但必须说清它这次说明不了什么，否则它就是一个看起来
          很合理的数字在替排序背书。 */}
      <p className="text-[11px] leading-relaxed text-ink-soft/80">
        {proposal.after.precision.degenerate ? (
          <>
            precision@{proposal.after.precision.k} is {proposal.after.precision.value.toFixed(2)}{" "}
            either way — {proposal.after.precision.reason}
          </>
        ) : (
          <>
            precision@{proposal.after.precision.k}:{" "}
            <span className="tnum">
              {proposal.before.precision.value.toFixed(2)} →{" "}
              {proposal.after.precision.value.toFixed(2)}
            </span>
          </>
        )}
      </p>

      <button
        onClick={onAccept}
        className="rounded-full bg-ink px-3.5 py-1 text-[12px] text-white transition-all duration-300 ease-fluid hover:opacity-85"
      >
        Reorder the draft
      </button>
      <p className="text-[11px] leading-relaxed text-ink-soft/80">
        {CONSEQUENCE} Saving is still yours — this only moves the row in the editor below.
      </p>
    </div>
  );
}
