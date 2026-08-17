"""归一化补空 —— Acquisition Agent 的非 agentic 那一半。design.md §3.2。

**这不是一个 agent，是一次结构化调用**：无工具、无循环、模型不控制流程。§3.2 把
Acquisition 的确定性部分与 agentic 部分分开写，正是这个意思 —— 自愈（repair.py）
是 agent，归一化不是。用 Haiku。

## 它补什么

页面的结构化 JSON 是主来源，解析它不需要模型。但**总有几条落在散文里**：

    "Set on a generous 492sqm allotment"        → land_size_sqm，JSON 里没有
    "Offers above $1.5m"                        → asking_price，正则认不出
    "three generous bedrooms"                   → beds 写成了英文数字

实测 6 条房源里 `propertySizes.land` 缺 1 条，而它是 `land` 准则的输入 —— 缺了那条
准则判 UNKNOWN，退出加权分母，分数看起来完全正常。

## 三条守卫，都在代码里

1. **只补空缺，不覆盖。** 结构化字段比散文可靠，让模型有权改写它们，等于用最不
   可靠的来源盖掉最可靠的。
2. **引文必须逐字出现在原文里。** 这是「从文本里读出来」与「猜一个合理值」之间
   唯一的区别 —— 而两者的输出长得一模一样。对不上就整条丢掉。
3. **取值要能转成该字段的类型、并落在合理区间。** 模型给 `land_size_sqm="4920000"`
   （把价格读成了面积）时，范围检查是最后一道。

三条全在 `apply_fills` 里，纯函数、不需要模型就能测 —— 这一层的价值全在它们上面，
所以它们必须是能单独验证的。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from bluebower_contracts import FieldFill, ListingGapFill, NormalizedListing
from bluebower_telemetry import ROUTES, InstrumentedAnthropic

log = logging.getLogger(__name__)

FILLABLE = ("asking_price", "beds", "baths", "carspaces", "land_size_sqm")
"""能补的字段。两个刻意的缺席：

`description` —— 它是**输入**不是产出。让模型「补描述」等于让它写房源文案，
而这套系统的全部工作就是从别人写的文案里剥出事实。

`property_type` —— 契约里它有默认值（house），也就是永远「已经有值」，
而第一条守卫是不覆盖已有值。留在这里只会得到一个每次都被拒的选项。
"""

PLAUSIBLE: dict[str, tuple[float, float]] = {
    "asking_price": (100_000, 50_000_000),
    "beds": (1, 12),
    "baths": (1, 10),
    "carspaces": (0, 10),
    "land_size_sqm": (20, 20_000),
}
"""合理区间。上下界都放得很宽 —— 它防的是**数量级错误**（把 $1,470,000 读成
土地面积、把 492sqm 读成价格），不是「这个数字合不合常识」。"""


@dataclass(frozen=True, slots=True)
class FillOutcome:
    listing: NormalizedListing
    accepted: list[FieldFill]
    rejected: list[tuple[FieldFill, str]]
    """被拒的那些，连同原因。**要留下来** —— 一次「模型给了 5 条、4 条被拒」
    与一次「模型什么都没给」在结果上相同，在诊断上完全不同。"""


def missing_fields(listing: NormalizedListing) -> list[str]:
    """哪些字段还空着。`0` 也算空 —— 解析不到时 collector 填的就是 0。"""
    gaps: list[str] = []
    if listing.asking_price is None:
        gaps.append("asking_price")
    if not listing.beds:
        gaps.append("beds")
    if not listing.baths:
        gaps.append("baths")
    if listing.land_size_sqm is None:
        gaps.append("land_size_sqm")
    # carspaces / property_type 有默认值，只有明显不合理时才补
    if listing.carspaces == 0:
        gaps.append("carspaces")
    return gaps


def _normalise(text: str) -> str:
    """比对引文用的归一化：折叠空白、统一大小写。

    不做更激进的处理（去标点、去连字符）—— 那会让「几乎对得上」也算通过，
    而这条检查的全部意义就在于**不允许几乎**。
    """
    return re.sub(r"\s+", " ", text).strip().lower()


def _to_value(field: str, raw: str) -> object | None:
    """把模型给的字符串转成该字段的类型。转不了返回 None。

    容忍 `"$1,470,000"` / `"492 sqm"` / `"3.5"` —— 引文要求逐字照抄原文，
    所以取值带上货币符号与单位是**被这条要求逼出来的**，在这里剥掉才对；
    要求模型先自己清洗一遍，等于让它做一次没人能复核的转换。

    不认英文数字（"three"）：那需要一张映射表，而一张不完整的映射表会让
    「转不出来」与「转错了」变成同一种表现。转不出来就丢掉，缺一个字段
    会让对应准则判 UNKNOWN，那是安全的失败方向。
    """
    text = raw.strip()
    cleaned = re.sub(r"[^\d.]", "", text.replace(",", ""))
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        number = float(cleaned)
    except ValueError:
        return None

    low, high = PLAUSIBLE[field]
    if not low <= number <= high:
        return None
    return number if field == "baths" else int(number)


def apply_fills(
    listing: NormalizedListing,
    gap_fill: ListingGapFill,
    *,
    source_text: str,
) -> FillOutcome:
    """把模型补的字段落到 listing 上 —— 但只放行过得了三条守卫的。

    `source_text` 是**给模型看过的那份文本**（描述 + 指示价原文）。引文要在它里面
    逐字找得到；对不上说明这个值不是从文本里读出来的。
    """
    updates: dict[str, Any] = {}
    accepted: list[FieldFill] = []
    rejected: list[tuple[FieldFill, str]] = []
    haystack = _normalise(source_text)

    for fill in gap_fill.fills:
        current = getattr(listing, fill.field, None)
        if fill.field not in FILLABLE:
            rejected.append((fill, f"{fill.field} is not a fillable field"))
            continue
        if current not in (None, 0, 0.0):
            # 守卫 1：不覆盖。结构化来源赢。
            rejected.append((fill, f"{fill.field} already has a value ({current!r})"))
            continue
        if not fill.quote.strip() or _normalise(fill.quote) not in haystack:
            # 守卫 2：引文不在原文里 ⇒ 这不是抽取，是编造
            rejected.append((fill, "quote does not appear verbatim in the source text"))
            continue
        value = _to_value(fill.field, fill.value)
        if value is None:
            # 守卫 3：类型或量级不对
            rejected.append((fill, f"value {fill.value!r} is not a plausible {fill.field}"))
            continue
        updates[fill.field] = value
        accepted.append(fill)

    filled = listing.model_copy(update=updates) if updates else listing
    if rejected:
        log.info(
            "gap fill for %s: %d accepted, %d rejected (%s)",
            listing.source_id,
            len(accepted),
            len(rejected),
            "; ".join(reason for _, reason in rejected),
        )
    return FillOutcome(filled, accepted, rejected)


_SYSTEM = """You extract facts that a structured parser missed, from the free text of
a property listing.

