/**
 * 准则参数的编辑控件。`CriterionKind` 决定出哪套表单 —— 契约里那句
 *「它同时决定了谁来判和前端出什么控件」在这里兑现。
 *
 * **用户不需要理解「类型」这个概念**，他只是在填一个长得合理的表单；
 * 后端据此知道该走代码还是模型。
 *
 * proximity 的目的地走地图选点（`MapPicker`，Leaflet + OSM 栅格图），
 * 数字框保留在旁边 —— 地图回答「这个点对不对」，数字框接受粘贴进来的精确坐标。
 */

import { useQuery } from "@tanstack/react-query";
import { Suspense, lazy } from "react";

import { api } from "../../lib/api";

/**
 * 地图**懒加载**。Leaflet + 它的 CSS 是约 47KB gzip，而它只在展开一条
 * proximity 准则时才可能出现 —— 房源看板、评估页、运行页一个都用不到。
 * 静态 import 会把这 47KB 加进首屏包，让所有页面替准则编辑器付钱。
 *
 * 分包之后主包回到 211KB gzip，地图那块只在真的要画地图时才去取。
 */
const MapPicker = lazy(() =>
  import("./MapPicker").then((m) => ({ default: m.MapPicker })),
);
import type {
  Criterion,
  ProximityCriterion,
  SemanticCriterion,
  ThresholdCriterion,
  TravelMode,
  WithinZoneCriterion,
  ZoneQualityCriterion,
} from "../../lib/api";

const INPUT =
  "w-full rounded-lg border border-hairline/70 bg-white px-2.5 py-1.5 text-[13px] " +
  "transition-colors duration-200 focus:border-accent focus:outline-none";

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block space-y-1">
      <span className="text-[11px] uppercase tracking-[0.06em] text-ink-soft">{label}</span>
      {children}
      {hint && <span className="block text-[11px] leading-relaxed text-ink-soft">{hint}</span>}
    </label>
  );
}

/** 只读字段。改它等于换一条准则，不是调参数 —— 所以给的是事实展示，不是输入框。 */
function ReadOnly({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <Field label={label} hint={hint}>
      <span className="block rounded-lg bg-black/[0.035] px-2.5 py-1.5 font-mono text-[12px] text-ink-soft">
        {value}
      </span>
    </Field>
  );
}

/**
 * 数字输入。**空串 → null 而不是 0** —— 这两者语义完全不同：
 * `ideal` 为 null 是「退化成二值判定」，为 0 是「满分点在 0」。
 */
function NumberInput({
  value,
  onChange,
  nullable = false,
  step,
  placeholder,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  nullable?: boolean;
  step?: number;
  placeholder?: string;
}) {
  return (
    <input
      type="number"
      step={step}
      value={value ?? ""}
      placeholder={placeholder}
      className={`${INPUT} tnum`}
      onChange={(e) => {
        const raw = e.target.value;
        if (raw === "") {
          onChange(nullable ? null : 0);
          return;
        }
        const n = Number(raw);
        if (!Number.isNaN(n)) onChange(n);
      }}
    />
  );
}

function Toggle({
  label,
  checked,
  onChange,
  hint,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  hint?: string;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 py-1">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 size-3.5 accent-[var(--color-accent)]"
      />
      <span className="space-y-0.5">
        <span className="block text-[13px]">{label}</span>
        {hint && <span className="block text-[11px] leading-relaxed text-ink-soft">{hint}</span>}
      </span>
    </label>
  );
}

const MODES: TravelMode[] = ["driving", "transit", "walking", "cycling"];

/**
 * 从数据集里挑一个区域，而不是听写。
 *
 * 名字必须与数据集里的 `School_Name` 逐字一致，否则判定时查不到 —— 而查不到
 * 判 `UNKNOWN`，与「这所学校没有数据」长得一模一样，那条准则就悄悄失效了。
 * 比拼错更根本的是：让人手打等于要求他事先知道有哪些合法值。
 *
 * `<datalist>` 而不是 `<select>`：名单是三百多条，下拉滚不动，输入即筛更快。
 * 名单取不到时（数据集没部署到 API 那侧）**不禁用输入框** —— 那只是少了候选，
 * 手打仍然应当可用。
 */
