"""已售房源的解析。design.md §2 / §5.1.3。

**这里守的是一个不报错的错误。** REA 把成交价放在与要价**同一个** `price.display`
里，只有 `__typename` 不同。照在售的读法读，成交价会被当成要价存进快照 —— 然后它
进硬过滤的预算判断、进 divergence 的偏离度、进 value_score，而 eval 的
`realised_premium = (sold − asking) / asking` 会因为分子分母同源而恒等于 0。
全程没有任何一层会报错，看板上那条房源看起来也完全正常。

payload 的形状取自实测页面（6 Dion Street 的已售详情页：`SoldPrice` +
`dateSold.display = "25 Apr 2026"`），**但这里的数据是合成的** —— 第三方房源内容
不进版本库（CLAUDE.md 的数据源一节）。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from bluebower_collector import listing_from_node
from bluebower_contracts import ListingStatus


def _node(price: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": "100000001",
        "address": {
            "display": {
                "shortAddress": "1 Example Street",
                "fullAddress": "1 Example Street, Glen Iris, Vic 3146",
                "geocode": {"latitude": -37.8, "longitude": 145.0},
            },
            "suburb": "Glen Iris",
            "postcode": "3146",
        },
        "propertyType": {"id": "house"},
        "generalFeatures": {"bedrooms": {"value": 4}, "bathrooms": {"value": 2}},
        "propertySizes": {"land": {"displayValue": "722"}},
        "price": price,
        **extra,
    }


def test_a_sold_price_never_becomes_an_asking_price() -> None:
    listing = listing_from_node(
        _node(
            {"display": "$1,785,000", "__typename": "SoldPrice"},
            dateSold={"display": "25 Apr 2026"},
        )
    )

    assert listing is not None
    assert listing.status is ListingStatus.SOLD
    assert listing.sold_price == 1_785_000
    assert listing.sold_at == date(2026, 4, 25)
    # ⚠️ 这两条是本文件的重点。
    assert listing.asking_price is None
    assert listing.price_guide_text is None


def test_a_live_listing_is_untouched() -> None:
    """在售那条路一个字节都不该变 —— 已售是新增的分支，不是改写。"""
    listing = listing_from_node(
        _node({"display": "$1,600,000 - $1,700,000", "__typename": "PriceDisplay"})
    )

    assert listing is not None
    assert listing.status is ListingStatus.STILL_LISTED
    assert listing.asking_price == 1_650_000  # 区间取中值
    assert listing.sold_price is None and listing.sold_at is None


def test_sold_without_a_published_price_is_still_sold() -> None:
    """EOI 与私下成交常常不公布价格。**那仍然是已售** —— 只是没有价。

    对应 `ValueState.AWAITING_PRICE`：房子卖了、分数还没被市场验证，等人手填。
    把它判成在售的后果是这条房源永远留在重评候选池里，每轮花钱评一套买不到的房子。
    """
    listing = listing_from_node(
        _node({"display": "Price withheld", "__typename": "SoldPrice"}, dateSold={"display": ""})
    )

    assert listing is not None
    assert listing.status is ListingStatus.SOLD
    assert listing.sold_price is None
    assert listing.sold_at is None


def test_an_unreadable_sold_date_does_not_lose_the_listing() -> None:
    """日期格式变了是小事，整条房源解析失败是大事。"""
    listing = listing_from_node(
        _node(
            {"display": "$960,000", "__typename": "SoldPrice"},
            dateSold={"display": "2026-04-25"},  # 不是 `25 Apr 2026`
        )
    )

    assert listing is not None
    assert listing.sold_price == 960_000
    assert listing.sold_at is None
