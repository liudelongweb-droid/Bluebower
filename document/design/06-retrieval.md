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
