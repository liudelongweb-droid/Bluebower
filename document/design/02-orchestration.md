## 3. Agent 定义

### Operational Plane

#### 3.1 Orchestrator —— **确定性，不是 agent**

按「执行用代码、优化用 agent」原则，Orchestrator 的决策全部是确定性的，**不调用模型**：

- 处理哪些房源 → diff 引擎输出（`NEW` / `PRICE_DROP`）
- 是否触发 Research → 由 **Triage 分类器**判定（见 3.1.1），Orchestrator 只执行其结果
- 重试与降级 → 固定策略
- **职责**：驱动工作队列、按终态机推进每个候选、聚合结果、逐条持久化

##### 3.1.1 Triage 分类器 —— 用模型，但不是 agent

**这是一次结构化分类调用，不是 agent**：无工具、无循环、无模型自主控制流。加一次 LLM 调用 ≠ 加一个 agent。

**为什么不能用纯数值阈值**：`divergence_score` 由四个数字算出，看不见房源描述文本，因此有两类错误——

- *误报*：6 房 4 卫大宅落在中位数为两房公寓的区，divergence 必然爆表，但原因从数据里一眼可见，不值得花钱调研
- *漏检（更贵）*：价格与中位价、AVM 完美吻合，但描述写着 `deceased estate, sold as is` / `mortgagee in possession` / `renovator's delight` / `development potential STCA`——数值毫无异常，实际全是信号

触发调研的本质是「这里有没有我不理解的东西」，这是模型的活，公式做不到。

**模式：代码算特征，模型做判断。**

```
输入：DivergenceSignal（代码算好的数值）+ 房源描述原文 + 偏好摘要
模型：claude-haiku-4-5
输出：TriageDecision（强制 schema，见 §4）
```

> **顺带产出向量检索的输入。** 这次调用本来就在读描述原文，因此额外输出 `feature_tags` 与 `neutral_summary`（边际成本≈0），供 §5.6 的 embedding、前端标签展示、red flag 捕捉三处复用。

数值部分**必须留在代码里**：模型算百分比不可靠（把 22.4% 算好再递给它）、该数字在看板与 eval 中本来就要用、且保证决策可审计（数字与理由并列可查）。

**成本（论据支持加这一层，而非反对）**：

| 项 | 单价 | 说明 |
|---|---|---|
| Triage 一套 | ~$0.002 | 输入 ~800 tok，输出 ~150 tok（Haiku）|
| 一轮 50 套 | ~$0.10 | 叠加 prompt caching 后更低 |
| Research 一次 | ~$0.15 | **少触发一次不必要调研 ≈ 够付 75 次分诊** |

该层为净收益。

**可评估**：标注一批房源「该/不该触发调研」作为 golden set，直接测 trigger 决策的 precision/recall。消融对比「纯数值阈值 vs LLM 分诊」是简历上最有价值的数字之一。

> **后续增强（阶段 7 后再评估）**：唯一值得 agentic 化的是**预算约束下的分诊**——「47 个候选、预算够 30 个深度评估，哪些值得、跳过哪些、何时交付部分结果」。届时终止条件才真正归模型所有。初版不做。

##### 3.1.2 候选终态机（穷尽且互斥）

全局「完成」是假命题，真正要定义的是每个候选的终态：

| 终态 | 含义 | 下轮行为 |
|---|---|---|
| `SCORED` | 已评分，有完整 `ValuationResult` | 不再处理 |
| `SKIPPED_HARD_FILTER` | A 阶段硬过滤淘汰，从未进 LLM | 不再处理 |
| `SCORED_DEGRADED` | Research 超时/失败，用部分数据评分 + 低置信度标记 | 不再处理 |
| `FAILED` | 无法评分（不可恢复错误）| 重试一次 |
| `DEFERRED_BUDGET` | 预算耗尽，本轮未处理 | **同 lane 内优先处理**（见 §3.1.4）|

**Orchestrator 终止条件 = 所有候选均处于上述五态之一。** 这是可断言的，可直接写进 golden set。

