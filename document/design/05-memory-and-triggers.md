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

**两个 debounce，窗口不同，因为撤销的形态不同。** 偏好编辑是权重滑块，拖一次产生十几次
变更，所以失效查询里有 `changed_at < now() - 10 minutes`；收藏是一次动作，收错了几秒内就
会取消，所以队列有 20 秒的投递延迟（`DELIVERY_DELAY`）。没有后者，一次点岔的收藏立刻变成
一整条流水线（triage + research + valuation，实测约 $0.20），而用户的意图在 5 秒后就撤销了。

撤销走两条路，因为消息可能丢：取消收藏时 API **删掉待投递的队列行**（20 秒内点掉就一分钱
不花），而 worker 取到工作项后**再核一次这条房源是否仍被收藏**——「候选 = 收藏」是这条
流水线的定义，不该有一条绕过它的路。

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

**成交事实来自已售页面本身**（§2.1）。REA 把成交价放在与要价同一个 `price.display` 里，
只有 `__typename` 是 `SoldPrice` —— 照在售的读法读，成交价会被当成要价存进快照，
然后进硬过滤的预算判断、进 divergence、进 value_score，而 eval 的
`realised_premium = (sold − asking)/asking` 因为分子分母同源恒等于 0。**全程不报错。**

所以已售房源的 `asking_price` 记 NULL，成交价与成交日期落在 `listing.sold_price` /
`sold_at`（观察到的市场事实，与 `listing_label.sold_price` 那个人工标注列刻意分开）。
eval 取的是**评分当时那份快照**的要价（`JOIN listing_snapshot ON id = v.listing_snapshot_id`），
所以这条链要成立有个前提：**必须在它还在售的时候见过它**。初次见面就已售的房源永远
拿不到要价——那不是没实现，是数据源里没有；它们的用途是 §5.3 的可比房源，不是候选。

**两条 lane 对「什么是候选」的定义必须一致。** 失效查询一直查「还收藏着 + 还在售」，
而增量 lane 此前只查了收藏，于是收藏一套已售房源会照跑一整条流水线（约 $0.20，
评一套买不到的房子）。现在两边都走 `Repo.still_candidates()`。

`status != 'still_listed'` 的房源排除出重评集合，这能一次性砍掉一大批。但「永久」有三个限定：

1. **只从重评集合排除，不删数据。** §5.4 的成交价是检验 `value_score` 的真实标签、自动积累——sold 房源是 eval 体系里最珍贵的数据。
2. **`RELISTED` 会回来。** 重新上架时 `listing_snapshot_id` 变化使旧评分自动失效，它以「实质上的 NEW」重新进入。
3. **withdrawn ≠ sold。** withdrawn 常在数周后重新挂牌（试水价失败），只有 sold 是真结束。

##### 5.1.4 失效查询

**候选 = 这个人当前收藏着的房源**，不是 `listing` 表里的全部。这一条是随浏览器扩展
加上的，它推翻了原设计的一个前提：§3.1 设想的采集是 collector 按搜索条件去拉房源，
**系统决定什么进库**，于是「在 listing 表里」与「是候选」是同一件事。扩展把前提反了
过来——进库的是用户**浏览过的一切**，而浏览是探索性的，扫一眼不等于愿意为它花一次
triage + research + valuation。实测一天的正常使用攒下 13 条候选，其中只有 1 条是真收
藏的。收藏是明确意图，所以它就是候选集的定义；取消收藏的（`status = 'removed'`）也
排除——那正是「我不要这条了」。

**并且是「这一轮属于的那个人」收藏的。** 下面 SQL 里 `$4` 出现四次（`favorite`、
`user_preference`、`criterion_set`，以及结尾 join 的 `listing_valuation`），**每一处漏掉都
不报错，只是悄悄地错**：漏在 `favorite` 上是拿 A 的偏好去评 B 收藏的房子；漏在偏好或准则
上是用别人的尺子；漏在估值上最隐蔽——A 评过的房源会让 B 看起来「不 stale」，于是 B 永远
拿不到自己的分数，而全程没有任何一处异常。数据库层的兜底见 §8.4 的行级安全。

