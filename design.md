# BlueBower — Design

> **Melbourne property intelligence.** Reconciling asking price, algorithmic
> valuation, and actual sale data into one opinion you can act on.

> 目标：一个可部署、可演示、有评估体系的多 agent 系统，作为简历项目。
> 范围：**墨尔本地区住宅**。取代 `initial_plan.md` 中的单体 pipeline 方案。

**命名**：缎蓝园丁鸟（satin bowerbird）专门收集蓝色物品，挑剔到近乎偏执，且分布于澳洲东部含维州。行为链与系统逐项对应：大范围搜集 → 极度挑剔地筛选 → 精心排布展示 → 反复回来维护重整。`Blue` 亦叠加墨尔本 bluestone 的读法。

---

## 1. 系统全貌

三层 + 两个平面：

```
┌─ Frontend (React SPA, 静态托管) ────────────────────────────┐
│  房源看板 │ Agent 轨迹查看器 │ 评估看板 │ 偏好编辑 │ 反馈  │
└───────────────────────┬─────────────────────────────────────┘
                        │ REST + SSE（同源，经 ingress 路径路由）
┌─ Backend API (FastAPI) ─────────────────────────────────────┐
│  房源查询 │ 轨迹流 │ 评估指标 │ 偏好 CRUD │ 触发运行        │
└───────────────────────┬─────────────────────────────────────┘
                        │ 入队
┌─ Agent Worker ──────────────────────────────────────────────┐
│  【Operational Plane】                                       │
│    Orchestrator                                              │
│      ├─ Acquisition Agent   多源拉取 + 归一化 + schema 自愈  │
│      ├─ Research Agent      冲突驱动的深度可变调研           │
│      └─ Valuation Agent     多源信号对账 + 评分              │
│  【Meta Plane】(独立调度，读遥测、改系统)                    │
│      ├─ Quality Agent       golden set / 漂移诊断 / prompt 提案│
│      └─ Cost Agent          trace 分析 / 路由策略提案         │
└──────────────────────────────────────────────────────────────┘
```

**两个平面的区别是本设计的核心：** 业务平面处理房源数据，由 3 天一次的调度驱动；控制平面消费系统自身的遥测数据（trace、成本、评分 vs 真实反馈），并反过来作用于系统配置。

---

## 2. 数据源策略（已确定）

### 2.1 采用的数据源

| 源 | 类型 | 提供什么 | 获取方式 |
|---|---|---|---|
| **Domain API** | 官方 API，自助免费层 | 在售房源、价格、房型、代理商；AVM 估价；学校数据 | `developer.domain.com.au` 注册即得 `Agents & Listings` + `Properties & Locations` |
| **Victorian Property Sales Report** | 政府开放数据 | 各 suburb 真实成交中位价、按房型拆分、近 10 年年度中位价、季度趋势 | `discover.data.vic.gov.au`，季度发布 CSV/Excel |
| **City of Melbourne Open Data** | 政府开放数据，带 API | 规划、交通、设施、人口统计（200+ 数据集）| `data.melbourne.vic.gov.au` |

### 2.2 明确排除的数据源

**`realestate.com.au` 与 `property.com.au`（均属 REA Group）—— 不抓取。** 三条理由叠加：

1. ToS 明确禁止任何自动化手段访问、抓取、索引站点内容
2. 站点由 Kasada 反爬保护，绕过属于规避主动技术控制
3. REA 有在联邦法院起诉竞争对手抓取数据的实际记录（被告包括 Domain）

对一个**公开在 GitHub 上、给澳洲雇主看**的简历项目，这个风险不成比例——墨尔本房产科技圈子小，REA 本身就是主要雇主。

**Cotality（原 CoreLogic Australia）—— 不作为架构依赖。** 面向企业客户的商务合同模式，个人项目大概率无法获取。若考虑付费数据，先取得报价再评估，不要预设可用。

### 2.3 这如何改变了核心亮点

原方案的"自愈爬虫"失去了主要理由——唯一值得抓的站点恰好不能抓。替代的核心亮点是：

> **多源信号对账（multi-source signal reconciliation）——在互相冲突的证据下做估值判断**

三个源天然会矛盾：Domain 给**挂牌要价**，Domain AVM 给**算法估价**，维州政府数据给**同区真实成交中位价与趋势**。当要价高于区域中位价 20%、AVM 却说合理、而该区近两季在跌时，需要真正的判断——是房源本身有溢价理由，是挂高等砍价，还是 AVM 用了过时可比样本。

**自愈能力保留了一小块**：维州政府季度数据的 CSV 列名/格式在版本间会变，这是合法、真实、适合自愈修复的场景（见 3.2）。

---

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

#### 3.2 Acquisition Agent
- **职责**：从三个异质源拉数据、归一化到统一模型、**在数据源 schema 漂移时自我修复**
- **模型**：`claude-haiku-4-5`（归一化），修复循环升级到 `claude-sonnet-5`
- **确定性部分**：Domain API 调用、分页、限流、重试——有稳定契约，不需要 agent
- **Agentic 部分（schema 自愈）**：维州政府季度数据格式变更时触发
  - **工具**：`list_columns(file)` / `sample_rows(file, n)` / `run_parser(code)` / `submit_parser`
  - **流程**：解析后按 Pydantic schema + 合理性规则校验（中位价 > 0、suburb 数 ≈ 79、非空率 > 阈值）→ 失败进入修复循环 → 读取新文件结构、重写解析逻辑、跑 golden fixture 验证 → 通过后**开 PR 等人工确认**
  - **护栏**：修复循环最多 8 次工具调用、单次成本上限、改代码只能开 PR