`DEFERRED_BUDGET` 是关键设计：**预算耗尽不丢工作，而是顺延**。每天 1–2 轮的节奏下，本轮未完成的下轮接上。

> ⚠️ **终态是相对于某个偏好版本终止的，不是绝对终止。** 因此终态记录必须带 `preference_version`，判断「是否已终态」时要比对当前版本。
>
> `SKIPPED_HARD_FILTER` 最明显：偏好一放宽，这批房源必须被重新考虑——否则 §5.1 第 3 条那个「本应浮现的房源永远不可见」的问题会换个形式回来（原来因为不是 `NEW` 而不可见，现在因为被标了终态而不可见）。`SCORED` 同理：偏好变更使其失效后要重新进入候选池。

**判定「已终态可跳过」的完整条件** = 处于上述五态之一 **且** 该记录的 `preference_version` 等于当前版本 **且** §5.1.4 的失效查询未命中它。

##### 3.1.3 四层终止（性质不同，不可混为一谈）

| 层 | 条件 | 谁决定 | 后果 |
|---|---|---|---|
| 1 模型自主终止 | `stop_reason == "end_turn"` | **模型**（仅子 agent 内）| 正常完成 |
| 2 工作集耗尽 | 所有候选进入终态 | 代码 | 正常完成 |
| 3 资源护栏 | 预算上限 / 迭代上限 / 墙钟超时 | 代码 | 降级返回，未处理标 `DEFERRED_BUDGET` |
| 4 熔断 | 连续失败 N 次 / 不可恢复错误 | 代码 | 中止并告警 |

##### 3.1.4 可恢复性与编排实现（K8s 硬约束）

worker 由 KEDA 伸缩、跑在可突发实例上，**pod 随时可能被驱逐**。这条约束决定了编排的实现形态。

**一轮 run 属于一个人。** 偏好、准则、分数、配额全按他算。实现上不是给八个方法各加一个
`user_id` 参数——那种写法漏掉一处不报错，只是把别人的数据返回给你；而是 `Repo.for_user()`
与 `Orchestrator.for_user()` 各返回一个绑定了用户的实例，于是外层每一处 `self._repo` 都
自动带上正确的归属。worker 每轮先问「谁有待办」，再逐个人跑。

**worker 常驻消费，不是跑一轮就退出**（`--once` 才是后者，留给 eval 与临时重跑）。差别不是
风格：收藏只是往队列写一行，没有一个一直在听的消费者，那一行要等到下一次 CronJob 才被看见
——而 §5.2 承诺的是约 70 秒。两条 lane 因此有两种节奏：

```
增量  队列，每 2 秒问一次「有谁有工作」   ← 「收藏后多久开始跑」的那段延迟
存量  失效查询，每 15 分钟一次            ← 偏好/准则/基线变了才需要，没人在等它
```

把存量扫描也塞进 2 秒轮询，等于每 2 秒为每个有收藏的用户重放一次硬过滤——零模型成本，
但纯粹是数据库空转。停止发生在两轮**之间**，不打断进行中的那一轮：`terminationGracePeriodSeconds`
短于一轮的典型时长，所以被 SIGKILL 是设计内的路径，恢复靠下面那两级。

常驻之后有三件单进程时不存在的事：

1. **一个用户跑挂了不能带走整个进程**（那在 k8s 上是 CrashLoopBackOff，所有人都不再被处理），
   所以失败退避 5 分钟且**不动他的队列行**。
2. **同一个用户同时只能有一个副本在跑**（KEDA 最多 3 个，而存量 lane 是一条 SQL、每个副本
   都查得到同一批候选），靠 Postgres advisory lock 互斥——锁跟着连接走，pod 被杀锁自动释放。
3. **连接断开是必然事件，不是异常。** 实测：笔记本睡了一下，`pending_users()` 抛
   `ConnectionDoesNotExistError`（底下是 `WinError 121`），而轮询这一半当时没有保护——一次
   网络抖动杀掉了一个本该跑几天的进程。现在退一个轮询周期重试，asyncpg 的池会在下次取用时
   重建连接。**这一条比第 1 条更硬**：跑得越久越必然遇到。

