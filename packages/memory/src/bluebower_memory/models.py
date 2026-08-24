"""SQLAlchemy 2.0 表模型 —— DB 的真相来源。

**刻意与 packages/contracts 分开**（design.md §4 的修正）：
契约与存储的演进节奏不同 —— 给 `ResearchReport` 加个字段不该产生一次数据库迁移；
而 append-only 快照拆表、索引、pgvector 列、CHECK 约束在 agent 契约里没有位置。
两侧由显式的 `to_contract()` / `from_contract()` 转换（约 30 行样板），
换来的是可以自由加索引、拆历史表、写 raw SQL 聚合而不惊动 agent 契约。


## 行级安全不在这个文件里

RLS 策略只能写在迁移里（SQLAlchemy 的元数据表达不了它）。**加一张带 `user_id`
的表时，迁移 0015 的 `OWNED` 也要补一行** —— 漏了不会报错，那张表只是没有策略。
`packages/memory/tests/test_rls_coverage.py` 把这两份清单对起来，就是为了让"漏了"
变成一条失败的测试。
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any, ClassVar

from bluebower_contracts import FavoriteStatus, FavoriteTrigger, FeedbackVerdict, ListingStatus
from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JsonDict = dict[str, Any]
"""JSONB 列的 Python 侧类型。语义上是「str-keyed JSON 对象」，不是任意 dict。"""

JsonList = list[Any]
"""JSONB 数组列。与 JsonDict 分开是因为 red_flags / comparisons 存的是**列表**，
标成 dict 会让读侧的 `list(row[...])` 在类型上说不通，也误导后来的人。"""


def _in_enum(column: str, values: type[StrEnum]) -> str:
    """`column IN ('a', 'b')` —— 取值由枚举生成，不再手写。

    手写的字面量会与枚举悄悄分家：加一个取值时若忘了改 CHECK，写入直接被数据库
    拒掉；删一个取值时若忘了改，约束就白留着。让它们同源，这两种情况都不存在。

    ⚠️ 迁移里**不能**这么写 —— 见 `bluebower_contracts.favorites` 的说明。
    """
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Base(DeclarativeBase):
    # ClassVar 是 SQLAlchemy 的约定用法 —— DeclarativeBase 在类创建时读它，
    # 不是实例可变默认值。
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        JsonDict: JSONB,
        JsonList: JSONB,
        datetime: DateTime(timezone=True),
        date: Date,
    }


# ═══════════════════════════════════════════════════════════ 用户与身份
class AppUserRow(Base):
    """一个登录过的人。design.md §9.4。

    **身份锚点是 `google_sub` 而不是 email。** Google 的 `sub` 是这个账号在这个
    OAuth client 下永不改变的标识；email 会变（改名、换域、企业账号迁移），
    而且被释放的地址可以重新分配给另一个人。拿 email 当主键的系统，会在某人改了
    邮箱之后把他变成一个新用户，或者更糟 —— 把新用户接到旧用户的数据上。

    所以 email 这一列**不加唯一约束**：它是展示用的联系方式，不是身份。

    这张表是多租户改造的地基，分三步落地（刻意分开：混在一次迁移里，出问题时分不清
    是登录坏了、还是查询漏了过滤）：**0011** 只建表；**0014** 给 13 张表加 `user_id`
    并把 7 张的主键改成带人的；**0015/0016** 加行级安全与受限角色。RLS 之下，这张表
    自己的策略是"只看得见自己那一行"，而登录那一刻还不知道你是谁 —— 所以按
    `google_sub` 找人走的是 `auth_upsert_user()` 那个 SECURITY DEFINER 函数。
    """

    __tablename__ = "app_user"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    """我们自己的 uuid4。**不用 `google_sub` 当主键** —— 将来接第二个身份提供方
    （Apple / 邮箱魔法链接）时，主键不该带着「这是个 Google 用户」的语义，
    否则那次迁移要动每一张引用它的外键。"""

    google_sub: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(255))
    picture_url: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column()
    last_seen_at: Mapped[datetime] = mapped_column(index=True)
    """每次签发会话时刷新。留着是为了将来按活跃度清理数据 —— 一旦开始存浏览
    快照，「多久没来过」就是保留期策略的输入。"""


class BrowseEventRow(Base):
    """看过一次。**只有时间戳和 id，没有内容。**

    房源长什么样记在 `listing_snapshot` 里，而且只在**变了**的时候追加一行。
    这两件事的生命周期完全不同：同一套房子可能被看十次而内容一次没变，按浏览
    次数存 payload 就是十份 64 KB 里有八份重复。拆开之后浏览计数几乎不花钱。

    重复本身就是数据 —— 看过几次、隔多久回头再看，是偏好的信号，所以这张表
    **不去重**。
    """

    __tablename__ = "browse_event"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), index=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), index=True)
    seen_at: Mapped[datetime] = mapped_column(index=True)
    url: Mapped[str] = mapped_column(Text)
    """当时那条 URL。房源 id 已经在 listing_id 里了，留 URL 是因为它带着 suburb
    与房型的写法，将来查"这个人在看哪一片"不用回表拼。"""

    __table_args__ = (Index("ix_browse_user_listing", "user_id", "listing_id"),)


class FavoriteRow(Base):
    """用户在 REA 上收藏了这一条。**状态，不是流水** —— 一个人一套房一行。

    取消收藏**不删行**，改 `status`。"收了又取消"是一条真实的负向信号，而且是
    最强的那一类 —— 看过、认真到愿意收藏、然后改了主意。删掉之后这套房子与从未
    被看上过的毫无区别。

    状态用显式的列而不是一个可空的 `removed_at`：拿"时间戳是不是 NULL"隐含状态，
    读侧每条查询都得记得写 `IS NULL`，漏写不报错、只会把取消掉的当成还在清单里。
    这也与 `listing.status` / `candidate_state.state` 一致 —— 本项目的状态一律是
    「字符串列 + CHECK」。
    """

    __tablename__ = "favorite"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(index=True)
    """**第一次**收藏的时刻。重新收藏不重置 —— 「什么时候第一次进了我的清单」
    比「最近一次」更有信息量，而最近一次由 `status_changed_at` 承担。"""

    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    """`active` = 还在清单里；`removed` = 收过又取消了。

    ⚠️ **`default=` 不够，必须同时给 `server_default=`**（同 `Listing.status`）——
    本项目所有写入都是裸 SQL，Python 侧默认值不会生效。

    **刻意不建单列索引。** 两个取值的列选择性太差，规划器多半还是走顺序扫描；
    真正会被问的是「我现在收藏了哪些」，那由部分索引 `ix_favorite_active`
    （`WHERE status = 'active'`）覆盖。
    """
    status_changed_at: Mapped[datetime] = mapped_column()
    """最近一次状态翻转的时刻。

    ⚠️ 不保留完整的开关历史：收了取消收了取消，只留得下最后一次翻转。真要完整
    历史那是一张事件表，目前没有消费方需要它。这里存的是**状态**。"""

    detected_as: Mapped[str] = mapped_column(String(16))
    """`user-action` = 我们看着他点的；`on-load` = 打开页面时就已经是收藏态。

    两者必须分开：装扩展之前收藏过的房源全是后者，混为一谈会让"今天收藏了几套"
    这个数字失真。判定依据见扩展的 content.js —— 只有紧跟真实手势的状态翻转
    才算 user-action，其余是 REA 客户端补上收藏态。
    """

    __table_args__ = (
        CheckConstraint(_in_enum("detected_as", FavoriteTrigger), name="ck_favorite_detected_as"),
        CheckConstraint(_in_enum("status", FavoriteStatus), name="ck_favorite_status"),
    )


# ═══════════════════════════════════════════════════════════ 房源与历史
class Listing(Base):
    """稳定实体。价格与状态的变化历史在 ListingSnapshot（append-only）。

    ⚠️ **这张表现在混着两个概念，将来要拆。**

        房产（property）  地址、坐标、地块面积、房型、床卫车位 —— 房子本身的事实
        挂牌（listing）   价格、文案、图片、中介、状态 —— 一次**售卖活动**

    今天主键是 `rea-<REA 的挂牌 id>`，也就是说**同一套房子重新挂牌就是新的一行**，
    与上一次挂牌的成交、调研、坐标全部断开。这已经在几处付出代价：

      · VPSR 的成交记录是**房产**的，不是广告的 —— 想接「这套 2019 年卖过多少」
        就必须有房产实体可挂
      · Vicmap 地籍同理
      · 地理编码按 listing id 缓存，重新挂牌会再查一次同一个地址

    将来的形状是 `property` ← `listing`（一次活动）← `listing_snapshot`（活动中的
    时刻）。**在拆之前，写入侧按未来的边界分组**：房产类字段就地更新（`_upsert`
    里的 COALESCE），挂牌类字段变了就追加快照。这样那次拆表是搬移，不是考古。
    """

    __tablename__ = "listing"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(
        String(32), default="domain_api", server_default="domain_api"
    )
    source_id: Mapped[str] = mapped_column(String(64))
    address: Mapped[str] = mapped_column(Text)
    suburb: Mapped[str] = mapped_column(String(64), index=True)
    postcode: Mapped[str | None] = mapped_column(String(8))

    beds: Mapped[int] = mapped_column(Integer)
    baths: Mapped[float] = mapped_column(Float)
    carspaces: Mapped[int] = mapped_column(Integer)
    property_type: Mapped[str] = mapped_column(String(16), index=True)
    land_size_sqm: Mapped[int | None] = mapped_column(Integer)

    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    status: Mapped[str] = mapped_column(
        String(16), default="still_listed", server_default="still_listed", index=True
    )
    """§5.1.3：只有 still_listed 进重评集合。sold 不删 —— 它是 eval 的标签源。

    ⚠️ **`default=` 不够，必须同时给 `server_default=`。** 本项目所有写入都是裸 SQL，
    而 `default=` 是 SQLAlchemy 的 Python 侧默认值，只在 ORM 插入时生效 ——
    裸 SQL 的 INSERT 若省略该列，拿到的是 NULL 而不是默认值。
    `candidate_state.retry_count` 就是这么炸的（NotNullViolationError）。
    """

    sold_price: Mapped[int | None] = mapped_column(Integer)
    """成交价 —— **观察到的市场事实**（已售页面上印着的那个数）。

    与 `listing_label.sold_price` 刻意分开：那一列是**人工标注**。前者答「市场给了
    多少」，后者答「我记下的是多少」。中介不公布价格时这里是 NULL 而 status 仍是
    sold —— 对应 `ValueState.AWAITING_PRICE`。"""

    sold_at: Mapped[date | None] = mapped_column(Date)

    first_seen_at: Mapped[datetime] = mapped_column()
    last_seen_at: Mapped[datetime] = mapped_column()

    __table_args__ = (
        UniqueConstraint("source", "source_id", name="uq_listing_source"),
        # §5.1.4 失效查询的驱动索引
        Index("ix_listing_active", "status", "suburb", "property_type"),
        Index("ix_listing_sold_at", "sold_at"),
        CheckConstraint(
            "sold_price IS NULL OR sold_price > 0", name="ck_listing_sold_price_positive"
        ),
        # 封闭取值就该有 CHECK（迁移 0017 补的）—— 写错一个状态值不会报错，
        # 只会让这一行从 `WHERE status = 'still_listed'` 里静默消失。
        CheckConstraint(_in_enum("status", ListingStatus), name="ck_listing_status"),
    )


class ListingSnapshot(Base):
    """append-only。每次采集到变化就追加一行 —— 价格历史不可篡改。"""

    __tablename__ = "listing_snapshot"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), index=True)
    snapshot_at: Mapped[datetime] = mapped_column(index=True)
    """§5.1.1 的输入源时间戳之一：`scored_at < listing_at` ⇒ 房源侧失效。"""

    asking_price: Mapped[int | None] = mapped_column(Integer)
    price_guide_text: Mapped[str | None] = mapped_column(Text)
    """中介的价格原文，**给模型看的那份**。

    ⚠️ 曾经是 `String(64)`，实测装不下：EOI 房源的文案是「截止时间 + 指示价区间」
    拼起来的，最长 91 字符（`Expressions of Interest Close Tue 18 Aug 3.00pm —
    Indicative price: $2,100,000 - $2,300,000`）。这类文案没有可靠的长度上限 ——
    中介想写多长就多长 —— 所以用 Text 而不是换一个更大的 varchar。
    """
    status: Mapped[str] = mapped_column(String(16))
    description: Mapped[str | None] = mapped_column(Text)

    image_templates: Mapped[JsonList] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    """房源照片的 URL 模板（含 `{size}` 占位符）。契约见 `NormalizedListing`。

    **放快照而不是 `listing`**：中介会换图、加图，而快照本来就是「这一刻这套房子
    长什么样」的 append-only 记录。放 listing 表则每次换图都在原地覆盖，
    和价格历史不可篡改的语义打架。

    ⚠️ `server_default` 不能省 —— 本项目所有写入都是裸 SQL，`default=` 那个
    Python 侧默认值永远不会触发，列会是 NULL 而不是 `[]`。
    """

    floorplan_templates: Mapped[JsonList] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    """户型图的 URL 模板。与 `image_templates` 同源同形，**分列而不是合并**。

    合并会省掉一列，但也会永久丢掉「哪张是户型图」——  URL 本身看不出来
    （都是 `reastatic.net/{size}/<hash>/image.jpg`，扩展名也不可靠）。
    分开是这条信息唯一的存放处。契约层的理由见 `NormalizedListing`。
    """

    agency: Mapped[str | None] = mapped_column(String(128))
    auction_date: Mapped[date | None] = mapped_column()
    next_inspection_at: Mapped[datetime | None] = mapped_column()
    change_kind: Mapped[str] = mapped_column(String(16))
    """diff 引擎输出：NEW / PRICE_CHANGED / CONTENT_CHANGED / RELISTED /
    REMOVED / UNCHANGED。

    `CONTENT_CHANGED` 是 ingest 端点加的：改文案、换图、加户型图同样会让
    divergence 与 triage 失效，但它们不是改价 —— 记成 `PRICE_CHANGED` 会污染
    价格历史。
    """

    __table_args__ = (
        CheckConstraint(_in_enum("status", ListingStatus), name="ck_listing_snapshot_status"),
    )


# ═══════════════════════════════════════════════════════════ 评估输入（版本化）
class UserPreferenceRow(Base):
    """§5.1.1 的输入源。`changed_at` 参与失效比较；`version` 只做归因。

    **每个用户一套。** 在此之前这是个单例，于是两个预算不同的人共用一份偏好，
    分数互相覆盖且不报错。
    """

    __tablename__ = "user_preference"

    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    """**全局递增**，不是每人从 1 开始 —— 它的用途是「这个分数按哪一版偏好算的」，
    全局唯一更好排查；每人独立编号要一张计数表，买不到任何东西。"""
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    changed_at: Mapped[datetime] = mapped_column(index=True)
    payload: Mapped[JsonDict] = mapped_column()
    """UserPreference 契约的 model_dump()。整块存 —— 偏好字段会频繁增删，
    拆列会让每次产品迭代都产生迁移。"""


class CriterionSetRow(Base):
    """用户自定义准则集（版本化）。契约见 `bluebower_contracts.criteria`。

    **与 `user_preference` 分表而非塞进它的 payload**：两者的变更节奏不同。改一个
    通知阈值不该让所有房源的准则判定失效，而增删一条准则必须让 fit_score 重算 ——
    合表会把这两件事绑死，且 `eval_run.rubric_version` 再也分不清曲线跳变的来源。
    """

    __tablename__ = "criterion_set"

    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    changed_at: Mapped[datetime] = mapped_column(index=True)
    payload: Mapped[JsonList] = mapped_column()
    """`CriterionSet.criteria` 的 model_dump()。整块存 —— 准则是**用户自定义**的，
    条数与形状都不固定，拆列意味着每加一种准则类型就要迁移一次。"""


class CriterionAssessmentRow(Base):
    """单条准则对单个房源的判定。

    **独立成表而不是塞进 `listing_valuation` 的 JSON**：eval 要按准则聚合 ——
    「school 这条准则在多少房源上判不出来」「哪条准则的覆盖率最低」都是
    `GROUP BY criterion_key` 的一句 SQL，而在 JSON 里做同样的事既慢又难读。
    覆盖率本身是 §7 的指标之一。
    """

    __tablename__ = "criterion_assessment"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), index=True)
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    """判定依赖**这个人的**准则集，所以判定本身也属于他。"""
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    criterion_set_version: Mapped[int] = mapped_column(Integer)
    criterion_key: Mapped[str] = mapped_column(String(64), index=True)

    verdict: Mapped[str] = mapped_column(String(12))
    """satisfied / unsatisfied / unknown。"""
    score: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[str] = mapped_column(Text)
    assessed_at: Mapped[datetime] = mapped_column()

    __table_args__ = (
        # 契约层的 `CriterionAssessment` 校验器已经拦过一次，但**本项目所有写入都是
        # 裸 SQL**，绕过 Pydantic 轻而易举。把这条不变式钉在数据库上：
        # UNKNOWN 表示「判不了」，它带分数就说明有人把「不知道」当成了一档分数，
        # 而那正是 `aggregate_fit` 的归一化最不能容忍的事。
        CheckConstraint(
            "(verdict = 'unknown') = (score IS NULL)",
            name="ck_assessment_unknown_has_no_score",
        ),
        Index("ix_assessment_listing_version", "listing_id", "criterion_set_version"),
    )


class ValuationRubricRow(Base):
    """§5.1 触发条件 4。缺这张表会静默污染去重规则与 precision@10 时间序列。"""

    __tablename__ = "valuation_rubric"

    version_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    changed_at: Mapped[datetime] = mapped_column(index=True)
    prompt: Mapped[str] = mapped_column(Text)
    anchors: Mapped[JsonDict] = mapped_column()


class MarketBaselineRow(Base):
    """维州政府 VPSR。已核实：只有 suburb × property_type × quarter 的聚合中位价。"""

    __tablename__ = "market_baseline"

    suburb: Mapped[str] = mapped_column(String(64), primary_key=True)
    property_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    quarter: Mapped[str] = mapped_column(String(8), primary_key=True)
    median_price: Mapped[int] = mapped_column(Integer)
    sale_count: Mapped[int | None] = mapped_column(Integer)
    published_at: Mapped[datetime] = mapped_column(index=True)
    """§5.1.1 的输入源时间戳之一。"""

    __table_args__ = (CheckConstraint("median_price > 0", name="ck_baseline_positive"),)


# ═══════════════════════════════════════════════════════════ 评估输出
class ResearchReportRow(Base):
    """独立存表**就是为了跨轮复用**（§5.1.4）—— 偏好/rubric 变更时只重跑 Valuation。"""

    __tablename__ = "research_report"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), index=True)
    created_at: Mapped[datetime] = mapped_column()
    listing_snapshot_id: Mapped[int] = mapped_column(ForeignKey("listing_snapshot.id"))
    """绑定到具体快照 —— 房源变了则这份调研也失效。"""
    payload: Mapped[JsonDict] = mapped_column()
    degraded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class ListingValuation(Base):
    """§5.1.1：一个时间锚（scored_at）+ 两个归因字段。

    **归因字段不参与失效判断** —— 失效由 `scored_at` 与各输入源 `changed_at` 比较得出。
    保留版本号是为了：看板显示「此分数按你上一版预算计算」、
    §7 的 precision@10 按 rubric 版本分组。
    """

    __tablename__ = "listing_valuation"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    """⚠️ 主键里有人，是因为**分数本身就是相对某个人的偏好算出来的**。
    此前主键只有 listing_id，于是两个预算不同的用户跑同一套房，后跑的直接覆盖
    先跑的 —— 没有冲突、没有报错，只是看板上的数字悄悄换了个人的口径。"""
    scored_at: Mapped[datetime] = mapped_column(index=True)

    preference_version: Mapped[int] = mapped_column(Integer)
    rubric_version: Mapped[str] = mapped_column(String(64), index=True)
    listing_snapshot_id: Mapped[int] = mapped_column(ForeignKey("listing_snapshot.id"))

    fit_score: Mapped[float] = mapped_column(Float, index=True)
    value_score: Mapped[float] = mapped_column(Float, index=True)
    fit_rationale: Mapped[str] = mapped_column(Text)
    value_rationale: Mapped[str] = mapped_column(Text)
    red_flags: Mapped[JsonList] = mapped_column(JSONB)
    comparisons: Mapped[JsonList] = mapped_column(JSONB)
    divergence: Mapped[JsonDict] = mapped_column()
    confidence: Mapped[str] = mapped_column(String(8))

    __table_args__ = (
        CheckConstraint("fit_score BETWEEN 0 AND 100", name="ck_fit_range"),
        CheckConstraint("value_score BETWEEN 0 AND 100", name="ck_value_range"),
    )


class CandidateStateRow(Base):
    """§3.1.2 终态机。**终态相对偏好版本终止，不是绝对终止** —— 故带 preference_version。"""

    __tablename__ = "candidate_state"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    preference_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    state: Mapped[str] = mapped_column(String(24), index=True)
    lane: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column()
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """`mark_state` 的 INSERT 不列这一列（ON CONFLICT 分支才读它做 +1），
    所以必须有 **DB 侧**默认值 —— 见 `Listing.status` 的说明。"""
    detail: Mapped[str | None] = mapped_column(Text)


# ═══════════════════════════════════════════════════════════ 检索（§5.6）
class ListingEmbedding(Base):
    """§5.6：v1 **不建向量索引** —— 个人可比候选池是几百到低几千行，
    pgvector 暴力精确扫描是亚毫秒级且结果精确；HNSW 只带来调参复杂度与召回损失。
    """

    __tablename__ = "listing_embedding"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    feature_vec: Mapped[list[float] | None] = mapped_column(Vector(16))
    """结构化特征，归一化后。⚠️ 价格与面积**不进**此向量 ——
    余弦相似度丢幅度：$800k/500sqm 与 $1.6M/1000sqm 的余弦相似度是 1.0。"""
    text_vec: Mapped[list[float] | None] = mapped_column(Vector(512))
    """neutral_summary + feature_tags 的 embedding（Azure OpenAI，dimensions=512）。"""
    feedback_vec: Mapped[list[float] | None] = mapped_column(Vector(512))
    """§5.6 方案 C，阶段 8：「这套房命中了我过去拒绝的理由」。"""

    embedding_model: Mapped[str] = mapped_column(String(64))
    """换模型后新旧向量**不可比**，混查得到无意义结果。存了才能批量重 embed。"""
    source_text_hash: Mapped[str] = mapped_column(String(64))
    """中介改文案常见但多为无关改动 —— 有 hash 才能只在实质变化时重算。"""
    embedded_at: Mapped[datetime] = mapped_column()


class SuburbAdjacency(Base):
    """§5.6 陷阱 2：地理不进 embedding。手工整理的目标区邻接表（不需全维州 79 个）。"""

    __tablename__ = "suburb_adjacency"

    suburb: Mapped[str] = mapped_column(String(64), primary_key=True)
    neighbour: Mapped[str] = mapped_column(String(64), primary_key=True)


# ═══════════════════════════════════════════════════════════ 反馈与通知
class FeedbackRow(Base):
    __tablename__ = "feedback"

    __table_args__ = (
        CheckConstraint(_in_enum("verdict", FeedbackVerdict), name="ck_feedback_verdict"),
        # 「最近 N 条带理由的反馈」是主题归纳每次都要问的一句，而它按人、按时间倒序。
        # 没有这个索引就是全表扫再排序 —— 现在几十行无所谓，但这张表只增不减。
        Index("ix_feedback_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.id", ondelete="CASCADE"), index=True)
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    verdict: Mapped[str] = mapped_column(String(8))
    """`FeedbackVerdict`。CHECK 由枚举生成（`_in_enum`）—— 迁移 0018 补上了它，
    初始迁移漏了，而写错一个值（`"Liked"`）数据库照收，然后那一行在按方向分组的
    归纳里静默消失。"""
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column()


class DismissedThemeRow(Base):
    """「别再提这条」。design.md §5.5。

    ## 为什么这件事必须落库

    主题归纳每次调用都是重新读一遍全部理由 —— 它没有记忆。用户忽略掉一条提案，
    下一次打开准则页，同一条会原样再出现一次。那不是一个小瑕疵：一个反复提出
    已经被拒绝过的建议的界面，会被整块学会忽略，连带把真正有用的那几条一起埋掉。

    存的是**忽略这个动作**，不是主题本身。主题是每次算出来的（不落库，见
    `ThemeProposal`），这张表只回答「这个键我说过不要」。

    ⚠️ `theme_key` 由模型生成，所以它**只是尽量稳定**：同一批理由第二次归纳
    可能给出一个略微不同的键，那时被忽略过的主题会再冒出来一次。已知的代价，
    理由见 `InducedTheme.theme_key`。
    """

    __tablename__ = "dismissed_theme"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    theme_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    """`bluebower_contracts.dismissal_key` 的产物 —— `<verdict>:<slug>`。
    方向是键的一部分：忽略负向的「土地面积」不该连带消掉正向的那一条。"""
    dismissed_at: Mapped[datetime] = mapped_column()
    """留着是为了将来能回答「忽略了多久之后又想看了」—— 目前没有消费方。
    一人一键一行（复合主键），重复忽略靠它挡掉而不是靠应用层先查后插。"""


class WatchlistRow(Base):
    __tablename__ = "watchlist"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    watched_at: Mapped[datetime] = mapped_column()
    note: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(String(16))
    sold_price: Mapped[int | None] = mapped_column(Integer)
    """⚠️ 无法从政府数据自动回填（只有 suburb 中位价，非逐笔）。见 contracts 的说明。"""


class ListingLabelRow(Base):
    """人工标签 —— eval 的地面真相。契约见 `bluebower_contracts.evaluation`。

    **两轴的形状不同不是不对称，是它们本来就不同**：`fit` 是主观评分（只有用户
    知道「多符合我的偏好」），`sold_price` 是市场裁决（「这个价合不合理」最终由
    成交价回答）。让人给 value 打 1–10 是把它当成偏好；让模型打则让指标测「模型
    与自己一致」。

    与 `watchlist.sold_price` 的区别是 population：那一列属于关注列表，要求先关注
    才能记；这里是任何一套被标注过的房源。
    """

    __tablename__ = "listing_label"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """标签属于打标签的人 —— `fit` 评的就是"多符合**我的**偏好"。"""
    fit: Mapped[int | None] = mapped_column(Integer)
    sold_price: Mapped[int | None] = mapped_column(Integer)
    """⚠️ 无法自动回填 —— 政府数据只有 suburb 中位价，非逐笔。手工录入。"""
    note: Mapped[str | None] = mapped_column(Text)
    labelled_at: Mapped[datetime] = mapped_column()

    preference_version: Mapped[int | None] = mapped_column(Integer)
    criterion_set_version: Mapped[int | None] = mapped_column(Integer)
    """标注当时的版本。任意一个与当前不同 ⇒ 卡片上显示「待复核」。

    fit 标签评的是「多符合**当时的**我」。偏好变了之后旧标签未必还成立，而
    一个布尔的「已 review」表达不了这件事 —— 它会让过期标签静默地继续参与指标。
    """

    __table_args__ = (
        # 契约层校验过一次，但所有写入都是裸 SQL，绕过 Pydantic 轻而易举。
        # 上限与 `FIT_MAX` 同步 —— 改刻度要同时改这里、契约、和一次迁移。
        CheckConstraint("fit IS NULL OR fit BETWEEN 1 AND 10", name="ck_label_fit_range"),
        CheckConstraint(
            "sold_price IS NULL OR sold_price > 0", name="ck_label_sold_price_positive"
        ),
    )


class NotificationStateRow(Base):
    __tablename__ = "notification_state"

    listing_id: Mapped[str] = mapped_column(ForeignKey("listing.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), primary_key=True
    )
    """这一行属于谁。删号由数据库连带删掉，不靠应用层自觉。"""
    last_notified_at: Mapped[datetime | None] = mapped_column()
    last_notified_fit: Mapped[float | None] = mapped_column(Float)
    last_notified_value: Mapped[float | None] = mapped_column(Float)
    last_notified_reason: Mapped[str | None] = mapped_column(String(32))
    last_notified_criterion_set_version: Mapped[int | None] = mapped_column(Integer)
    """`rubric_version` 只解释得了 value_score —— fit 由准则算出，改一条准则会让
    所有 fit 平移。两个版本号都要记，否则一次准则重排会被读成「几十套房子同时
    变好了 +12 分」。"""
    last_notified_rubric_version: Mapped[str | None] = mapped_column(String(64))
    """跨 rubric 版本比较分数无意义 —— 「提高 +10」必须以同版本为前提。"""


# ═══════════════════════════════════════════════════════════ 可观测与评估
class TraceSpan(Base):
    """§6.1：**主存储必须与领域表同库** —— 因为 trace 同时承担 usage metering
    且预算熔断在控制路径上读它，而 eval 的多项查询要 join 领域表。
    """

    __tablename__ = "trace_span"

    span_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), index=True
    )
    """这笔花费算给谁。**可空** —— 系统级的 span（eval、维护任务）不属于任何人。

    配额靠它：`run_cost(run_id)` 回答"这一轮花了多少"，而产品要问的是"这个用户
    今天花了多少"。没有这一列就问不出来。"""
    parent_span_id: Mapped[str | None] = mapped_column(String(32), index=True)
    trace_id: Mapped[str] = mapped_column(String(64), index=True)
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    listing_id: Mapped[str | None] = mapped_column(String(64), index=True)

    name: Mapped[str] = mapped_column(String(128), index=True)
    started_at: Mapped[datetime] = mapped_column()
    ended_at: Mapped[datetime | None] = mapped_column()
    latency_ms: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(Text)

    attributes: Mapped[JsonDict] = mapped_column()
    """含 gen_ai.* 与 bluebower.cost.usd / unit_price 快照。"""
    payload_input: Mapped[JsonDict | None] = mapped_column()
    payload_output: Mapped[JsonDict | None] = mapped_column()
    """OTel attribute 只能放标量 —— 大 JSON 走这两列。"""

    __table_args__ = (
        # 预算熔断的热查询：SUM(cost) WHERE run_id = ?
        Index("ix_span_run_cost", "run_id", "name"),
    )


