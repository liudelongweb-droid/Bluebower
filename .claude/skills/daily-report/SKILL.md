---
name: daily-report
description: Produce the project status report — what runs today, what is only written, and what is blocked on whom — as a published Artifact with diagrams. Use whenever the user asks for a 日报/周报, a status snapshot, an architecture-with-status picture, "现在还有什么没完成", or wants to see what happens to data after it arrives.
---

# 日报 / 现状图

产出物是**一张能点开看的 Artifact**，不是一段聊天回复。它回答同一个问题的三个面：

1. 数据进来之后，依次发生了什么（机制）
2. 每一步现在是**真在跑**、还是只写完了代码（状态）
3. 没完成的那些，各自卡在谁身上（阻塞方）

## 铁律：先核实，再写

**不要照抄 `TODO.md` 或上一份报告。** 它一定过期 —— 实测过期过的条目：

| 写着 | 实际 |
|---|---|
| PR 16 开着未合 | 已合 |
| `subscribeProgress` 零调用点 | 早就接在 `RunsPage.tsx` 里 |
| 「没配 Build Validation 策略」 | 更靠前一步：ADO 上 **一个 pipeline 都没建** |

每一条状态都要有当场查到的证据。查法见下面「取数」。查不到就写「未验证」，别写「已完成」。

## 状态只有三档，中间那档才是重点

    ● 在真实数据上跑过        —— 在那个库的真房源 / 真 span 上实际执行过
    ● 代码写完，没在真数据上跑过 —— 单测过了不算跑过
    ○ 没实现

**「通过了单元测试」与「跑过真实数据」必须分开。** 混成「已完成」是这份报告最容易犯、
也最没人能察觉的错：`acquisition_normalize` 的三条守卫有 12 条测试，但它一次也没读过
真实房源页面 —— 这两件事在读者做决策时含义完全不同。

箭头也编码状态：**实线 = 今天真的会走，虚线 = 设计里有、现在不走**。虚线尽头就是断口，
断口是这张图最有信息量的部分（摘要组装完但投递没做、反馈接上了但没人读）。

## 未完成的按「卡在什么上」分组，不按模块

模块分组产出的是一份任务清单，读者已经有了。按阻塞方分组才回答「我下一步该做什么」：

    你的操作      存房源页、在 ADO 建 pipeline、重排准则、浏览器眼检
    要花钱        消融实验（真外部调用）
    外部依赖      Domain API key、ADO service connection、ACS 资源

每一行写清楚**解锁什么** —— 「20+ 条房源」本身不是收益，「precision@10 脱离退化、
质量 agent 第一次真的说话」才是。

## 取数

`.env` 里的 `DATABASE_URL` 指向 Azure 的库，本机没有 docker（见 memory 里那条）。
读路径用 `bluebower_memory.create_pool`，**不要用裸 `asyncpg.connect`** —— DSN 里的
ssl 参数会让它报 `CantChangeRuntimeParamError`。脚本写在 scratchpad 里时
`load_dotenv()` 找不到项目 `.env`（它从脚本所在目录往上找），要显式传路径：

```python
from dotenv import dotenv_values

env = dotenv_values(pathlib.Path("c:/Users/liude/Downloads/project/bluebower/.env"))
pool = await create_pool(env["DATABASE_URL"])
```

Windows 上打中文要 `PYTHONIOENCODING=utf-8`，否则 cp1252 直接抛 `UnicodeEncodeError`。

一整轮的数字（这组查询就是报告里那条数字条）：

```sql
SELECT count(*) FROM listing;                                    -- 房源
SELECT count(*) FROM listing_valuation;                          -- 评过分
SELECT count(*) FROM listing_label WHERE fit IS NOT NULL;        -- 标注（golden set 大小）
SELECT count(*) FROM listing_label WHERE sold_price IS NOT NULL; -- 成交价
SELECT count(*) FROM criterion_assessment;                       -- 准则判定
SELECT count(*) FROM research_report;
SELECT count(*) FROM market_baseline;                             -- 市场基线（注意见下）
SELECT count(*) FROM trace_span;                                  -- 全部 span
SELECT count(*) FROM feedback;
SELECT count(*) FROM notification_state;                          -- 0 = 去重判据还没开始积累
SELECT count(*) FROM listing_embedding;                           -- 0 = §5.6 检索未实现
SELECT count(*) FROM eval_run;
SELECT name, value FROM eval_metric WHERE eval_run_id = (SELECT max(id) FROM eval_run);
-- 户型图那条链是否通（照片正常而户型图全 0 = 键路径错）
SELECT l.address,
       jsonb_array_length(COALESCE(s.floorplan_templates, '[]'::jsonb)) AS floorplans,
       jsonb_array_length(COALESCE(s.image_templates, '[]'::jsonb))     AS photos
FROM listing_snapshot s JOIN listing l ON l.id = s.listing_id;
```

⚠️ `market_baseline` 的行数会骗人：772 suburb × 5 季度 ≈ 3859 行是**真实 VPSR 数据**，
但 `parse_vpsr` 的调用点是 0 —— 数据能用，加载过程不可重现。报告里要写成两件事。

成本与节点分布直接用现成的：

```bash
uv run python scripts/cost_review.py --dry --days 90   # 每节点调用数/成本/缓存命中，不花钱
```

代码侧的状态查法：