**编排结构：外层确定性代码 + 内层 LangGraph（每候选一个 thread）**

```
外层（普通 Python，无图）—— 五步，全部确定性
  ⓿ 硬过滤重放          零模型成本的前置 pass（§5.1.2）
  ❶ 组装候选集           增量 lane：diff 引擎 → Service Bus 队列
                        存量 lane：§5.1.4 的失效查询，不入队
  ❷ 映射 ReusePlan       按失效维度决定跳过哪些阶段（§5.1.4 的映射表）
  ❸ 排序                 lane 优先 → lane 内按 stale_for DESC
  ❹ 逐个 dispatch        每次 dispatch 前读 run_cost 判断预算熔断（§3.6）

内层（LangGraph StateGraph，thread_id = f"{run_id}:{listing_id}"）

  节点   divergence · triage · research · valuation · persist

  边     START      ─⟨A⟩→ divergence | valuation     A: 按 ReusePlan 选入口
         divergence ─⟨B⟩→ triage | valuation         B: reuse_research 决定是否跳过调研
         triage     ─⟨C⟩→ research | valuation       C: needs_research 决定
         research   ────→ valuation
         valuation  ─⟨D⟩→ research | persist         D: 回调，每候选最多一次（§3.4）
         persist    ────→ END                        唯一提交点：写领域表终态
```

##### 图的实际拓扑

下图由 `graph.get_graph().draw_mermaid()` 从**编译后的图**导出，不是手画的 ——
所以它不会与 `apps/worker/src/bluebower_worker/graph.py` 漂移。虚线是条件边。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	divergence(divergence)
	triage(triage)
	research(research)
	valuation(valuation)
	constraints(constraints)
	persist(persist)
	__end__([<p>__end__</p>]):::last
	__start__ -.-> divergence;
	__start__ -.-> valuation;
	constraints -.-> persist;
	constraints -.-> valuation;
	divergence -.-> triage;
	divergence -.-> valuation;
	research --> constraints;
	triage -.-> research;
	triage -.-> valuation;
	valuation -.-> persist;
	valuation -.-> research;
	persist --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

**12 条边、5 个条件 router。** 四条值得单独指出：

| 边 | 含义 |
|---|---|
| `__start__ -.-> valuation` | **偏好或 rubric 变更时的存量重评入口** —— divergence 是纯算术且与二者无关，research 产出的是客观事实，两者都可复用，于是直接进评分。这条边是「存量重评从昂贵变为可接受」的全部原因 |
| `divergence -.-> valuation` | **季度政府数据落地时的路径** —— 市场基线变了要重算 divergence，但房源事实未变，跳过 triage/research。**光有 `__start__` 的 router 覆盖不了这条**，所以 `divergence` 的出边也必须是条件边 |
| `valuation -.-> research` | **agent 间协作的回环** —— Valuation 证据不足时主动请求补充调研。`research_rounds` 守着上限，每候选最多一次，否则「拿到调研仍不确定 → 再要一次」会成环 |
| `constraints -.-> persist` | **业务级重路由** —— 调研**查出来**的事实违反了用户写下的硬约束，于是不再评分，直接进终态 `DISQUALIFIED_BY_RESEARCH`。与 A 阶段硬过滤的区别是信息来源：那一步看库里已有的字段，这一步看刚查出来的事实，所以终态也分开。它挡在 Valuation（Opus）前面，一次拦截省下的钱是那次 Haiku 复核的一百倍以上 |

四种失效原因对应的实际路径：

| 触发 | 走过的节点 | 省下的成本 |
|---|---|---|
| `never_scored` / `ttl_expired` | divergence → triage → (research) → valuation → persist | — |
| `listing_changed`（降价） | divergence → triage → (research) → valuation → persist | — |
| `quarterly_baseline` | divergence → **valuation** → persist | Triage + Research |
| `preference_change` / `rubric_change` | **valuation** → persist | Divergence + Triage + Research |

最后一行是最常发生的（Prompt CI 会频繁改 rubric），也是省得最多的。

