/**
 * §9.3 约束 3：**环境变量集中在此，其他模块只从它 import。**
 *
 * 迁移到 Next.js 时只需改这一个文件（`import.meta.env.VITE_*` → `process.env.NEXT_PUBLIC_*`），
 * 而不是在 40 个模块里搜替换。
 */

export const config = {
  /**
   * 空字符串 = 同源相对路径。§9.2 用 ingress 路径路由做同源：
   *   /       → frontend-service（nginx）
   *   /api/*  → backend-service（FastAPI）
   * 于是不需要 CORS，SSE 也不需要额外处理。
   */
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL ?? "",

  /** 完整轨迹树在 Langfuse（§6.4 双 sink）—— 本应用只做一行进度流 + 评估看板。 */
  langfuseUrl: import.meta.env.VITE_LANGFUSE_URL ?? "https://cloud.langfuse.com",

  progressPath: "/api/runs/progress",
} as const;
