/**
 * 偏好编辑。design.md §9 / §5.1。
 *
 * ⚠️ 滑块会产生密集写入，每次都是新版本行 —— 这没问题：
 * **debounce 在读端**（§5.1.4 失效查询里的 10 分钟条件），不在写端。
 * 写端 debounce 会丢掉中间版本的审计轨迹。
 *
 * 收窄 vs 放宽的成本差异很大（§5.1.2），所以要给用户提示。
 */

import { CriteriaEditor } from "./CriteriaEditor";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { config } from "../../config";

interface Preference {
  version: number;
  budget_max: number;
  budget_min: number | null;
  min_beds: number;
  notify_fit_threshold: number;
  notify_value_threshold: number;
  negative_constraints: string[];
}

async function fetchPreference(): Promise<Preference> {
  const res = await fetch(`${config.apiBaseUrl}/api/preferences`);
  if (!res.ok) throw new Error(`${res.status}`);
  return res.json() as Promise<Preference>;
}

export function PreferencesPage() {
  const queryClient = useQueryClient();
  const { data } = useQuery({ queryKey: ["preferences"], queryFn: fetchPreference });
  const [draft, setDraft] = useState<Partial<Preference>>({});

  const save = useMutation({
    mutationFn: async (payload: Record<string, unknown>) => {
      const res = await fetch(`${config.apiBaseUrl}/api/preferences`, {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ payload }),
      });
      if (!res.ok) throw new Error(`${res.status}`);
      return res.json() as Promise<{ version: number; will_trigger_backfill: boolean }>;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["preferences"] }),
  });

  if (!data) return <p className="text-sm text-neutral-500">Loading…</p>;

  const merged = { ...data, ...draft };
  const widened = merged.budget_max > data.budget_max || merged.min_beds < data.min_beds;

  return (
    <div className="max-w-xl space-y-10">
      <CriteriaEditor />

      <section className="space-y-6">
      <h2 className="text-[22px] font-semibold tracking-[-0.015em]">Hard filters</h2>
      <p className="text-xs text-neutral-500">
        Current preference version v{data.version}. Saving invalidates the scores of
        existing listings and requeues them — this takes effect after a 10-minute
        debounce, so adjusting several times in a row is not billed repeatedly.
      </p>

      <Slider
        label="Budget cap (AUD)"
        value={merged.budget_max}
        min={400_000}
        max={3_000_000}
        step={25_000}
        format={(v) => `$${(v / 1000).toFixed(0)}k`}
        onChange={(budget_max) => setDraft((d) => ({ ...d, budget_max }))}
      />
      <Slider
        label="Minimum bedrooms"
        value={merged.min_beds}
        min={1}
        max={6}
        step={1}
        format={String}
        onChange={(min_beds) => setDraft((d) => ({ ...d, min_beds }))}
      />
      <Slider
        label="Notify threshold · fit"
        value={merged.notify_fit_threshold}
        min={50}
        max={100}
        step={1}
        format={String}
        onChange={(v) => setDraft((d) => ({ ...d, notify_fit_threshold: v }))}
      />
      <Slider
        label="Notify threshold · value"
        value={merged.notify_value_threshold}
        min={50}
        max={100}
        step={1}
        format={String}
        onChange={(v) => setDraft((d) => ({ ...d, notify_value_threshold: v }))}
      />

      {Object.keys(draft).length > 0 && (
        <div
          className={`rounded border p-3 text-xs ${
            widened
              ? "border-amber-300 bg-amber-50 text-amber-900"
              : "border-emerald-300 bg-emerald-50 text-emerald-900"
          }`}
        >
          {widened ? (
            <>
              <strong>This is a widening.</strong> Listings previously eliminated by
              the hard filter re-enter the candidate pool, and they have{" "}
              <strong>no existing research to reuse</strong> — the most expensive
              direction to re-score, worked through gradually across several runs
              of budget.
            </>
          ) : (
            <>
              <strong>This is a narrowing.</strong> Listings that no longer qualify
              are cleared out by the hard filter for free (zero model cost); only
              the ones still qualifying need Valuation re-run.
            </>
          )}
        </div>
      )}

      <button
        onClick={() => save.mutate(merged as unknown as Record<string, unknown>)}
        disabled={save.isPending || Object.keys(draft).length === 0}
        className="rounded bg-slate-800 px-4 py-1.5 text-sm text-white disabled:opacity-40"
      >
        {save.isPending ? "Saving…" : "Save (creates a new version)"}
      </button>
      </section>
    </div>
  );
}

function Slider({
  label,
  value,
  min,
  max,
  step,
  format,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  format: (v: number) => string;
  onChange: (v: number) => void;
}) {
  return (
    <label className="block">
      <span className="flex justify-between text-sm">
        <span>{label}</span>
        <span className="font-mono text-neutral-600">{format(value)}</span>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-1 w-full"
      />
    </label>
  );
}