#### 3.3 Research Agent
- **职责**：对单套房源做深度可变的调研。**深度由信号冲突程度决定**——这是它区别于"固定 enrichment 步骤"的关键
- **模型**：`claude-sonnet-5`，`effort: "medium"`
- **工具**：`web_search` / `web_fetch` / `get_suburb_medians` / `get_school_zones` / `get_planning_data` / `get_transport_access`
- **触发条件**：由 Valuation Agent 在信号冲突时回调，或 Orchestrator 对高分候选主动派发
- **示例轨迹**：要价高于区域中位价 20% 但 AVM 说合理 → 判断需要解释 → 查地址 → 查学区边界（是否在名校校区内）→ 查规划数据（是否临主干道/规划中的开发）→ 输出溢价归因或 red flag
- **终止条件（真正的模型自主终止）**：当它判断已能解释 divergence，或继续检索不会带来新信息时结束。**证据是否充分由模型自己决定**——这是本系统中 agent 属性最实在的体现
- **护栏**：单房源工具调用上限、墙钟超时 → 降级（返回部分数据 + 低置信度标记，候选转 `SCORED_DEGRADED`）

#### 3.4 Valuation Agent
- **职责**：硬过滤 → **多源信号对账** → 检索相似历史房源 → 评分 → 生成对比叙述
- **模型**：`claude-opus-5`，`effort: "high"`
- **三阶段**：
  - **A（确定性代码）**：预算/房型/面积/区域硬性条件、黑名单关键词
  - **B（确定性代码）**：计算信号差值——要价 vs AVM、要价 vs 同区中位价、区域趋势方向、挂牌天数 vs 中位数。得出量化的 `divergence` 指标
  - **C（LLM）**：当 `divergence` 超阈值时解释矛盾；结合检索出的历史相似房源（你喜欢/跳过过的）输出结构化评分
- **可回调 Research Agent**：证据不足以解释矛盾时主动请求补充调研——真正的 agent 间协作
- **回调上限：每个候选最多一轮。** 否则「拿到调研仍不确定 → 再要一次」会成环。第二次仍不确定则以当前证据评分并标低置信度
- **输出**：强制 JSON schema（`output_config.format`），禁止自由文本

### Meta Plane

#### 3.5 Quality Agent
- **触发**：每周一次 + 每次 prompt 变更后
- **模型**：`claude-sonnet-5`
- **确定性部分**：跑 golden set、算 precision@10 / Spearman / 各 agent 指标
- **Agentic 部分**：指标下跌时诊断根因（数据源变了？prompt 改了？偏好漂移？）、提出 prompt 修改并在 golden set 上验证
- **强制护栏**：**只能开 PR，绝不允许自动修改生产 prompt**

#### 3.6 Cost Agent
- **触发**：每周一次
- **模型**：`claude-sonnet-5`
- **确定性部分**：预算熔断中间件（`if run_cost > cap: abort`）——**必须是代码，不是 agent**
- **Agentic 部分**：读 trace 找浪费模式、设计降本实验、验证质量影响、提出路由策略变更
  - 例：「Valuation 从 Opus 5 降到 Sonnet 5，precision@10 从 0.71 → 0.69，成本降 40%」
- **可调杠杆**：模型选择、`effort` 等级、prompt caching 命中率、工具调用上限

> **贯穿原则：执行用确定性代码，优化用 agent。** 预算熔断、指标计算、信号差值计算是代码；成本优化、根因诊断、矛盾解释是 agent。

---

## 4. Agent 间契约

**规则：agent 之间只传类型化对象，绝不传自由文本。**

