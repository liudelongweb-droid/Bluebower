"""行级安全 —— 漏写 WHERE 的后果从「查到别人的」变成「查不到」

Revision ID: 0015_row_level_security
Revises: 0014_per_user_scoring
Create Date: 2026-08-19

0014 把 user_id 加到了 13 张表上，`Repo.for_user()` 让每条查询自动带上归属。
那是**应用层的保险**，它的失效方式是：某天有人加一条新查询忘了带 `WHERE
user_id`。那时不会报错，只会把别人的数据返回给你，中间没有任何一层会察觉。

RLS 把这个失效方式换掉。策略挂在表上，数据库在每个查询上自动加条件 ——
漏写 WHERE 的那条查询返回 0 行。少数据是看得见的 bug，串数据是看不见的事故。

## 为什么要一个新角色

**RLS 不作用于表的 owner。** 应用连库用的就是建表的那个角色，所以策略对它一行
都不生效。两条路：

  FORCE ROW LEVEL SECURITY   让 owner 也受约束。代价是**所有**路径都被过滤 ——
                             包括本文件这类迁移里的回填 UPDATE、worker 查「谁有
                             待办」、登录时按 Google sub 找 app_user、eval 跨用户
                             算指标。它们没设 `app.user_id`，于是安静地影响 0 行。
  换一个非 owner 的角色       ← 选这条

`bluebower_app` 是 NOLOGIN 角色，**没有独立密码，不改连库的方式**：DSN、连接池、
账号全不动，改的是拿到连接之后的第一句 SQL（见 `bluebower_memory.db.scope_to_user`）。
迁移、脚本、eval、worker 找用户这些跨用户的系统路径不发 `SET ROLE`，仍是 owner，
照常绕过 —— 这是刻意的：把它们也关进策略里只会逼我们再造一个后门。

⚠️ **它防的是代码写错，不防被攻破的应用进程** —— 后者自己能 `RESET ROLE` 切回去。
真要防那个，运行时需要一个独立的登录角色和密码。策略与授权是同一套，届时只要把
`DATABASE_URL` 换成那个角色，一条策略都不用改。

## 归属靠会话变量传

连接池是共享的，所以「现在是谁」不能绑在连接上，只能每次取用时设：

    SELECT set_config('role', 'bluebower_app', false),
           set_config('app.user_id', '<uid>', false)

`current_setting('app.user_id', true)` 在**没设**时返回 NULL，于是 `user_id = NULL`
为 NULL，一行都过不了。忘记设 = 查不到，而不是查到全部 —— 失败方向是安全的那侧。
归还连接时 asyncpg 会 `RESET ALL`，角色和 user_id 不会串到下一个请求。

## 共享表不设策略

`listing` / `listing_snapshot` / `research_report` / `market_baseline` /
`valuation_rubric` / `listing_embedding` / `suburb_adjacency` 是关于房子和市场的
事实，本来就该所有人共享（见 0014 关于 research_report 占单套成本 43% 的那段）。
`eval_run` / `eval_metric` 是系统表。这些只授权，不挂策略。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0015_row_level_security"
down_revision: str | None = "0014_per_user_scoring"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "bluebower_app"

OWNED = (
    "browse_event",
    "dismissed_theme",
    "favorite",
    "user_preference",
    "criterion_set",
    "criterion_assessment",
    "listing_valuation",
    "candidate_state",
    "listing_label",
    "feedback",
    "watchlist",
    "notification_state",
    "trace_span",
    "work_queue",
)
"""按 user_id 分的表。**迁移里把表名写死**，不 import models —— 迁移必须自洽
（同 0014：契约里的枚举值也是在迁移里逐字拼出来的）。

⚠️ **这份清单是「有没有想到」的检查表，不是「跑没跑过」的记录。**
`test_rls_coverage.py` 拿它与 models.py 里带 user_id 的表对账，所以新表要补进来；
但本迁移在既有的库上不会重跑，那张表的策略必须由它自己那条迁移建出来
（`dismissed_theme` → 0018）。
"""

SELF = {"app_user": "id"}
"""app_user 上「属于我」的那一列是主键本身。登录（按 Google sub 找人、建人）走
owner 连接，那时还不知道自己是谁 —— 那是系统路径，不受策略约束。"""

POLICY = "app_user_owns_row"


def upgrade() -> None:
    # ── 角色。CREATE ROLE 没有 IF NOT EXISTS，且本地/CI/Azure 可能已经建过。
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN;
            END IF;
            -- 现有账号必须是它的成员才能 SET ROLE 过去。写成 format(%I) 而不是
            -- `TO CURRENT_USER`：后者在旧版本上不是合法的 grantee 写法。
            EXECUTE format('GRANT {APP_ROLE} TO %I', current_user);
        END $$;
        """
    )

    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    # 以后新建的表也要授到 —— 否则加一张表就得记得回来补一次授权，而忘了的表
    # 症状是运行时 permission denied，只在那条路径被走到时才暴露。
    #
    # ⚠️ 默认权限只对**执行这条语句的角色**建的对象生效。迁移一直由同一个账号跑，
    # 所以够用；换账号跑迁移就要重跑这两行。
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE}"
    )

    for table, column in ((t, "user_id") for t in OWNED):
        _protect(table, column)
    for table, column in SELF.items():
        _protect(table, column)


def _protect(table: str, column: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    # `FOR ALL` 一条策略同时管读与写：USING 决定看得见哪些行，WITH CHECK 决定
    # 能写出哪些行。**只有 USING 的话，写别人的 user_id 是允许的** —— 那正是
    # 「串数据」里更糟的一半。
    #
    # `TO {APP_ROLE}` 让策略只针对运行时角色。owner 本就绕过，写出来是为了让
    # 读到这段的人知道这条策略的作用对象是谁。
    op.execute(
        f"""
        CREATE POLICY {POLICY} ON {table}
            FOR ALL TO {APP_ROLE}
            USING ({column} = current_setting('app.user_id', true))
            WITH CHECK ({column} = current_setting('app.user_id', true))
        """
    )


def downgrade() -> None:
    for table in (*OWNED, *SELF):
        op.execute(f"DROP POLICY IF EXISTS {POLICY} ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM {APP_ROLE}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE USAGE, SELECT ON SEQUENCES FROM {APP_ROLE}"
    )
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {APP_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {APP_ROLE}")
    # 角色留着不删：删它要求先清掉它在**每个数据库**里的权限，而降级只连得到
    # 这一个。一个没有登录权限、没有任何授权的空角色是无害的。
