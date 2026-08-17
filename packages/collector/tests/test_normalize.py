"""归一化补空的三条守卫。design.md §3.2。

**这一层的价值全在守卫上，所以守卫必须能单独验证。** 一个「从描述里读出土地面积」
的调用与一个「猜一个合理土地面积」的调用，输出的字段完全一样、都能通过 schema
校验、落库之后再也分不出来 —— 分开两者的只有这里的三条检查。

模型调用本身不测：那测的是模型。测的是拿到模型输出之后代码怎么处置它。
"""

from __future__ import annotations

from datetime import UTC, datetime

from bluebower_collector import apply_fills, missing_fields, source_text_of
from bluebower_contracts import FieldFill, ListingGapFill, NormalizedListing, PropertyType

DESCRIPTION = (
    "Set on a generous 492sqm allotment in the Balwyn High zone, this three bedroom "
    "residence offers a north-facing rear garden and off-street parking for two cars."
)


def _listing(**overrides: object) -> NormalizedListing:
    kwargs: dict[str, object] = {
        "source": "rea_saved",
        "source_id": "rea-1",
        "address": "1 Test Street",
        "suburb": "Balwyn North",
        "beds": 3,
        "baths": 2.0,
        "carspaces": 2,
        "property_type": PropertyType.HOUSE,
        "description": DESCRIPTION,
        "listed_at": datetime(2026, 8, 1, tzinfo=UTC),
    }
    kwargs.update(overrides)
    return NormalizedListing.model_validate(kwargs)


def _fill(field: str, value: str, quote: str) -> ListingGapFill:
    return ListingGapFill(
        fills=[FieldFill(field=field, value=value, quote=quote, confidence="high")]  # type: ignore[arg-type]
    )


# ══════════════════════════════════════════ 守卫 1：不覆盖


def test_a_field_that_already_has_a_value_is_never_overwritten() -> None:
    """结构化 JSON 比散文可靠。让模型有权改写它，等于用最不可靠的来源盖掉最可靠的。"""
    listing = _listing(land_size_sqm=650)
    outcome = apply_fills(
        listing, _fill("land_size_sqm", "492", "492sqm allotment"), source_text=DESCRIPTION
    )

    assert outcome.listing.land_size_sqm == 650
    assert outcome.accepted == []
    assert "already has a value" in outcome.rejected[0][1]


# ══════════════════════════════════════════ 守卫 2：引文必须逐字在原文里


def test_a_quote_found_in_the_text_is_accepted() -> None:
    outcome = apply_fills(
        _listing(land_size_sqm=None),
        _fill("land_size_sqm", "492", "492sqm allotment"),
        source_text=DESCRIPTION,
    )

    assert outcome.listing.land_size_sqm == 492
    assert len(outcome.accepted) == 1


def test_an_invented_quote_takes_the_field_down_with_it() -> None:
    """**本文件最重要的一条。** 引文对不上就说明这个数字不是读出来的 ——
    而一个编出来的 500 会安静地进到 land 准则里，分数看起来完全正常。"""
    outcome = apply_fills(
        _listing(land_size_sqm=None),
        _fill("land_size_sqm", "500", "a substantial 500sqm block"),
        source_text=DESCRIPTION,
    )

    assert outcome.listing.land_size_sqm is None
    assert "verbatim" in outcome.rejected[0][1]


def test_quote_matching_ignores_whitespace_and_case_only() -> None:
    """折叠空白、忽略大小写 —— 但不做更多。「几乎对得上」正是这条检查要拒的东西。"""
    outcome = apply_fills(
        _listing(land_size_sqm=None),
        _fill("land_size_sqm", "492", "492SQM   allotment"),
        source_text=DESCRIPTION,
    )
    assert outcome.listing.land_size_sqm == 492

    paraphrased = apply_fills(
        _listing(land_size_sqm=None),
        _fill("land_size_sqm", "492", "allotment of 492sqm"),
        source_text=DESCRIPTION,
    )
    assert paraphrased.listing.land_size_sqm is None


