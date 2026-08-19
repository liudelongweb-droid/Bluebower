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


# ── 搜索结果页 ──────────────────────────────────────────────


def _search_page(*nodes: dict[str, object]) -> str:
    """把若干条结果按结果页的形状包起来。"""
    payload: dict[str, object] = {
        "buySearch": {
            "results": {
                "exact": {"items": [{"listing": nodes[0]}]},
                "surrounding": {"items": [{"listing": n} for n in nodes[1:]]},
            }
        }
    }
    return _wrap(payload)


def test_search_results_pick_the_one_that_was_saved() -> None:
    """列表页收藏：整页送过来，服务端只挑出被点的那一条。

    **其余的一律丢掉。** 整页收下来就是在建一份 REA 的房源库副本，那是另一回事。
    """
    from bluebower_collector import parse_page

    other = _listing_node(
        id="999", address={"suburb": "Kew", "display": {"shortAddress": "1 Other St"}}
    )
    page = parse_page(_search_page(_listing_node(), other), listing_id="999")
    assert page.source_id == "999"
    assert page.listing.suburb == "Kew"


def test_search_results_description_hangs_off_the_listing() -> None:
    """结果页的文案在 `listing.description`，不在详情页那条 component 路径下。

    实测一页 24 条全都有，1162–3460 字符 —— 是完整正文，不是截断的 blurb。
    """
    from bluebower_collector import parse_page

    node = _listing_node()
    node["description"] = "Deceased estate, first time offered in 60 years."
    page = parse_page(_search_page(node), listing_id="151605420")
    assert page.listing.description == "Deceased estate, first time offered in 60 years."


def test_search_results_without_an_id_cannot_choose() -> None:
    """结果页有几十条，不给 id 就无从选择 —— 这是调用方的错，不是数据的错。"""
    from bluebower_collector import parse_page

    with pytest.raises(PayloadError) as exc:
        parse_page(_search_page(_listing_node()))
    assert exc.value.reason == "not-in-page"


def test_search_results_missing_id_is_distinguishable() -> None:
    """翻页后旧文档里没有这个 id —— 与「解析不了」是两回事，reason 要分得开。"""
    from bluebower_collector import parse_page

    with pytest.raises(PayloadError) as exc:
        parse_page(_search_page(_listing_node()), listing_id="404")
    assert exc.value.reason == "not-in-page"


def test_search_results_carry_no_coordinates() -> None:
    """⚠️ 实测 24/24 全无坐标，payload 里任何形态的经纬度都没有。

    钉住它是因为下游依赖这个事实：`derive_facts` 在评分**之前**地理编码补齐，
    补晚了那条房源会永远停在缺一半权重（proximity + within_zone）的分数上。
    """
    from bluebower_collector import parse_page

    node = _listing_node()
    node["address"] = {
        "suburb": "Balwyn North",
        "display": {"shortAddress": "24 Kawarren Street", "fullAddress": "24 Kawarren Street"},
    }
    page = parse_page(_search_page(node), listing_id="151605420")
    assert page.listing.latitude is None and page.listing.longitude is None


def test_address_withheld_listing_says_so_rather_than_not_in_page() -> None:
    """REA 会隐藏部分房源的街道地址（`shortAddress` / `fullAddress` 都是 null）。

    它**就在这一页上**，只是建不成一条房源。报 `not-in-page` 会把人指向"文档陈旧了，
    去刷新"，而刷新多少次都一样 —— 这条房源本身就没有地址。
    """
    from bluebower_collector import parse_page

    node = _listing_node(
        id="151990524",
        address={
            "suburb": "Burwood",
            "state": "Vic",
            "postcode": "3125",
            "display": {"shortAddress": None, "fullAddress": None},
        },
    )
    with pytest.raises(PayloadError) as exc:
        parse_page(_search_page(node), listing_id="151990524")
    assert exc.value.reason == "no-address"