**两条 lane 的优先级不能颠倒。** 增量（`NEW` / `PRICE_DROP`）是时间敏感的——§5.2 说明墨尔本是拍卖市场，好房源数天内即有 offer；存量重评不是。一次偏好放宽可能产生比日常批次大 10–40 倍的重评集合，若不分 lane，偏好变更第二天上架的新房源会排在数百个陈旧重评之后。

因此：**增量队列排空后才处理存量 lane，用当轮剩余预算，每轮取 top N 不追求一轮补完。** 存量重评不入队（由 SQL 驱动）——省掉第二个队列组件，且 KEDA 仍只按增量队列深度伸缩。

**入口路由用一张图 + `START` 条件边，不用多张编译图。** 四种失效原因意味着三四种跳过组合，多图方案的组合会持续增长；trace 的可读性靠在 `candidate` span 上打 `reuse.reason` 属性解决（且 research/triage 子 span 的**缺失本身就是可见的**）。

**为什么 thread 粒度是「每候选」而不是「每轮」**——thread 粒度等于崩溃时的工作损失上界：

| | 一轮一个 thread | **每候选一个 thread** |
|---|---|---|
| 崩溃损失上界 | 全轮 state 绑在一个 blob 上 | **一个候选** |
| 预算熔断 | **放不进去**——`Send` 一次性 fanout 后，各并行分支只能看到 fanout 之前的 state 快照，累计花费对它们不可见 | 外层确定性代码，符合 §3.6 |
| checkpoint 体积 | 全轮 state 反复重写（含全部 ResearchReport 全文），MB 级 | 单候选，KB 级 |
| `DEFERRED_BUDGET` 跨轮 | 需额外机制 | 天然——未派发就没 thread，下轮外层优先取 |
| 图的可读性 | 47 分支 fanout，画不出来 | 5 节点 2 条件边 |

**两级恢复**

| 级别 | 机制 | 覆盖 |
|---|---|---|
| **粗** | 外层查领域表终态，跳过已完成候选 | 前 40 个已 committed 的候选。一行 SQL，**零成本且不依赖 checkpointer** |
| **细** | 同 `thread_id` 重新 invoke，从中断节点续跑 | 第 41 个候选内部的进度（如 research 已完成、valuation 未跑）|

「跑到 40/47 被杀不重付前 40 条」由**粗级别**保证；checkpoint 只是在此之上再省下一个候选内部的重复开销。因此：

- **每个候选的终态必须即时持久化**，不得攒批写入
- **队列重投与 checkpoint 恢复天然对齐**——消息未 ack 被 Service Bus 重投，消费者用同一个 `thread_id` invoke，LangGraph 从中断处续跑，**幂等性不需要额外设计**

**数据生命周期三层**（决定各自存哪）

| 数据 | 生命周期 | 谁读 | 存储 |
|---|---|---|---|
| **checkpoint** | **分钟级**——单候选处理期间，`persist` 提交后即为垃圾 | 只有 LangGraph 自己 | **Redis，TTL 48h** |
| **trace span**（§6）| 长期 | eval、Cost Agent、轨迹查看器 | Postgres |
| **领域数据**（房源/快照/评分/向量/终态/反馈）| 永久 | 前端、diff 引擎、检索、eval | Postgres |

checkpoint 存 Redis 而非 Postgres 的理由：它的价值窗口只有分钟级，想要的语义恰好是 **TTL 自动过期**——于是不必写清理策略、不必多一套 Alembic 迁移、领域库里不会堆积序列化的执行状态 blob。48h 约为单候选最长处理时间（含 Research 墙钟超时）的 50 倍余量；过期损失最多是重跑一个候选，而粗级别恢复本来就兜住了。

> **不要为了调试重放而拉长 TTL。** 「用改过的 prompt 重跑 Valuation 而不重付 Research」已由 §5.1 的存量重评作为一等功能覆盖，数据来源是领域表里的 `ResearchReport`（可按 `listing_id` 查询），比只能凭 `thread_id` 精确命中的序列化 blob 好用得多。若日后发现确实经常需要从 checkpoint 重放，该修的是存量重评入口，不是 TTL。
