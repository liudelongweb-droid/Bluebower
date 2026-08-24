/**
 * 准则编辑器 —— fit_score 的来源，此前只存在于数据库里。
 *
 * **保存写的是新版本，不是原地改。** 准则一动，所有房源的分数都变 —— 而
 * `eval_run.rubric_version` 要能分辨「模型变好了」和「你改了准则」，这两件事
 * 在曲线上长得一模一样。
 *
 * ## 权重不再是滑杆，是排序
 *
 * 滑杆问的是「土地值 0.30 还是 0.28」，而那个问题没人答得上来。这一版改成
 * 拖动优先级顺序，权重由 Rank-Order Centroid 从顺序算出来（见
 * `packages/contracts/weights.py`）—— 排序比赋值稳定得多，这是决策分析里
 * 反复验证过的。
 *
 * 直接后果是增删准则终于说得通了：加一条，其余各条的权重自动重算，
 * 而不是留给用户拿滑杆去手动调平。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Criterion, type CriterionProposal } from "../../lib/api";
import { CriterionFields } from "./CriterionFields";
import { Suggestions } from "./Suggestions";

/**
 * Rank-Order Centroid：`w_i = (1/n) · Σ(j=i..n) 1/j`。
 *
 * ⚠️ **这是 `packages/contracts/weights.py` 的镜像，权威的那份在后端。**
 * `PUT /criteria` 会用后端那份重算一遍并覆盖请求里的 `weight` —— 这里算只为
 * 让用户在**点保存之前**就看见重排的效果。没有这份预览，排序界面就退化成
 * 「排完了猜一下会变成什么」。
 *
 * 镜像的代价与 `validDepartAt` 那处一样：两边算不一致时，存进库的是后端那份，
 * 而用户看到的是这一份。所以这里保持逐字对应，包括四位小数的舍入。
 */
function rankOrderCentroid(n: number): number[] {
  if (n <= 0) return [];
  const weights: number[] = [];
  let tail = 0;
  for (let j = n; j >= 1; j--) {
    tail += 1 / j;
    weights.push(Math.round((tail / n) * 1e4) / 1e4);
  }
  return weights.reverse();
}

/** 谁来判 —— 这是准则最重要的属性，比参数更值得占一个视觉位置。 */
const JUDGE: Record<string, { label: string; tone: string }> = {
  threshold: { label: "code", tone: "bg-accent/10 text-accent" },
  proximity: { label: "code", tone: "bg-accent/10 text-accent" },
  within_zone: { label: "code", tone: "bg-accent/10 text-accent" },
  zone_quality: { label: "code", tone: "bg-accent/10 text-accent" },
  semantic: { label: "model", tone: "bg-amber-500/12 text-amber-700" },
};

function summarise(c: Criterion): string {
  switch (c.kind) {
    case "threshold":
      return [
        c.floor != null ? `≥ ${c.floor.toLocaleString()}` : null,
        c.ceiling != null ? `≤ ${c.ceiling.toLocaleString()}` : null,
        c.ideal != null ? `ideal ${c.ideal.toLocaleString()}` : null,
      ]
        .filter(Boolean)
        .join(" · ");
    case "proximity": {
      const direction = c.from_destination ? "from" : "to";
      const day = c.weekday ? "weekday" : "weekend";
      return `${c.mode} ${direction} ${c.destination_label} · ${day} ${c.depart_at} · ≤ ${c.max_minutes} min`;
    }
    case "within_zone":
      return c.zone_names.join(", ");
    case "zone_quality": {
      const entries = Object.entries(c.zone_scores).sort((a, b) => b[1] - a[1]);
      const top = entries
        .slice(0, 3)
        .map(([name, score]) => `${name} ${score.toFixed(2)}`)
        .join(" · ");
      const rest = entries.length > 3 ? ` +${entries.length - 3} more` : "";
      const unrated =
        c.unlisted_score === null
          ? "unrated zones drop out"
          : `unrated zones ${c.unlisted_score.toFixed(2)}`;
      return `${top}${rest} — ${unrated}`;
    }
    case "semantic":
      return c.description;
  }
}

/**
 * `depart_at` 的合法性，**逐字镜像契约层的 validator**：
 * 小时可以是一位（`8:00` 合法），只要 < 24；分钟 < 60。
 *
 * ⚠️ 一开始这里写的是 `/^\d{2}:\d{2}$/`，比后端**更严**。`<input type="time">`
 * 永远吐两位数，所以走 UI 触发不了 —— 但只要库里存着一条 `8:00`（后端会接受它
 * 落库），这个编辑器就会一直报错且**任何改动都保存不了**，而那条准则本身没有毛病。
 * 镜像一份校验的代价就在这里：宽了会吃 422，严了会锁死合法数据。
 */
