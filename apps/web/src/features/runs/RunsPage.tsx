/**
 * 运行进度。design.md §9。
 *
 * **不是完整轨迹树** —— 那是 Langfuse 的活（§6.4 双 sink）。
 * 这里只做一行状态流 + 深链，成本极低但演示了实时性。
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { config } from "../../config";
import { api, subscribeProgress, type ProgressEvent } from "../../lib/api";

const MAX_LINES = 200;

export function RunsPage() {
  const queryClient = useQueryClient();
  const [lines, setLines] = useState<ProgressEvent[]>([]);
  const bottomRef = useRef<HTMLDivElement>(null);

  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  // 队列深度此前在界面上完全看不见 —— 点了按钮之后消息躺在队列里等 worker，
  // 而页面上没有任何东西提示「排了一条」，表现就是「点了没反应」。
  const queue = useQuery({
    queryKey: ["queue"],
    queryFn: api.queueDepth,
    refetchInterval: 5_000,
  });
  const trigger = useMutation({
    mutationFn: () => api.triggerRun(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
      void queryClient.invalidateQueries({ queryKey: ["queue"] });
    },
  });

  useEffect(() => {
    // 原生 EventSource。同源之后不需要处理 CORS。
    return subscribeProgress((event) => {
      setLines((prev) => [...prev.slice(-(MAX_LINES - 1)), event]);
    });
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [lines.length]);

  return (
    <div className="space-y-6">
      <section className="flex items-center gap-3">
        <button
          onClick={() => trigger.mutate()}
          disabled={trigger.isPending}
          className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-50"
        >
          {trigger.isPending ? "Enqueuing…" : "Run now"}
        </button>
        <p className="text-xs text-neutral-500">
          {/* §8.2 统一执行路径：这个按钮只往队列发消息，worker 是唯一执行入口 */}
          Queues listings that have never been scored. Already-scored ones are re-scored
          from the card, or by the staleness query when an input changes.
        </p>
        {trigger.data && (
          <span className="font-mono text-xs text-neutral-600">
            {trigger.data.enqueued > 0
              ? `${trigger.data.run_id} · ${trigger.data.enqueued} queued`
              : "Nothing to queue — every listing already has a score"}
          </span>
        )}
      </section>

      {/* 队列状态。**深度不变 ≠ 队列空** —— 前者说明没人消费，后者说明没事可做，
          而「点了没反应」几乎总是前者。 */}
      {queue.data && queue.data.depth > 0 && (
        <section className="rounded border border-amber-500/30 bg-amber-500/[0.06] px-3 py-2.5 text-xs text-amber-800">
          <strong>{queue.data.depth}</strong> listing{queue.data.depth === 1 ? "" : "s"} waiting
          in the queue
          {queue.data.oldest_enqueued_at &&
            ` since ${new Date(queue.data.oldest_enqueued_at).toLocaleTimeString()}`}
          . Nothing runs until a worker consumes it — <code>uv run bluebower-worker</code>.
        </section>
      )}

      <section>
        <h2 className="mb-2 text-sm font-semibold">Live progress</h2>
        <div className="h-64 overflow-auto rounded border border-neutral-200 bg-neutral-950 p-3 font-mono text-xs text-neutral-200">
          {lines.length === 0 && (
            <p className="text-neutral-500">
              Waiting for events… This stream needs REDIS_URL; without it the server says so
              once and closes, and nothing will ever appear here. Per-listing progress on the
              Listings page polls the database instead and works either way.
            </p>
          )}
          {lines.map((line, i) => (
            <div key={i} className="whitespace-nowrap">
              <span className="text-neutral-500">{line.listing_id ?? "—"}</span>{" "}
              <span className={line.status === "ERROR" ? "text-red-400" : "text-sky-300"}>
                {line.span}
              </span>
              {line.latency_ms != null && (
                <span className="text-neutral-500"> {line.latency_ms.toFixed(0)}ms</span>
              )}
              {line.cost_usd != null && (
                <span className="text-emerald-400"> ${line.cost_usd.toFixed(5)}</span>
              )}
            </div>
          ))}
          <div ref={bottomRef} />
        </div>
      </section>

      <section>
        <h2 className="mb-2 text-sm font-semibold">Run history</h2>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm">
            <thead className="text-left text-xs text-neutral-500">
              <tr>
                <th className="py-1">run</th>
                <th>Started</th>
                <th>Cost</th>
                <th>SCORED</th>
                <th>DEGRADED</th>
                <th>DEFERRED</th>
                <th>Trace</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {(runs.data ?? []).map((run) => (
                <tr key={run.run_id} className="border-t border-neutral-100">
                  <td className="py-1 text-xs">{run.run_id}</td>
                  <td className="text-xs">{new Date(run.started_at).toLocaleString()}</td>
                  <td>${run.cost_usd.toFixed(4)}</td>
                  <td>{run.scored}</td>
                  <td className={run.degraded > 0 ? "text-amber-700" : ""}>{run.degraded}</td>
                  <td className={run.deferred_budget > 0 ? "text-sky-700" : ""}>
                    {run.deferred_budget}
                  </td>
                  <td>
                    <a
                      href={config.langfuseUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="font-sans text-xs text-slate-600 underline"
                      title={run.langfuse_hint}
                    >
                      Langfuse ↗
                    </a>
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
