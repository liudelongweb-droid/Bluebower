"""历史反馈检索的契约。design.md §5.6，消融臂 `no_feedback_history`。

## 要回答的问题

「**这套房命中了我过去拒绝的理由**」。Valuation 看得到这套房子的全部事实，看不到
你去年对着一套很像的房子写过「地太小了」—— 而后者往往才是这次判断的关键。

## 基线为什么是全文检索，而不是 pg_trgm

原计划是 `pg_trgm` 的三元组相似度（零凭据、零模型）。实测这条路在 Azure Database
for PostgreSQL 上走不通：

    extension "pg_trgm" is not allow-listed for users in Azure Database for PostgreSQL

放开它要去门户改 `azure.extensions` 服务器参数 —— 也就是说这条「零凭据」的基线
其实带着一个基础设施前提，而那正是它想避开的东西。

Postgres **自带**的全文检索没有这个前提：`to_tsvector` / `ts_rank` 属于核心，
不需要任何扩展、任何凭据、任何门户操作。所以基线改走它。

⚠️ **这是一个弱信号，而且我们知道它弱。** 两份中介文案共享大量套话
（"stunning"、"family home"、"entertainer's kitchen"），词面重合度因此天然偏高，
排出来的「最相似」未必真的相似。这不是缺陷，是基线的定义：它存在的意义是让
`no_feedback_history` 那一臂**跑得出第一组数字**，从而回答「检索式反馈上下文到底
有没有用」。§5.6 的 embedding 版本（要 Azure OpenAI 凭据）只有在这组数字证明
这条路有用之后才值得做。

## 语言

`reason` 是用户原话（多半是中文），而它会进 Valuation 的 prompt —— 这是 CLAUDE.md
语言规则的一个真实例外，且是刻意的：翻译一遍就等于让模型去解释一句我们改写过的
话，而**用户到底怎么说的**正是这条上下文的全部价值。同一条理由已经原样进过
主题归纳的 prompt（见 `bluebower_contracts.induction`）。
"""

from __future__ import annotations

from pydantic import BaseModel

from .notification import FeedbackVerdict

MAX_ECHOES = 4
"""一套房最多带几条历史反馈进 prompt。

上限不是为了省 token（几条短句而已），是为了**不让弱信号压过强证据**：检索出
八条相关性递减的旧评论堆在 prompt 里，模型会开始拿它们当主要依据，而这套房子
自己的调研与市场基线才是。四条已经足够让「你反复说过这件事」显形。
"""


class FeedbackEcho(BaseModel):
    """一条被检索出来的历史反馈，连同它属于哪套房。

    带地址不是装饰：模型要能写出「你对 12 Smith St 说过同样的话」，而不是
    「你以前说过类似的话」—— 后者用户无从核对。
    """

    listing_id: str
    address: str
    verdict: FeedbackVerdict
    reason: str
    """用户原话，**原文**。见模块 docstring 关于语言的那一段。"""
    similarity: float
    """检索得分（`ts_rank`）。

    **一起带进 prompt**，因为它是这条上下文的置信度：0.9 的「很像」与 0.02 的
    「勉强算像」放在一起读是两回事，而只看理由本身分不出来。分数低的那几条
    模型应当当作弱线索 —— prompt 里明说了这一点。
    """
