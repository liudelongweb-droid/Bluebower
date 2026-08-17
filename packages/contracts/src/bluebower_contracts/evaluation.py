"""人工标签 —— eval 的地面真相。design.md §7。

## 两轴的标签来源不同，这不是不对称，是它们本来就不同

    fit     「这套房子多符合我的偏好」   只有你知道      1–10 主观评分
    value   「这个价格合不合理」         市场最终裁决    成交价，客观

让人凭感觉给 value 打 1–10 是把它当成了偏好，而它不是：你在这一轴上手里的
私有信息最少。反过来，让模型给 value 打标签更糟 —— `value_score` 本来就是
模型产出的，标签也归模型，`precision_at_10_value` 测的就是模型与自己一致，
它会很高、很稳、且毫无信息。

所以 value 的标签是**房子最终卖了多少钱**。它不是一个评分，是一个数字。

⚠️ **它不能自动回填。** 维州政府只发布 suburb 中位价，不发布逐笔成交
（见 `document/design/01-data-sources.md`）—— 所以现在是房子成交后手工录入
一个数。这个口子留在这里，等有了逐笔数据源再接。

## 为什么标签要带版本

fit 标签是「多符合**我的**偏好」，而偏好会变。你调了预算、加了一条准则之后，
半年前那条 fit=5 未必还成立 —— 它评的是当时的你。记下标注当时的
`preference_version` 与 `criterion_set_version`，看板才能把「标过」和
「标过但已经过期」分开，而 eval 才能知道自己在拿什么年代的标签评什么年代的分。

一个布尔的「已 review」表达不了这件事。
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from ._schema import SERIALIZED_DEFAULTS_REQUIRED

FIT_MIN, FIT_MAX = 1, 10
"""fit 的档位。

## 为什么是 10 而不是 5，也不是 100

刻度粗细**只影响一件事：并列多不多**。Spearman 第一步就把分数换成秩，数值
全部丢掉 —— 所以「范围太小」在数学上精确等于「并列太多」，没有别的含义。

  5 档   并列多。golden set 涨到 30 条时每档挤六套，分辨率被吃掉一大半
  10 档  评分量表的可复现性在 7–10 档之间最好
  100 档 **更糟**。你今天写 72、75、78，两周后重标会写 68、80、73 ——
         秩变了，而 Spearman 只看秩。那些「多出来的区分度」全是噪音，
         但指标会把它当信号，每次重标都跳一下

## 锚点在偶数档

    10  一定去看，马上约          4  大概不看
     8  想去看                    2  绝不看
     6  会看一眼

奇数档是「介于两者之间」。**不给每一档都编一句话**是刻意的：十句互相分不清的
描述比五句清楚的更难用，而人本来就是先落到锚点、再微调一格。
"""

FIT_RELEVANT = 8
"""≥8 算「相关」—— precision@k 的分子数的就是它。对应「想去看」及以上。

