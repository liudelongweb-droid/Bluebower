/**
 * 评估看板 —— **最关键的自建页面**。design.md §7 / §9。
 *
 * 轨迹树给 Langfuse，这一页必须自己做：它展示 SQL 聚合与指标设计能力，
 * 且是两个自动标签源的门面，与 Langfuse 完全不重叠。
 *
 * 消融实验是「证明它是 agent」最强的证据 —— 它是一个数字。
 */

import { useQuery } from "@tanstack/react-query";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "../../lib/api";

export function EvalsPage() {
  const ablations = useQuery({ queryKey: ["ablations"], queryFn: api.ablations });
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: () => api.metrics() });
  const cost = useQuery({ queryKey: ["cost"], queryFn: api.cost });

  return (
    <div className="space-y-8">
      <section>
        <h2 className="mb-1 text-sm font-semibold">Ablation study</h2>
        <p className="mb-3 text-xs text-neutral-500">
          Quality alongside cost — "fixed depth vs conflict-driven depth" is the most
          direct quantitative evidence that this behaves as an agent
        </p>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-sm">
            <thead className="text-left text-xs text-neutral-500">
              <tr>
                <th className="py-1">Variant</th>
                <th>precision@10 (fit)</th>
                <th>precision@10 (value)</th>
                <th>Spearman</th>
                <th>Avg cost</th>
                <th>Research rate</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {(ablations.data ?? []).map((row) => (
                <tr key={row.variant} className="border-t border-neutral-100">
                  <td className="py-1 font-sans">{row.variant}</td>
                  <td>{fmt(row.precision_at_10_fit)}</td>
                  <td>{fmt(row.precision_at_10_value)}</td>
                  <td>{fmt(row.spearman)}</td>
                  <td>{row.avg_cost_usd != null ? `$${row.avg_cost_usd.toFixed(4)}` : "—"}</td>
                  <td>{fmt(row.avg_research_calls)}</td>
                </tr>
              ))}
              {(ablations.data ?? []).length === 0 && (
                <tr>
                  <td colSpan={6} className="py-3 text-neutral-400">
                    No ablation data yet — produced in phase 7
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h2 className="mb-1 text-sm font-semibold">
          precision@10 over time (dual axis)
        </h2>
        <p className="mb-3 text-xs text-neutral-500">
          Coloured by rubric version — otherwise a jump in the curve is
          indistinguishable between "the model got better" and "the rubric changed"
        </p>
        <div className="h-56 w-full overflow-x-auto">
          <ResponsiveContainer width="100%" height="100%" minWidth={360}>
            <LineChart data={metrics.data ?? []}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e5e5e5" />
              <XAxis dataKey="started_at" tick={{ fontSize: 10 }} />
              <YAxis domain={[0, 1]} tick={{ fontSize: 10 }} />
              <Tooltip contentStyle={{ fontSize: 12 }} />
              <Line type="monotone" dataKey="value" stroke="#0284c7" dot={false} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section>
        <h2 className="mb-1 text-sm font-semibold">Per-run cost and cache hit rate</h2>
        <p className="mb-3 text-xs text-neutral-500">
          The hit rate is the health metric for §13's biggest cost lever — near zero
          means the cache prefix has been polluted
        </p>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm">
            <thead className="text-left text-xs text-neutral-500">
              <tr>
                <th className="py-1">run</th>
                <th>Candidates</th>
                <th>Cost</th>
                <th>Input tok</th>
                <th>Output tok</th>
                <th>Cache hit rate</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {(cost.data ?? []).map((row) => (
                <tr key={row.run_id} className="border-t border-neutral-100">
                  <td className="py-1 text-xs">{row.run_id}</td>
                  <td>{row.candidates}</td>
                  <td>${row.cost_usd.toFixed(4)}</td>
                  <td>{row.input_tokens.toLocaleString()}</td>
                  <td>{row.output_tokens.toLocaleString()}</td>
                  <td className={row.cache_hit_ratio < 0.3 ? "text-red-600" : ""}>
                    {(row.cache_hit_ratio * 100).toFixed(0)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

const fmt = (v: number | null) => (v != null ? v.toFixed(3) : "—");
