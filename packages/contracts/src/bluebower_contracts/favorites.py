"""收藏的状态词汇。design.md §5。

这两个枚举同时被三处消费：`packages/memory` 的 CHECK 约束、API 的请求/响应模型、
以及 ingest 端点里的裸 SQL。**放在契约层是为了让它们只有一处定义** —— 此前它们是
散在各处的裸字符串，`detected_as` 甚至有三种写法（models 的 CHECK、迁移的 CHECK、
API 的 `Literal[...]`），改一个值要记得改三个地方，漏改哪一处都不报错。

⚠️ **迁移里刻意不 import 这两个枚举。** alembic 的迁移必须自包含：它记录的是
「当时的 schema 长什么样」，而枚举会随产品演进增删取值。让一条 2026 年的迁移在
2027 年跟着新枚举跑，等于让历史被后来的代码改写。所以迁移里写死字面量，
两边靠这份 docstring 和 CHECK 约束名对上。
"""

from __future__ import annotations

from enum import StrEnum


class FavoriteStatus(StrEnum):
    """一条收藏此刻处于哪个状态。

    取消收藏**不删行**，改成 `REMOVED`。"收了又取消"是一条真实的负向信号，而且是
    最强的那一类 —— 用户看过、认真到愿意收藏、然后改了主意。删掉之后，这套房子在
    库里与从未被看上过的房子毫无区别。
    """

    ACTIVE = "active"
    """还在清单里。看板问的永远是这一档。"""
    REMOVED = "removed"
    """收过又取消了。留着是为了偏好学习，不参与「我的收藏」。"""


class FavoriteTrigger(StrEnum):
    """这条收藏是怎么被察觉到的。

    ⚠️ 两者必须分开，否则"今天收藏了几套"这个数字会失真：装扩展之前就收藏过的
    房源全是 `ON_LOAD`，它们不是今天的动作。

    判定依据在扩展的 content.js —— REA 的按钮在首屏渲染成"未收藏"，一秒后客户端
    拉到用户的收藏列表才翻过来，这在 DOM 上与用户真的点了收藏完全一样。区分靠的是
    **翻转前面有没有真实手势**。
    """

    USER_ACTION = "user-action"
    """我们看着他点的 —— 翻转紧跟在一次 pointerdown / keydown 之后。"""
    ON_LOAD = "on-load"
    """打开页面时就已经是收藏态，或由 REA 客户端补上的状态。"""
