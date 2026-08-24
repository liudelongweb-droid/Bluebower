# BlueBower — Design

> **Melbourne property intelligence.** Reconciling asking price, algorithmic
> valuation, and actual sale data into one opinion you can act on.

> 目标：一个可部署、可演示、有评估体系的多 agent 系统，作为简历项目。
> 范围：**墨尔本地区住宅**。

**命名**：缎蓝园丁鸟（satin bowerbird）专门收集蓝色物品，挑剔到近乎偏执，且分布于澳洲东部含维州。行为链与系统逐项对应：大范围搜集 → 极度挑剔地筛选 → 精心排布展示 → 反复回来维护重整。`Blue` 亦叠加墨尔本 bluestone 的读法。

---

## 章节编号刻意保持不变

代码注释里有约 100 处 `§3.1.4` / `§5.1.4` / `§6.4` / `§12.5` 这样的引用。
拆分文档时**没有重新编号** —— 否则那些引用会全部失效。下表把 § 映射到文件：

| § | 内容 | 文件 |
|---|---|---|
| §1 | 系统全貌 | 本文件（下方） |
| §2 | 数据源策略 | [01-data-sources.md](01-data-sources.md) |
| §3.1 | Orchestrator、Triage 分类器、候选终态机、四层终止、**可恢复性与编排实现** | [02-orchestration.md](02-orchestration.md) |
| §3.2–3.6 | Acquisition / Research / Valuation / Quality / Cost Agent | [03-agents.md](03-agents.md) |
| §4 | Agent 间契约 | [04-contracts.md](04-contracts.md) |
| §5–5.5 | 上下文与记忆、评估触发、失效检测、通知与去重 | [05-memory-and-triggers.md](05-memory-and-triggers.md) |
| §5.6 | 向量表示与检索 | [06-retrieval.md](06-retrieval.md) |
| §6 | 可观测性（Agent Observability） | [07-observability.md](07-observability.md) |
| §7 | 评估体系 | [08-evaluation.md](08-evaluation.md) |
| §8 | Azure 基础设施 | [09-infrastructure.md](09-infrastructure.md) |
| §9 | 前端 | [10-frontend.md](10-frontend.md) |
| §10–11 | 构建顺序、仓库结构与命名 | [11-roadmap.md](11-roadmap.md) |
| §12–13 | 已做的架构判断、模型路由表 | [12-decisions.md](12-decisions.md) |
| §14 | 待确认 | [13-open-questions.md](13-open-questions.md) |

---

## 1. 系统全貌

三层 + 两个平面：

```
┌─ Frontend (React SPA, 静态托管) ────────────────────────────┐
│  房源看板 │ 评估看板 │ 运行进度 │ 偏好编辑 │ 反馈           │
└───────────────────────┬─────────────────────────────────────┘
                        │ REST + SSE（同源，经 ingress 路径路由）
┌─ Backend API (FastAPI) ─────────────────────────────────────┐
│  房源查询 │ 进度流 │ 评估指标 │ 偏好 CRUD │ 触发运行        │
└───────────────────────┬─────────────────────────────────────┘
                        │ 入队
┌─ Agent Worker ──────────────────────────────────────────────┐
│  【Operational Plane】                                       │
│    Orchestrator（外层确定性代码 + 内层 LangGraph）           │
│      ├─ Acquisition Agent   多源拉取 + 归一化 + schema 自愈  │
│      ├─ Research Agent      冲突驱动的深度可变调研           │
│      └─ Valuation Agent     多源信号对账 + 评分              │
│  【Meta Plane】(独立调度，读遥测、改系统)                    │
│      ├─ Quality Agent       golden set / 漂移诊断 / prompt 提案│
│      └─ Cost Agent          trace 分析 / 路由策略提案         │
└──────────────────────────────────────────────────────────────┘
```

**两个平面的区别是本设计的核心：** 业务平面处理房源数据，由每天 1–2 次的调度驱动；控制平面消费系统自身的遥测数据（trace、成本、评分 vs 真实反馈），并反过来作用于系统配置。

---

## 建议阅读顺序

给第一次读这份设计的人：

1. **[01-data-sources.md](01-data-sources.md)** —— 先知道能拿到什么数据，因为它约束了其余一切
2. **[02-orchestration.md](02-orchestration.md)** —— 编排是骨架；含 LangGraph 图的**从代码导出的**实际拓扑
3. **[03-agents.md](03-agents.md)** + **[04-contracts.md](04-contracts.md)** —— 三个 agent 与它们之间传什么
4. **[05-memory-and-triggers.md](05-memory-and-triggers.md)** —— 最长的一篇，也是产品逻辑最密的地方
5. **[08-evaluation.md](08-evaluation.md)** —— 没有 eval 就加 agent 等于盲飞
6. 其余按需

给面试官/雇主：**[12-decisions.md](12-decisions.md)** 是十条架构取舍，每条都附了理由；**[08-evaluation.md](08-evaluation.md)** 是可量化的部分。

---

## 与代码的对应关系

