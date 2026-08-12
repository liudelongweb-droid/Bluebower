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
