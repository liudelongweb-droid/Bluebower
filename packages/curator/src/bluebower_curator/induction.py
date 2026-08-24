"""主题归纳 —— 一堆随手写下的理由，读成几条主题。design.md §5.5。

**一次结构化调用，不聚类、不 embedding。** 几十条短句的规模下，聚类的调参成本
高过它省下的那一次调用，而「这三句是不是在说同一件事」本来就是模型比 k-means
做得好的判断。§5.6 的向量检索是另一件事（那条路要凭据、要重 embed、要索引），
它回答的是「这套房命中了我过去拒绝的理由」，不是「我反复在说什么」。

## 这个模块拿不到 Repo

与 `review_quality()` 完全同一个形状，理由也一样：产物是**提案**，写入是另一条
由人触发的路。这不是靠自觉 —— 函数签名里没有连接、没有仓储，它写不了库。
调用方（API 的 `GET /criteria/suggestions`）拿到主题之后自己决定要不要往下走。

## 两道锁在模型之前，一道在模型之后

    调用前   带理由的反馈不足 MIN_OCCURRENCES 条 ⇒ 不调模型（`insufficient_feedback`）
    调用前   全是同一个方向 ⇒ 照常调（那是真实状态，不是错误）
    调用后   quotes 必须逐字来自输入，且一条理由只能数一次（`verified`）

第三道挡的是这条路最隐蔽的失败方式：模型把「地太小了」和「房龄太老了」总结成
一句更顺口的「对房子的基本条件不满意」，然后把它当成原话放进 quotes。卡片上
于是出现一句用户从没说过的话，而它看起来完全像是用户说的 —— 提案的全部说服力
（「你说过三次」）在那一刻变成了伪造的。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from bluebower_contracts import (
    MIN_OCCURRENCES,
    FeedbackNote,
    InducedTheme,
    ThemeInduction,
)
from bluebower_telemetry import CACHE_TTL_1H, ROUTES, InstrumentedAnthropic

log = logging.getLogger(__name__)


def insufficient_feedback(notes: Sequence[FeedbackNote]) -> bool:
    """要不要在调模型之前就停下来。

    **门槛不是拍脑袋定的，是从 `MIN_OCCURRENCES` 推出来的**：一条主题至少要被
    说过 3 次才配得上提案，那么手上总共不到 3 条带理由的反馈时，无论模型归纳出
    什么，`ThemeProposal` 的校验器都会把提案全部拦下。那次调用的产物必然是一份
    什么都不能点的卡片列表 —— 于是不调。

    与 `quality.insufficient` 的差别在于返回什么：那边要返回一个能展示的结论
    （「样本太小」本身就是 Quality Agent 的一种回答），这边空手而归就是正确的
    界面状态 —— 准则页顶部什么都不显示。
    """
    return len(notes) < MIN_OCCURRENCES


_SYSTEM = """You read a home buyer's own notes about properties they liked or
skipped, and group them into themes.

## What a theme is

A theme is one thing the buyer keeps reacting to — land size, renovation
quality, the age of the building, noise. It is **not** a summary of one note,
and it is not a category you think a buyer ought to care about. If three notes
say the land was too small, that is a theme. If one note mentions a pool, that
is one note; report it as its own theme with its one quote and let the code
decide it is too thin to act on.

## Quotes are verbatim, and this matters more than it looks

Every quote must be **the buyer's own words, character for character**, copied
from the notes you were given. Do not translate, tidy, rephrase, or merge two
notes into one sentence. The buyer sees these quotes next to the theme, and
their whole purpose is to let them check your grouping against what they
actually wrote. A polished paraphrase presented as their own words is worse
than no theme at all — it reads exactly like a real quote.