```sql
WITH inputs AS (
  SELECT l.id AS listing_id,
         p.changed_at   AS pref_at,
         b.published_at AS baseline_at,
         r.changed_at   AS rubric_at,
         c.changed_at   AS criteria_at,
         s.snapshot_at  AS listing_at
  FROM listing l
  JOIN latest_snapshot s ON s.listing_id = l.id
  LEFT JOIN market_baseline b
         ON b.suburb = l.suburb AND b.property_type = l.property_type
  -- 偏好与准则取**这个用户的**最新一版；rubric 共享（估值方法由运维调、按版本做
  -- eval 归因）。准则是 LEFT JOIN 而非 CROSS JOIN —— 没配准则是合法状态，用
  -- CROSS JOIN 会让整张失效表变空，表现是「worker 每次都说没有候选」而不报错。
  CROSS JOIN LATERAL (SELECT changed_at FROM user_preference
                       WHERE user_id = $4 ORDER BY version DESC LIMIT 1) p
  CROSS JOIN LATERAL (SELECT changed_at FROM valuation_rubric
                       ORDER BY changed_at DESC LIMIT 1) r
  LEFT  JOIN LATERAL (SELECT changed_at FROM criterion_set
                       WHERE user_id = $4 ORDER BY version DESC LIMIT 1) c ON TRUE
  JOIN favorite fav ON fav.listing_id = l.id                -- ③ 候选 = 收藏
                   AND fav.status = 'active' AND fav.user_id = $4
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

---

### 5.5' 自然语言反馈的五个去处

你在看板上写下一句话——「太靠主干道」，或者「后院朝北，下午一直有光」。
**拓扑图与提案的交互稿：[`assets/feedback-loop.html`](assets/feedback-loop.html)**（浏览器打开）。

⚠️ 这一节此前写的是「解析 → **更新偏好配置** → 下轮生效」。那个说法不成立：
**凡是会永久改变系统的路径，产物都是提案，写入是另一条由人触发的路**——与两个 meta agent
（§3.5 / §3.6）同一个形状，理由也相同。

|  | 软（进加权，可补偿） | 硬（不进加权，不可补偿） |
|---|---|---|
| `skipped` 主题 | 扣分准则 —— 排后面，仍在看板上 | `negative_constraints` —— 调研查到即 `DISQUALIFIED` |
| `liked` 主题 | 加分准则 —— **常常是新增的维度** | `veto` 准则 —— 没有就不进候选（§4 `Criterion.veto`） |

第五条是权重：由 fit 打分驱动，产出**一个新排序**（不是直接写权重——权重由排序经 ROC 推导，
绕过排序去写会让界面显示的顺序与实际权重对不上）。回测是**免费**的：`criterion_assessment`
逐条存着判定，换个排序重算 `aggregate_fit` 是纯算术，一次模型调用都不需要。

**正负不是镜像。** 拒绝的理由通常在收窄一个已有维度（预算、位置、噪音——你已经写下来了）；
认可的理由更常暴露**一个准则集里根本没有的维度**——你一直在用它判断，却从没写下来，
于是此前每一次排序都没有它。所以正向提案的标题直接点破这一点。

**软硬之分只有用户知道。** 「太靠主干道」是「我不喜欢」还是「我绝对不要」，
系统分不出来——所以提案把两个版本都摆出来，不替他选。硬的那一版存在的理由见
`Criterion.veto`：线性加权隐含「准则之间可互相补偿」，而有些准则不是这样。

**门槛：同一主题重复 ≥ 3 次才提案。** 同 §3.5 的 `MIN_SAMPLE`——样本不足时让模型解释，
它一定能编出一段听起来很有道理的话，而那段话会被当成洞察。宁可漏掉一条真模式。

**检索（§5.6）是这五条之外的第六种去处，也是唯一不需要批准的**：它什么都不改，
只在这一次评分里把相似的历史理由（正负都有）作为证据拼进 prompt，因此只撬动得动
`semantic` 准则的判定——确定性判定是代码算的，检索一个字也动不了。
