/**
 * 应用外壳。**唯一** import react-router-dom 的组件文件（§9.3 约束 1 的例外：
 * 路由容器本身）—— 迁移到 Next.js 时这个文件被 app/layout.tsx 取代。
 */

import { Route, Routes } from "react-router-dom";
import { EvalsPage } from "./features/evals/EvalsPage";
import { ListingsPage } from "./features/listings/ListingsPage";
import { PreferencesPage } from "./features/preferences/PreferencesPage";
import { RunsPage } from "./features/runs/RunsPage";
import { AppLink, useCurrentPath, type AppRoute } from "./lib/navigation";

const NAV: ReadonlyArray<{ to: AppRoute; label: string }> = [
  { to: "/", label: "Listings" },
  { to: "/evals", label: "Evals" },
  { to: "/runs", label: "Runs" },
  { to: "/preferences", label: "Preferences" },
];

export function App() {
  const path = useCurrentPath();

  return (
    <div className="min-h-screen bg-neutral-50 text-neutral-900">
      <header className="border-b border-neutral-200 bg-white">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-4 px-4 py-3">
          <span className="font-semibold tracking-tight">
            Blue<span className="text-sky-700">Bower</span>
          </span>
          <nav className="flex gap-1 text-sm">
            {NAV.map((item) => (
              <AppLink
                key={item.to}
                to={item.to}
                className={`rounded px-2 py-1 ${
                  path === item.to
                    ? "bg-slate-800 text-white"
                    : "text-neutral-600 hover:bg-neutral-100"
                }`}
              >
                {item.label}
              </AppLink>
            ))}
          </nav>
          <span className="ml-auto text-xs text-neutral-400">
            Melbourne property intelligence
          </span>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-4 py-6">
        <Routes>
          <Route path="/" element={<ListingsPage />} />
          <Route path="/evals" element={<EvalsPage />} />
          <Route path="/runs" element={<RunsPage />} />
          <Route path="/preferences" element={<PreferencesPage />} />
        </Routes>
      </main>
    </div>
  );
}
