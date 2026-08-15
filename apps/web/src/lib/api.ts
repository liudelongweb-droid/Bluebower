/**
 * §9.3 约束 4：**API 层框架无关** —— 纯 fetch 函数 + TanStack Query hooks，
 * 不引入任何路由/框架 API。
 *
 * 类型来源：`npm run gen:api` 用 openapi-typescript 从 FastAPI 的 OpenAPI schema
 * 生成 `api-schema.d.ts`。于是前端类型与 agent 契约同源 —— 一处定义，三处复用。
 */

import createClient from "openapi-fetch";
import { config } from "../config";

// 生成的 schema 尚未存在时用宽松类型占位；跑过 gen:api 后换成:
//   import type { paths } from "./api-schema";
//   export const client = createClient<paths>({ baseUrl: config.apiBaseUrl });
type Paths = Record<string, unknown>;
export const client = createClient<Paths>({ baseUrl: config.apiBaseUrl });

// ─────────────────────────────────────────────── 读模型（与后端 response_model 对应）
export interface ListingCard {
  listing_id: string;
  address: string;
  suburb: string;
  beds: number;
  baths: number;
  property_type: string;
  asking_price: number | null;
  fit_score: number;
  value_score: number;
  fit_rationale: string;
  value_rationale: string;
  red_flags: string[];
  confidence: string;
  vic_median_price: number | null;
  domain_avm_estimate: number | null;
  asking_vs_median_pct: number | null;
  scored_at: string;
  preference_version: number;
  rubric_version: string;
  days_on_market: number;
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

export interface MetricPoint {
  run_id: number;
  started_at: string;
  rubric_version: string;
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
async function get<T>(path: string, params?: Record<string, string | number>): Promise<T> {
  const url = new URL(`${config.apiBaseUrl}/api${path}`, window.location.origin);
  for (const [k, v] of Object.entries(params ?? {})) url.searchParams.set(k, String(v));
  const res = await fetch(url, { headers: { accept: "application/json" } });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json() as Promise<T>;
}

export const api = {
  listings: (params?: { sort?: string; min_fit?: number; min_value?: number }) =>
    get<ListingCard[]>("/listings", params as Record<string, string | number>),

  /** 展开卡片时才拉 —— 判定明细是 6 条/房源，列表页全量取会白拿一堆没人看的数据。 */
  assessments: (listingId: string) =>
    get<AssessmentRow[]>(`/listings/${encodeURIComponent(listingId)}/assessments`),

  metrics: (name?: string) =>
    get<MetricPoint[]>("/evals/metrics", name ? { name } : undefined),

  ablations: () => get<AblationRow[]>("/evals/ablations"),

  cost: () => get<CostSummary[]>("/evals/cost"),

  runs: () => get<RunSummary[]>("/runs"),

  triggerRun: async (listingIds?: string[]) => {
    const res = await fetch(`${config.apiBaseUrl}/api/runs/trigger`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ listing_ids: listingIds ?? null }),
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.json() as Promise<{ run_id: string; enqueued: number }>;
  },

  submitFeedback: async (
    listingId: string,
    verdict: "liked" | "skipped",
    reason?: string,
  ) => {
    const res = await fetch(`${config.apiBaseUrl}/api/feedback`, {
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
};

// ─────────────────────────────────────────────── SSE
export interface ProgressEvent {
  run_id: string | null;
  listing_id: string | null;
  span: string;
  status: string;
  latency_ms: number | null;
  cost_usd: number | null;
}

/** 原生 EventSource —— 不需要额外库。同源之后无需处理 CORS。 */
export function subscribeProgress(onEvent: (e: ProgressEvent) => void): () => void {
  const source = new EventSource(config.progressPath);
  source.addEventListener("span", (evt) => {
    try {
      onEvent(JSON.parse((evt as MessageEvent<string>).data) as ProgressEvent);
    } catch {
      /* 忽略畸形事件 —— 进度流是尽力而为的展示，不是真相来源 */
    }
  });
  return () => source.close();
}
