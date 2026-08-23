"""土地面积的三层补齐。design.md §3.2 / §5.1。

**这里守的是一条会一路走到 golden set 的错误。** `land` 准则的权重仅次于通勤，
而 REA 的 `propertySizes.land` 经常是 null（结果页那 24 条全缺）。缺了它准则判
UNKNOWN、退出加权分母 —— 分数看起来完全正常，只是少了三成权重。

补它有两个来源，可信度不同：**地籍是登记事实，文案是卖方措辞**。所以顺序是
地籍 → 文案 → 记账，而第三步**绝不发明值**：要求模型"保证字段齐全"时它一定
交得出一个数，而那个数与真值长得一模一样。
"""

from __future__ import annotations

from typing import Any

from bluebower_collector.vicmap import Parcel
from bluebower_curator import DerivedFacts
from bluebower_worker import derive

LISTING = "rea-1"
POINT = {LISTING: (-37.845068, 145.093554)}


class _Repo:
    def __init__(self, missing: list[str]) -> None:
        self._missing = missing
        self.saved: dict[str, int] = {}

    async def listings_missing_land_size(self, listing_ids: list[str]) -> list[str]:
        return [i for i in listing_ids if i in self._missing]

    async def save_land_sizes(self, sizes: dict[str, int]) -> None:
        self.saved.update(sizes)


def _patch(monkeypatch: Any, *, parcels: dict[str, Parcel] | None = None) -> None:
    async def _find_parcels(_http: Any, points: dict[str, tuple[float, float]]) -> Any:
        return {k: v for k, v in (parcels or {}).items() if k in points}

    monkeypatch.setattr(derive, "find_parcels", _find_parcels)


async def test_the_parcel_register_answers_first(monkeypatch: Any) -> None:
    """地籍在前：它是登记事实，带 SPI，可核查。实测 59 Fairview → 556 m²，
    而中介文案说的是「558 sqm approx.」—— 两个数很接近，但只有一个查得到出处。"""
    repo = _Repo([LISTING])
    facts = {LISTING: DerivedFacts()}
    _patch(monkeypatch, parcels={LISTING: Parcel(spi=r"2\LP14733", area_sqm=556, lga_code="307")})

    await derive._fill_land_sizes(repo, [LISTING], POINT, facts, client=None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]

    assert repo.saved == {LISTING: 556}
    assert facts[LISTING].unresolved == {}


async def test_nothing_anywhere_records_the_reason_and_no_value(monkeypatch: Any) -> None:
    """**这条是本文件的重点。** 地籍没有、文案也没有时，正确输出是「不知道」。

    第三层只写一句「查了什么」，绝不填数字：编出来的 500 会进 fit 分、进 eval、
    进 golden set，而没有任何一层会再看它一眼（见 `Verdict.UNKNOWN`）。
    """
    repo = _Repo([LISTING])
    facts = {LISTING: DerivedFacts()}
    _patch(monkeypatch, parcels={})

    await derive._fill_land_sizes(repo, [LISTING], POINT, facts, client=None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]

    assert repo.saved == {}
    why = facts[LISTING].unresolved["land_size_sqm"]
    assert "not stated anywhere" in why
    assert "Vicmap parcel register" in why  # 说清楚查过哪里
    assert not any(ch.isdigit() for ch in why.split("tried:")[0])  # 前半句里没有编造的数字


async def test_a_listing_without_coordinates_says_so(monkeypatch: Any) -> None:
    """没有坐标就查不了地籍 —— 记账要说清是这个原因，而不是"地籍里没有"。"""
    repo = _Repo([LISTING])
    facts = {LISTING: DerivedFacts()}
    _patch(monkeypatch, parcels={})

    await derive._fill_land_sizes(repo, [LISTING], {}, facts, client=None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]

    assert "no coordinate to look up" in facts[LISTING].unresolved["land_size_sqm"]


async def test_listings_that_already_have_it_are_not_touched(monkeypatch: Any) -> None:
    """只填空，不覆盖 —— 结构化字段里已有的值来自房源登记，比事后补的更可信。"""
    repo = _Repo([])  # 没有缺口
    facts = {LISTING: DerivedFacts()}
    _patch(monkeypatch, parcels={LISTING: Parcel(spi="x", area_sqm=999, lga_code="1")})

    await derive._fill_land_sizes(repo, [LISTING], POINT, facts, client=None)  # pyright: ignore[reportPrivateUsage, reportArgumentType]

    assert repo.saved == {}
    assert facts[LISTING].unresolved == {}
