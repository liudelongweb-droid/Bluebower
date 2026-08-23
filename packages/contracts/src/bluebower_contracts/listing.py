"""房源与市场基线契约。design.md §4。"""

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class PropertyType(StrEnum):
    HOUSE = "house"
    UNIT = "unit"
    TOWNHOUSE = "townhouse"
    LAND = "land"


class ListingChange(StrEnum):
    """diff 引擎的输出。design.md §5。"""

    NEW = "NEW"
    PRICE_CHANGED = "PRICE_CHANGED"
    RELISTED = "RELISTED"
    REMOVED = "REMOVED"
    UNCHANGED = "UNCHANGED"


class ListingStatus(StrEnum):
    """§5.1.3：只有 STILL_LISTED 进重评集合；SOLD 是 eval 的标签源，不删。"""

    STILL_LISTED = "still_listed"
    UNDER_OFFER = "under_offer"
    SOLD = "sold"
    WITHDRAWN = "withdrawn"


class NormalizedListing(BaseModel):
    """Acquisition → Orchestrator。归一化后的单条挂牌快照。"""

    source: str = "domain_api"
    source_id: str
    address: str
    suburb: str
    postcode: str | None = None

    asking_price: int | None = None
    """部分挂牌无明确标价（拍卖 / EOI）。"""
    price_guide_text: str | None = None
    """如 "$800k-$880k"。数值解析留在 collector 层，不进模型。"""

    beds: int
    baths: float
    carspaces: int
    property_type: PropertyType
    land_size_sqm: int | None = None

    description: str | None = None
    """Triage（§3.1.1）与 embedding（§5.6）的唯一文本来源。
    ⚠️ Domain API 是否返回此字段待在 portal 内确认（design.md §14.1）。"""

    image_templates: list[str] = Field(default_factory=list[str])
    """房源照片的 URL **模板**，形如
    `https://i2.au.reastatic.net/{size}/<hash>/image.jpg`。

    **存模板而不是存定死尺寸的 URL**：`{size}` 该填什么是展示层的决定 ——
    列表缩略图要 `360x270`，展开的大图要 `800x600`，同一份数据都能供。
    在采集期挑一个尺寸写死，等于让「换个尺寸」变成一次重新解析。

    ⚠️ **这些 URL 只由浏览器加载，不由我们的程序取。** CLAUDE.md 禁的是
    programmatic fetch；`<img src>` 是浏览器渲染行为，且我们不落盘、不转存，
    正好也满足「不把第三方房源内容提交进仓库」。批量拉图缓存到本地会越过这条线。

    户型图见下面的 `floorplan_templates` —— 同一个 `media` 节点，形状相同，
    但**分开两列**，理由见那里。
    """

    floorplan_templates: list[str] = Field(default_factory=list[str])
    """户型图的 URL 模板。与 `image_templates` 同源（`media.floorplans`）、同形状。

    **为什么不并进 `image_templates`**：它们是两种不同的信息，而买家看它们的
    方式也不同。照片是氛围，户型图是**事实** —— 房间怎么连、朝向、有没有那种
    「三房但其中一间要穿过另一间」的布局。这些是照片拍不出来、中介文案也不会写
    的东西，对买家的信息密度往往高于照片。混在一条图片流里，户型图会淹没在
    第 14 张厨房特写后面。

    ⚠️ 多数是 `.gif`，且长宽比与照片完全不同（常见接近正方形或竖向）。
    展示层不能套用照片那套 `object-cover` 裁切 —— 裁掉的正好是图例和尺寸标注。

    与照片同一条红线：**只由浏览器加载，不由我们的程序取**，不落盘、不转存。
    """

    agency: str | None = None
    listed_at: datetime
    status: ListingStatus = ListingStatus.STILL_LISTED

    sold_price: int | None = None
    """成交价 —— **市场对这条挂牌的裁决**，只有已售房源有。

    ⚠️ 它**不是** `asking_price`。REA 的已售页面把成交价放在同一个 `price.display`
    里（`SoldPrice`），照着在售的读法读，会把成交价当成要价存进快照 —— 然后它
    会进硬过滤的预算判断、进 divergence 的偏离度、进 value_score，而 eval 的
    `realised_premium = (sold − asking) / asking` 会因为两个数同源而恒等于 0。
    没有任何一层会报错。

    价格未公布的成交（EOI、私下成交）是 `None` 而 `status` 仍是 SOLD ——
    对应 `ValueState.AWAITING_PRICE`，等人手填。"""

    sold_at: date | None = None
    """成交日期。有它才谈得上「这条分数在成交前多久给出的」。"""

    auction_date: date | None = None
    """驱动 §5.2 的即时提醒层与 §5.4 的关注提醒。"""
    next_inspection_at: datetime | None = None

    latitude: float | None = None
    longitude: float | None = None
    """§5.6 陷阱 2：地理走 earthdistance，不进 embedding 向量。"""


class MarketBaseline(BaseModel):
    """维州政府 VPSR 的一行。suburb × property_type × quarter 的中位价。

    已核实：政府数据只有**聚合中位价**，无逐笔成交（逐笔走 LANDATA PSD，需资质审核 + 收费）。
    """

    suburb: str
    property_type: PropertyType
    quarter: str
    """如 "2026Q2"。"""
    median_price: int
    sale_count: int | None = None
    published_at: datetime
    """§5.1.1 失效检测的输入源时间戳。"""


class MarketContext(BaseModel):
    """Acquisition → Valuation。一个候选的市场侧证据。"""

    suburb: str
    property_type: PropertyType

    vic_median_price: int
    """政府数据，按 property_type。"""
    vic_median_trend_4q: float
    """近四季度变化率。"""
    baseline_published_at: datetime

    domain_avm_estimate: int | None = None
    """⚠️ Price Estimation 是 Domain 的独立 package，大概率不在自助层。
    None 时 §2.3 退化为「要价 vs 政府基线 + Research 调研发现」两源+调研，
    亮点仍成立（见 design.md §2.3）。"""

    comparable_listings: list[str] = Field(default_factory=list)
    """§5.6 ① 硬过滤 + ② 结构化距离筛出的市场可比（非个人可比）。"""