function ZonePicker({
  dataset,
  exclude,
  onPick,
  placeholder,
}: {
  dataset: string;
  exclude: string[];
  onPick: (name: string) => void;
  placeholder: string;
}) {
  const listId = `zones-${dataset}`;
  const { data, isError } = useQuery({
    queryKey: ["zones", dataset],
    queryFn: () => api.zones(dataset),
    staleTime: Infinity,
  });

  const available = (data?.names ?? []).filter((n) => !exclude.includes(n));

  return (
    <div className="space-y-1">
      <input
        type="text"
        list={listId}
        placeholder={placeholder}
        className={INPUT}
        onKeyDown={(e) => {
          if (e.key !== "Enter") return;
          e.preventDefault();
          const value = e.currentTarget.value.trim();
          if (!value) return;
          onPick(value);
          e.currentTarget.value = "";
        }}
      />
      <datalist id={listId}>
        {available.map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
      <span className="block text-[11px] leading-relaxed text-ink-soft">
        {isError
          ? "Zone list unavailable on this server — type the name exactly as it appears in the dataset."
          : data
            ? `Start typing to pick from ${data.names.length} zones in this dataset${
                data.boundary_year ? ` (${data.boundary_year} boundaries)` : ""
              }.`
            : "Loading zone names…"}
      </span>
    </div>
  );
}

function ProximityFields({
  c,
  on,
}: {
  c: ProximityCriterion;
  on: (patch: Partial<ProximityCriterion>) => void;
}) {
  return (
    <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2">
      <div className="sm:col-span-2">
        <Field label="Destination" hint="Goes into the prompt — keep it English.">
          <input
            type="text"
            value={c.destination_label}
            onChange={(e) => on({ destination_label: e.target.value })}
            className={INPUT}
          />
        </Field>
      </div>

      <div className="sm:col-span-2">
        {/* fallback 要与地图**同高**，否则加载完成的瞬间下面的表单会跳一下。 */}
        <Suspense
          fallback={
            <div className="h-56 w-full animate-pulse rounded-lg border border-hairline/70 bg-black/[0.03]" />
          }
        >
          <MapPicker
            lat={c.destination_lat}
            lon={c.destination_lon}
            onPick={(lat, lon) => on({ destination_lat: lat, destination_lon: lon })}
          />
        </Suspense>
      </div>

      {/* 数字框留着，没有被地图取代 —— 两者各有对方做不到的事：地图回答
          「这个点对不对」，数字框接受从别处粘贴过来的精确坐标，也让人能
          原样读出并核对。两个入口写的是同一对字段，地图会跟着数字框动。 */}
      <Field label="Latitude">
        <NumberInput
          value={c.destination_lat}
          step={0.000001}
          onChange={(v) => on({ destination_lat: v ?? 0 })}
        />
      </Field>
      <Field label="Longitude">
        <NumberInput
          value={c.destination_lon}
          step={0.000001}
          onChange={(v) => on({ destination_lon: v ?? 0 })}
        />
      </Field>

      <Field label="Mode">
        <select
          value={c.mode}
          onChange={(e) => on({ mode: e.target.value as TravelMode })}
          className={INPUT}
        >
          {MODES.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Depart at" hint="8am and Sunday noon differ by more than double.">
        <input
          type="time"
          value={c.depart_at}
          onChange={(e) => on({ depart_at: e.target.value })}
          className={INPUT}
        />
      </Field>

      <Field label="Max minutes">
        <NumberInput value={c.max_minutes} onChange={(v) => on({ max_minutes: v ?? 0 })} />
      </Field>
      <Field label="Ideal minutes" hint="Leave empty for a plain pass/fail cutoff.">
        <NumberInput
          value={c.ideal_minutes}
          nullable
          placeholder="—"
          onChange={(v) => on({ ideal_minutes: v })}
        />
      </Field>

      <div className="sm:col-span-2 space-y-1 pt-1">
        <Toggle label="Weekday" checked={c.weekday} onChange={(v) => on({ weekday: v })} />
        <Toggle
          label="Measure the return trip"
          checked={c.from_destination}
          onChange={(v) => on({ from_destination: v })}
          hint="Destination → listing. Driving is not symmetric once there is traffic."
        />
      </div>
    </div>
  );
}

function ThresholdFields({
  c,
  on,
}: {
  c: ThresholdCriterion;
  on: (patch: Partial<ThresholdCriterion>) => void;
}) {
  return (
    <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2">
      <div className="sm:col-span-2">
        <ReadOnly
          label="Listing field"
          value={c.field}
          hint="Changing this would be a different criterion, not a different setting."
        />
      </div>

      <Field label="Floor" hint="Minimum acceptable.">
        <NumberInput value={c.floor} nullable placeholder="—" onChange={(v) => on({ floor: v })} />
      </Field>
      <Field label="Ceiling" hint="Maximum acceptable.">
        <NumberInput
          value={c.ceiling}
          nullable
          placeholder="—"
          onChange={(v) => on({ ceiling: v })}
        />
      </Field>
      <div className="sm:col-span-2">
        <Field
          label="Ideal"
          hint="Full marks at this value. Its position relative to floor/ceiling is what says whether more is better."
        >
          <NumberInput
            value={c.ideal}
            nullable
            placeholder="—"
            onChange={(v) => on({ ideal: v })}
          />
        </Field>
      </div>
    </div>
  );
}

function WithinZoneFields({
  c,
  on,
}: {
  c: WithinZoneCriterion;
  on: (patch: Partial<WithinZoneCriterion>) => void;
}) {
  return (
    <div className="space-y-3">
      <ReadOnly
        label="Dataset"
        value={c.dataset}
        hint="The year is part of the name — zone boundaries are redrawn annually, and eval curves have to tell a better model apart from a moved boundary."
      />

      <Field
        label="Accepted zones"
        hint="A listing satisfies this criterion if it falls inside any one of these. Names come from the dataset above — a name that isn't in it can never match."
      >
        <ul className="flex flex-wrap gap-1.5 pt-0.5">
          {c.zone_names.map((zone, i) => (
            <li
              key={zone}
              className="flex items-center gap-1.5 rounded-full bg-black/[0.05] py-1 pl-3 pr-1.5 text-[12px]"
            >
              {zone}
              <button
                type="button"
                aria-label={`Remove ${zone}`}
                // 最后一条不能删 —— 契约要求 min_length=1，空列表会在保存时 400
                disabled={c.zone_names.length <= 1}
                onClick={() =>
                  on({ zone_names: c.zone_names.filter((_, j) => j !== i) })
                }
                className="flex size-4 items-center justify-center rounded-full text-ink-soft transition-colors duration-200 hover:bg-black/10 hover:text-ink disabled:opacity-30 disabled:hover:bg-transparent"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      </Field>

      <ZonePicker
        dataset={c.dataset}
        exclude={c.zone_names}
        placeholder="Add a zone — start typing to search"
        onPick={(name) => {
          if (!c.zone_names.includes(name)) on({ zone_names: [...c.zone_names, name] });
        }}
      />
    </div>
  );
}

/**
 * 评分表。**「未评分」和「差」是两件事** —— 表里没有的区域默认判 UNKNOWN，
 * 退出加权分母，而不是拿 0 分。所以这里把 `unlisted_score` 做成一个显式开关，
 * 而不是一个默认填 0 的数字框：填 0 是一句声明（「表外一律算差」），
 * 不该是手滑的结果。
 *
 * ⚠️ **学校名是手打的,拼错的后果是静默的**：查不到就落进「表里没有」那一档，
 * 判 UNKNOWN，看起来和「这所学校没数据」一模一样。正解是从数据集里选 ——
 * 需要一个列出 `School_Name` 的 endpoint，而 API 目前不依赖 collector（学区
 * 多边形住在那里）。加那条依赖是独立的一步；在此之前，seed 里已经把这批房源
 * 涉及的三所学校填好了，手打只发生在扩表的时候。
 */
function ZoneQualityFields({
  c,
  on,
}: {
  c: ZoneQualityCriterion;
  on: (patch: Partial<ZoneQualityCriterion>) => void;
}) {
  const entries = Object.entries(c.zone_scores);

  const setScore = (name: string, value: number) =>
    on({ zone_scores: { ...c.zone_scores, [name]: value } });
  const removeZone = (name: string) => {
    const next = { ...c.zone_scores };
    delete next[name];
    on({ zone_scores: next });
  };

  return (
    <div className="space-y-3">
      <ReadOnly label="Dataset" value={c.dataset} />

      <Field
        label="Source"
        hint="Where these ratings came from and for which year. It goes into the evidence line on every listing this scores."
      >
        <input
          type="text"
          value={c.source_note}
          onChange={(e) => on({ source_note: e.target.value })}
          placeholder="VCE median study score, 2025"
          className={INPUT}
        />
      </Field>

      <Field
        label="Zone ratings"
        hint="How good each zone is, 0 to 1. A listing gets the rating of the zone it falls in; if it falls in several, the highest one wins."
      >
        <ul className="space-y-1.5 pt-0.5">
          {entries.map(([name, score]) => (
            <li key={name} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-[13px]">{name}</span>
              <input
                type="range"
                min={0}
                max={1}
                step={0.01}
                value={score}
                aria-label={`${name} rating`}
                onChange={(e) => setScore(name, Number(e.target.value))}
                className="w-28 accent-[var(--color-accent)]"
              />
              <span className="tnum w-9 text-right text-[12px]">{score.toFixed(2)}</span>
              <button
                type="button"
                aria-label={`Remove ${name}`}
                // 契约要求至少一条 —— 空表意味着这条准则什么都判不了
                disabled={entries.length <= 1}
                onClick={() => removeZone(name)}
                className="flex size-4 items-center justify-center rounded-full text-ink-soft transition-colors duration-200 hover:bg-black/10 hover:text-ink disabled:opacity-30 disabled:hover:bg-transparent"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      </Field>

      <ZonePicker
        dataset={c.dataset}
        exclude={Object.keys(c.zone_scores)}
        placeholder="Rate another zone — start typing to search"
        onPick={(name) => {
          // 新加的默认 0.5 而不是 0 —— 0 是「这个学区很差」这句话，
          // 不该是「我刚把它加进来还没评」的副作用。
          if (!(name in c.zone_scores))
            on({ zone_scores: { ...c.zone_scores, [name]: 0.5 } });
        }}
      />

      <Toggle
        label="Score unrated zones instead of leaving them unknown"
        checked={c.unlisted_score !== null}
        onChange={(v) => on({ unlisted_score: v ? 0 : null })}
        hint="Off (recommended): a zone missing from the table drops out of the weighting instead of scoring zero — coverage of the table reflects your effort, not the property."
      />
      {c.unlisted_score !== null && (
        <Field label="Score for unrated zones">
          <NumberInput
            value={c.unlisted_score}
            step={0.05}
            onChange={(v) => on({ unlisted_score: Math.min(Math.max(v ?? 0, 0), 1) })}
          />
        </Field>
      )}
    </div>
  );
}

function SemanticFields({
  c,
  on,
}: {
  c: SemanticCriterion;
  on: (patch: Partial<SemanticCriterion>) => void;
}) {
  return (
    <Field
      label="What the model judges"
      hint="This text goes straight into the prompt, so it must be English. The model returns satisfied / unsatisfied / unknown — never a score."
    >
      <textarea
        value={c.description}
        rows={3}
        onChange={(e) => on({ description: e.target.value })}
        className={`${INPUT} resize-y leading-relaxed`}
      />
    </Field>
  );
}

export function CriterionFields({
  criterion,
  onChange,
}: {
  criterion: Criterion;
  onChange: (patch: Partial<Criterion>) => void;
}) {
  // 每个分支的字段在各自的类型里都是必需的，所以下面没有一处 `?? 0` 兜底 ——
  // 那正是把可选字段换成判别联合换来的东西。
  switch (criterion.kind) {
    case "threshold":
      return <ThresholdFields c={criterion} on={onChange} />;
    case "proximity":
      return <ProximityFields c={criterion} on={onChange} />;
    case "within_zone":
      return <WithinZoneFields c={criterion} on={onChange} />;
    case "zone_quality":
      return <ZoneQualityFields c={criterion} on={onChange} />;
    case "semantic":
      return <SemanticFields c={criterion} on={onChange} />;
  }
}