⚠️ **改这个常量等于换了指标定义**，历史数据点从那一刻起不再可比。
从 5 档迁到 10 档时它从 4 变成 8 —— 两者锚在同一句话（「想去看」）上，
所以迁移前后的相关集合不变，`precision@k` 的历史点仍然可比。
"""


class ValueState(StrEnum):
    """value_score 的**认识论地位**。design.md §7。

    卡片上有两台状态机，它们正交、不该合并：

        LabelState   fit 轴 —— 你标了没有、标的还算不算数        3 态
        ValueState   value 轴 —— 这个分数被验证了没有            5 态

    fit 的真相来自你，value 的真相来自市场，两者的进度互不相干：一套你早就
    评过 5 分的房子可能一年都不卖，而一套你根本没看过的房子可能上周就成交了。

    ## 为什么 value 轴需要五档而不是「已验证 / 未验证」

    因为「未验证」里混着四种完全不同的处境，而它们要求的动作不同：

        CONJECTURE       还在市场上          等着，以后会揭晓
        UNDER_OFFER      价格已定未公开      等着，很快揭晓
        AWAITING_PRICE   已成交、没录价      ← **只有这一档要你动手**
        UNVERIFIABLE     已撤下              永远不会揭晓，别再等了

    ⚠️ `UNVERIFIABLE` 最容易被漏掉，而漏掉它的代价是它会伪装成 `CONJECTURE` ——
    「推测」隐含「以后会知道对不对」，而撤下的房源永远不会。那条断言会一直挂在
    看板上等一个不会到来的裁决。
    """

    CONJECTURE = "conjecture"
    """还在市场上。`value_score` 是一个**未经验证的断言** —— 没有任何东西测过它。

    这一档里模型自己的 `confidence` 是关于这个数字可靠性的全部信息，
    所以卡片应当把两者一起显示。
    """
    UNDER_OFFER = "under_offer"
    """已接受报价。价格已定但未公开，仍然无法验证。"""
    AWAITING_PRICE = "awaiting_price"
    """已成交但没录成交价。**唯一需要用户动作的一档**，界面上要与其余四档区分开。

    ⚠️ 录入只能手工：维州政府只发布 suburb 中位价，不发布逐笔成交。
    """
    VERIFIED = "verified"
    """已成交且录了成交价 —— 这一档才有地面真相，也只有它进 value 轴的指标。"""
    UNVERIFIABLE = "unverifiable"
    """已撤下 / 流拍。它不会再成交，所以那个 `value_score` 永远不会被裁决。

    与 `CONJECTURE` 分开是本枚举最重要的一条边：两者都「没有真相」，
    但一个在等，一个等不到。
    """


def value_state(listing_status: str, sold_price: int | None) -> ValueState:
    """由房源状态 + 有没有录成交价推出 value 轴的状态。

    **纯函数，且住在契约层** —— 前端与 API 都用它，规则只有一份。判定写在
    React 组件里会让「这个分数验证了没有」变成一个界面细节，而它是一条领域事实。

    ⚠️ **成交价优先于房源状态。** 状态来自采集（会滞后、会漏），而录进来的价格
    是人给出的断言。一套显示 withdrawn 却有成交价的房源多半是场外成交了 ——
    相信那个数字，而不是相信爬来的状态。
    """
    if sold_price is not None:
        return ValueState.VERIFIED
    if listing_status == "sold":
        return ValueState.AWAITING_PRICE
    if listing_status == "under_offer":
        return ValueState.UNDER_OFFER
    if listing_status == "withdrawn":
        return ValueState.UNVERIFIABLE
    return ValueState.CONJECTURE


class LabelState(StrEnum):
    """卡片上显示的评定状态。**由服务端算**，不在前端镜像一份 ——
    它依赖「当前偏好版本」，而那是服务端才有的事实。"""

    UNLABELLED = "unlabelled"
    """没标过。"""
    CURRENT = "current"
    """标过，且标注之后偏好与准则都没变过。"""
    STALE = "stale"
    """标过，但偏好或准则之后变了 —— 这条标签评的是当时的你，可能已经不作数。

    这一档是整个状态机存在的理由。没有它，一次偏好调整会让所有旧标签静默地
    继续参与指标，而指标看起来完全正常。
    """


class ListingLabel(BaseModel):
    """一套房源上的人工标签。每套至多一条（覆盖式更新，不做历史）。

    **不做 append-only**：这里记的是「你现在怎么看这套房子」，不是一条需要
    审计的决策流水。真要回溯，`labelled_at` 与两个版本号已经说明了它属于哪个
    时期；保留历次修改只会让「当前标签是哪条」变成一个需要查询的问题。
    """

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    listing_id: str
    fit: int | None = Field(default=None, ge=FIT_MIN, le=FIT_MAX)
    """1–10。`None` = 这一轴还没标。**不是 0** —— 0 会让「没标」在算术里变成
    「最差」，而那正是 `Verdict.UNKNOWN` 一直在防的错。"""

    sold_price: int | None = Field(default=None, gt=0)
    """真实成交价（AUD）。`None` = 还没卖 / 还没录。

    这是 value 轴的地面真相。与 `asking_price` 一起构成「挂牌价定得对不对」的
    唯一客观裁决 —— 见 `eval.harness` 里 realised premium 的算法。
    """

    note: str | None = None
    """给你自己看的判断依据。**允许中文** —— 它不进 prompt。"""

    labelled_at: datetime
    preference_version: int | None = None
    criterion_set_version: int | None = None
    """标注当时的版本。见模块 docstring：它们决定这条标签是 `CURRENT` 还是 `STALE`。"""

    def state(self, preference_version: int, criterion_set_version: int | None) -> LabelState:
        """与当前版本比，得出卡片上显示的状态。

        两个版本号里**任意一个**变了就算过期：改预算（偏好）与改准则都会移动
        fit_score，也都可能让你对同一套房子的判断改变。
        """
        if self.fit is None:
            return LabelState.UNLABELLED
        if self.preference_version != preference_version:
            return LabelState.STALE
        if self.criterion_set_version != criterion_set_version:
            return LabelState.STALE
        return LabelState.CURRENT