| 设计概念 | 实现位置 |
|---|---|
| §3.1.4 每候选一个 thread | `apps/worker/src/bluebower_worker/graph.py:thread_id()` |
| §3.1.4 外层五步循环 | `apps/worker/src/bluebower_worker/runner.py:run_once()` |
| §3.1.4 四个 router | `graph.py:route_entry / route_after_divergence / route_after_triage / route_after_valuation` |
| §3.1.4 checkpoint Redis 48h | `apps/worker/src/bluebower_worker/checkpointer.py` |
| §5.1.1 时间戳判失效 | `packages/memory/src/bluebower_memory/staleness.py:STALENESS_SQL` |
| §5.1.2 硬过滤重放 | `packages/curator/src/bluebower_curator/divergence.py:passes_hard_filter()` |
| §5.1.4 ReusePlan 映射 | `packages/contracts/src/bluebower_contracts/signals.py:ReusePlan.from_staleness()` |
| §6.3 OTel instrumentation | `packages/telemetry/src/bluebower_telemetry/{spans,anthropic_client}.py` |
| §6.4 双 sink | `packages/telemetry/src/bluebower_telemetry/{setup,processor}.py` |
| §6.5 span 不入领域事务 | `packages/curator/src/bluebower_curator/persist.py` |
| §13 prompt caching 前缀 | `packages/telemetry/src/bluebower_telemetry/caching.py` |
| §3.1.4 一轮属于一个人 | `runner.py:Orchestrator.for_user()` · `repo.py:Repo.for_user()` |
| §3.1.4 常驻消费与两种节奏 | `apps/worker/src/bluebower_worker/main.py:_serve()` |
| §3.6 per-user 日额度 | `runner.py:_start_of_day()` · `repo.py:user_spend_since()` |
| §5.1.4 候选 = 收藏 | `staleness.py:STALENESS_SQL` 里的 `JOIN favorite` |
| §3.3 调研工具查表 | `curator/tools.py` · `collector/vicmap.py:fetch_planning()` |
| §8.4 行级安全 | 迁移 `0015_row_level_security` · `db.py:scope_to_user()` |
| §8.4 两个数据库账号 | 迁移 `0016_app_login_role` · `scripts/provision_db_roles.py` |
| §5.5' 反馈的五个去处（拓扑 + 交互稿）| [`assets/feedback-loop.html`](assets/feedback-loop.html) —— **设计稿，尚未实现** |
| §9.4 Google OIDC + 会话 JWT | `apps/api/src/bluebower_api/auth.py` · `apps/extension/background.js` |

---

## 当前状态

校验：`ruff` 全绿 · `pyright` strict 0 error · `pytest` 340 通过 · 前端 `tsc` + `vite build` 通过。
**但「通过校验」和「真跑过」是两件事**，所以下面按后者分。

**真跑过，库里有数据为证**（2026-08-20 查）：

| | 证据 |
|---|---|
| 扩展采集 → 入库 | 17 条房源、18 条浏览、1 条有效收藏 |
| 收藏 → 评分 → 看板 | 8 条估值、13 份调研、375 条 span |
| 人工标注 → eval | 4 条标签、4 次 `eval_run`（`kind=golden`）、24 条指标 |
| 行级安全与账号分工 | API 以受限账号跑通全部读写路径；跨用户写被策略拒绝 |

**写了但从没跑过**：digest 组装与 ACS 投递（`notification_state` 0 行）；消融实验
（`eval_run` 里没有一条 `kind=ablation`——README 根目录那张空表就是这个意思）；
Service Bus（本地一直用 Postgres 队列实现）；SSE 进度流（本地 `REDIS_URL` 为空，
checkpointer 退化为进程内，进度流禁用）。

**挡在「端到端跑通」前面的**，按优先级：

1. **最近一次真实评分是 2026-08-19 11:21**，早于常驻 worker、RLS 与受限账号那三次
   改动。组件都各自验过，但「收藏 → 常驻 worker 自动评分 → 看板出分」这条完整链路
   在新代码上还没端到端跑过一次。
2. **从未部署**。`infra/` 的 manifests 一次都没 apply 过，首次部署要跑积压的迁移。

看板的登录已经补上（§9.4）：token 存 localStorage、每个请求带 `Authorization`、
`/auth/callback` 收 fragment。**浏览器里的点击流程尚未实测**——这台机器上没有无头
浏览器，验到的是它依赖的每一条服务端路径（白名单内 302 / 白名单外 400、带 token 的
`/api/auth/me` 与 `/api/listings` 200、无 token 401、SSE 带 token 收到帧、深链
`/auth/callback` 返回 SPA）。

**未实现**：Domain API client（等 ABN + portal 字段确认，见 §14.1）。

调研工具的三个桩已接上真数据源（§2.1）：学区走已有的 `ZoneIndex`（数据本来就在，
断的只是工具这一路），规划与道路等级走 Vicmap 的 `plan_zone` / `plan_overlay` /
`tr_road`，最近火车站走 `vmlite_tr_rail_station`。**电车与公交仍然没有**——它们在
PTV 的 GTFS 里，工具的返回值里写明了这个边界。
