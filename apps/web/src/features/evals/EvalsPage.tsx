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
        <h2 className="mb-1 text-sm font-semibold">消融实验</h2>
        <p className="mb-3 text-xs text-neutral-500">
          质量与成本并列 —— 「固定深度 vs 冲突驱动深度」是 agent 属性最直接的量化证据
        </p>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-sm">
            <thead className="text-left text-xs text-neutral-500">
              <tr>
                <th className="py-1">变体</th>
                <th>precision@10 (fit)</th>
                <th>precision@10 (value)</th>
                <th>Spearman</th>
                <th>平均成本</th>
                <th>调研触发率</th>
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
                    尚无消融数据 —— 阶段 7 产出
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h2 className="mb-1 text-sm font-semibold">precision@10 时间序列（双轴）</h2>
        <p className="mb-3 text-xs text-neutral-500">
          按 rubric 版本着色 —— 否则曲线跳变分不清是模型变好了还是 rubric 换了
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
        <h2 className="mb-1 text-sm font-semibold">每轮成本与缓存命中率</h2>
        <p className="mb-3 text-xs text-neutral-500">
          命中率是 §13 最大降本杠杆的健康指标 —— 接近 0 说明缓存前缀被污染了
        </p>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm">
            <thead className="text-left text-xs text-neutral-500">
              <tr>
                <th className="py-1">run</th>
                <th>候选数</th>
                <th>成本</th>
                <th>输入 tok</th>
                <th>输出 tok</th>
                <th>缓存命中率</th>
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
