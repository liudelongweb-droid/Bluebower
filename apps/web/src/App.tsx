/**
 * 应用外壳。**唯一** import react-router-dom 的组件文件（§9.3 约束 1 的例外：
 * 路由容器本身）—— 迁移到 Next.js 时这个文件被 app/layout.tsx 取代。
 */

import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { Route, Routes } from "react-router-dom";
import { AuthCallback } from "./features/auth/AuthCallback";
import { SignIn } from "./features/auth/SignIn";
import { EvalsPage } from "./features/evals/EvalsPage";
import { ListingsPage } from "./features/listings/ListingsPage";
import { PreferencesPage } from "./features/preferences/PreferencesPage";
import { RunsPage } from "./features/runs/RunsPage";
import { api } from "./lib/api";
import { AppLink, useCurrentPath, type AppRoute } from "./lib/navigation";
import { clearSession, loadSession, signOutReason, subscribeSession } from "./lib/session";

const NAV: ReadonlyArray<{ to: AppRoute; label: string }> = [
  { to: "/", label: "Listings" },
  { to: "/evals", label: "Evals" },
  { to: "/runs", label: "Runs" },
  { to: "/preferences", label: "Preferences" },
];

/** 会话在 localStorage 里，登录/登出/另一个标签页都会改它 —— 外部 store 正是这个形状。 */
function useSession() {
  return useSyncExternalStore(subscribeSession, loadSession);
}

function AccountMenu() {
  // token 有效才问「我是谁」。这一条同时是探针：401 会让 authFetch 清掉会话，
  // 于是外壳自动回到登录页，不需要在这里写任何跳转。
  const { data } = useQuery({ queryKey: ["me"], queryFn: api.me, retry: false });
  return (
    <div className="ml-auto flex items-center gap-3 text-[12px] text-ink-soft">
      <span className="hidden sm:block">{data?.email ?? "…"}</span>
      <button
        type="button"
        onClick={() => clearSession()}
        className="rounded-full px-3 py-1.5 transition-all duration-300 ease-fluid
                   hover:bg-black/5 hover:text-ink"
      >
        Sign out
      </button>
    </div>
  );
}

export function App() {
  const path = useCurrentPath();
  const session = useSession();

  // ⚠️ **回跳页必须在门外。** 它正是那个把人从「没登录」变成「登录了」的地方，
  // 关在门里就是一个永远进不去的循环。
  if (path === "/auth/callback") return <AuthCallback />;

  if (session === null) {
    return (
      <div className="min-h-screen">
        <SignIn reason={signOutReason() ?? undefined} />
      </div>
    );
  }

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

          <AccountMenu />
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10">
        <Routes>
          <Route path="/" element={<ListingsPage />} />
          <Route path="/evals" element={<EvalsPage />} />
          <Route path="/runs" element={<RunsPage />} />
          <Route path="/preferences" element={<PreferencesPage />} />
          <Route path="/auth/callback" element={<AuthCallback />} />
        </Routes>
      </main>
    </div>
  );
}