```python
class NormalizedListing(BaseModel):      # Acquisition → Orchestrator
    source: Literal["domain_api"]
    source_id: str; address: str; suburb: str
    asking_price: int | None              # 部分挂牌无明确标价
    price_guide_text: str | None          # "$800k-$880k" 这类区间
    beds: int; baths: float; carspaces: int
    property_type: Literal["house", "unit", "townhouse", "land"]
    land_size_sqm: int | None
    listed_at: datetime

class MarketContext(BaseModel):          # Acquisition → Valuation
    suburb: str
    domain_avm_estimate: int | None
    vic_median_price: int                 # 政府数据，按 property_type
    vic_median_trend_4q: float            # 近四季度变化率
    comparable_listings: list[str]

class DivergenceSignal(BaseModel):       # 确定性代码计算，非 LLM
    asking_vs_avm_pct: float | None
    asking_vs_median_pct: float
    trend_direction: Literal["rising", "flat", "falling"]
    days_on_market_vs_median: float
    divergence_score: float               # 触发 Research 的阈值依据

class ReusePlan(BaseModel):              # 外层失效查询算出 → 决定图的入口节点
    reuse_divergence: bool                # baseline/listing 未变则可复用
    reuse_research: bool                  # 房子的物理事实未变则可复用
    reason: Literal["new", "listing_changed", "preference_change",
                    "quarterly_baseline", "rubric_change", "ttl_expired"]
    stale_for_hours: float | None         # 陈旧时长，存量 lane 的排序键

class TriageDecision(BaseModel):         # Triage 分类器 → Orchestrator
    needs_research: bool
    reason: str
    focus_areas: list[str]
    feature_tags: list[str]               # 中性特征标签，剥掉营销词（供 §5.6 embedding）
    neutral_summary: str                  # 一到两句中性描述（供 §5.6 embedding）

class ResearchReport(BaseModel):         # Research → Valuation
    listing_id: str
    findings: list[Finding]
    premium_attribution: list[str]        # 溢价的可能解释
    confidence: Literal["high", "medium", "low"]
    unresolved_questions: list[str]

class ValuationResult(BaseModel):        # Valuation → Orchestrator
    listing_id: str
    fit_score: float                      # 0-100 多符合偏好
    value_score: float                    # 0-100 相对市场有多划算
    fit_rationale: str
    value_rationale: str
    red_flags: list[str]
    comparisons: list[HistoricalComparison]
    needs_more_research: str | None

class NotificationState(BaseModel):      # 每房源一条，去重依据
    listing_id: str
    last_notified_at: datetime | None
    last_notified_fit: float | None
    last_notified_value: float | None
    last_notified_reason: Literal["high_fit", "good_value", "price_drop",
                                  "surfaced_by_pref_change", "urgent_auction"] | None

class WatchlistEntry(BaseModel):         # 显式关注，区别于隐式的喜欢/跳过
    listing_id: str
    watched_at: datetime
    note: str | None                      # "喜欢采光，担心临路噪音"
    auction_date: date | None             # 来自 Domain API，驱动紧迫度
    next_inspection_at: datetime | None
    outcome: Literal["sold", "withdrawn", "still_listed"] | None
    sold_price: int | None                # ← 成交后回填，检验 value_score 的真实标签
```

同一份 Pydantic 模型同时充当：agent 契约 → DB schema（SQLModel）→ REST schema → 前端 TS 类型（openapi-typescript 生成）。**一处定义，四处复用。**

---

## 5. 上下文与记忆

| 存储 | 内容 | 技术 |
|---|---|---|
| 房源历史库 | 首见/末见时间、价格变更历史（append-only）、状态机 | Postgres |
| Diff 引擎 | 每轮与上次快照对比 → `NEW / PRICE_CHANGED / RELISTED / REMOVED / UNCHANGED` | 确定性代码 |
| 市场基线库 | 维州政府季度数据，按 suburb × property_type 存储时间序列 | Postgres |
| 用户偏好库 | 预算、房型、目标 suburb、权重、negative constraints（版本化）| Postgres |
| 反馈库 | 你对历史推送的真实反应 + 自然语言理由 | Postgres |
| 相似度检索 | 「这套和你之前跳过的那套很像」 | **pgvector**（同库，不引入独立向量库）|

### 5.1 「评估什么」与「通知什么」是两个决策

二者关心的问题不同，**不可合并成一条规则**：

| | 评估什么 | 通知什么 |
|---|---|---|
| 关心 | 成本——不重算所有房源 | 注意力——不被同一件事打扰两次 |
| 触发 | **输入变了** | **值得告知的程度变了** |

#### 评估触发（满足任一）

1. 从未评估过（`NEW`）
2. 房源自身变了：价格变动 / 状态变更 / 重新上架
3. **评估输入变了**——该 suburb 新季度政府数据落地，或偏好配置版本更新
4. **rubric / Valuation prompt 变更**
5. 评分超过 TTL（30 天）且房源仍在售

> **第 3 条是关键。** 若缺失，则当变化的不是房源而是评估依据时，整个存量库永远不会被重新审视：你把预算从 $900k 提到 $1.1M，一批本应浮现的房源因为不是 `NEW` 而永远不可见；某区季度数据显示连续下跌，该区所有在售房源的「是否低于市场价」结论都该变。
>
> **第 4 条同样必需。** §7 有 Prompt CI，意味着 rubric 会经常改——而改了之后新旧分数**不可比**。缺这一条会静默污染两处：§5.1 的去重规则（「较上次通知提高 +10」跨 rubric 版本比较无意义）与 §7 的 precision@10 时间序列（曲线跳变分不清是模型变好还是 rubric 换了）。

##### 5.1.1 失效检测：时间戳判失效，版本号做归因

**不用事件驱动入队**（偏好一变就塞进几百条重评消息）。改为每个输入源记录自己的最后变更时间，评分只记一个 `scored_at`，失效由时间比较得出：

```
失效 ⟺ scored_at < GREATEST(pref_at, baseline_at, rubric_at, listing_at)
        或 scored_at < now() - 30 days
```

```sql
-- 输入源各自记录最后变更时间
user_preference(version, changed_at, ...)                       -- 已版本化
market_baseline(suburb, property_type, quarter, published_at, ...)
valuation_rubric(version_hash, changed_at, ...)                 -- prompt 内容 hash
listing_snapshot(listing_id, snapshot_at, ...)

-- 评分记录：一个时间锚 + 两个归因字段
listing_valuation(listing_id, scored_at,
                  preference_version,   -- 归因用，不参与失效判断
                  rubric_version,       -- 归因用，不参与失效判断
                  ...)
```

时间戳形式相对整数版本号有四个收益：

