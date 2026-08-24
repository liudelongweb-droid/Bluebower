/**
 * §9.3 约束 4：**API 层框架无关** —— 纯 fetch 函数 + TanStack Query hooks，
 * 不引入任何路由/框架 API。
 *
 * ## 类型来源
 *
 *     uv run python scripts/export_openapi.py   # FastAPI → apps/web/openapi.json
 *     npm run gen:api                           # → src/lib/api-schema.d.ts
 *
 * 「一处定义，三处复用」此前只有两处是真的：这个文件的读模型全是手写的，
 * `paths` 是 `Record<string, unknown>`，而 `gen:api` 指着一个跑起来的服务
 * （所以从没跑过）。现在导出这一步不连数据库，两条命令就能重来一遍，
 * CI 也会检查 `openapi.json` 是不是最新的。
 *
 * 下面的接口仍然手写 —— 理由与一致性怎么保证，见 `ContractsInSync`。
 */

import createClient from "openapi-fetch";
import { config } from "../config";
import { clearSession, sessionToken } from "./session";
import type { components, paths } from "./api-schema";

export const client = createClient<paths>({ baseUrl: config.apiBaseUrl });

type Schema<K extends keyof components["schemas"]> = components["schemas"][K];

/**
 * 两个类型是否**严格相同**（不只是互相可赋值）。
 *
 * 条件类型的推迟求值让编译器逐字段比较两个签名 —— 可选性、null、字面量联合
 * 的差异都算不同。互相 `extends` 的写法做不到这一点：`{a: string}` 与
 * `{a: string; b?: number}` 在那种写法下会被判为相同。
 */
