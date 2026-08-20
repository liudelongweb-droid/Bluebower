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

**两个进程连库用两个账号**（迁移 0015/0016，详见 §8.4）：

```
backend-api    → bluebower_app   受限：只有 DML，RLS 限制在一个人的行上
agent-worker   → owner           跨用户是本职：找「谁有待办」、写系统级 span、peek 队列
迁移 / 脚本 / eval → owner
```

worker 连到受限账号会**直接拒绝启动**。这不是洁癖：它的第一步是跨用户地问「谁有待办」，
而受限角色在 RLS 下没绑归属时答案恒为「没有」——于是它每 2 秒查一次、每次空集、日志一片
祥和，队列里的活没人干。起不来是一行日志，安静地不干活是几小时后才发现。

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
- **数据库两个账号，对外那一面拿小的那个**（迁移 0015/0016）：owner 建表、跑迁移、给
  worker 与脚本用（它们跨用户是本职）；`bluebower_app` 只有 DML，且 RLS 把每条语句
  限制在一个人的行上。API 只拿后者的连接串，于是拿到 API 进程 ≠ 拿到所有人的数据。
  两处必须跨用户的读各开一扇写明白的门：登录用 SECURITY DEFINER 函数（那一刻还不
  知道你是谁），运维看板用 `trace_span_cross_user` 视图（名字刺眼是故意的）。
  口令不进版本库，由 `scripts/provision_db_roles.py` 注入并自检。
- 修复 agent 改代码只能开 PR

---
