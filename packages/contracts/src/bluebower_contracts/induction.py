"""反馈主题归纳 —— 一堆自由文本的理由，变成几条可以被提案的主题。design.md §5.5。

## 为什么归纳这一步单独存在

`feedback.reason` 是用户随手写下的一句话（「地太小了」「装修好看，土地面积合适」）。
它对**这一套**房子有意义，对系统没有：没有任何一条准则会因为它改变。此前这些句子
只是躺在表里，等着 §5.6 的 embedding 把它们变成检索上下文 —— 而那条路要 Azure 凭据、
要重 embed、要向量索引，代价远大于「把十几句话读一遍，看看哪几句在说同一件事」。

归纳走的是后一条：**一次结构化调用**，几十条短句一起进去，主题列表出来。
不聚类、不 embedding、不建索引 —— 几十条短句的规模下，聚类的调参成本高过它省下的
模型调用，而模型本来就擅长「这三句是不是在说同一件事」。

## 三道锁，理由各不相同

    quotes 必须逐字来自输入   模型改写过的句子无法回溯到那次反馈（curator 侧校验）
    一条理由只数一次          同一句话里切出三段不是「说过三次」（同上）
    occurrences 由代码数      `len(quotes)`，不采信模型报的数字
    低于 MIN_OCCURRENCES 不许带提案   ← 本模块的校验器

第三道是照抄 `QualityReview` 那道锁的形状（`insufficient_data` 不许带
`proposed_change`），理由也是同一个：**样本不足时模型一定能编出一段听起来很有
道理的话**。一次「你好像不喜欢老房子」的提案，背后可能只是一条关于某一套房子的
随口评论；而它会以「系统学到的东西」的姿态出现在准则页顶部，被接受、被保存、
从此参与每一套房源的打分。

## 归纳的产物是提案，写入是另一条由人触发的路

这与 §3.5 的 Quality Agent 是同一条界线，且这里同样不靠自觉：归纳模块拿不到
`Repo`，它写不了库。用户点「Add as criterion」之后，那一条以**未保存的草稿行**
落进准则编辑器，随整集 `PUT /criteria` 一起保存 —— 与自由输入框解构出来的提案
走完全相同的一条路。

## 语言

`theme` 是**英文**：它显示在看板上，并且原样喂给 `/criteria/propose` 的 prompt。
`quotes` 是**用户原话，保持原文**（多半是中文）—— 它们不是指令，是待解构的输入
与回显给用户的凭据，与自由输入框里那句话的地位完全相同。
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, computed_field, model_validator

from ._schema import SERIALIZED_DEFAULTS_REQUIRED
from .criteria import CriterionProposal
from .notification import FeedbackVerdict

MIN_OCCURRENCES = 3
"""一个主题至少被说过这么多次，才配得上一条提案。

3 不是统计门槛（那要多得多），是「不再是一次性评论」的下限：同一件事说过两次
可能是同一套房子的两条反馈，说过三次才开始像一个稳定的偏好。

⚠️ 这个常量同时是**要不要调模型**的下限：手上总共不到 3 条带理由的反馈时，
没有任何主题可能达标，那次调用的产物必然是一份被校验器全部拦下的提案。
见 `bluebower_curator.induction.insufficient`。
"""

MAX_QUOTES = 6
"""一条主题最多回显几句原话。