class EvalRun(Base):
    __tablename__ = "eval_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column()
    kind: Mapped[str] = mapped_column(String(32))
    """golden / ablation。`/evals/ablations` 只看后者。"""
    subset: Mapped[str | None] = mapped_column(String(32))
    """smoke / full。**必须参与分组** —— 十条与全量的 precision 分母不同、
    覆盖的房源不同，串成一条曲线会让 PR 与 merge 的交替看起来像质量波动。
    NULL = 那次跑的是整个 golden set，或那次运行早于这个概念。"""
    rubric_version: Mapped[str] = mapped_column(String(64))
    """precision@10 按 rubric 版本分组 —— 否则曲线跳变分不清是模型变好还是 rubric 换了。"""
    criterion_set_version: Mapped[int | None] = mapped_column(Integer)
    """fit_score 现在由准则算出，不再来自模型 —— 所以 `rubric_version` 只解释得了
    value_score。改一条准则或重排优先级会让所有 fit_score 平移，归因靠这一列。"""
    git_sha: Mapped[str | None] = mapped_column(String(40))
    variant: Mapped[str | None] = mapped_column(String(64))
    """消融实验的臂：with_baseline / no_baseline / fixed_depth / conflict_driven。"""

    __table_args__ = (Index("ix_eval_run_series", "kind", "subset", "variant", "started_at"),)
    """门禁每次都按 (kind, subset, variant) 取最近两行 —— 它唯一的查询形状。"""


class EvalMetric(Base):
    __tablename__ = "eval_metric"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    eval_run_id: Mapped[int] = mapped_column(ForeignKey("eval_run.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    """precision_at_10_fit / precision_at_10_value / spearman / research_trigger_precision …"""
    value: Mapped[float] = mapped_column(Float)
    detail: Mapped[JsonDict | None] = mapped_column()
