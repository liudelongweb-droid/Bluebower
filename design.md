# BlueBower — Design（已拆分）

设计文档已按主题拆到 **[`document/design/`](document/design/)**。

从 **[document/design/README.md](document/design/README.md)** 开始 —— 那里有系统全貌、建议阅读顺序、以及设计概念到代码位置的对应表。

---

## § 编号 → 文件

代码注释里的 `design.md §3.1.4` 这类引用**仍然有效** —— 拆分时刻意没有重新编号
（否则约 100 处引用会同时失效）。按下表找到对应文件即可：

| § | 内容 | 文件 |
|---|---|---|
| §1 | 系统全貌 | [README.md](document/design/README.md) |
| §2 | 数据源策略 | [01-data-sources.md](document/design/01-data-sources.md) |
| §3.1 | Orchestrator、Triage、终态机、四层终止、可恢复性与编排实现 | [02-orchestration.md](document/design/02-orchestration.md) |
| §3.2–3.6 | Acquisition / Research / Valuation / Quality / Cost Agent | [03-agents.md](document/design/03-agents.md) |
| §4 | Agent 间契约 | [04-contracts.md](document/design/04-contracts.md) |
| §5–5.5 | 上下文与记忆、评估触发、失效检测、通知与去重 | [05-memory-and-triggers.md](document/design/05-memory-and-triggers.md) |
| §5.6 | 向量表示与检索 | [06-retrieval.md](document/design/06-retrieval.md) |
| §6 | 可观测性（Agent Observability） | [07-observability.md](document/design/07-observability.md) |
| §7 | 评估体系 | [08-evaluation.md](document/design/08-evaluation.md) |
| §8 | Azure 基础设施 | [09-infrastructure.md](document/design/09-infrastructure.md) |
| §9 | 前端 | [10-frontend.md](document/design/10-frontend.md) |
| §10–11 | 构建顺序、仓库结构与命名 | [11-roadmap.md](document/design/11-roadmap.md) |
| §12–13 | 已做的架构判断、模型路由表 | [12-decisions.md](document/design/12-decisions.md) |
| §14 | 待确认 | [13-open-questions.md](document/design/13-open-questions.md) |

LangGraph 图的实际拓扑（由 `graph.get_graph().draw_mermaid()` 从编译后的图导出，
不是手画的）在 **[02-orchestration.md](document/design/02-orchestration.md)** 的
「图的实际拓扑」一节。