You are reading an agent's marketing copy. It is written to persuade, and it will
happily imply things it does not state. Extract only what is **stated**.

## Rules

- Every field you return must come with the exact sentence fragment you read it
  from, copied **verbatim** from the text. A fill whose quote cannot be found in
  the source is discarded — so paraphrasing the quote loses you the field.
- Do not compute, infer or average. "Two living zones" is not a bedroom count;
  "a block of this size in Balwyn" is not a land area.
- If the text does not state a field, put it in `unresolved`. That is a useful
  answer: a missing land size makes the land criterion abstain, while a guessed
  one silently moves the score.
- `value` is the number or word as written ("492", "1.5m", "house"). Units,
  currency symbols and word-numbers are fine — the caller converts.
"""


def _user_prompt(listing: NormalizedListing, gaps: list[str], source_text: str) -> str:
    return f"""## Listing
{listing.address}, {listing.suburb}
Already known from the structured source: {_known(listing)}

## Fields still missing
{", ".join(gaps)}

## Text to read (this is the only source; quotes must come from here)
{source_text}
"""


def _known(listing: NormalizedListing) -> str:
    parts = [
        f"beds={listing.beds}" if listing.beds else "",
        f"baths={listing.baths}" if listing.baths else "",
        f"carspaces={listing.carspaces}" if listing.carspaces else "",
        f"land_size_sqm={listing.land_size_sqm}" if listing.land_size_sqm else "",
        f"asking_price={listing.asking_price}" if listing.asking_price else "",
        f"property_type={listing.property_type.value}",
    ]
    return ", ".join(p for p in parts if p) or "(nothing)"


def source_text_of(listing: NormalizedListing) -> str:
    """模型能看的全部文本。**只有这两段** —— 引文检查是对着它做的，
    所以这个函数的返回值就是「可以被引用的范围」的定义。"""
    return "\n".join(filter(None, [listing.price_guide_text, listing.description]))


async def fill_gaps(
    listing: NormalizedListing,
    *,
    client: InstrumentedAnthropic,
) -> FillOutcome:
    """结构化解析漏掉的字段，从散文里补齐。没有空缺时**不调模型**。"""
    gaps = missing_fields(listing)
    source_text = source_text_of(listing)
    if not gaps or not source_text.strip():
        return FillOutcome(listing, [], [])

    gap_fill = await client.parse(
        route=ROUTES["acquisition_normalize"],
        output_format=ListingGapFill,
        system=_SYSTEM,
        messages=[{"role": "user", "content": _user_prompt(listing, gaps, source_text)}],
        span_name="llm.acquisition_normalize",
    )
    return apply_fills(listing, gap_fill, source_text=source_text)
