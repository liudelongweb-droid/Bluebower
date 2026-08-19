"""每一张按人分的表都必须挂上策略。迁移 0015。

**这条测试防的是「以后加表」。** RLS 的策略写在迁移里，表定义写在 models.py 里，
两边没有任何机制互相牵制：新加一张带 `user_id` 的表、忘了在 0015 的 OWNED 里
补一行，那张表就没有策略 —— 而症状是**什么都不发生**。查询照常返回结果，只是
它不再受行级约束，跟 RLS 从没开过一样。

所以这里不连数据库，只把两份清单对起来：SQLAlchemy 元数据里"有 user_id 的表"，
和迁移里"挂了策略的表"。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from bluebower_memory import Base

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260819_2330_row_level_security.py"
)


def _load(path: Path) -> ModuleType:
    """迁移不是包的一部分（alembic 按路径加载），所以测试也按路径加载。"""
    spec = importlib.util.spec_from_file_location("rls_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_user_scoped_table_has_a_policy() -> None:
    rls = _load(MIGRATION)
    protected = set(rls.OWNED) | set(rls.SELF)

    with_user_column = {
        name for name, table in Base.metadata.tables.items() if "user_id" in table.columns
    }
    # app_user 的归属列是主键本身，不叫 user_id —— 它在 SELF 里单列。
    missing = with_user_column - protected
    assert not missing, (
        f"这些表带 user_id 却没有 RLS 策略：{sorted(missing)}。"
        " 在迁移 0015 的 OWNED 里补上，并写一条新迁移把策略建出来"
        "（0015 已经跑过的库不会因为改它而重跑）。"
    )


OUTSIDE_METADATA = {"work_queue"}
"""不由 SQLAlchemy 定义的表。`work_queue` 的 DDL 在 `queue.py` 里 —— 它是队列的
实现细节，本地是 Postgres、生产是 Service Bus，没有理由出现在领域模型里。"""


def test_policy_list_does_not_name_tables_that_are_gone() -> None:
    """反向也要对上：改名或删表之后，策略清单里留下的名字会让迁移在新库上直接失败。"""
    rls = _load(MIGRATION)
    known = set(Base.metadata.tables) | OUTSIDE_METADATA
    stale = (set(rls.OWNED) | set(rls.SELF)) - known
    assert not stale, f"策略清单里的表已经不存在了：{sorted(stale)}"


def test_shared_tables_are_deliberately_absent() -> None:
    """共享表不挂策略是**刻意**的，不是漏了 —— 钉住这一点，免得有人"顺手补齐"。

    `research_report` 占单套成本的 43%（见迁移 0014）：它是关于房子的事实，
    两个人收藏同一套只调研一次。给它挂上按人分的策略就等于把这份复用作废。
    """
    rls = _load(MIGRATION)
    protected = set(rls.OWNED) | set(rls.SELF)
    for shared in ("listing", "listing_snapshot", "research_report", "market_baseline"):
        assert shared in Base.metadata.tables
        assert shared not in protected