| 收益 | 说明 |
|---|---|
| **幂等** | 失效是**状态**而非**事件**。崩溃、重启、跑两次都无所谓；事件驱动一旦丢消息，那套房永久停在旧分数上而你不会发现 |
| **多重失效自然合并** | 偏好变了**且**季度数据也落地了 → 一条记录同时命中两维，跳过集自动取交集，不必处理「两个重评事件撞在一起」 |
| **给出「陈旧时长」** | `now() - GREATEST(...)` 直接是 backfill lane 的排序键。整数版本号算不出这个数 |
| **免费 debounce** ⭐ | §9 的偏好编辑是**权重滑块**，拖动会在几分钟内产生十几次变更。事件驱动会为每个中间态各烧一次钱；时间戳形式只需查询里加 `AND p.changed_at < now() - interval '10 minutes'` |

**版本号仍要保留**，但只做归因：看板显示「此分数按你上一版预算计算」、§7 的 precision@10 按 `rubric_version` 分组。二者分工是「**时间戳判失效，版本号做归因**」。

##### 5.1.2 前置 pass：硬过滤重放（零模型成本）

§3.4 A 阶段的硬过滤是纯确定性代码，**重放它不花模型费**。所以它是重评集合的免费前置 pass，跑在任何预算核算之前。注意方向不对称：

| 偏好变更方向 | 存量库里发生什么 | 成本 |
|---|---|---|
| **收窄**（删 suburb / 提高最小房数 / 加 negative constraint） | 大批已评分房源现在不合格 → 标 `SKIPPED_HARD_FILTER` 并移出重评集合 | **免费，且减少后续负担** |
| **放宽**（预算上调 / 加 suburb） | 之前被 `SKIPPED_HARD_FILTER` 的房源现在合格，且**没有 `ResearchReport` 可复用** → 需完整流程 | **最贵**——但这正是 §5.1 第 3 条存在的理由：发现被遗漏的候选 |
| 权重 / rubric 变（不动硬性条件） | 全部已评分房源，复用 research，只重跑 Valuation | 中等 |

##### 5.1.3 状态过滤与「永久 drop」的三个边界

`status != 'still_listed'` 的房源排除出重评集合，这能一次性砍掉一大批。但「永久」有三个限定：

1. **只从重评集合排除，不删数据。** §5.4 的成交价是检验 `value_score` 的真实标签、自动积累——sold 房源是 eval 体系里最珍贵的数据。
2. **`RELISTED` 会回来。** 重新上架时 `listing_snapshot_id` 变化使旧评分自动失效，它以「实质上的 NEW」重新进入。
3. **withdrawn ≠ sold。** withdrawn 常在数周后重新挂牌（试水价失败），只有 sold 是真结束。

##### 5.1.4 失效查询

```sql
WITH inputs AS (
  SELECT l.id AS listing_id,
         p.changed_at   AS pref_at,
         b.published_at AS baseline_at,
         r.changed_at   AS rubric_at,
         s.snapshot_at  AS listing_at
  FROM listing l
  JOIN latest_snapshot s ON s.listing_id = l.id
  LEFT JOIN market_baseline b
         ON b.suburb = l.suburb AND b.property_type = l.property_type
  CROSS JOIN current_preference p
  CROSS JOIN current_rubric r
  WHERE l.status = 'still_listed'                     -- ① 状态过滤（§5.1.3）
    AND p.changed_at < now() - interval '10 minutes'  -- ② debounce（§5.1.1）
)
SELECT i.listing_id,
       v.scored_at IS NULL                        AS never_scored,
       v.scored_at < i.pref_at                    AS pref_stale,
       v.scored_at < i.baseline_at                AS baseline_stale,
       v.scored_at < i.rubric_at                  AS rubric_stale,
       v.scored_at < i.listing_at                 AS listing_stale,
       v.scored_at < now() - interval '30 days'    AS ttl_expired,
       now() - GREATEST(i.pref_at, i.baseline_at,
                        i.rubric_at, i.listing_at) AS stale_for   -- ③ backfill 排序键
FROM inputs i
LEFT JOIN listing_valuation v ON v.listing_id = i.listing_id
WHERE v.scored_at IS NULL
   OR v.scored_at < GREATEST(i.pref_at, i.baseline_at, i.rubric_at, i.listing_at)
   OR v.scored_at < now() - interval '30 days'
ORDER BY stale_for DESC;
```

**「哪一维失效」直接推导出「跳过哪些阶段」**，映射为 `ReusePlan`（§4）的规则是确定性代码：

| 失效维度 | `divergence` 仍有效？ | `research` 仍有效？ | 图的入口 |
|---|---|---|---|
| `never_scored` / `ttl_expired` | ❌ | ❌ | `divergence` → 完整流程 |
| `listing_stale`（降价 / 改描述） | ❌ 要价变了 | ⚠️ 物理事实未变，但描述可能变，保守重跑 Triage | `divergence` → `triage` |
| `baseline_stale`（季度数据落地） | ❌ 市场基线变了 | ✅ | `divergence` → **跳过 triage/research** → `valuation` |
| `pref_stale`（预算 / 权重 / 硬性条件） | ✅ 与偏好无关 | ✅ | `valuation` |
| `rubric_stale`（Valuation prompt 变） | ✅ 纯算术，与 rubric 无关 | ✅ 事实未变 | `valuation` |

复用的依据：**改预算不会改变「这套房临主干道」这个事实**，改 rubric 也不会。`divergence` 是确定性算术，只受要价与市场基线影响；`research` 产出的是房源的客观事实，只受房源本身变化影响。