```bash
# 路由表里哪些有调用点（8 条应当全部 ≥1）
for r in acquisition_normalize acquisition_repair triage research valuation \
         criterion_proposal quality_agent cost_agent; do
  echo -n "$r: "; grep -rn "ROUTES\[\"$r\"\]" --include=*.py packages apps eval scripts \
    | grep -v __pycache__ | wc -l
done

# 前端有没有界面入口（api.ts 里的函数在 .tsx 里被调用几次）
grep -rn "api\.<fn>\b" --include=*.tsx apps/web/src

# 每个包有没有测试
for p in bower contracts curator memory telemetry collector; do
  echo -n "$p: "; ls packages/$p/tests/*.py 2>/dev/null | wc -l; done

# ADO 上到底有没有 pipeline（YAML 存在 ≠ 门禁存在）
PAT=$(grep '^AZURE_DEVOPS_PAT=' .env | cut -d= -f2- | tr -d '\r\n')
AUTH=$(printf ':%s' "$PAT" | base64 -w0)
curl -s -H "Authorization: Basic $AUTH" \
  "https://dev.azure.com/DemoProjects2026/BlueBower/_apis/build/definitions?api-version=7.1"
```

## 画图

先读 `artifact-design`（必须）与 `artifact-diagramming`。要点：

- **一张图一个论点。** 采集 / 编排 / 产出与学习各一张，比一张全景图清楚得多。
  硬塞成一张的结果是每个盒子都缩到读不出字。
- **画机制，不画名字。** 值得画的是条件边与断口：入口路由跳过 divergence 直接进评分、
  valuation 回头要一次调研、摘要组装之后那条通往 ACS 的虚线。一排没有连线的方框
  等于把清单重排了一遍。
- **箭头要有标签**，且状态编码在整份报告里保持一致（三张图共用一个图例）。
- 手写 inline SVG，`viewBox` 定尺寸，状态类写在**页面样式里**而不是 `<svg>` 内部 ——
  这样它跟着明暗主题走。包在 `overflow-x: auto` 里，`min-width` 保证窄屏也不挤。

## 视觉沿用产品自己的 token

这份报告讲的就是那个看板，不该长成另一套视觉。从
[`apps/web/src/index.css`](../../../apps/web/src/index.css) 抄 token：

    --color-ink #1d1d1f   --color-ink-soft #6e6e73   --color-canvas #fbfbfd
    --color-hairline #d2d2d7   --color-accent #0071e3   --radius-card 18px
    --ease-fluid cubic-bezier(0.32, 0.72, 0, 1)   系统字体栈 + tabular-nums

**只扩展状态色，且与 accent 分开**：跑过 `#0f7b62` / 没跑过 `#9a6410` / 没实现用
虚线加 ink-soft（不用红色 —— 「没做」不是错误）。三个主题态都要给（`:root`、
`prefers-color-scheme` 下 `:root:not([data-theme="light"])`、`:root[data-theme="dark"]`）。

## 输出到哪

产出是**一个自包含的 HTML 文件**：inline CSS、手写 inline SVG、零外部请求。所以它同时
能落三个地方，源文件只有一份。

**1. 仓库里（默认，先做这个）**

```
document/status/YYYY-MM-DD-<名字>.html
```

双击就能看，不联网也能看。是否提交进 git 由仓库主人定 —— 它是一份带日期的快照，
留在历史里有价值，但每天一份会让 diff 变吵。

**2. Artifact（要给别人看链接时）**

`Artifact` 工具把它托管在 claude.ai 上，默认私有（只有本人能看，除页面里手动分享）。
好处是能直接发链接、能改完重新发布保持同一个 URL；坏处是它不在自己的域名下。
**同一个文件路径重新发布会更新同一个 URL**，换路径就是另一个 artifact。

**3. Azure Blob 静态站点（要挂在自己域名下时）**

`az` CLI 已装（2.89.0）。⚠️ **`$web` 容器是公开可读的** —— 这份报告含真实房源数量、
成本、指标，公开前要本人明确同意。有 SAS URL 时不需要登录：

```bash
# 用 SAS（推荐，不需要 az login；SAS 不要落进 git 或日志）
curl -X PUT -H "x-ms-blob-type: BlockBlob" -H "Content-Type: text/html; charset=utf-8" \
     --data-binary "@document/status/2026-08-17-pipeline-map.html" \
     "<容器 SAS URL>/2026-08-17-pipeline-map.html"

# 或者已 az login
az storage blob upload --account-name <acct> --container-name '$web' \
  --name status/2026-08-17.html --file document/status/2026-08-17-pipeline-map.html \
  --content-type "text/html; charset=utf-8" --overwrite
```

`--content-type` 不给的话浏览器会把它当附件下载，而不是渲染。

## 语言

**报告正文用中文**（它是给仓库主人看的，与 `document/design/` 同类），
代码标识符、路径、span 名保持原样。Artifact 的标题给一个**名字**而不是一句说明 ——
「从一页存档到一封摘要」而不是「BlueBower 系统现状报告」。

## 结尾必须写清楚

页脚交代三件事，否则这份报告三天后就没法判断它还准不准：

- 数字来自哪个库、哪天
- 代码状态对应哪个 commit / 哪个 PR 合入之后，以及有哪些 PR 还开着
- 「跑过真实数据」这个说法在这份报告里的准确含义
