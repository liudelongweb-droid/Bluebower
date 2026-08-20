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
  - **两层上限，问的是两个问题**：per-run 是失控保险（没有它，一次死循环能在一天内烧光额度
    而中途没有任何刹车）；per-user-per-day 是产品护栏。收藏即跑之后**每次收藏都是新的一轮**，
    per-run 对总量不再有任何约束——所以第二层不是冗余，它是那次改动的直接后果。
  - 配额窗口是 UTC 整日，不是滚动 24 小时：滚动窗口让用户永远说不清「我今天还能跑几套」，
    额度会随着昨天的花费一点点释放回来。
  - 花费能按人算的前提是 `trace_span.user_id`——它由一个包住整轮的 contextvar 写入
    （`llm.*` span 自己不知道属于谁，和 run_id 是同一个老问题）。没有那一列，日额度永远
    读到 0，护栏是装饰。
- **Agentic 部分**：读 trace 找浪费模式、设计降本实验、验证质量影响、提出路由策略变更
  - 例：「Valuation 从 Opus 5 降到 Sonnet 5，precision@10 从 0.71 → 0.69，成本降 40%」
- **可调杠杆**：模型选择、`effort` 等级、prompt caching 命中率、工具调用上限

> **贯穿原则：执行用确定性代码，优化用 agent。** 预算熔断、指标计算、信号差值计算是代码；成本优化、根因诊断、矛盾解释是 agent。

---