> `rubric_stale` 只重跑 Valuation 这一条对成本影响很大——§7 的 Prompt CI 意味着 rubric 会频繁变更，若按完整流程处理，每次改 prompt 都要为全部存量重付 Research 费用。
>
> 例外情况留一个手动开关：若新 rubric 引入了旧 research 未覆盖的维度（如开始重视学区而当初没查），需要 `--force-full` 强制完整重评。默认复用。

##### 5.1.5 兜底层（与上面的过滤同等重要）

过滤减少成本，兜底防止**漏检**与**洪水**。四条兜底都要保留：

| 兜底 | 防的是什么 |
|---|---|
| **TTL 30 天**（触发条件 5） | 上面四个维度都没变，但世界变了。没有 TTL，一套长期挂牌且输入未变的房源会永久停在首次评分上 |
| **`DEFERRED_BUDGET` 顺延** | 预算耗尽不丢工作。但优先级必须**限定在同 lane 内**——见 §3.1.4 |
| **digest 分区上限 + 长尾一行摘要** | 见 §5.2。偏好放宽后可能有数百套首次越过阈值，不设上限邮件即不可用 |
| **同房源 N 天内最多通知一次**（默认 7 天，按**房源**计而非按理由类别计） | 存量重评洪水期间的最后一道闸 |

#### 通知触发：两个正交的轴

单一 `score` 会抹掉信息——一套房可以「很划算但户型一般」，也可以「完美符合但挂高了」。这是两种不同的通知，理由不同、反应也不同。故 `ValuationResult` 拆为：

- **`fit_score`**：多符合偏好（户型、区域、通勤、negative constraints）
- **`value_score`**：价格相对市场证据有多划算（vs AVM、vs 同区中位价、结合趋势）

**通知条件：`fit_score ≥ A` 或 `value_score ≥ B`**，邮件中标明由哪一个触发。附带好处：precision@10 可在两轴上分别评估。

#### 去重：按「值得告知的程度」变化，而非按房源变化

每套房源记录 `last_notified_at` / `last_notified_scores` / `last_notified_reason`，满足任一则重新通知：

- 从未通知过且达到阈值
- 任一分数较上次通知**实质提高**（默认 +10）
- 上次通知后降价超过阈值
- 触发了**新的理由类别**（原因高 fit 通知，现在也变划算）

兜底：同一房源 N 天内最多通知一次（默认 7 天）。

### 5.2 抓取节奏与推送节奏分离

**抓取：每天 1–2 次。推送：两级。**

提高抓取频率**几乎不增加模型成本**——成本由新增/变化房源数决定，而该数量单位时间固定。3 天一批 30 套 vs 每天两批 5 套，总量相同，只是发现更早、批次更小。增加的只有 API 调用次数与每轮固定开销。KEDA scale-to-zero 反而更适配「频繁短任务」。

> ⚠️ **Domain API 配额因此成为硬约束**，见 §13。关键是**是否支持增量查询**（按 `listed_since` / 更新时间过滤）——支持则 2x/天无压力，不支持只能全量拉则配额消耗 6 倍，需缩小 suburb 范围或降频。

#### 两级推送

墨尔本是拍卖市场，好房源数天内即有 offer；周六拍卖的房子周三才通知，来不及安排 inspection。故单一节奏不够：

| 层级 | 触发条件 | 频率 |
|---|---|---|
| **即时提醒** | 极高分 **且** 时间紧迫（临近拍卖 / 本周末开放日）| 罕见，门槛须高 |
| **每日 digest** | 其余所有满足通知条件的 | 固定时间，可预期 |

**时间紧迫度来自 Domain API 的拍卖日期与 inspection 时间字段**——「这套 5 天后拍卖，你还没看过」是有行动价值的提醒。

#### 每日 digest 结构

```
【即时/紧急】            拍卖临近且高分，尚未查看
【新上架 · 高分】        完整展示：双分数、理由、red flags、三源价格对比
                        + 可比房源（见 5.3）
【降价】                 已跟踪房源的价格变动
【关注列表动态】         见 5.4
【因偏好变更浮现】       改变条件后新符合的存量房源 —— **上限 top 10 按 fit_score**
【仍在市场的高分房源】   一行一个：地址 · fit/value · 挂牌天数
```

**最后一区是关键**：挂 60 天、未降价、但 fit 92 分的房子以一行摘要持续留在视野中——既不丢失，也不会重复推销。

**它同时是存量重评洪水的兜底。** 偏好放宽后可能有数百套房源首次越过阈值 A，若「因偏好变更浮现」区不设上限，整封邮件会变成几百行而不可用。设上限（top 10）后长尾自动落进最后这一区的一行摘要——不丢信息，也不淹没注意力。配合 §5.1 的「同房源 7 天内最多通知一次」，两道闸足够。

### 5.3 可比房源：两种，价值不同

- **市场可比**：同区近期成交/在售的类似房源 → 支撑 `value_score` 的证据
- **个人可比**（更有用）：来自 pgvector 检索你的历史反馈
  - 「与你上月喜欢的 Brunswick 那套高度相似」
  - 「与你跳过的那套几乎相同，但便宜 $50k」← 可直接驱动决策

两种都进通知邮件，标明来源。

### 5.4 关注列表（Watchlist）

