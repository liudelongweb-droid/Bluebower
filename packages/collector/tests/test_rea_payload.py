"""payload 解析的边界。用真实结构的最小 payload，不连网、不读磁盘，故标 smoke。

这里**不重复测**价格解析、图片键路径那些 —— 那些逻辑在 scripts 里跟着真实另存
页面跑了很久。新增的是搬进包之后才有的东西：`parse_page` 的三种失败要分得开，
以及 `source_id` 必须被带出来（调用方靠它确认这份数据属于它以为的那条房源）。
"""

from __future__ import annotations

import json

import pytest
from bluebower_collector import PayloadError, parse_page

pytestmark = pytest.mark.smoke


def _wrap(payload: dict[str, object]) -> str:
    """按 REA 的三层嵌套把 payload 包回去：对象 → urqlClientCache 字符串 →
    每个 entry 的 data 字符串。解析器要能逐层剥开。"""
    blob = {"widget": {"urqlClientCache": json.dumps({"k": {"data": json.dumps(payload)}})}}
    return f"<script>window.ArgonautExchange={json.dumps(blob)}</script>"


def _listing_node(**overrides: object) -> dict[str, object]:
    node: dict[str, object] = {
        "id": "151605420",
        "address": {
            "suburb": "Balwyn North",
            "postcode": "3104",
            "display": {
                "shortAddress": "24 Kawarren Street",
                "fullAddress": "24 Kawarren Street, Balwyn North, Vic 3104",
                "geocode": {"latitude": -37.784869, "longitude": 145.091922},
            },
        },
        "generalFeatures": {
            "bedrooms": {"value": 5},
            "bathrooms": {"value": 2},
            "parkingSpaces": {"value": 2},
        },
        "propertyType": {"id": "house"},
        "propertySizes": {"land": {"displayValue": "674"}},
        "price": {"display": "$1,900,000 - $1,950,000"},
        "media": {"images": [{"templatedUrl": "https://i2.au.reastatic.net/{size}/a/image.jpg"}]},
        "listingCompany": {"name": "Ray White - Balwyn"},
    }
    node.update(overrides)
    return node


def _page(**overrides: object) -> str:
    return _wrap({"details": {"listing": _listing_node(**overrides)}})


def test_parses_listing_and_keeps_source_id() -> None:
    page = parse_page(_page())
    assert page.source_id == "151605420"
    assert page.listing.suburb == "Balwyn North"
    assert page.listing.beds == 5
    assert page.listing.asking_price == 1_925_000  # 区间取中值
    assert page.listing.latitude == -37.784869


def test_payload_is_returned_whole() -> None:
    """落盘的是原始 payload 而不是契约模型 —— 契约会演进，payload 是当时的事实。"""
    page = parse_page(_page())
    assert page.payload["details"]["listing"]["id"] == "151605420"


def test_description_is_attached() -> None:
    text = _wrap(
        {
            "details": {"listing": _listing_node()},
            "components": {
                "details": {
                    "components": {
                        "PropertyDescriptionComponent": {
                            "component": {"summary": "Deceased estate"}
                        }
                    }
                }
            },
        }
    )
    assert parse_page(text).listing.description == "Deceased estate"


def test_missing_description_is_none_not_error() -> None:
    """related 条目就没有文案。空描述是正常状态，不是解析失败。"""
    assert parse_page(_page()).listing.description is None


# ── 三种失败必须分得开 ────────────────────────────────────────────


def test_no_anchor() -> None:
    with pytest.raises(PayloadError) as exc:
        parse_page("<html><body>not a listing page</body></html>")
    assert exc.value.reason == "no-anchor"


def test_no_details_node() -> None:
    with pytest.raises(PayloadError) as exc:
        parse_page(_wrap({"somethingElse": {}}))
    assert exc.value.reason == "no-details"


def test_no_address() -> None:
    with pytest.raises(PayloadError) as exc:
        parse_page(_page(address={}))
    assert exc.value.reason == "no-address"


def test_nested_braces_in_strings_do_not_break_extraction() -> None:
    """括号配对是手写的 —— 字符串里的 `}` 不能把它提前收尾。

    图片模板 URL 里正好有 `{size}`，所以这不是假想的边界。
    """
    page = parse_page(_page(listingCompany={"name": "Ray } White {"}))
    assert page.listing.agency == "Ray } White {"
    assert page.listing.image_templates == ["https://i2.au.reastatic.net/{size}/a/image.jpg"]


# ── 站内跳转拦到的 payload ────────────────────────────────────


def test_parse_payload_takes_an_already_unwrapped_object() -> None:
    """扩展从页面自己的请求里拦到的响应，剥掉 `{"data": ...}` 之后就是这个形状。

    与整页加载那条路**必须得到同一个结果** —— 否则同一套房子的分数会随进入方式
    而变。
    """
    from bluebower_collector import parse_payload

    payload: dict[str, object] = {"details": {"listing": _listing_node()}}
    direct = parse_payload(payload)
    through_document = parse_page(_wrap(payload))

    # `listed_at` 是解析时刻的 now() —— 两次调用差几微秒，与本测试无关。
    exclude = {"listed_at"}
    assert direct.source_id == through_document.source_id
    assert direct.listing.model_dump(exclude=exclude) == through_document.listing.model_dump(
        exclude=exclude
    )


def test_intercepted_payload_without_description_is_not_an_error() -> None:
    """客户端那次查询未必带 `PropertyDescriptionComponent`，首屏文档一定带。

    缺文案是这条路的正常状态。调用方要知道这份数据比首屏那份薄（ingest 端点据此
    拒绝用它覆盖一份更完整的快照），但解析本身不该失败。
    """
    from bluebower_collector import parse_payload

    page = parse_payload({"details": {"listing": _listing_node()}})
    assert page.listing.description is None
    assert page.listing.address == "24 Kawarren Street, Balwyn North, Vic 3104"
