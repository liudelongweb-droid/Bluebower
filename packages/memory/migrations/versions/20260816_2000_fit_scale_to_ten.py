"""widen listing_label.fit from 1–5 to 1–10

Revision ID: 0009_fit_scale_to_ten
Revises: 0008_listing_label
Create Date: 2026-08-16

五档偏低。刻度粗细只影响一件事 —— 并列多不多（Spearman 第一步就把分数换成秩，
数值全丢掉），而五档在 golden set 涨到 30 条时每档会挤六套，分辨率被吃掉一大半。
评分量表的可复现性在 7–10 档之间最好；100 档反而更糟，因为多出来的区分度
两周后重标就不复现，那是噪音而 Spearman 会当信号读。

## 已有标签 ×2

存量的 1–5 分乘 2 落到新刻度上。这个变换**恰好保留两个指标**：

  · 秩不变（严格单调）             ⇒ `spearman_fit` 逐位相同
  · 相关线 4/5 → 8/10 锚在同一句话  ⇒ `precision@k` 的相关集合相同

所以迁移之前落的 `eval_run` 仍然与之后的可比，曲线上不会出现一个由刻度变化
造成的假跳变。

⚠️ **但迁移出来的分数不比原来更精确。** 一个 6 分来自「3/5」，用户从来没有在
5、6、7 之间做过选择。它是那次判断的忠实换算，不是一次更细的判断 —— 需要更细
就回卡片上重点一下。这里没有字段记录「这条是换算来的」，因为唯一的补救办法
（重新标注）本来就只要点一下。

## 为什么不是清空重标

只有四条，清空确实更干净。但清空会丢掉 `eval_run` 的基线可比性，而那条基线是
下一步「重排准则 → 看 spearman_fit 有没有变好」的对照组 —— 它比四次点击值钱。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009_fit_scale_to_ten"
down_revision: str | None = "0008_listing_label"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 顺序要紧：先放宽约束，再改数据。反过来 UPDATE 会撞上旧的 BETWEEN 1 AND 5。
    op.drop_constraint("ck_label_fit_range", "listing_label", type_="check")
    op.execute("UPDATE listing_label SET fit = fit * 2 WHERE fit IS NOT NULL")
    op.create_check_constraint(
        "ck_label_fit_range", "listing_label", "fit IS NULL OR fit BETWEEN 1 AND 10"
    )


def downgrade() -> None:
    """回到 1–5。**有损** —— 奇数分会被向下取整到偶数档再折半。

    这是刻度收窄的必然代价，不是实现的缺陷：新刻度上表达的区分度在旧刻度上
    没有位置放。写出来是为了让人在跑 downgrade 之前就知道会丢什么。
    """
    op.drop_constraint("ck_label_fit_range", "listing_label", type_="check")
    op.execute("UPDATE listing_label SET fit = GREATEST(1, fit / 2) WHERE fit IS NOT NULL")
    op.create_check_constraint(
        "ck_label_fit_range", "listing_label", "fit IS NULL OR fit BETWEEN 1 AND 5"
    )