原设计只有隐式反馈（喜欢/跳过），缺显式关注。用户可标记房源进入关注列表，触发以下事件提醒：

| 事件 | 说明 |
|---|---|
| 降价 | 按 §5.5 阈值 |
| 拍卖日 / 开放日临近 | 提前 N 天提醒（可配置）|
| 状态变更 | under offer / sold / withdrawn |
| 长期无变化 | 挂牌 > N 天且无价格变动 → 议价窗口提示 |

**成交价闭环（重要）**：关注房源一旦成交即产生**真实成交价**，可直接检验当初 `value_score` 的准确度。维州政府季度数据会公布成交价，**该标注自动积累、无需人工标注**。这是系统中第二个自动获得真实标签的来源（第一个是邮件打开/反馈行为），对 eval 体系价值很高。

### 5.5 「显著降价」的定义

它是终态机与通知规则的共同输入，不能含糊。初始阈值：**降幅 ≥ 5% 或 ≥ AUD 25,000，取先达到者**，作为可配置参数放进偏好库，按实际噪音水平调整。定得太松会把中介微调标价当成事件反复推送。

**自然语言反馈闭环**：你回邮件或在前端写"太远了，而且我讨厌开放式厨房" → 解析 → 更新偏好配置 → 下轮生效。

### 5.6 向量表示与检索

§5.3 的「个人可比」需要把房源变成可比较的向量，但**不能把描述原文直接丢进 embedding**——房源的相似性主要是结构化的，只有一小部分是语义的。

#### 为什么单个文本 embedding 会失效

| 问题 | 说明 |
|---|---|
| **中介文案让向量塌缩** | 澳洲挂牌文案高度模板化（`stunning family home in this sought-after pocket`），同一中介的挂牌相似度极高——检索到的是「同一个中介写的」而非「同一类房子」|
| **结构化信号被浪费** | beds / baths / land_size 是精确数字，进文本 embedding 反而变模糊 |
| **算不了「便宜 $50k」** | §5.3 最有行动价值的那句，后半句是算术不是相似度 |

#### 三层检索结构

| 层 | 手段 | 职责 |
|---|---|---|
| **① 硬过滤** | SQL | 同区/邻区 · 同 property_type · beds ±1 · 价格 ±20%。候选池从几千缩到几十 |
| **② 结构化距离** | 归一化特征的显式距离 | beds / baths / carspaces / land_size / price_per_sqm / 年代 |
| **③ 文本向量** | pgvector rerank | **只负责「定性残差」**——在结构上已相似的房子里，气质是否也像 |

**第三层的职责被刻意缩小，这是本设计的关键**：向量不是用来「找相似房子」，而是在结构化过滤之后做气质排序。

#### embed 什么：Triage 的副产品

对 `neutral_summary + " | ".join(sorted(feature_tags))` 做 embedding（字段来自 §3.1.1 的 `TriageDecision`）。营销词已被剥掉，塌缩问题消失；同一份输出还供前端标签与 red flag 捕捉使用。

**反馈理由单独 embed（阶段 8）**：§5.5 的自然语言反馈存为 `feedback_embedding`，支撑一个前者做不到的检索——**「这套房命中了我过去拒绝的理由」**。它捕捉的是判断依据而非房子外形，比「与拒绝过的那套相似」更可行动。

#### 表设计

```sql
CREATE TABLE listing_embedding (
    listing_id       text PRIMARY KEY REFERENCES listing(id),
    feature_vec      vector(16),        -- 结构化特征，归一化后
    text_vec         vector(512),       -- neutral_summary + feature_tags
    embedding_model  text NOT NULL,     -- ← 必须版本化
    source_text_hash text NOT NULL,     -- 描述实质变化才重新 embed
    embedded_at      timestamptz NOT NULL
);
```

两个字段是必需的：

- **`embedding_model`**：换 embedding 模型后新旧向量**不可比**，混查得到无意义结果。存了模型名才能做「检测到变更 → 后台批量重 embed」，也服务 §7 消融实验的索引重建
- **`source_text_hash`**：中介改文案很常见但多为无关改动，有 hash 才能只在实质变化时重算

#### embedding 模型（Anthropic 无 embeddings API）

| 选项 | 维度 | 评价 |
|---|---|---|
| **Azure OpenAI `text-embedding-3-small`** | 1536，用 `dimensions` 降到 **512** | ✅ 采用。同订阅、同 Managed Identity、走 Private Endpoint，不破坏 §8.4「出站白名单只有三个域名」|
| Voyage AI | 1024 | 检索质量通常更好，但多一个外部供应商 + Key Vault 条目 + 破坏出站白名单 |
| 本地 sentence-transformers | 384 | 免费，但要打进镜像、吃内存，B 系列节点上不划算 |

512 维对「几百条标签化摘要」的检索完全够，行更小、扫描更快。

#### 三个陷阱

1. **余弦相似度丢掉幅度。** 价格/面积归一化后，`$800k / 500sqm` 与 `$1.6M / 1000sqm` 的余弦相似度是 **1.0**。**价格与面积必须走硬过滤或显式距离，不进余弦向量**——这是这类系统最常见的静默错误。
2. **地理不进 embedding。** 距离是度量的、不是语义的。用 PostGIS / `earthdistance` 算真实距离，加一张**手工整理的目标区 suburb 邻接表**（不需要全维州 79 个）。
3. **两类检索分开实现。** 市场可比查全库同区在售/成交；个人可比只查 `WHERE feedback IS NOT NULL`。候选池差一个数量级，别共用查询函数。

