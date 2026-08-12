"""从编译后的 LangGraph 导出 mermaid 拓扑，覆盖写进设计文档。

    uv run python scripts/export_graph.py           # 打印
    uv run python scripts/export_graph.py --write    # 写回 02-orchestration.md

手画的架构图一定会与代码漂移。这个脚本让 document/design/02-orchestration.md
里的图成为**代码的投影**而不是独立维护的资产 —— 改了 graph.py 就重跑一次。
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys
from datetime import UTC, datetime
from typing import Any, cast

from bluebower_contracts import PropertyType, UserPreference, ValuationRubric
from bluebower_worker.graph import build_graph
from langgraph.checkpoint.memory import InMemorySaver

DOC = pathlib.Path(__file__).resolve().parents[1] / "document/design/02-orchestration.md"
FENCE_START = "```mermaid"
FENCE_END = "```"


def render() -> str:
    """只需要拓扑，所以依赖全部塞 stub —— 节点函数不会被调用。"""
    preference = UserPreference(
        version=1,
        changed_at=datetime.now(UTC),
        budget_max=1_100_000,
        min_beds=3,
        property_types=[PropertyType.HOUSE],
        target_suburbs=["Brunswick"],
    )
    rubric = ValuationRubric(version_hash="stub", changed_at=datetime.now(UTC), prompt="")
    graph = build_graph(
        client=cast(Any, None),
        repo=cast(Any, None),
        tools=[],
        preference=preference,
        rubric=rubric,
        run_id="stub",
        listing_snapshot_id=0,
        checkpointer=InMemorySaver(),
    )
    return graph.get_graph().draw_mermaid().strip()


def write_back(mermaid: str) -> bool:
    text = DOC.read_text(encoding="utf-8")
    pattern = re.compile(rf"{re.escape(FENCE_START)}\n.*?\n{re.escape(FENCE_END)}", re.DOTALL)
    if not pattern.search(text):
        print(f"no mermaid fence found in {DOC}", file=sys.stderr)
        return False
    updated = pattern.sub(f"{FENCE_START}\n{mermaid}\n{FENCE_END}", text, count=1)
    if updated == text:
        print("diagram already up to date")
        return True
    DOC.write_text(updated, encoding="utf-8")
    print(f"updated {DOC}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="写回设计文档")
    args = parser.parse_args()

    mermaid = render()
    if args.write:
        return 0 if write_back(mermaid) else 1
    print(mermaid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