function validDepartAt(value: string): boolean {
  const [hh, mm, ...rest] = value.split(":");
  if (rest.length > 0 || hh === undefined || mm === undefined) return false;
  if (!/^\d+$/.test(hh) || !/^\d+$/.test(mm)) return false;
  return Number(hh) < 24 && Number(mm) < 60;
}

/**
 * 保存前拦一道，而不是把 pydantic 的报错原样丢给用户。
 *
 * 这些规则是后端 validator 的镜像 —— 重复了一份，但对面报错时整批都不落库，
 * 而用户看到的是一条 422 里嵌着的 loc 路径。宁可这里先说清是哪条准则的哪个字段。
 */
function problems(criteria: Criterion[]): string[] {
  const out: string[] = [];
  for (const c of criteria) {
    switch (c.kind) {
      case "threshold":
        if (c.floor == null && c.ceiling == null)
          out.push(`${c.label}: needs a floor or a ceiling`);
        break;
      case "proximity":
        if (!c.destination_label.trim()) out.push(`${c.label}: destination is empty`);
        // 解构出来的 proximity 坐标是 0,0 —— 模型不可能知道「我爸妈家」在哪，
        // prompt 要求它填 0 而不是猜一个地方。这里把补全的责任交回给用户。
        // 0,0 在几内亚湾，墨尔本房产不可能落在那，所以拿它当哨兵是安全的。
        if (c.destination_lat === 0 && c.destination_lon === 0)
          out.push(`${c.label}: needs real coordinates — the model left them blank`);
        if (!validDepartAt(c.depart_at))
          out.push(`${c.label}: depart time must be HH:MM under 24:60`);
        if (!(c.max_minutes > 0)) out.push(`${c.label}: max minutes must be above zero`);
        break;
      case "within_zone":
        if (c.zone_names.length === 0) out.push(`${c.label}: needs at least one zone`);
        break;
      case "zone_quality": {
        const entries = Object.entries(c.zone_scores);
        if (entries.length === 0) out.push(`${c.label}: needs at least one rated zone`);
        if (entries.some(([, score]) => score < 0 || score > 1))
          out.push(`${c.label}: ratings must be between 0 and 1`);
        // source_note 进每一条 evidence —— 空着等于让读的人无从判断这些分数的来历
        if (!c.source_note.trim()) out.push(`${c.label}: say where the ratings came from`);
        break;
      }
      case "semantic":
        if (!c.description.trim()) out.push(`${c.label}: the model needs something to judge`);
        break;
    }
  }
  return out;
}

/**
 * 自由输入 → 结构化准则。
 *
 * **拒绝和成功是同等的结果，不是错误路径。** 模型说「这条准则做不出来」时，
 * 这里给的是一段和准则卡片同样正经的说明 —— 没有红色、没有报错样式。
 * 把它渲染成 error 会诱导用户重写句子直到蒙混过关，而那恰好绕开了这条路径
 * 存在的意义：没有数据源支撑的准则，模型只会编一个看起来合理的判定。
 *
 * 提案**不落库**。加进来的是草稿里的一条，用户补完参数、连同整集一起保存。
 */
