## 6. 可观测性（Agent Observability）

### 6.1 trace 在本系统里扮演三个角色

不是「日志的好看版本」。列出所有消费者就清楚了：

| 角色 | 术语 | 消费者 |
|---|---|---|
| **可观测性** | Observability / Debugging | 日常调试、演示 |
| **评估基底** | **Trajectory evaluation**（对应 outcome evaluation）；跑在生产 trace 上时为 online evaluation | §7「调了哪些工具、是否在该触发调研时触发」、§3.5 Quality Agent 的根因诊断 |
| **计量** ⚠️ | **Usage metering / Cost attribution** | §3.1.4 外层循环的预算熔断（`spent = repo.run_cost(run_id)`）、§3.6 Cost Agent、§13 缓存命中率监控 |

**第三个角色是关键**：当 trace 数据进入控制路径（决定是否熔断）时，它已经不是 observability 而是 metering——对写入可靠性与及时性的要求高一个档次，且**不能是远端读取**。

同时 §7 与 §9 的多项查询需要把 span 与领域表 join：「`SCORED_DEGRADED` 候选的平均成本」（join `candidate_state`）、「precision@10 与每轮成本的相关性」（join `eval_metric`）、「触发调研的候选其 `divergence_score` 分布」（join `listing_valuation`）。

> **结论：span 的主存储必须是与领域表同库的 Postgres。** 这条不可让——不是因为「要自己做 UI」，而是因为四个消费者需要 SQL join，其中一个在控制路径上。

### 6.2 span 树

per-candidate thread（§3.1.4）决定了树的形状：采集是每轮一次，评分是每候选一棵子树。

```
run_id  (trace)
 ├─ span: acquisition                       每轮一次
 │   ├─ span: tool.domain_api_search
 │   ├─ span: tool.parse_vic_sales_csv
 │   └─ span: schema_repair_loop            ← 自愈发生在这里
 ├─ span: candidate(listing_42)             ← 一个 LangGraph thread = 一棵子树
 │   ├─ span: divergence                    确定性代码，无模型调用
 │   ├─ span: triage                        Haiku 分类调用，决定是否调研
 │   ├─ span: research                      仅当 triage 判定需要
 │   │   ├─ span: llm.messages              模型调用本身
 │   │   └─ span: tool.get_planning_data
 │   ├─ span: valuation
 │   └─ span: persist
 ├─ span: candidate(listing_43)             ← 另一棵，互不影响
 └─ span: notify                            每轮一次
```

每个 span 记录：`agent_name, model, effort, input_tokens, output_tokens, cache_read_tokens, cost_usd, unit_price_snapshot, latency_ms, status, error`。字段命名照 **OpenTelemetry GenAI semantic conventions**（`gen_ai.request.model`、`gen_ai.usage.input_tokens` 等）——标准词汇表，零成本。

### 6.3 instrumentation：OpenTelemetry SDK

用 `opentelemetry-api` + `opentelemetry-sdk`，**只用 tracing 那一部分**。不用 Collector、不用 metrics/logs 柱子、不引入任何新的运行组件。

| 要捕获的 | 机制 |
|---|---|
| 节点边界（`divergence` / `triage` / `research` / `valuation` / `persist`） | 一个装饰器包住五个节点函数 |
| 模型调用细节 | **自己的 wrapper 包 `client.messages.*`**，手动提取 `usage` 字段 |
| 工具调用 | wrapper 内部开子 span |
| **父子关联** | **OTel 的 context API** |

两个设计理由：

1. **不用 langchain 的 callback handler。** §12.5 决定模型调用走裸 SDK，callback 协议看不见这些调用；而节点边界已由装饰器覆盖，callback 只多给条件边决策与 state diff——§6.2 的 span 树不需要（`needs_research` 已记在 triage span 的输出里）。少一套机制。
2. **不用第三方 instrumentor**（OpenInference / OpenLLMetry）。它们提取哪些字段由其自身决定，而 `cache_read_input_tokens`、`effort`、adaptive thinking 配置是最新字段且是 Cost Agent 的核心输入。这与 §12.5 拒绝 `ChatAnthropic` 是同一个理由。自己写约 40 行 wrapper，字段有保证。

**选 OTel 而非手写 span 类的首要理由是上下文传播**：异步链路里正确维护 parent-child 关系（`asyncio.create_task` 拿到的是 context 拷贝；Claude 一次响应可返回多个 `tool_use` 块并发执行，需各自认领同一个父 span）。手写 contextvars 约 60–80 行且容易出静默 bug——错了的表现是轨迹树结构错乱，可能几周都不会被发现。

### 6.4 双 sink：Postgres 主存储 + Langfuse 看界面

```
                ┌─→ 自定义 SpanProcessor ─┬─→ Postgres     主存储：metering / eval / SQL join
OTel SDK ─span──┤                        └─→ Redis pub/sub 运行进度流（见 §9）
                └─→ OTLP exporter ────────→ Langfuse Cloud  现成 UI：调试与演示
```

同一份 span 数据两个出口，注册两个 SpanProcessor 即可，不需要 ETL。

**分工明确**：预算熔断、eval 聚合、Cost Agent 一律读 Postgres（控制路径留在本地）；日常调试与演示看 Langfuse 的 trace explorer——因此**不自建轨迹树可视化**，把这几天投到 §7 的消融实验（见 §9 与 §12.6）。

明确排除的：

| | 理由 |
|---|---|
| **Langfuse 作为主存储** | metering 在控制路径上，读远端 API 是延迟 + 故障面；且 eval 的多项查询要 join 领域表 |
| **Langfuse 自托管** | v3 需 Clickhouse + Redis + Blob + web + worker，4–5 个容器，与 §8.3 的成本压力不匹配 |
| **LangSmith** | 数据离开 Azure 且为商业 SaaS；Langfuse Cloud 免费层已覆盖同样的需求 |
| **OTel Collector** | 无中间层需求，SpanProcessor 直接落库 |

### 6.5 事务边界：span 不入领域事务

`persist_node` 提交领域表终态时**不把 span 写入同一个事务**：

- span 边产生边提交（每个节点结束即写 Postgres + publish），保证 §9 的进度流实时性与 §3.1.4 预算熔断能读到最新累计花费
- 领域表终态在 `persist_node` 单独事务提交

代价是崩溃时可能出现「有 span 无终态」的孤儿轨迹——**但这恰好是想要的**：那条中断的轨迹就是抢占发生的证据，而 §3.1.2 的终态机本来就把该候选归为未处理、下轮重试。反过来（同事务）会把 span 攒到最后一起提交，与实时性和 metering 直接冲突。

> **trace 与 checkpoint 职责不重叠。** trace 是「发生过什么」的长期记录（永久留存，供 eval / 成本分析 / 轨迹查看器按任意维度查询）；checkpoint 是「可恢复的执行状态」（分钟级、Redis、48h TTL、只能凭 `thread_id` 命中）。**「历史轨迹」的职责完全由 trace 承担**——不要试图用 checkpoint 做归档。
>
> 单价要随 span 一起存快照，不能只存 `cost_usd`。Sonnet 5 的促销价在 2026-08-31 结束，否则 Cost Agent 的历史成本曲线会出现一个与系统行为无关的台阶。

---
