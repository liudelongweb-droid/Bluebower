## 12. 已做的架构判断

1. **自建编排，不用 Managed Agents**。Anthropic 的 Managed Agents 原生支持 cron 调度、coordinator + subagent roster、session 级美元硬预算、rubric 评分循环、跨 session memory store。但简历项目选自建，因为编排逻辑、eval 体系、trace 系统才是工程能力的证明。**应当能说出这个取舍理由。**
2. **只用官方 API 和政府开放数据**，不抓 REA 系站点（见 2.2）。
3. **两个 meta agent 强制 human-in-the-loop**，只能提 PR。
4. **pgvector 而非独立向量库**——数据量级不值得引入新组件。
5. **三层分工：LangGraph 编排 / LangChain 检索 / 裸 SDK 调模型。** 这是三个独立判断，不是一个笼统立场：
   - **模型调用一律裸 Anthropic SDK**，不经 `ChatAnthropic` 之类的封装。因为 `output_config.effort`、adaptive thinking、prompt caching 断点、`cache_read_input_tokens` 的精确读数正是 Cost Agent 的核心输入，经过封装层会有版本滞后，而这些参数恰恰是本设计最具体的部分。
   - **编排用 LangGraph**，因为 worker 跑在可突发实例上随时被驱逐；per-candidate thread + 短 TTL checkpoint 把崩溃损失上界压到一个候选（见 §3.1.4）。确定性的调度、预算熔断、终态管理仍留在外层普通代码里。
   - **检索层用 LangChain**（`langchain-postgres` 的 PGVector + embeddings 封装，见 §5.6），这是常规用法且完全隔离于 agent 热路径。
6. **trace 双 sink：Postgres 主存储 + Langfuse 看界面**（§6.4）。主存储不可让——因为 trace 同时承担 usage metering 且预算熔断在控制路径上读它，而 eval 的多项查询要 join 领域表。但 trace explorer 的 UI 没有自建价值：「证明它是 agent」最强的证据是消融实验的数字，不是可视化。**省下的前端工时投入 §7 的消融实验。**
7. **checkpoint 放 Redis 带 48h TTL，不放 Postgres**（§3.1.4）。它的价值窗口只有分钟级、`persist` 提交后即为垃圾，想要的语义恰好是 TTL 自动过期——于是不必写清理策略、不必多一套迁移、领域库不堆积序列化执行状态。跨轮持久化由领域表承担。
8. **收藏定义候选集，浏览不算**（§5.1.4）。浏览器扩展把「谁决定什么进库」反了过来——进库的是用户浏览过的一切，而扫一眼不等于愿意为它花一次 triage + research + valuation。实测一天正常使用攒下 13 条候选、只有 1 条真收藏。代价是收藏之前不会有任何分数，**这是有意的**：花钱的动作要由一次明确的意图触发。
9. **按人存分数，共享调研**（迁移 0014）。`user_preference` / `criterion_set` / `listing_valuation` / `candidate_state` 这些「按谁的尺子量出来的」跟人走；`listing` / `listing_snapshot` / `market_baseline` / `research_report` 这些「关于房子和市场的事实」共享。共享 `research_report` 是成本上的关键——它占单套成本的 43%，两个人收藏同一套只调研一次，等于把第二个用户的账单砍掉近一半。`valuation_rubric` 同样共享：它是"我们怎么估值"这件事本身，由运维调、按版本做 eval 归因，不是某个用户的设定。
10. **隔离靠数据库，不只靠代码**（迁移 0015/0016，§8.4）。应用层的 `Repo.for_user()` 失效方式是安静的：有人加一条查询忘了带 `WHERE user_id`，不报错，只是返回别人的行。RLS 把这个失效方式换掉——漏写的那条查询返回 0 行。**少数据是看得见的 bug，串数据是看不见的事故。** 代价是多一个数据库角色、两处必须跨用户的读要各开一扇写明白的门（登录用 SECURITY DEFINER 函数，运维看板用命名刺眼的视图）。

---

## 13. 模型路由表

| Agent | 模型 | 价格（每百万 token 入/出）| effort |
|---|---|---|---|
| Acquisition（归一化）| `claude-haiku-4-5` | $1 / $5 | — |
| Acquisition（schema 修复）| `claude-sonnet-5` | $3 / $15 | medium |
| **Triage 分类器**（非 agent）| `claude-haiku-4-5` | $1 / $5 | — |
| Research | `claude-sonnet-5` | $3 / $15 | medium |
| Valuation | `claude-opus-5` | $5 / $25 | high |
| Orchestrator | `claude-opus-5` | $5 / $25 | high |
| Quality / Cost | `claude-sonnet-5` | $3 / $15 | medium |

> Sonnet 5 在 2026-08-31 前有 $2/$10 促销价。

> **Embedding 不走 Claude**（Anthropic 无 embeddings API）——用 Azure OpenAI `text-embedding-3-small`，见 §5.6。

**Prompt caching**：把「用户偏好画像 + 评分 rubric + 该 suburb 的市场基线」放在稳定前缀并标记 `cache_control`，单套房源数据放其后。**一批 20 套是 20 次独立 API 调用共享同一个缓存前缀**（不是塞进一个 context），缓存读取仅 0.1 倍价格。这是 Valuation Agent 最大的降本杠杆，也是 Cost Agent 要监控的指标（`cache_read_input_tokens` 为 0 说明前缀被污染了，最常见污染源是把 `datetime.now()` 或 run_id 拼进了 system prompt）。

两个实现约束：

- **用 `cache_control: {"type": "ephemeral", "ttl": "1h"}`**，不用默认的 5 分钟。单个候选若触发 Research 可能耗时数分钟，20 个候选跑下来默认 TTL 会过期。1h TTL 写入成本 2 倍、读取仍是 0.1 倍，20 次读取下来明显划算。
- **顺序执行优于并行首调**：并行的首次调用会同时 miss（缓存要等第一个响应开始流式返回才可读）。per-candidate 顺序循环天然符合。
- Opus 5 的最小可缓存前缀是 512 token（Opus 4.8 为 1024），本设计的前缀远超此值。

**评分必须是绝对的，不是批内相对的。** rubric 要带具体锚点（*90 分 = 满足全部硬性条件且通勤 <30min 且无 negative constraint；60 分 = 满足硬性条件但有一项明显折扣*）。原因有两条硬约束：§5.1 的去重规则依赖「分数较上次通知提高 +10」跨轮可比；§5.1 的 TTL 与存量重评让来自十几个不同批次的分数并存于同一张表并被一起排序。**批内相对分数在这两个场景下是没有意义的数。**

---