def test_an_empty_quote_is_rejected() -> None:
    outcome = apply_fills(
        _listing(land_size_sqm=None), _fill("land_size_sqm", "492", "   "), source_text=DESCRIPTION
    )
    assert not outcome.accepted


# ══════════════════════════════════════════ 守卫 3：类型与量级


def test_a_price_read_as_a_land_size_is_rejected() -> None:
    """把 $1,470,000 当成土地面积 —— 引文是真的，数字也是真的，只是读错了列。
    量级检查是这种错法的最后一道。"""
    text = "Offers above $1,470,000 for this family home."
    outcome = apply_fills(
        _listing(land_size_sqm=None, description=text),
        _fill("land_size_sqm", "1470000", "$1,470,000"),
        source_text=text,
    )

    assert outcome.listing.land_size_sqm is None
    assert "plausible" in outcome.rejected[0][1]


def test_currency_symbols_and_separators_are_tolerated() -> None:
    """模型照抄原文写法是**被要求的**（引文要逐字），所以取值也会带上 `$` 与逗号。
    在这里剥掉，而不是要求模型先做一次清洗 —— 那等于让它做算术。"""
    text = "Offers above $1,470,000 for this family home."
    outcome = apply_fills(
        _listing(asking_price=None, description=text),
        _fill("asking_price", "$1,470,000", "$1,470,000"),
        source_text=text,
    )
    assert outcome.listing.asking_price == 1_470_000


def test_a_word_number_is_rejected_rather_than_guessed() -> None:
    """「three bedroom」里的 three 转不成数字。**不猜** —— 猜一次就等于承认
    「模型说什么都行」，而这条路上没有第二道检查。"""
    outcome = apply_fills(
        _listing(beds=0), _fill("beds", "three", "three bedroom residence"), source_text=DESCRIPTION
    )
    assert not outcome.accepted
    assert outcome.listing.beds == 0


def test_a_quote_without_a_number_yields_nothing() -> None:
    """引文在原文里、字段也确实空着，但取值里没有数字 —— 仍然丢掉。
    三条守卫是**与**的关系，不是投票。"""
    outcome = apply_fills(
        _listing(carspaces=0),
        _fill("carspaces", "for two cars", "off-street parking for two cars"),
        source_text=DESCRIPTION,
    )
    assert not outcome.accepted
    assert outcome.listing.carspaces == 0


def test_property_type_is_not_fillable() -> None:
    """它在契约里有默认值，也就是永远「已经有值」。放进可补集合只会得到一个
    每次都被拒的选项，而模型会反复花 token 去填它 —— 所以它根本不在集合里。"""
    outcome = apply_fills(
        _listing(),
        ListingGapFill(
            fills=[
                FieldFill.model_construct(
                    field="property_type", value="townhouse", quote="", confidence="high"
                )
            ]
        ),
        source_text=DESCRIPTION,
    )
    assert not outcome.accepted
    assert "not a fillable field" in outcome.rejected[0][1]


# ══════════════════════════════════════════ 缺口检测与可引用范围


def test_missing_fields_treats_zero_as_missing() -> None:
    """解析不到时 collector 填的是 0，不是 None —— 把 0 当成「有值」会让
    这条路径对最常见的缺失情况完全失效。"""
    assert "beds" in missing_fields(_listing(beds=0))
    assert "beds" not in missing_fields(_listing(beds=3))


def test_source_text_is_exactly_what_quotes_are_checked_against() -> None:
    """可引用范围 = 指示价原文 + 描述。这个函数的返回值就是那条边界的定义。"""
    listing = _listing(price_guide_text="$1.4m - $1.5m")
    text = source_text_of(listing)
    assert "$1.4m - $1.5m" in text
    assert DESCRIPTION in text


def test_no_fills_leaves_the_listing_object_untouched() -> None:
    listing = _listing()
    outcome = apply_fills(listing, ListingGapFill(), source_text=DESCRIPTION)
    assert outcome.listing is listing
