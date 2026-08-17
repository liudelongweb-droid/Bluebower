"""契约模型共用的 JSON schema 配置。

## 为什么需要这一条

`weight_rationale: str | None = None` 有默认值，于是它在 OpenAPI 里是 **optional**，
而 openapi-typescript 把 optional 生成成 `weight_rationale?: string | null`。

但**响应里它一定在** —— FastAPI 序列化时会把默认值一起写出去。那个 `?` 描述的是
「构造这个对象时可以不传」，不是「读到的 JSON 里可能没有」。前端拿着带 `?` 的类型，
就得为一个不会发生的情况多写一路 `undefined` 分支；更糟的是那一路会悄悄改掉语义 ——
`unlisted_score === null`（判 UNKNOWN）与 `undefined`（字段没来）在 UI 上是同一个
勾选框的两种相反状态，而它们本来就不该同时存在。

`json_schema_serialization_defaults_required=True` 让**序列化**方向的 schema 把这些
字段标成必需（仍然可为 null），验证方向不变。于是 FastAPI 会为同一个模型分别产出
`X-Input`（请求体，可省略）与 `X-Output`（响应，一定有）两份 schema —— 这正是事实：
PUT 一条准则时 `weight_rationale` 可以不写，GET 回来时它一定在。

⚠️ 只影响 JSON schema 的生成，不影响校验与序列化行为，也不影响模型进 prompt 的样子。
"""

from __future__ import annotations

from pydantic import ConfigDict

SERIALIZED_DEFAULTS_REQUIRED = ConfigDict(json_schema_serialization_defaults_required=True)
"""给**会出现在 API 响应里**的契约模型用。纯 agent 间传递的模型不需要它。"""