#### v1 不建向量索引

个人可比的候选池是「有过反馈的房源」，几个月量级为**几百到低几千行**。在此规模上 pgvector 的**暴力精确扫描是亚毫秒级且结果精确**，HNSW / IVFFlat 只带来调参复杂度（`m` / `ef_construction` / `ef_search`）与召回损失。等候选池过万、或需对全量在售做语义检索时再加。

这同时强化 §12.4 的判断：几千行的数据量引入独立向量库是纯粹的过度工程。

#### 分阶段

| 阶段 | 内容 |
|---|---|
| **1–2** | 只做 ① + ②，纯 SQL 不碰向量。先验证结构化可比房源这个信号本身有没有用 |
| **5** | 加 `text_vec`（Triage 已在跑，标签是副产品）|
| **8** | 加 `feedback_embedding` |

**先做纯 SQL 基线是有意的**：向量层的增量价值因此变得可测量——正好是 §7「有/无检索式历史反馈上下文」那个消融实验的对照组。先有基线，消融数字才有意义。

---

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

## 7. 评估体系

### 每个 agent 独立评估

| Agent | 指标 | Golden set |
|---|---|---|
| Acquisition | 归一化字段准确率、schema 修复成功率 | 历史季度 CSV + 期望输出 |
| Research | 事实召回率、溢价归因合理性 | 已知答案的房源集 |
| Valuation | **precision@10**（fit / value **两轴分别测**）、Spearman 秩相关、漏检率 | 手工标注 50–100 套，每套标 fit 与 value 两个 1-5 分 |
| 通知决策 | 通知精确率（推给我的里有多少我真点开了）、通知疲劳率（连续忽略次数）| 你的实际打开/反馈记录（**自动积累**）|
| `value_score` 校准 | 预测 vs 真实成交价的偏差分布 | 关注列表房源的成交价回填（**自动积累**）|

> **两个自动标签源是本系统 eval 体系的特殊优势**：邮件打开/反馈行为、以及关注房源的真实成交价（维州政府季度数据会公布）。绝大多数 LLM 项目只有手工标注，这里有两条免费且持续增长的真实标签流——值得在 README 里单独讲。
| Orchestrator | 端到端成功率、Research 触发准确率 | 完整运行样本 |

区分 **trajectory eval**（过程：调了哪些工具、是否在该触发调研时触发）与 **outcome eval**（结果对不对）。

### 必做项
- **Prompt CI**：改 prompt 后自动重跑 golden set，指标下降则 fail（GitHub Actions）
- **LLM-as-judge 元验证**：先证明 judge 与人类标注的一致率
- **消融实验**（简历上最有价值的数字）：
  - 有/无维州政府市场基线数据
  - 有/无检索式历史反馈上下文
  - Research Agent 固定深度 vs 冲突驱动深度

---

## 8. Azure 基础设施

### 8.1 服务映射

| 需求 | Azure 服务 |
|---|---|
| 容器编排 | **AKS**（1–2 个 B 系列节点起步）|
| 关系数据库 | **Azure Database for PostgreSQL Flexible Server**（B1ms 起）|
| 向量检索 | 同库启用 **pgvector** 扩展 |
| 队列 | **Azure Service Bus** |
| 缓存 / pub-sub | **Azure Cache for Redis**（Basic C0），`db=0` |
| **Agent checkpoint** | 同一个 Redis 实例，**`db=1`，TTL 48h**（见 §3.1.4）。独立 db index 便于重置开发环境时安全 `FLUSHDB` 而不炸掉 SSE 通道 |
| 文本向量化 | **Azure OpenAI** `text-embedding-3-small`（`dimensions=512`，见 §5.6）|
| **邮件通知** | **Azure Communication Services Email**（同订阅、同 Managed Identity，不接第三方）|
| 密钥管理 | **Azure Key Vault** + **Workload Identity**（联合凭据，不用环境变量存密钥）|
| 镜像仓库 | **Azure Container Registry**（Basic）|
| 对象存储 | **Azure Blob Storage**（季度 CSV 原件、房源图片、eval 产物）|
| Ingress + TLS | ingress-nginx + cert-manager |
| CI/CD | GitHub Actions → ACR → AKS（**OIDC 联合凭据，仓库零密钥**）|
| IaC | **Bicep** |

### 8.2 AKS 工作负载拓扑

**关键设计：agent 是批处理任务，不是常驻服务。**

```
Deployment: backend-api        常驻，2 副本（FastAPI）
Deployment: frontend           常驻，2 副本（nginx 托管 Vite 静态产物，~20MB 镜像）
Deployment: agent-worker       消费队列，KEDA 按队列长度伸缩，空闲缩到 0
CronJob:    fetch-trigger      每天 1–2 次，往队列塞一条 run 消息
CronJob:    digest-trigger     每天固定时间，触发 digest 邮件组装与发送
```

**统一执行路径**：定时触发和前端"立即运行"按钮都只往同一个队列发消息，worker 是唯一执行入口。

**KEDA scale-to-zero**：worker 按 Service Bus 队列深度伸缩，空闲时 0 副本。既是正确架构，也直接压成本。

### 8.3 成本现实

