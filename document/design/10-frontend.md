## 9. 前端

| 页面 | 内容 | 为什么重要 |
|---|---|---|
| **房源看板** | 评分排序、理由、red flags、**三源价格对比图**、链接 | 产品价值 |
| **评估看板** | **消融对比**、precision@10 双轴时间序列、各 agent 指标、成本 vs 质量散点、两个自动标签源的校准曲线 | **最关键**——见下 |
| **运行进度** | 当前轮的一行状态流（`12/47 · research(listing_42)`）+ 深链到 Langfuse trace | 演示实时性，成本极低 |
| **偏好编辑** | 权重滑块、硬性条件、目标 suburb、negative constraints | 可配置性 |
| **反馈** | 喜欢/跳过 + 自然语言理由，回写记忆系统 | 闭环 |

> **不自建轨迹树可视化。** trace explorer 由 Langfuse 承担（§6.4 双 sink，同一份 span 数据）。理由是「证明它是 agent」的三样证据里，可视化是最弱的一样：
>
> | 证据 | 说服力 | 依赖自建查看器 |
> |---|---|---|
> | §7 消融实验（Research 固定深度 vs 冲突驱动深度） | 最强——**它是一个数字** | ❌ |
> | §7 trajectory eval（Research 触发决策的 precision/recall） | 强，可量化 | ❌ |
> | 轨迹树可视化（同批候选有的调 6 次工具、有的 0 次） | 直观但定性 | ✅ |
>
> 省下的 2–4 天投入消融实验。**评估看板则必须自建**——它展示的是 SQL 聚合与指标设计，且是两个自动标签源（邮件行为、政府数据回填的成交价）的门面，与 Langfuse 完全不重叠。
>
> 「是不是 agent」由架构决定（模型自主终止、可变深度、agent 间回调），与用什么工具看 trace 无关。

### 9.1 技术栈：纯 React SPA（不用 Next.js）

```
Vite + React + TypeScript
React Router          路由
TanStack Query        服务端状态
Tailwind              样式
Recharts              图表
EventSource           SSE 运行进度流（原生 API，非完整轨迹树）
openapi-typescript    从 FastAPI OpenAPI schema 生成类型
```

**为什么不用 Next.js**（面试会被问到，理由要能说出口）：

- **无 SEO 需求**——私人 dashboard，没有需要索引的内容，SSR 最大的理由不成立
- **后端已存在**——Next.js 的 server components / API routes 本质是 BFF，而 BFF 就是 FastAPI。用了等于在浏览器和 FastAPI 之间插一层只做转发的 Node 服务
- **部署更轻**——Vite 产出静态文件，nginx 镜像 ~20MB；Next.js SSR 需要常驻 Node pod。在成本敏感的 AKS 上差别实在
- **应用形态匹配**——全是高交互有状态界面（轨迹树、图表、滑块），没有一个内容优先的页面

### 9.2 部署与同源

静态 SPA + 独立后端会遇到 CORS。**不配 CORS，用 ingress 路径路由做同源**：

```
ingress:
  /        → frontend-service  (nginx，静态文件)
  /api/*   → backend-service   (FastAPI)
```

同源后 CORS 问题不存在，SSE 也无需额外处理。

### 9.3 保留迁移到 Next.js 的可能性

组件、Tailwind、TanStack Query、Recharts、类型、API 层全部框架无关，迁移时原样搬。真正要改的只有：路由、入口、环境变量名、`"use client"` 指令、部署方式。其中只有路由有认知成本。

**为把迁移成本压到一天以内，实现时遵守四条约束：**

1. **组件内禁止直接 import `react-router-dom`。** 统一走 `src/lib/navigation.ts` 导出的 `useAppNavigate()` / `<AppLink>`。换框架时改 2 个文件而非 40 个。
2. **按 feature 分目录，与未来路由结构对齐**：`src/features/listings/`、`src/features/traces/`、`src/features/evals/`。Next.js 的 `app/listings/page.tsx` 只需 import 并渲染，页面组件本身不动。
3. **环境变量集中在 `src/config.ts`**，其他模块只从它 import。
4. **API 层框架无关**：纯 fetch 函数 + TanStack Query hooks，不引入任何路由/框架 API。

**但预期不会迁移。** 触发迁移的现实理由只有两个，且都有更好的解法：
- *JD 关键词匹配* → 中间路线是用 Next.js + `output: 'export'`，仍产出静态文件交 nginx，无需 Node pod（代价：基本只把 Next.js 当构建工具）
- *将来要加需要 SEO 的公开落地页* → **不要迁 dashboard**，单独起一个静态站放落地页即可

### 9.4 认证

原设计写的是「单用户场景下用 ingress 的 oauth2-proxy + Entra ID 挡在前面，应用只读它注入的头」。**浏览器扩展推翻了这个前提**：扩展直接从 `chrome-extension://` 发请求，前面没有 ingress 可以挡，它得自己拿一个能带在请求上的凭证，而且必须和看板是同一套身份——否则「扩展采集的收藏」与「看板显示的分数」会挂在两个不同的人名下。

于是认证落回本服务：**Google OIDC + 自签会话 JWT**。选 Google 而不是 Entra 有个具体原因——这个组织背后是个人 Microsoft 账号，Entra 身份根本不会被物化（`AadUserStateException`），扩展的 app registration 也拒绝个人账号。

```
扩展 → chrome.identity.launchWebAuthFlow → /api/auth/google/start
                                          → Google 同意页 → /api/auth/google/callback
     ← 会话 JWT（30 天）——之后每个请求带 Authorization: Bearer
```

用户 id 是我们自己的 uuid4，不是 `google_sub`——接第二个身份提供方时，主键不该带着「这是个 Google 用户」的语义（迁移 `0011_app_user`）。

看板走同一组端点，只多一条白名单（`http://localhost:5173/auth/callback`，生产是 `https://<域名>/auth/callback`）。前端只做三件事：把 fragment 里的 token 收下、放进 localStorage、之后每个请求带上。会话放 localStorage 而不是 cookie——**cookie 对扩展没用**（它从 `chrome-extension://` 发请求），选 cookie 就得让服务端同时支持两种凭证形式，而两条认证路径意味着两处会漏。

⚠️ **进度流不能用 `EventSource`。** 那个 API 设不了请求头，而 `/runs/progress` 要 `Authorization`。把 token 塞进 query 是另一条路，但那会把一个 30 天的会话写进 nginx 访问日志与浏览器历史。所以前端用 `fetch` + `ReadableStream` 自己解一层 SSE（帧以空行分隔）——顺带修掉了 EventSource 那个「流结束一律当断线」的无限重连。代价是不再自动重连：进度流是尽力而为的展示，断了就断了，页面上的数字仍由 TanStack Query 拉。

`ApiSettings.auth_required` 目前仍然没有任何端点读它——按人的路由本来就要 token，它留给「把 `/evals/*` 这类现在匿名可读的也关起来」那一步。

---
