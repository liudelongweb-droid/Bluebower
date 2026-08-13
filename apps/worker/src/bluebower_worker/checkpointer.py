"""checkpointer —— Redis + 48h TTL。design.md §3.1.4 / §12.7。

**为什么 Redis 而不是 Postgres**：checkpoint 的价值窗口只有**分钟级**
（单候选处理期间，`persist` 提交后即为垃圾），它想要的语义恰好是
**TTL 自动过期** —— 于是：

  · 不必写清理策略（过期是免费的）
  · 不必多一套 Alembic 迁移（Postgres checkpointer 要建自己的表）
  · 领域库保持干净，不堆积序列化的执行状态 blob

**数据生命周期三层**：
  checkpoint    分钟级   只有 LangGraph 自己读     Redis，TTL 48h
  trace span    长期     eval / Cost Agent / UI    Postgres
  领域数据       永久     前端 / diff / 检索 / eval  Postgres

Basic C0 层无持久化/无副本，Redis 重启会丢全部 checkpoint —— 可接受，
损失上界是「当时在飞的那几个候选」，而领域表的粗粒度恢复本来就兜住了。
"""

from __future__ import annotations

import logging

from bluebower_memory import DB_CHECKPOINT

log = logging.getLogger(__name__)


def _redis_url_with_db(url: str, db: int) -> str:
    """独立 db index：重置开发环境时可安全 FLUSHDB 而不炸掉 SSE 通道。

    内存是共享的，所以这不隔离容量 —— 隔离容量靠短 TTL。
    """
    base = url.rstrip("/")
    # redis://host:port  或  redis://host:port/0
    head, _, tail = base.rpartition("/")
    if head.startswith("redis") and tail.isdigit():
        return f"{head}/{db}"
    return f"{base}/{db}"


class _NullCM:
    """让无 Redis 分支与 Redis 分支返回同样的 (saver, cm) 形状。

    调用方 `runner.py` 在 finally 里无条件调 `__aexit__` —— 与其在那里加
    `if saver_cm is not None`，不如让这一层把差异吃掉。
    """

    async def __aexit__(self, *_: object) -> None:
        return None


async def build_checkpointer(redis_url: str, *, ttl_hours: int = 48):
    """返回 (saver, context manager)。`redis_url` 为空时退化为进程内 saver。

    **空串退化是刻意的**：Redis 只承担 checkpoint 与 SSE 通道，而 §3.1.4 的
    「粗级别恢复」（外层查领域表终态跳过已完成候选）本来就不依赖 checkpointer。
    所以开发期完全可以先只有 Postgres —— 少一个要付费且无法停机的组件。

    ⚠️ **生产必须配 Redis**：pod 被驱逐时进程内存一起消失，LangGraph 唯一的
    实质好处（抢占恢复）就被抵消掉了，只剩粗级别恢复兜底。

    ⚠️ 两处需在首次运行时对着已安装版本核对：
      1. `.setup()` 必须在首次使用前调用（建索引）——本函数已包含
      2. TTL 的配置形状（`ttl` 参数的键名与单位）在版本间有过变化。
         若报错，只需改这一个地方 —— 这是把它收进工厂函数的原因。
    """
    if not redis_url:
        log.warning("REDIS_URL 为空 —— 用进程内 checkpointer（仅限开发，见 §3.1.4）")
        return InMemoryFallback.build(), _NullCM()

    from langgraph.checkpoint.redis.aio import AsyncRedisSaver

    url = _redis_url_with_db(redis_url, DB_CHECKPOINT)
    ttl_minutes = ttl_hours * 60

    saver_cm = AsyncRedisSaver.from_conn_string(
        url,
        ttl={"default_ttl": ttl_minutes, "refresh_on_read": False},
    )
    saver = await saver_cm.__aenter__()
    await saver.asetup()
    log.info("checkpointer ready: redis db=%d ttl=%dh", DB_CHECKPOINT, ttl_hours)
    return saver, saver_cm


class InMemoryFallback:
    """测试与本地无 Redis 时的退路。

    **生产不能用**：pod 被驱逐时进程内存一起消失，LangGraph 唯一的实质好处
    （抢占恢复）就被抵消掉了 —— 那时你还是得靠领域表的粗粒度恢复。
    """

    @staticmethod
    def build():
        from langgraph.checkpoint.memory import InMemorySaver

        return InMemorySaver()