全最小 SKU 常驻仍需 **约 $150–250/月**。三条路：
1. 用 Azure 免费额度（$200 试用 / 学生额度）撑过开发期
2. KEDA 缩到 0 + B 系列可突发实例（推荐）
3. 改用 Azure Container Apps——原生 scale-to-zero，便宜很多，但 K8s 信号弱

### 8.4 安全要点

- **Workload Identity 全链路**：GitHub Actions → Azure（OIDC，无长期密钥）；Pod → Key Vault（联合凭据，无 Secret 挂载）
- Anthropic API key、Domain API key 只存 Key Vault，经 CSI driver 注入
- Postgres 关闭公网，走 Private Endpoint
- agent-worker 出站白名单：`api.domain.com.au`、`data.vic.gov.au`、`api.anthropic.com`、Azure OpenAI 端点（embedding，§5.6）、Langfuse Cloud 端点（trace 第二 sink，§6.4）
- **已评估的数据外流**：trace payload 含个人偏好与反馈文本（预算是收入代理，「我讨厌开放式厨房」是个人偏好）发往 Langfuse Cloud。这是本人关于本人的数据，风险可接受——但明确记录而非默认发出。领域数据、房源图片、成交价均不外流。
- 修复 agent 改代码只能开 PR

---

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

### 9.4 认证（待补）

公网可访问的 dashboard 需要认证。单用户场景下建议 **Azure Entra ID + MSAL**——Azure 原生、与已有的 Workload Identity 体系一致、且展示了企业级认证模式。后端用 FastAPI 的 JWT 依赖校验 token。此项当前设计中尚未细化。

---

## 10. 构建顺序（垂直切片）

**原则：先打通一条端到端细线，再逐步加粗。绝不横向铺。**

| 阶段 | 内容 | 产出 |
|---|---|---|
| **0** | 本地：Domain API → Valuation Agent → SQLite → 命令行输出 | 能跑通 |
| **1** | 接入维州政府数据 → 信号对账逻辑；Orchestrator + trace；FastAPI + 最简列表页 | 能看见矛盾 |
| **2** | **eval 框架 + golden set + precision@10** | ← 必须先于加 agent |
| **3** | Bicep 起 Azure 资源；容器化；部署 AKS；CI/CD 打通 | 有公网地址 |
| **4** | Langfuse 接入（第二 sink）+ 运行进度 SSE；邮件通知（ACS）| **可演示** |
| **5** | Research Agent（冲突驱动调研）| 核心亮点成型 |
| **6** | Acquisition schema 自愈 + demo 视频 | 第二亮点 |
| **7** | Quality Agent + Cost Agent + 消融实验 | 有数字可写 |
| **8** | 反馈闭环、KEDA 伸缩、README 打磨 | 收尾 |

**阶段 2 必须在加更多 agent 之前完成**——没有 eval 就加 agent 等于盲飞。

---

## 11. 仓库结构与命名

`packages/` 是库，`apps/` 是可部署单元。**隐喻只用在贴切的地方**——采集/筛选/呈现三个包用鸟的行为命名，基建和评估用平实命名，不强行凑。

```
bluebower/
├── README.md               ← 公开门面，英文（雇主读的是这个）
├── plans/                  ← design.md 等设计文档
├── packages/
│   ├── contracts/          Pydantic 模型 —— 一处定义四处复用的脊柱
│   ├── collector/          采集：Domain API、维州政府数据、归一化
│   ├── curator/            筛选：Triage、Research、Valuation（挑剔的那部分）
│   ├── bower/              呈现：digest 组装、紧迫度分级、邮件投递
│   ├── memory/             历史库、偏好、反馈、pgvector 检索
│   └── telemetry/          trace span、成本核算
├── apps/
│   ├── api/                FastAPI 后端
│   ├── worker/             Orchestrator + 队列消费者
│   └── web/                React SPA
├── eval/                   golden set、指标、消融实验
├── infra/                  Bicep、K8s manifests
└── .github/workflows/      CI/CD（含 prompt CI）
```

---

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

## 14. 待确认

### 14.1 阻塞项：Domain API 配额与增量查询（开工第一件事）

抓取频率提到每天 1–2 次后，配额成为硬约束。注册后需实测两件事：

1. **免费层的调用额度与限流**（公开文档未列出，看响应头）
2. **是否支持增量查询**——按 `listed_since` / 更新时间过滤
   - **支持** → 每轮只拉新增/变化，配额压力极小，2x/天可行
   - **不支持**（只能全量拉）→ 配额消耗 6 倍，大概率撑不住免费层，需缩小 suburb 范围、降频、或评估付费层

**此项决定频率上限，其余设计参数都要等它。**

3. 顺带确认：拍卖日期、inspection 时间字段是否可得（驱动 §5.2 的紧迫度判断与 §5.4 的关注提醒）

### 14.2 待深入讨论

- **决策条件（通知阈值 A / B、紧迫度定义、可比房源筛选规则）** —— 已确定结构，具体阈值待后续结合实际数据优化
- 抓取时段分布：澳洲中介多在周三/周四挂牌以配合周六看房，实际节奏需用 trace 数据验证后再决定是否做非均匀调度（**先做均匀 2x/天，勿过早优化**）

### 14.3 已澄清

- 维州政府数据为**季度发布**，与抓取周期无关——市场基线按季度更新即可，无需每轮拉取；但季度数据落地时需触发存量重评（见 §5.1）
