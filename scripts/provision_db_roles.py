"""给受限角色 `bluebower_app` 设登录口令，并把它验一遍。

    uv run python scripts/provision_db_roles.py --generate        # 生成口令并打印一次
    APP_DB_PASSWORD=... uv run python scripts/provision_db_roles.py

迁移 0016 只给角色加了 LOGIN 属性，**没设口令** —— 迁移进版本库，口令不能进版本库。
没有口令的 LOGIN 角色连不上（Azure Postgres 要求密码认证），所以这一步跑之前，
那个角色仍然只能靠 owner `SET ROLE` 切过去用。

用 owner 的 `DATABASE_URL` 连库改口令，然后**用新口令真连一次**，确认三件事：

    ① 能登录
    ② 绑了归属就只看得见那个人的行（RLS 生效）
    ③ 建不了表（没有 DDL 权限 —— 这正是让 API 用它的理由）

口令不写进任何文件。`--generate` 打印一次，你自己放进 `.env` 的
`APP_DATABASE_URL` 与生产的 Key Vault。**再跑一次就是轮换**：改口令不影响策略、
授权和已建的连接串形状，只需要把新的 DSN 发给应用。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import sys

import asyncpg
from bluebower_memory import APP_ROLE, app_role_dsn, create_pool
from bluebower_memory.db import normalize_dsn_for_asyncpg

logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
log = logging.getLogger("provision")


async def _set_password(pool: asyncpg.Pool, password: str) -> None:
    async with pool.acquire() as conn:
        # `ALTER ROLE` 不接受参数，所以让**服务端**去引号化：`format(%L)` 比在
        # Python 里拼引号可靠，也不会把口令写进任何日志或语句缓存的字面量里。
        statement = await conn.fetchval(
            "SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', $1::text, $2::text)",
            APP_ROLE,
            password,
        )
        await conn.execute(statement)


async def _verify(admin_dsn: str, password: str) -> bool:
    """用新口令真连一次。**不验就等于没配** —— 口令设错的表现是应用起不来，
    而那时离这里已经隔了一次部署。"""
    conn = await asyncpg.connect(normalize_dsn_for_asyncpg(app_role_dsn(admin_dsn, password)))
    try:
        who = await conn.fetchval("SELECT current_user")
        log.info("① 登录成功，current_user = %s", who)

        user_id = await conn.fetchval("SELECT id FROM app_user LIMIT 1")
        if user_id is None:
            # RLS 生效时，没绑归属就一行都看不见 —— 这本身就是证据。
            log.info("② 未绑归属时 app_user 读到 0 行（策略生效）")
        else:
            log.error("② 未绑归属却读到了 app_user 的行 —— 策略没生效，检查迁移 0015")
            return False

        try:
            await conn.execute("CREATE TABLE _provision_probe (x int)")
        except asyncpg.InsufficientPrivilegeError:
            log.info("③ 建表被拒 —— 没有 DDL 权限，符合预期")
            return True
        await conn.execute("DROP TABLE _provision_probe")
        log.error("③ 这个角色居然建得了表 —— 它不该有 public 上的 CREATE 权限")
        return False
    finally:
        await conn.close()


async def main() -> int:
    parser = argparse.ArgumentParser(prog="provision_db_roles")
    parser.add_argument(
        "--generate",
        action="store_true",
        help="生成一个随机口令并打印（否则从 APP_DB_PASSWORD 读）",
    )
    args = parser.parse_args()

    admin_dsn = os.environ.get("DATABASE_URL", "")
    if not admin_dsn:
        log.error("DATABASE_URL 没设 —— 这一步要用 owner 账号连库")
        return 2

    password = os.environ.get("APP_DB_PASSWORD", "")
    if args.generate:
        # token_urlsafe 可能含 `-` 与 `_`，两者在 DSN 里都是安全字符；
        # 真正需要转义的是 `@` 和 `:`，而这个字母表里没有。
        password = secrets.token_urlsafe(24)
    if not password:
        log.error("给个口令：--generate，或者设 APP_DB_PASSWORD")
        return 2

    pool = await create_pool(admin_dsn)
    try:
        await _set_password(pool, password)
        log.info("已给 %s 设置口令", APP_ROLE)
    finally:
        await pool.close()

    if not await _verify(admin_dsn, password):
        return 1

    if args.generate:
        # 只在生成时打印。从环境变量读的那条路径上，口令是调用方给的，
        # 再打印一遍只是多一处泄漏点。
        log.info("把这一行放进 .env（生产放 Key Vault，键名 app-database-url）：")
        sys.stdout.write(f"APP_DATABASE_URL={app_role_dsn(admin_dsn, password)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