function ProposeBox({ onAccept }: { onAccept: (criterion: Criterion) => void }) {
  const [text, setText] = useState("");
  const [result, setResult] = useState<CriterionProposal | null>(null);

  const propose = useMutation({
    mutationFn: (value: string) => api.proposeCriterion(value),
    onSuccess: setResult,
  });

  const submit = () => {
    const value = text.trim();
    if (value) propose.mutate(value);
  };

  return (
    <section className="space-y-3 rounded-card border border-dashed border-hairline bg-black/[0.015] p-4">
      <div className="space-y-1">
        <h3 className="text-[14px] font-medium">Add a criterion</h3>
        <p className="text-[12px] leading-relaxed text-ink-soft">
          Describe it in your own words, in any language. It gets turned into something
          code can judge where possible — or you get told why it cannot be judged at all.
        </p>
      </div>

      <div className="flex gap-2">
        <input
          type="text"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") submit();
          }}
          // 示例本身必须是英文 —— 它是 UI 字符串。「可以用任何语言写」这件事由
          // 上面那句说明承担，不该靠 placeholder 现身说法。
          placeholder="Within a 30 minute drive of my parents' place"
          className="min-w-0 flex-1 rounded-lg border border-hairline/70 bg-white px-2.5 py-1.5 text-[13px] transition-colors duration-200 focus:border-accent focus:outline-none"
        />
        <button
          onClick={submit}
          disabled={propose.isPending || !text.trim()}
          className="shrink-0 rounded-full bg-ink px-4 py-1.5 text-[13px] text-white transition-all duration-300 ease-fluid hover:opacity-85 disabled:opacity-40"
        >
          {propose.isPending ? "Thinking…" : "Interpret"}
        </button>
      </div>

      {propose.error && (
        <p className="text-[12px] text-red-600">{String(propose.error)}</p>
      )}

      {result?.rejection_reason && (
        <div className="animate-rise space-y-1.5 rounded-lg bg-white p-3">
          <div className="flex items-center gap-2">
            <span className="text-[13px] font-medium">Cannot be judged</span>
            <span className="rounded-full bg-black/5 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-ink-soft">
              no data source
            </span>
          </div>
          <p className="text-[12px] leading-relaxed text-ink-soft">
            {result.rejection_reason}
          </p>
          <p className="text-[11px] leading-relaxed text-ink-soft/80">
            Added anyway, this would score every listing on a verdict the model invented,
            and nothing downstream could tell.
          </p>
        </div>
      )}

      {result?.criterion && (
        <div className="animate-rise space-y-2 rounded-lg bg-white p-3">
          <div className="flex items-center gap-2">
            <span className="text-[13px] font-medium">{result.criterion.label}</span>
            <span className="rounded-full bg-black/5 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-ink-soft">
              {result.criterion.kind}
            </span>
            {result.criterion.veto && (
              // veto 走硬过滤，会**直接排除**房源而不是扣分，且这个判断实测不稳定
              //（同一句「地至少要 500 平」两次跑出过 veto 与非 veto）。
              // 必须显式说出后果，让用户在加进来之前就看见。
              <span className="rounded-full bg-red-500/10 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-red-700">
                veto — excludes listings outright
              </span>
            )}
          </div>
          <p className="text-[12px] leading-relaxed text-ink-soft">{summarise(result.criterion)}</p>
          <div className="flex gap-2 pt-1">
            <button
              onClick={() => {
                onAccept(result.criterion!);
                setResult(null);
                setText("");
              }}
              className="rounded-full bg-ink px-3.5 py-1 text-[12px] text-white transition-all duration-300 ease-fluid hover:opacity-85"
            >
              Add to draft
            </button>
            <button
              onClick={() => setResult(null)}
              className="rounded-full px-3.5 py-1 text-[12px] text-ink-soft transition-colors duration-300 hover:bg-black/5 hover:text-ink"
            >
              Discard
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

export function CriteriaEditor() {
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ["criteria"], queryFn: api.criteria });
  // 草稿是**整个列表**，不是按 key 的补丁表。上一版用 Record<key, Criterion>，
  // 那种形状表达不了「加了一条」「删了一条」—— 它只能覆盖服务端已有的 key。
  const [draft, setDraft] = useState<Criterion[] | null>(null);
  const [openKey, setOpenKey] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (criteria: Criterion[]) => api.updateCriteria(criteria),
    onSuccess: () => {
      setDraft(null);
      void qc.invalidateQueries({ queryKey: ["criteria"] });
    },
  });

  if (isLoading) return <p className="text-[13px] text-ink-soft">Loading criteria…</p>;
  if (!data)
    return (
      <p className="text-[13px] text-ink-soft">
        No criteria configured. Scores fall back to the model's own judgement.
      </p>
    );

  // 草稿一旦存在就是**全量**的，不是差集 —— 保存时直接提交它，不必再和服务端合并。
  const edited = draft ?? data.criteria;
  const patch = (key: string, changes: Partial<Criterion>) =>
    setDraft((d) =>
      (d ?? data.criteria).map((c) =>
        // spread 一个判别联合，TS 无法自证结果仍属于该联合 —— 但每个调用点传进来的
        // patch 都来自对应 kind 的表单，键不会跨类型串。
        c.key === key ? ({ ...c, ...changes } as Criterion) : c,
      ),
    );
  const remove = (key: string) =>
    setDraft((d) => (d ?? data.criteria).filter((c) => c.key !== key));
  /**
   * 上移 / 下移一位。**用按钮而不是拖拽**：拖拽要么引一个依赖，要么自己实现
   * HTML5 DnD，而后者在键盘与屏幕阅读器下基本不可用。两个按钮天生可聚焦、
   * 可键盘操作，且表达的语义完全相同 —— 顺序就是优先级。
   *
   * 否决项一起参与移动。它们不占 ROC 的排位（后端把它们的权重钉在 0），
   * 但把它们锁死在列表里会让「上移」在跨过一个否决项时表现得很怪。
   */
  const move = (index: number, delta: number) =>
    setDraft((d) => {
      const list = [...(d ?? data.criteria)];
      const target = index + delta;
      if (target < 0 || target >= list.length) return list;
      const [item] = list.splice(index, 1);
      if (item) list.splice(target, 0, item);
      return list;
    });
  /**
   * 按给定的 key 顺序重排草稿 —— 排序回测提案接受之后走这条。
   *
   * **未出现在 `order` 里的准则留在原位之后**，不是被丢掉：提案是在服务端那一刻
   * 的准则集上算出来的，而草稿这边可能已经加了一条。丢掉它等于用一次「接受建议」
   * 悄悄撤销了用户刚做的编辑。
   */
  const reorder = (order: string[]) =>
    setDraft((d) => {
      const list = d ?? data.criteria;
      const rank = new Map(order.map((key, i) => [key, i]));
      return [...list].sort(
        (a, b) => (rank.get(a.key) ?? Infinity) - (rank.get(b.key) ?? Infinity),
      );
    });
  const add = (criterion: Criterion) =>
    setDraft((d) => {
      const list = d ?? data.criteria;
      // key 撞车会让整集在保存时被 CriterionSet 的 validator 拒掉（duplicate key），
      // 而模型只是「被告知」现有的 key，没有保证。加后缀比丢掉这条提案好。
      let key = criterion.key;
      for (let i = 2; list.some((c) => c.key === key); i++) key = `${criterion.key}_${i}`;
      return [...list, { ...criterion, key } as Criterion];
    });

  const dirty = draft !== null;
  const blockers = problems(edited);

  // 排位只数非否决准则 —— 否决项走硬过滤，不进加权和。
  const ranked = edited.filter((c) => !c.veto);
  const roc = rankOrderCentroid(ranked.length);
  const derived = new Map(ranked.map((c, i) => [c.key, { rank: i + 1, weight: roc[i] ?? 0 }]));

  return (
    <section className="space-y-5">
      <header className="space-y-2">
        <div className="flex items-baseline justify-between gap-4">
          <h2 className="text-[22px] font-semibold tracking-[-0.015em]">Criteria</h2>
          <span className="tnum text-[12px] text-ink-soft">v{data.version}</span>
        </div>
        <p className="text-[13px] leading-relaxed text-ink-soft">
          fit_score is a weighted sum of these, and the weights come from the order below —
          ranking is a far steadier thing to state than a number. Reordering, adding or
          removing a criterion changes every listing's score, so saving writes a new
          version and requeues the batch.
        </p>
      </header>

      {/* 提案区在列表**之前** —— 它讲的是「要不要改这份列表」，读完再往下看列表。
          放在下面的话，它会被一份十来条的准则挤到屏幕外，等于不存在。 */}
      <Suggestions
        onAccept={(c) => {
          add(c);
          setOpenKey(c.key);
        }}
        onReorder={reorder}
      />

      <ul className="space-y-2">
        {edited.map((c, i) => {
          const judge = JUDGE[c.kind] ?? { label: c.kind, tone: "bg-black/5 text-ink-soft" };
          const open = openKey === c.key;
          const rank = derived.get(c.key);
          return (
            <li
              key={c.key}
              className="animate-rise rounded-card border border-hairline/50 bg-white p-4 transition-all duration-500 ease-fluid hover:border-hairline hover:shadow-[0_6px_20px_-10px_rgba(0,0,0,0.15)]"
              style={{ animationDelay: `${Math.min(i, 8) * 55}ms` }}
            >
              <div className="flex items-baseline justify-between gap-3">
                <div className="flex items-center gap-2">
                  {/* 排位是这张卡片最重要的数字 —— 权重是它的结果，不是输入 */}
                  <span className="tnum w-5 shrink-0 text-[12px] text-ink-soft">
                    {rank ? rank.rank : "—"}
                  </span>
                  <span className="text-[14px] font-medium">{c.label}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] ${judge.tone}`}
                  >
                    {judge.label}
                  </span>
                  {c.veto && (
                    <span className="rounded-full bg-red-500/10 px-2 py-0.5 text-[10px] uppercase tracking-[0.06em] text-red-700">
                      veto
                    </span>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  {/* 权重是**推导出来的**，所以它是文字而不是控件。改它的方式
                      是改上下这两个箭头，而界面应当把这件事说清楚。 */}
                  <span className="tnum text-[15px] font-medium">
                    {rank ? rank.weight.toFixed(3) : "—"}
                  </span>
                  <button
                    onClick={() => move(i, -1)}
                    disabled={i === 0}
                    aria-label={`Move ${c.label} up`}
                    className="ml-2 rounded-md px-1.5 py-0.5 text-ink-soft transition-colors duration-200 hover:bg-black/5 hover:text-ink disabled:pointer-events-none disabled:opacity-25"
                  >
                    <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden>
                      <path
                        d="M2 7.5L6 3.5L10 7.5"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.5"
                        strokeLinecap="round"
                      />
                    </svg>
                  </button>
                  <button
                    onClick={() => move(i, 1)}
                    disabled={i === edited.length - 1}
                    aria-label={`Move ${c.label} down`}
                    className="rounded-md px-1.5 py-0.5 text-ink-soft transition-colors duration-200 hover:bg-black/5 hover:text-ink disabled:pointer-events-none disabled:opacity-25"
                  >
                    <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden>
                      <path
                        d="M2 4.5L6 8.5L10 4.5"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.5"
                        strokeLinecap="round"
                      />
                    </svg>
                  </button>
                </div>
              </div>

              <p className="pt-1.5 text-[12px] leading-relaxed text-ink-soft">{summarise(c)}</p>

              <button
                onClick={() => setOpenKey(open ? null : c.key)}
                aria-expanded={open}
                className="mt-2 flex items-center gap-1.5 text-[12px] text-ink-soft transition-colors duration-200 hover:text-ink"
              >
                <svg
                  width="10"
                  height="10"
                  viewBox="0 0 12 12"
                  aria-hidden
                  className={`transition-transform duration-500 ease-fluid ${
                    open ? "rotate-180" : ""
                  }`}
                >
                  <path
                    d="M2 4.5L6 8.5L10 4.5"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                  />
                </svg>
                {open ? "Hide parameters" : "Parameters"}
              </button>

              <button
                onClick={() => remove(c.key)}
                className="ml-4 text-[12px] text-ink-soft transition-colors duration-200 hover:text-red-600"
              >
                Remove
              </button>

              <div className="collapsible" data-open={open}>
                <div>
                  <div className="mt-3 border-t border-hairline/50 pt-4">
                    <CriterionFields
                      criterion={c}
                      onChange={(changes) => patch(c.key, changes)}
                    />
                  </div>
                </div>
              </div>
            </li>
          );
        })}
      </ul>

      <ProposeBox
        onAccept={(c) => {
          add(c);
          setOpenKey(c.key);
        }}
      />

      <div className="flex flex-wrap items-center gap-4">
        {/* 「权重和是不是 1」这个警告没有了 —— 它衡量的是手填数字的自洽性，
            而 ROC 权重按定义就和为 1。现在值得说的是别的：头部有多陡。 */}
        <span className="text-[12px] text-ink-soft">
          {ranked.length > 1 ? (
            <>
              Rank 1 carries{" "}
              <span className="tnum">{((roc[0] ?? 0) / (roc[ranked.length - 1] ?? 1)).toFixed(0)}×</span>{" "}
              the weight of rank {ranked.length}
            </>
          ) : (
            "Weights are derived from this order"
          )}
        </span>

        {dirty && (
          <div className="ml-auto flex gap-2">
            <button
              onClick={() => setDraft(null)}
              className="rounded-full px-4 py-1.5 text-[13px] text-ink-soft transition-colors duration-300 hover:bg-black/5 hover:text-ink"
            >
              Reset
            </button>
            <button
              disabled={save.isPending || blockers.length > 0}
              onClick={() => save.mutate(edited)}
              className="rounded-full bg-ink px-4 py-1.5 text-[13px] text-white transition-all duration-300 ease-fluid hover:opacity-85 disabled:opacity-40"
            >
              {save.isPending ? "Saving…" : "Save version"}
            </button>
          </div>
        )}
      </div>

      {dirty && blockers.length > 0 && (
        <ul className="space-y-1">
          {blockers.map((message) => (
            <li key={message} className="text-[12px] text-amber-700">
              {message}
            </li>
          ))}
        </ul>
      )}

      {save.error && <p className="text-[12px] text-red-600">{String(save.error)}</p>}
    </section>
  );
}
