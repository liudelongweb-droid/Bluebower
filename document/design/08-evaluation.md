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