**Copy each note in full**, even when only part of it is about this theme. One
note often mentions three things ("great location, nice renovation, and enough
land"); it belongs under all three themes, quoted whole each time. The
surrounding words are what let the buyer recognise which note it was.

One quote per note. Quoting the same note twice does not make a theme stronger
— what counts is how many separate times the buyer said it.

Quotes stay in whatever language they were written in. `theme` and `theme_key`
are **English**: they are shown in the interface and fed into the criterion
proposer.

## liked and skipped are different questions, never the same theme

    skipped   what ruled a property out. Usually points straight at a criterion
              — a floor, a ceiling, a zone.
    liked     what pulled the buyer toward it. This one much more often means
              the criterion set is **missing a dimension** entirely: they keep
              saying the renovation looked good, and nothing in their criteria
              mentions condition at all.

So a theme belongs to exactly one verdict. If land size shows up in both, that
is two themes — they lead to two different actions.

## theme_key

Short snake_case, English, descriptive of the theme rather than of one note:
`small_land`, `renovation_quality`, `building_age`. The buyer can dismiss a
theme permanently and that dismissal is stored under this key, so keep it the
obvious name for the idea — not a clever one.

## Returning nothing is a real answer

If the notes genuinely do not group — ten notes about ten different things —
return an empty list. Do not manufacture themes to fill the response. A theme
invented to look useful is indistinguishable from a real one on the card, and
it will be turned into a criterion that scores every property the buyer sees.
"""


def _user_prompt(notes: Sequence[FeedbackNote]) -> str:
    """把理由排成一份可读的清单。**按方向分组**，因为两个方向问的是两个问题。

    带上日期是为了让模型能分辨「最近三次都在说这个」与「半年前说过一次」；
    不带地址是为了不让它按房源分组（那是看板已经在做的事）。
    """
    blocks: list[str] = []
    for verdict in ("liked", "skipped"):
        lines = [f"- [{n.created_at[:10]}] {n.reason}" for n in notes if n.verdict.value == verdict]
        body = "\n".join(lines) if lines else "(none)"
        blocks.append(f"## Notes on properties the buyer {verdict}\n{body}")
    return "\n\n".join(blocks)


def verified(themes: Sequence[InducedTheme], notes: Sequence[FeedbackNote]) -> list[InducedTheme]:
    """把不是原话的 quote 剔掉，主题因此空掉就整条丢弃。

    ## 「是原话」= 是某一条理由里连续的一段

    最初这里要求逐字等于**整条**理由，跑一次就发现那不成立：一条理由常常同时
    在说三件事（「非常好的位置，好看的装修，土地面积也够」），而模型很自然地
    只引与本主题相关的那一段。整条相等的要求会把这种引用全部判成伪造，于是
    「装修」这条被说过三次的主题塌成一次 —— 而它恰恰是这个功能最该抓到的东西。

    改成子串之后，这道锁挡的仍然是它真正要挡的：**改写**。转述过的句子不会是
    任何一条理由的子串，而一段真的引文一定是。prompt 那边仍然要求整条复制，
    子串是容差，不是常态。

    ## 一条理由只能支撑一次

    否则同一条理由里切出三段就是三次，而 `MIN_OCCURRENCES` 数的是「说过几次」。
    所以匹配到的理由要记下来，重复命中的 quote 直接丢掉 —— `occurrences` 于是
    等于**不同理由的条数**，而不是引文的条数。

    比较前只做去首尾空白 —— **不做大小写折叠、不去标点**：那些会让「改写得很像」
    也通过，而这道锁挡的正是改写。
    """
    out: list[InducedTheme] = []
    for theme in themes:
        used: set[int] = set()
        kept: list[str] = []
        for quote in theme.quotes:
            needle = quote.strip()
            if not needle:
                continue
            source = next(
                (i for i, n in enumerate(notes) if i not in used and needle in n.reason.strip()),
                None,
            )
            if source is None:
                continue
            used.add(source)
            kept.append(quote)
        if len(kept) != len(theme.quotes):
            log.warning(
                "theme %s: 丢掉 %d 条引文（不是原话，或来自已经数过的那条理由）",
                theme.theme_key,
                len(theme.quotes) - len(kept),
            )
        if not kept:
            continue
        out.append(theme.model_copy(update={"quotes": kept}))
    return out


async def induce_themes(
    notes: Sequence[FeedbackNote],
    *,
    client: InstrumentedAnthropic,
) -> list[InducedTheme]:
    """理由 → 主题。**样本不足时不花钱**（见 `insufficient_feedback`）。

    返回的主题**尚未**经过 `MIN_OCCURRENCES` 那道锁 —— 说过一次的主题也在里面，
    而且应当在：前端要能显示「这条你只说过一次，再说一次我就能给出建议」。
    那道锁挡的是**提案**，不是主题本身（`ThemeProposal` 的校验器）。
    """
    if insufficient_feedback(notes):
        log.info("主题归纳跳过：只有 %d 条带理由的反馈", len(notes))
        return []

    induction = await client.parse(
        route=ROUTES["theme_induction"],
        output_format=ThemeInduction,
        # 断点打在 system 上，与 criterion_proposal 同一个理由：这段 system 与
        # `ThemeInduction` 的 schema 在每次归纳之间逐字相同，变的只有末尾那几十
        # 行理由。用户在准则页上会反复刷新，命中的是同一个前缀。
        system=[{"type": "text", "text": _SYSTEM, "cache_control": CACHE_TTL_1H}],
        messages=[{"role": "user", "content": _user_prompt(notes)}],
        span_name="llm.theme_induction",
    )
    return verified(induction.themes, notes)
