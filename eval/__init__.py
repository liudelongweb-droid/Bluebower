"""评估框架。design.md §7 / roadmap 阶段 2。

    uv run python -m eval.run                    # 度量当前库里的分数
    uv run python -m eval.gate --subset smoke    # 与上一次比，回归则 exit 1

分四层，边界是「需要什么才能跑」：

    metrics.py   纯算术                     无依赖，可单测
    labels.py    读标注文件                 只需文件系统
    harness.py   标签 × 分数 → 指标 → 落库   需要 Postgres
    gate.py      两次 eval_run 相比         需要 Postgres

⚠️ **这一层不产生分数**，只度量已经存在的分数。评分是 orchestrator 的事
（`uv run bluebower-worker --once`）。理由见 `harness` 的模块 docstring。
"""

__all__: list[str] = []
