"""拿到模型客户端时，这次调用的归属一定已经绑好了。design.md §6.1。

## 为什么这件事值得一条测试

API 里 span 的归属只有一个来源：`bind_user` 设的 contextvar（`ambient_user`）。
而在这个进程里，**没有归属的 span 根本写不进去** —— `trace_span` 挂着 RLS 策略，
裸连接写一条 `user_id=NULL` 会被拒。也就是说「忘了绑」的后果不是少记一条，
是那次调用彻底不留痕迹：钱花了，账上没有，预算熔断也看不见。

所以绑定挂在**客户端这个依赖**上，而不是写在各个端点里：拿不到客户端就发不出
调用，而拿客户端的路上一定绑好了人。这条测试钉住那个位置。
"""

from __future__ import annotations

import pytest
from bluebower_api.auth import AuthUser
from bluebower_api.deps import get_anthropic
from bluebower_telemetry.ambient import ambient_user


class _State:
    anthropic = "client-sentinel"


@pytest.mark.asyncio
async def test_the_user_is_bound_while_the_client_is_held() -> None:
    user = AuthUser(id="user-1", email="a@example.com")
    seen: list[str | None] = []

    gen = get_anthropic(_State(), user)  # type: ignore[arg-type]
    client = await anext(gen)
    seen.append(ambient_user())
    with pytest.raises(StopAsyncIteration):
        await anext(gen)

    assert client == "client-sentinel"
    assert seen == ["user-1"], "端点拿到客户端时，归属必须已经在 context 里"


@pytest.mark.asyncio
async def test_the_binding_does_not_outlive_the_request() -> None:
    """contextvar 不还原的话，下一个请求的 span 会被记到上一个人头上 ——
    而那是**跨用户的记账错误**，比不记账更糟。"""
    user = AuthUser(id="user-1", email="a@example.com")

    gen = get_anthropic(_State(), user)  # type: ignore[arg-type]
    await anext(gen)
    with pytest.raises(StopAsyncIteration):
        await anext(gen)

    assert ambient_user() is None


@pytest.mark.asyncio
async def test_it_is_an_async_dependency() -> None:
    """⚠️ 同步 `def` 依赖会被 FastAPI 丢进线程池，contextvar 设在那边的线程里，
    端点所在的协程读不到 —— 症状与压根没绑一模一样，而且测不出来。

    钉住「它是异步生成器」这一点，比钉住任何行为都直接。
    """
    import inspect

    assert inspect.isasyncgenfunction(get_anthropic)