type Equals<A, B> =
  (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;

type AssertTrue<T extends true> = T;

/**
 * 手写读模型 ⇄ 生成 schema 的一致性断言。**这就是「一处定义，三处复用」在
 * 前端这一侧的落点。**
 *
 * ## 为什么不干脆用生成的类型替换手写接口
 *
 * 因为下面那些注释比类型本身值钱：「`asking_price` 是区间的中值」「`label_state`
 * 由服务端算，因为它依赖当前偏好版本」——那是读代码的人真正需要的东西，而生成的
 * `.d.ts` 只搬得动 Python docstring，搬不动这些前端侧的约定。
 *
 * 于是折中：手写接口留着当文档，一致性交给编译器。后端改了字段而前端没跟，
 * 这里就是一次 `npm run typecheck` 失败 —— 而那正好是 CI 里跑的东西。
 *
 * 重新生成：`uv run python scripts/export_openapi.py && npm run gen:api`。
 */
export type ContractsInSync = [
  AssertTrue<Equals<ListingCard, Schema<"ListingCard">>>,
  AssertTrue<Equals<AssessmentRow, Schema<"AssessmentRow">>>,
  AssertTrue<Equals<ListingLabel, Schema<"ListingLabel">>>,
  AssertTrue<Equals<CriterionSet, Schema<"CriterionSet">>>,
  AssertTrue<Equals<Me, Schema<"Me">>>,
  AssertTrue<Equals<CriterionProposal, Schema<"CriterionProposal">>>,
  AssertTrue<Equals<Suggestions, Schema<"Suggestions">>>,
  AssertTrue<Equals<ThemeProposal, Schema<"ThemeProposal">>>,
  AssertTrue<Equals<InducedTheme, Schema<"InducedTheme">>>,
  AssertTrue<Equals<RankingProposal, Schema<"RankingProposal">>>,
  AssertTrue<Equals<RankingMeasurement, Schema<"RankingMeasurement">>>,
  AssertTrue<Equals<PrecisionAtK, Schema<"PrecisionAtK">>>,
  AssertTrue<Equals<ThresholdCriterion, Schema<"ThresholdCriterion">>>,
  AssertTrue<Equals<ProximityCriterion, Schema<"ProximityCriterion">>>,
  AssertTrue<Equals<WithinZoneCriterion, Schema<"WithinZoneCriterion">>>,
  AssertTrue<Equals<ZoneQualityCriterion, Schema<"ZoneQualityCriterion">>>,
  AssertTrue<Equals<SemanticCriterion, Schema<"SemanticCriterion">>>,
  AssertTrue<Equals<ZoneCatalog, Schema<"ZoneCatalog">>>,
  AssertTrue<Equals<MetricPoint, Schema<"MetricPoint">>>,
  AssertTrue<Equals<AblationRow, Schema<"AblationRow">>>,
  AssertTrue<Equals<CostSummary, Schema<"CostSummary">>>,
  AssertTrue<Equals<RunSummary, Schema<"RunSummary">>>,
  AssertTrue<Equals<SpanLine, Schema<"SpanLine">>>,
  AssertTrue<Equals<ListingProgress, Schema<"ListingProgress">>>,
  AssertTrue<Equals<QueueDepth, Schema<"QueueDepth">>>,
];

// ─────────────────────────────────────────────── 读模型（与后端 response_model 对应）
export interface ListingCard {
  listing_id: string;
  address: string;
  suburb: string;
  beds: number;
  baths: number;
  property_type: string;
  /**
   * still_listed / under_offer / sold / withdrawn。
   *
   * **`value_score` 的解释完全取决于它**：还在市场上时那个分数是一个未经验证的
   * 推测，成交之后才有地面真相。见 `ListingReview` 的 `valueRegime`。
   */
  status: string;
  /** 区间房源为**中值** —— 排序与硬过滤用它，画图用下面的 low/high。 */
  asking_price: number | null;
  price_guide_text: string | null;
  /** 指示价区间。明码标价或无价房源为 null，此时数轴上只有一个要价点。 */
  price_low: number | null;
  price_high: number | null;
  /** 照片 URL 模板，含 `{size}` 占位符 —— 见 `ListingPhotos`，尺寸由展示层替换。 */
  image_templates: string[];
  /**
   * 户型图 URL 模板。与照片同源同形，但**分开一条** —— URL 本身分不出哪张是
   * 户型图，这个字段是那条信息的唯一载体。常见为空数组（中介没上传）。
   */
  floorplan_templates: string[];
  fit_score: number;
  value_score: number;
  fit_rationale: string;
  value_rationale: string;
  red_flags: string[];
  /** 模型对自己这次判断的置信度。与准则覆盖率是两回事 —— 见 `Confidence`。 */
  confidence: string;
  /** 这次评分依据的调研是否降级（超时 / 工具上限）⇒ 用部分数据评的分。 */
  research_degraded: boolean;
  vic_median_price: number | null;
  domain_avm_estimate: number | null;
  asking_vs_median_pct: number | null;
  scored_at: string;
  preference_version: number;
  rubric_version: string;
  days_on_market: number;

  /** 人工标签 —— eval 的地面真相。见 `ListingReview`。 */
  label_fit: number | null;
  /** 真实成交价。value 轴的地面真相，**不是一个评分**。 */
  label_sold_price: number | null;
  label_note: string | null;
  /**
   * 评定状态，**由服务端算** —— 它依赖「当前偏好版本」，那是服务端才有的事实。
   * `stale` = 标过，但偏好或准则之后变了，这条标签可能已经不作数。
   */
  label_state: "unlabelled" | "current" | "stale";
  /**
   * `value_score` 被验证了没有 —— 五态，见 `contracts/evaluation.py::ValueState`。
   * 与 `label_state` **正交**：一个讲你标没标，一个讲市场裁决了没有。
   *
   * ⚠️ `unverifiable`（已撤下）与 `conjecture`（在售）都「没有真相」，但一个
   * 在等、一个等不到 —— 合并这两个会让一条永远不会兑现的断言一直挂在看板上。
   */
  value_state:
    | "conjecture"
    | "under_offer"
    | "awaiting_price"
    | "verified"
    | "unverifiable";

  /**
   * 最近一次反馈的判定。与上面的 `label_*` 是**两条不同的回路**：标签是 eval 的
   * 地面真相、永远不回流进分数；反馈是偏好信号，将来经 §5.6 的检索影响下一轮评分。
   *
   * `feedback` 表是追加式的，同一套房可以先 skipped 后 liked —— 这里是最近那一条。
   */
  feedback_verdict: "liked" | "skipped" | null;
  /** 那句话本身就是 embedding 的输入，所以它比 verdict 值钱。 */
  feedback_reason: string | null;
  feedback_at: string | null;
}

export interface AssessmentRow {
  criterion_key: string;
  verdict: "satisfied" | "unsatisfied" | "unknown";
  score: number | null;
  /** `unknown` 时为 null —— 数据库的 CHECK 约束保证这两者一致。 */
  evidence: string;
  weight: number;
  label: string;
}

/**
 * 准则。**按 `kind` 判别的联合**，与 `packages/contracts/criteria.py` 一一对应。
 *
 * 上一版把字段全写成可选，理由是「前端只读展示 + 改权重」。开始编辑参数之后那个
 * 取舍就不成立了：按 kind 出控件本来就是一个 switch，而联合能让每个分支里的字段
 * 是**必需**的 —— 少写一路 `c.max_minutes ?? 0`，也就少一路把 undefined 当 0
 * 存回数据库的机会。
 *
 * ⚠️ 那一版还漏了 `destination_lat/lon`、`weekday`、`from_destination`、
 * `ideal_minutes`、`dataset`。此前没出事只是因为 PUT 用 `{...c}` 整体回传，
 * 漏声明的字段被原样带了回去 —— 一旦开始逐字段构造对象，漏一个就是丢一个。
 */
/**
 * 权重从哪来。**不是 `string`** —— 三个取值各自对应一种推导方式，而看板要按它
 * 决定「这个数字可不可信」：`market_prior` 是占位先验（谁都没排过序），
 * 另外两个才是你自己的输入。写成 `string` 时这个判别只能靠字符串比较，
 * 拼错了不会报错。
 */
export type WeightSource = "market_prior" | "user_ranking" | "pairwise";

interface CriterionBase {
  key: string;
  label: string;
  weight: number;
  weight_source: WeightSource;
  weight_rationale: string | null;
  veto: boolean;
}

export interface ThresholdCriterion extends CriterionBase {
  kind: "threshold";
  /** `NormalizedListing` 上的字段名，如 `land_size_sqm`。改它等于换一条准则，只读。 */
  field: string;
  floor: number | null;
  ceiling: number | null;
  /** 满分点。留空则退化为二值判定。 */
  ideal: number | null;
}

export type TravelMode = "driving" | "transit" | "walking" | "cycling";

export interface ProximityCriterion extends CriterionBase {
  kind: "proximity";
  destination_label: string;
  destination_lat: number;
  destination_lon: number;
  mode: TravelMode;
  weekday: boolean;
  /** `HH:MM`。八点的 CBD 与周日中午能差一倍以上，所以它必填。 */
  depart_at: string;
  /** true = 算「目的地 → 房源」（下班回家）。有车流时两个方向并不对称。 */
  from_destination: boolean;
  max_minutes: number;
  ideal_minutes: number | null;
}

export interface WithinZoneCriterion extends CriterionBase {
  kind: "within_zone";
  /** 如 `vic_school_zone_2026_secondary`。带年份 —— 边界逐年重划。只读。 */
  dataset: string;
  /** 命中任意一个即算满足。 */
  zone_names: string[];
}

/**
 * 落在哪个区 + 那个区有多好。与 `within_zone` 的区别是**问题本身**：
 * 后者问「在不在我给的集合里」，要求你事先知道哪个学校好；这条问
 * 「你落在的学区，学校排到什么位置」。
 */
export interface ZoneQualityCriterion extends CriterionBase {
  kind: "zone_quality";
  dataset: string;
  /** 区域名 → [0,1]。键必须与数据集里的 `School_Name` **逐字一致**。 */
  zone_scores: Record<string, number>;
  /** 这张表的来源与年份 —— 一个 0.95 会直接改变排序，读的人有权知道谁给的。 */
  source_note: string;
  /** 落在表外区域给什么分。null = 判 UNKNOWN（默认，也是对的默认）。 */
  unlisted_score: number | null;
}

export interface SemanticCriterion extends CriterionBase {
  kind: "semantic";
  /** 判定标准，直接进 prompt —— 按 CLAUDE.md 的语言规则必须是英文。 */
  description: string;
}

export type Criterion =
  | ThresholdCriterion
  | ProximityCriterion
  | WithinZoneCriterion
  | ZoneQualityCriterion
  | SemanticCriterion;

export interface CriterionSet {
  version: number;
  changed_at: string;
  criteria: Criterion[];
}

/**
 * 一句自由输入的解构结果。**`criterion` 与 `rejection_reason` 恰好一个非空** ——
 * 契约层有 validator 强制这个异或，前端可以放心按「有哪个用哪个」渲染。
 *
 * 拒绝不是错误路径。模型说「这条准则做不出来」和它给出一条准则同等重要：
 * 没有这条路，它只会编一条永远在幻觉的准则，而那个判定看起来完全合理。
 */
export interface CriterionProposal {
  /** 用户原话，原样回显 —— 可能是中文，它不进 prompt 的指令部分。 */
  original_text: string;
  criterion: Criterion | null;
  rejection_reason: string | null;
}

/**
 * 从反馈理由里归纳出的一条主题。**`occurrences` 是不同理由的条数** ——
 * 由服务端数引文得到，不是模型自己报的数字。
 */
export interface InducedTheme {
  /** 稳定标识，snake_case。忽略这条主题时用的是 `ThemeProposal.key`，不是它。 */
  theme_key: string;
  /** 人话版本，**英文** —— 它显示在卡片标题上，也是喂给解构器的那句话。 */
  theme: string;
  /** liked = 什么把你拉过来，skipped = 什么让它出局。两个方向问的是两个问题。 */
  verdict: "liked" | "skipped";
  /** 用户原话，**原文**（多半是中文）。一条理由最多出现一次。 */
  quotes: string[];
  /** `readonly` 与生成的 schema 对齐：它是服务端算出来的（computed field），
      不是可以在前端改的字段。 */
  readonly occurrences: number;
}

/**
 * 一条主题 + 它能变成的准则。
 *
 * ⚠️ **`proposal` 为 null 与 `proposal.rejection_reason` 非空是两回事，卡片要分开画：**
 * 前者是「说的次数不够，服务端根本没去问」，用户再写一条理由就能解锁；
 * 后者是「问了，模型说这条判不了 / 你已经有一条在判它了」，那是一个结论。
 */
export interface ThemeProposal {
  theme: InducedTheme;
  proposal: CriterionProposal | null;
  /** 忽略时回传的键。**服务端算好的**，前端不要自己拼（归一化规则会分家）。 */
  readonly key: string;
  /** 有没有一条可以点「加进准则」的准则。 */
  readonly actionable: boolean;
}

/** precision@k 连同判断它可不可信所需的上下文。`degenerate` 为真时这个数与排序无关。 */
export interface PrecisionAtK {
  value: number;
  k: number;
  n: number;
  relevant: number;
  hits: number;
  degenerate: boolean;
  reason: string;
}

/** 一个准则顺序在这批标注上的表现。 */
export interface RankingMeasurement {
  /** 系统分数与人工 fit 的秩相关。**null = 算不出来**，不是 0。 */
  spearman_fit: number | null;
  precision: PrecisionAtK;
  /** 真算出分数的房源数 —— 一条准则都判不出来的房源不进排名。 */
  scored: number;
}

/**
 * 「把 A 排到 B 前面」的提案。**这一条不花钱** —— 权重来自顺序，而顺序变了
 * 不改变任何一条判定，所以整件事是拿库里已有的判定重算一遍。
 */
export interface RankingProposal {
  moved_key: string;
  moved_label: string;
  over_key: string;
  over_label: string;
  /** 新的完整顺序（准则 key）。接受时按它重排草稿。 */
  order: string[];
  before: RankingMeasurement;
  after: RankingMeasurement;
}

/** `GET /criteria/suggestions` 的全部产物。**没有任何一部分落库。** */
export interface Suggestions {
  themes: ThemeProposal[];
  ranking: RankingProposal | null;
  /** 这次读了多少条带理由的反馈。 */
  considered: number;
  /** 既标注过 fit、又有当前这版准则判定的房源数 —— 回测的样本量。 */
  labelled: number;
}

/** 数据集里可选的区域名。用来把「手打学校名」换成「从名单里选」。 */
export interface ZoneCatalog {
  dataset: string;
  boundary_year: string | null;
  names: string[];
}

/** 一条 span，进度弹窗里的一行。与 SSE 推的 `ProgressEvent` 是两条通道、一种含义。 */
export interface SpanLine {
  name: string;
  status: string;
  latency_ms: number | null;
  cost_usd: number | null;
  started_at: string;
}

/**
 * 一套房源现在跑到哪了。**按房源查，不按 run 查** —— 界面拿到的 run_id 是入队消息的，
 * 而 worker 每轮自己生成一个新的，拿前者查 span 会一条都查不到。
 */
export interface ListingProgress {
  listing_id: string;
  queued: boolean;
  queued_at: string | null;
  state: string | null;
  state_detail: string | null;
  state_at: string | null;
  run_id: string | null;
  scored_at: string | null;
  cost_usd: number;
  /**
   * 这一轮**为什么**跑（§5.1.4 的映射表）。时间线里少了 `divergence` / `triage` 时，
   * 原因就在这里 —— 不该让人从缺失去反推。
   */
  reuse_reason: string | null;
  lane: string | null;
  spans: SpanLine[];
}

/** 队列深度。**一直不变说明没有 worker 在消费**，而不是队列空了。 */
export interface QueueDepth {
  depth: number;
  oldest_enqueued_at: string | null;
}

export interface MetricPoint {
  run_id: number;
  started_at: string;
  rubric_version: string;
  /** fit_score 由准则算出 —— `rubric_version` 只解释得了 value_score。 */
  criterion_set_version: number | null;
  /** smoke / full。**画曲线要分开** —— 两者分母不同，串起来像质量波动。 */
  subset: string | null;
  variant: string | null;
  name: string;
  value: number;
}

export interface AblationRow {
  variant: string;
  precision_at_10_fit: number | null;
  precision_at_10_value: number | null;
  spearman: number | null;
  avg_cost_usd: number | null;
  avg_research_calls: number | null;
}

export interface CostSummary {
  run_id: string;
  cost_usd: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_hit_ratio: number;
  candidates: number;
}

export interface RunSummary {
  run_id: string;
  started_at: string;
  cost_usd: number;
  scored: number;
  degraded: number;
  deferred_budget: number;
  langfuse_hint: string;
}

// ─────────────────────────────────────────────── 纯 fetch 函数

/**
 * 带会话 token 的 fetch。**每一条打 API 的路都要走这里** —— 按人的路由（除
 * `/evals/*` 与 `/zones` 外几乎全部）没有 token 就是 401。
 *
 * 401 时清掉会话：过期或被撤销的 token 留在 localStorage 里只会让每个请求都失败，
 * 而清掉它会让外壳（`App`）立刻渲染登录页。**不在这里跳转** —— 这一层不认识路由。
 */
export async function authFetch(input: string | URL, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = sessionToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const res = await fetch(input, { ...init, headers });
  if (res.status === 401) clearSession("Your session expired. Sign in again to see your board.");
  return res;
}

async function get<T>(path: string, params?: Record<string, string | number>): Promise<T> {
  const url = new URL(`${config.apiBaseUrl}/api${path}`, window.location.origin);
  for (const [k, v] of Object.entries(params ?? {})) url.searchParams.set(k, String(v));
  const res = await authFetch(url, { headers: { accept: "application/json" } });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}

export const api = {
  listings: (params?: {
    sort?: string;
    min_fit?: number;
    min_value?: number;
    /** 带上已成交/已撤下的。默认只看在售 —— 成交的不可行动，但录成交价要够得着。 */
    include_closed?: boolean;
  }) => get<ListingCard[]>("/listings", params as Record<string, string | number>),

  /** 展开卡片时才拉 —— 判定明细是 6 条/房源，列表页全量取会白拿一堆没人看的数据。 */
  assessments: (listingId: string) =>
    get<AssessmentRow[]>(`/listings/${encodeURIComponent(listingId)}/assessments`),

  criteria: () => get<CriterionSet | null>("/criteria"),

  /** 当前会话对应的人。**同时是 token 还有效的探针** —— 它 401 就说明该重新登录。 */
  me: () => get<Me>("/auth/me"),

  /** 当前偏好。**每条打 API 的路都必须在这个文件里**（§9.3 约束 4）——
      偏好页曾经自己在组件里 `fetch()`，于是它是唯一一条没带 token 的路，
      表现是整页 401 而看板其余部分完全正常。 */
  preference: () => get<Preference>("/preferences"),

  updatePreference: async (payload: Record<string, unknown>) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/preferences`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ payload }),
    });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json() as Promise<PreferenceVersionInfo>;
  },

  /** 某数据集里可选的区域名。名字必须与数据集逐字一致，所以前端应当**选**而不是打。 */
  zones: (dataset: string) => get<ZoneCatalog>("/zones", { dataset }),

  /** 解构一句自由输入。**只返回提案，不落库** —— 用户看过、补全参数后才随
      整集 PUT 一起保存。503 = API 进程没配 ANTHROPIC_API_KEY。 */
  proposeCriterion: async (text: string) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/criteria/propose`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json() as Promise<CriterionProposal>;
  },

  /**
   * 反馈 → 主题 → 提案，外加一次免费的排序回测。
   *
   * ⚠️ **这个 GET 会花钱**（一次归纳 + 最多三次解构），所以它由用户显式触发，
   * 不在页面加载时自动拉 —— 见 `Suggestions.tsx` 里那个按钮。
   * 503 = API 进程没配 ANTHROPIC_API_KEY。
   */
  suggestions: () => get<Suggestions>("/criteria/suggestions"),

  /** 「别再提这条」。**这是这条路上唯一的写入**，而它由人按下。 */
  dismissSuggestion: async (themeKey: string) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/criteria/suggestions/dismiss`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ theme_key: themeKey }),
    });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  },

  updateCriteria: async (criteria: Criterion[]) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/criteria`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ criteria }),
    });
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json() as Promise<CriterionSet>;
  },

  metrics: (name?: string) =>
    get<MetricPoint[]>("/evals/metrics", name ? { name } : undefined),

  ablations: () => get<AblationRow[]>("/evals/ablations"),

  cost: () => get<CostSummary[]>("/evals/cost"),

  runs: () => get<RunSummary[]>("/runs"),

  /** 队列里还有多少条没人取。0 与「没有 worker」是两件事，界面要分开说。 */
  queueDepth: () => get<QueueDepth>("/runs/queue"),

  /** 轮询一套房源的进度。**只读**，不触发任何东西。 */
  progress: (listingId: string) =>
    get<ListingProgress>(`/listings/${encodeURIComponent(listingId)}/progress`),

  triggerRun: async (listingIds?: string[]) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/runs/trigger`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ listing_ids: listingIds ?? null }),
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.json() as Promise<{ run_id: string; enqueued: number }>;
  },

  /**
   * §5.5 的反馈回路。**追加，不是覆盖** —— 改主意会写一条新记录，
   * 旧的留在表里，因为 §5.6 的检索要的是你拒绝过的**所有**理由。
   *
   * `reason` 是这条路上真正值钱的部分：一个 skipped 只说明这套不行，
   * 「太靠主干道」能匹配到下一套临街的房子。
   */
  submitFeedback: async (
    listingId: string,
    verdict: "liked" | "skipped",
    reason?: string,
  ) => {
    const res = await authFetch(`${config.apiBaseUrl}/api/feedback`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        listing_id: listingId,
        verdict,
        reason: reason ?? null,
        created_at: new Date().toISOString(),
      }),
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  },

  /**
   * 记下（或改写）一套房源的人工标签 —— eval 的地面真相。
   *
   * 服务端会把当前的偏好/准则版本一起钉住，所以**这里不发版本号**：
   * 客户端算「标签属于哪个版本」等于让同一个判断有两个答案。
   */
  putLabel: async (
    listingId: string,
    body: { fit?: number | null; sold_price?: number | null; note?: string | null },
  ) => {
    const res = await authFetch(
      `${config.apiBaseUrl}/api/listings/${encodeURIComponent(listingId)}/label`,
      {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
    return res.json() as Promise<ListingLabel>;
  },
};

export interface ListingLabel {
  listing_id: string;
  fit: number | null;
  sold_price: number | null;
  note: string | null;
  labelled_at: string;
  preference_version: number | null;
  criterion_set_version: number | null;
}

export interface Preference {
  version: number;
  budget_max: number;
  budget_min: number | null;
  min_beds: number;
  notify_fit_threshold: number;
  notify_value_threshold: number;
  negative_constraints: string[];
}

export interface PreferenceVersionInfo {
  version: number;
  changed_at: string;
  will_trigger_backfill: boolean;
}

export interface Me {
  id: string;
  email: string;
  /** 可选而非可空：Google 不一定给名字与头像（服务端的 Pydantic 默认 None）。 */
  display_name?: string | null;
  picture_url?: string | null;
}

// ─────────────────────────────────────────────── SSE
export interface ProgressEvent {
  run_id: string | null;
  listing_id: string | null;
  span: string;
  status: string;
  latency_ms: number | null;
  cost_usd: number | null;
}

/**
 * 进度流。**不能用 `EventSource`** —— 它设不了请求头，而 `/runs/progress` 要
 * `Authorization`。把 token 塞进 query 是另一条路，但那会把一个 30 天的会话
 * 写进 nginx 访问日志与浏览器历史，代价太大。于是用 `fetch` + `ReadableStream`
 * 自己解一层 SSE：帧以空行分隔，每帧几行 `event:` / `data:`。
 *
 * ⚠️ **收到 `notice` 主动结束。** 无 Redis 时后端发一条 notice 就关流；
 * 换成 EventSource 会把「流结束」当断线无限重连（实测刷了十几条请求）。
 *
 * 与 EventSource 的另一个差别：**这里不自动重连**。进度流是尽力而为的展示，
 * 不是真相来源 —— 断了就断了，页面上的数字仍由 TanStack Query 拉。
 */
export function subscribeProgress(onEvent: (e: ProgressEvent) => void): () => void {
  const controller = new AbortController();

  const run = async (): Promise<void> => {
    const res = await authFetch(`${config.apiBaseUrl}${config.progressPath}`, {
      headers: { accept: "text/event-stream" },
      signal: controller.signal,
    });
    if (!res.ok || res.body === null) return;

    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      buffer += value.replace(/\r\n/g, "\n");
      let split = buffer.indexOf("\n\n");
      for (; split !== -1; split = buffer.indexOf("\n\n")) {
        const frame = buffer.slice(0, split);
        buffer = buffer.slice(split + 2);
        let event = "message";
        let data = "";
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trim();
        }
        if (event === "notice") {
          controller.abort();
          return;
        }
        if (event !== "span" || data === "") continue;
        try {
          onEvent(JSON.parse(data) as ProgressEvent);
        } catch {
          /* 忽略畸形事件 —— 进度流是尽力而为的展示，不是真相来源 */
        }
      }
    }
  };

  // abort 会让 fetch/reader 抛 AbortError —— 那是正常的取消路径，不是错误。
  void run().catch(() => undefined);
  return () => controller.abort();
}
