"""应用角色变成独立登录账号 —— 顺带两扇写明白的门

Revision ID: 0016_app_login_role
Revises: 0015_row_level_security
Create Date: 2026-08-20

0015 建了 `bluebower_app` 并挂上策略，但它是 NOLOGIN：应用仍以 owner 身份连库，
进库后 `SET ROLE` 切过去。那防的是**代码写错**（漏写 WHERE），防不了别的 ——
同一个连接自己就能 `RESET ROLE` 切回 owner。

这一条让它能自己登录。**API 进程从此不再持有 owner 凭据**：拿到它的连接串也做
不了 DDL、切不回 owner、读不到别人的行。worker 与迁移/脚本/eval 继续用 owner ——
它们本来就跨用户（找「谁有待办」、写系统级 span、算全局指标）。

密码不在这里。迁移进版本库，密码不能进版本库，所以角色只在这里获得 LOGIN 属性，
口令由 `scripts/provision_db_roles.py` 从环境变量注入。**没设密码的 LOGIN 角色连不上**
（Azure Postgres 要求密码认证），所以这一步单独跑之前不会有人能用它登录。

## 两处必须跨用户的读

降权之后有两条路会安静地读到 0 行 —— 它们本来就不是「某个人的数据」：

  登录     按 `google_sub` 找人或建人。**那一刻还不知道自己是谁**，`app.user_id`
           无从设起，而 app_user 上有策略。
  运维看板 §7 的消融对比与每轮成本，聚合的是**所有**用户的 span。

各开一扇门，而不是把 owner 凭据塞回 API：

  `auth_upsert_user(...)`  SECURITY DEFINER 函数。它只能做这一件事 —— 按
                           google_sub upsert 并返回 id，不能读别人的行。
  `trace_span_cross_user`  视图。PG15 起视图默认 `security_invoker = off`，
                           于是它以**视图所有者**（owner）的身份读表，绕过策略。
                           名字取得刺眼是故意的：新写的查询用到它，reviewer
                           应该问「为什么这条查询要跨用户」。只授 SELECT。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0016_app_login_role"
down_revision: str | None = "0015_row_level_security"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "bluebower_app"


def upgrade() -> None:
    # LOGIN 但**不设密码** —— 密码由 provision_db_roles.py 注入，见模块 docstring。
    op.execute(f"ALTER ROLE {APP_ROLE} WITH LOGIN")

    # ── 登录：唯一一处需要在"还不知道你是谁"时写 app_user 的地方
    #
    # `SET search_path` 是 SECURITY DEFINER 函数的必需项：不锁定的话，调用方可以
    # 把自己的 schema 排在前面，让函数体里的 `app_user` 解析到他自己造的表上。
    op.execute(
        """
        CREATE OR REPLACE FUNCTION auth_upsert_user(
            p_id           text,
            p_google_sub   text,
            p_email        text,
            p_display_name text,
            p_picture_url  text,
            p_now          timestamptz
        ) RETURNS text
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            INSERT INTO app_user (id, google_sub, email, display_name, picture_url,
                                  created_at, last_seen_at)
            VALUES (p_id, p_google_sub, p_email, p_display_name, p_picture_url,
                    p_now, p_now)
            ON CONFLICT (google_sub) DO UPDATE
               SET email        = EXCLUDED.email,
                   display_name = EXCLUDED.display_name,
                   picture_url  = EXCLUDED.picture_url,
                   last_seen_at = EXCLUDED.last_seen_at
            RETURNING id
        $$
        """
    )
    # SECURITY DEFINER 函数默认对 PUBLIC 可执行 —— 先收回再点名授予，
    # 否则这扇门对任何能连库的角色都是开的。
    op.execute(
        "REVOKE ALL ON FUNCTION auth_upsert_user(text,text,text,text,text,timestamptz) FROM PUBLIC"
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION auth_upsert_user(text,text,text,text,text,timestamptz)"
        f" TO {APP_ROLE}"
    )

    # ── 运维看板：跨用户的 span 聚合
    op.execute("CREATE OR REPLACE VIEW trace_span_cross_user AS SELECT * FROM trace_span")
    op.execute(f"GRANT SELECT ON trace_span_cross_user TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS trace_span_cross_user")
    op.execute("DROP FUNCTION IF EXISTS auth_upsert_user(text,text,text,text,text,timestamptz)")
    # 收回登录能力。密码留着无妨 —— 没有 LOGIN 属性它一样连不上。
    op.execute(f"ALTER ROLE {APP_ROLE} WITH NOLOGIN")