原话是这张卡片的全部说服力所在 —— 「你说过三次地太小」比「你似乎在意土地面积」
强得多。但十几句同义的话堆在卡片上只会把它变成一段没人读的文本，而前三句已经
把「这不是我编的」这件事说清楚了。
"""


class FeedbackNote(BaseModel):
    """一条带理由的反馈 —— 归纳的输入单元。

    **不带房源地址。** 归纳要回答的是「我反复在说什么」，而不是「这套房子怎么样」；
    把地址给模型，它会开始按房源分组（那是看板已经在做的事），而不是按理由分组。
    `listing_id` 留着是为了让卡片上的每一句原话都能点回那套房子。
    """

    listing_id: str
    verdict: FeedbackVerdict
    reason: str
    """用户原话，**保持原文**。空理由的反馈不会走到这里（读取时就滤掉了）。"""
    created_at: str
    """ISO 8601。给模型看日期是为了让它能说「最近三次都在说这个」，
    而不是把半年前的一句话与上周的一句话等量齐观。"""


class InducedTheme(BaseModel):
    """模型从一堆理由里读出来的一条主题。**模型只做归类，不做计数、不做判断。**"""

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    theme_key: str = Field(min_length=1, max_length=64)
    """稳定标识，snake_case，**英文**。`small_land`、`renovation_quality`。

    ⚠️ 它是「别再提这条」能持久的唯一依据（`dismissed_theme.theme_key`），而它
    由模型生成 —— 也就是说它**只是尽量稳定，不是保证稳定**。同一批理由第二次
    归纳可能给出 `land_too_small` 而不是 `small_land`，那时被忽略过的主题会再冒
    出来一次。这是已知的代价：另一条路是把 key 定成理由原文的哈希，那样连
    「改了一个字的同一句话」都算新主题，只会更糟。
    """
    theme: str = Field(min_length=1)
    """人话版本，**英文**，显示在卡片标题上并原样进 `/criteria/propose`。"""
    verdict: FeedbackVerdict
    """这条主题是从哪个方向的反馈里读出来的。**一条主题只属于一个方向** ——
    「土地面积」同时出现在喜欢与跳过里时，那是两条主题，因为它们指向的动作不同。"""
    quotes: list[str] = Field(min_length=1, max_length=MAX_QUOTES)
    """支撑这条主题的**原话，逐字**。改写过的句子会被 curator 侧的核对拦下。

    ⚠️ **一条理由最多出现一次。** 核对（`bluebower_curator.induction.verified`）
    会把命中同一条理由的第二段引文丢掉 —— 否则从「非常好的位置，好看的装修，
    土地面积也够」里切出三段就成了「你说过三次」，而那句话只被说过一次。
    """

    @computed_field  # type: ignore[prop-decorator]
    @property
    def occurrences(self) -> int:
        """说过几次 —— **不同理由的条数**。

        由代码数 `quotes`，不采信模型报的数字。「Numeric work stays in code」在
        这里是有实际后果的：这个数直接决定 `MIN_OCCURRENCES` 那道锁开不开，
        让模型自己报等于让它自己决定要不要被约束。

        数引文条数等于数理由条数，靠的是核对那一步保证「一条理由只贡献一条引文」
        （见 `quotes`）。两者的一致性在那里维持，不在这里。
        """
        return len(self.quotes)


class ThemeInduction(BaseModel):
    """一次归纳调用的完整产物。`output_format` 就是它。"""

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    themes: list[InducedTheme] = Field(default_factory=list[InducedTheme])
    """**允许为空**：十条理由各说各的，正确答案就是「还看不出主题」。
    逼模型凑出三条主题，凑出来的那两条会长得和真的一模一样。"""


class ThemeProposal(BaseModel):
    """一条主题 + 它能变成的准则。`GET /criteria/suggestions` 返回的就是这个。

    **不落库。** 与 `CriterionProposal` 完全同一个地位：用户看过、可以忽略、
    接受之后才作为草稿行进入编辑器。
    """

    model_config = SERIALIZED_DEFAULTS_REQUIRED

    theme: InducedTheme
    proposal: CriterionProposal | None = None
    """把主题喂给 `/criteria/propose` 得到的东西。

    `None` 有两种来路，前端要分开显示：**没达到门槛所以根本没去问**（下面的
    校验器保证的就是这一种），以及 `CriterionProposal.rejection_reason` ——
    问了，模型说这条判不了。后者不是 `None`，它是一份带拒绝理由的提案。
    """

    @computed_field  # type: ignore[prop-decorator]
    @property
    def key(self) -> str:
        """忽略这条主题时要回传的键。**由服务端算好，前端原样回传。**

        让前端自己拼 `verdict + ":" + theme_key` 是可以的，代价是归一化规则
        （大小写、连字符）会有第二份实现，而两份不一致的症状是「点了忽略，
        刷新之后它又回来了」—— 没有报错，只是那个按钮看起来失灵。
        """
        return dismissal_key(self.theme)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def actionable(self) -> bool:
        """够格给出一个可以点的按钮吗。前端据此决定这张卡长什么样。"""
        return self.proposal is not None and self.proposal.criterion is not None

    @model_validator(mode="after")
    def _below_threshold_carries_no_proposal(self) -> ThemeProposal:
        """**说过不到三次的主题，不许带提案。**

        照抄 `QualityReview` 上「`insufficient_data` 不许带 `proposed_change`」
        那道锁 —— 连理由都一样：证据不足时模型给出的建议看起来与证据充分时
        毫无区别，而这里的建议会变成一条参与所有房源打分的准则。

        锁在契约层而不是在调用方，是因为调用方会有第二个、第三个（API 一条、
        以后的定时归纳一条），而「记得先判断次数」这种要求漏掉一次不会有任何
        反应 —— 提案照样返回，只是它建立在一句随口的评论上。
        """
        if self.theme.occurrences < MIN_OCCURRENCES and self.proposal is not None:
            raise ValueError(
                f"theme {self.theme.theme_key!r} was said {self.theme.occurrences} time(s), "
                f"below MIN_OCCURRENCES={MIN_OCCURRENCES} — it must not carry a proposal"
            )
        return self


_SLUG = re.compile(r"[^a-z0-9]+")


def dismissal_key(theme: InducedTheme) -> str:
    """`dismissed_theme` 里存的那个键。**方向是键的一部分。**

    「土地面积」在喜欢和跳过两个方向上是两条主题，忽略掉负向那条不该连带把
    正向那条也一起消掉 —— 它们指向的动作根本不同（一条是加门槛，一条是补一个
    缺失的维度）。

    归一化到 `[a-z0-9_]` 是因为这个值要参与相等比较：模型偶尔会给出
    `Small Land` 或 `small-land`，那些应当与 `small_land` 是同一条。
    """
    slug = _SLUG.sub("_", theme.theme_key.strip().lower()).strip("_")
    return f"{theme.verdict.value}:{slug}"
