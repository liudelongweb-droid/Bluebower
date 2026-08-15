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
    <div className="min-h-screen">
      {/* sticky + 毛玻璃：内容从下面滑过去时透出来，比实心条更有层次。
          z-50 保证展开的卡片不会盖住它。 */}
      <header className="glass sticky top-0 z-50 border-b border-hairline/60">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-6 px-6 py-3.5">
          <span className="text-[17px] font-semibold tracking-[-0.01em]">
            Blue<span className="text-accent">Bower</span>
          </span>

          <nav className="flex gap-1 text-[13px]">
            {NAV.map((item) => {
              const active = path === item.to;
              return (
                <AppLink
                  key={item.to}
                  to={item.to}
                  className={`rounded-full px-3.5 py-1.5 transition-all duration-300 ease-fluid ${
                    active
                      ? "bg-ink text-white"
                      : "text-ink-soft hover:bg-black/5 hover:text-ink"
                  }`}
                >
                  {item.label}
                </AppLink>
              );
            })}
          </nav>

          <span className="ml-auto hidden text-[12px] text-ink-soft sm:block">
            Melbourne property intelligence
          </span>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10">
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
