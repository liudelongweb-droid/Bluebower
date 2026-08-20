/**
 * §9.3 约束 1：**组件内禁止直接 import `react-router-dom`。**
 * 统一走这里导出的 `useAppNavigate()` / `AppLink`。
 *
 * 换框架时改这 1 个文件而非 40 个。这是整份迁移约束里唯一有认知成本的部分 ——
 * 路由。其余（组件、Tailwind、TanStack Query、Recharts、类型、API 层）全部框架无关。
 *
 * 刻意用 `createElement` 而非 JSX，使本文件保持 `.ts` —— 它是纯适配层，不是组件。
 */

import { createElement, type AnchorHTMLAttributes, type ReactElement } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

export type AppRoute = "/" | "/evals" | "/runs" | "/preferences" | "/auth/callback";

export function useAppNavigate(): (to: AppRoute) => void {
  const navigate = useNavigate();
  return (to: AppRoute) => navigate(to);
}

export function useCurrentPath(): string {
  return useLocation().pathname;
}

type AppLinkProps = AnchorHTMLAttributes<HTMLAnchorElement> & { to: AppRoute };

export function AppLink({ to, ...rest }: AppLinkProps): ReactElement {
  return createElement(Link, { to, ...rest });
}
