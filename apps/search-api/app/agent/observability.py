"""线上评估 metadata 共享装配面（ARCH §6.6「评估声明键」段；契约载体
docs/research/deep-travel-eval-coverage-plan-20261223.md §2.1/§2.4）。

职责边界（单一装配点，与模式无关）：
- 紧凑投影 `sources_compact` 消费证据切片单一事实源 `evidence_slice.clip_evidence`
  （条目集/顺序/每条字符范围与 prompt 侧同源——对齐原则，忠实度提分批 P0-A）；
  `METADATA_VALUE_MAX_CHARS=200` 保留域收窄为**标量键**（`user_query` 等）：
  `sources_compact` 数组值豁免 200（fast 传 `snippet_max=None` 透传切片原文）。
  注：缺省 `snippet_max=METADATA_VALUE_MAX_CHARS` 仍服务 raw-item 调用方
  （deep writer/degraded_writer 与 legacy 直调）——deep 行为逐字节不变（本批不接线）；
- `with_eval_metadata`：为 deep/travel 轮生成 span config 的**评估声明键**——
  `eval_answer`（答案面过滤键：writer/degraded_writer/将来 travel_writer）/
  `eval_plan`（计划面过滤键：planner）/ `eval_mode`（deep|travel）/ `user_query`
  （复用 fast 既有键，≤200 截断）/ `sources_compact`（仅 answer 面，空供给键省略）/
  `sources_ledger_size`（仅 answer 面，= collected_sources 账本全长）。
- **不写** `search_strategy` / `query_type`：deep 契约书面声明不产出 search_strategy
  （deep_planner.py:17、prompts/deep/planner.txt、type_rules.txt），硬填会污染按策略
  分桶（契约 §2.2 候选 A 否决理由）；fast 的 `search_strategy` 留痕归 synthesis
  `_strategy_metadata`（fast 专属逻辑不进本模块）。
- config 浅拷贝：`callbacks` / `configurable` 原对象保留、既有 metadata 键
  （`langgraph_node` / `turn_id` / `mode` 等）全部保留——langgraph messages 放行门
  （`turn_service._messages_gate` 读 `langgraph_node`）与 Langfuse `UsageCollector`
  挂载依赖此语义。

依赖方向：本模块不 import 任何节点模块，仅依赖 `app.agent.evidence_slice`（纯函数
证据切片——零业务依赖，可安全反向不成立）与 `langchain_core.runnables.RunnableConfig`
（节点 → observability 单向）。travel 将来调同一 helper（`eval_mode` 取 `state.mode`，
自动为 `travel`），本文件不含任何 travel 分支代码。
"""

from collections.abc import Mapping
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig

from app.agent.evidence_slice import clip_evidence

__all__ = [
    "EvalTarget",
    "METADATA_VALUE_MAX_CHARS",
    "merge_config_metadata",
    "sources_compact",
    "with_eval_metadata",
]

#: 观测 metadata 截断上限（ARCH §6.6 v1.43「metadata 单值 ≤200 字符」口径的适用
#: 子域：**标量键** `user_query` 等；`sources_compact` 数组值豁免——条目切片由
#: `evidence_slice.clip_evidence` 统一决定，与 prompt 侧同切片（对齐原则）。
#: `sources_compact` 缺省 `snippet_max` 取本值仅服务 raw-item 调用方（deep 口径
#: 不变）；`url`/`title` 不截断，与 fast 既有形态一致）
METADATA_VALUE_MAX_CHARS: int = 200

#: 评估声明键目标面（answer=用户可见答案面 / plan=规划面）
EvalTarget = Literal["answer", "plan"]

_EVAL_TARGETS: tuple[str, ...] = ("answer", "plan")


def sources_compact(
    items: list[Any],
    *,
    ref_no_key: str | None = None,
    snippet_max: int | None = METADATA_VALUE_MAX_CHARS,
    include_attachments: bool = False,
) -> list[dict[str, Any]]:
    """来源列表紧凑投影 [{ref_no,url,title,snippet,(attachments),(snippet_truncated)}]。

    切片单一事实源：条目/顺序/字符范围全部委托 `evidence_slice.clip_evidence` 决定，
    本函数只做**投影**（不再对 snippet 做字面 `[:200]` 二次截断）；prompt 侧渲染器
    消费同一 `clip_evidence` 返回值（同切片、不同编码：prompt 转义 / metadata 原文）。

    参数口径：
    - `ref_no_key=None`（fast synthesis）：ref_no 由位置生成（1..N）——与 [n] 引用
      编号对齐（`_sources_block` 同序）；`ref_no_key="ref_no"`（deep writer/
      degraded_writer）：ref_no 取条目字段（collected_sources 自带 ref_no；非数值
      防御回落位置编号）；
    - `snippet_max` 缺省 `METADATA_VALUE_MAX_CHARS=200`：仅服务 raw-item 调用方
      （deep 行为逐字节不变）；**fast synthesis 显式传 `snippet_max=None`**——它
      已在入口一次 `clip_evidence(include_attachments=True)`，此处按切片原文透传
      （`sources_compact` 数组值豁免 200）；
    - `include_attachments=True`：透出 KB 附件 `attachments: [{title, content}]`
      （仅存在时；原文不转义）——OQ-02；
    - 总闸触发被裁条带 `snippet_truncated: true`（仅被裁条；OQ-03 增量键）。
    """
    records = clip_evidence(
        items,
        ref_no_key=ref_no_key,
        snippet_max=snippet_max,
        include_attachments=include_attachments,
    )
    compact: list[dict[str, Any]] = []
    for record in records:
        entry: dict[str, Any] = {
            "ref_no": record.get("ref_no"),
            "url": str(record.get("url") or ""),
            "title": str(record.get("title") or ""),
            "snippet": str(record.get("snippet") or ""),
        }
        attachments = record.get("attachments")
        if isinstance(attachments, list) and attachments:
            entry["attachments"] = [
                {
                    "title": str(attachment.get("title") or ""),
                    "content": str(attachment.get("content") or ""),
                }
                for attachment in attachments
                if isinstance(attachment, Mapping)
            ]
        if record.get("snippet_truncated"):
            entry["snippet_truncated"] = True
        compact.append(entry)
    return compact


def merge_config_metadata(
    config: RunnableConfig | None, patch: Mapping[str, Any]
) -> RunnableConfig:
    """config 浅拷贝 + metadata 合并（callbacks/configurable 原样保留，原 metadata 不原地改）。

    新外层 dict + 新 metadata dict；既有 metadata 键全部保留后叠加 `patch` 键。
    """
    base: dict[str, Any] = dict(config or {})
    metadata = dict((config or {}).get("metadata") or {})
    metadata.update(patch)
    base["metadata"] = metadata
    return base  # type: ignore[return-value]


def with_eval_metadata(
    config: RunnableConfig | None,
    state: Mapping[str, Any] | None,
    *,
    target: EvalTarget,
    sources: list[Any] | None = None,
    ledger_size: int | None = None,
    mode: str | None = None,
    ref_no_key: str | None = None,
) -> RunnableConfig:
    """deep/travel 节点 LLM 调用 config 装配（评估声明键 + config 浅拷贝）。

    - `target="answer"` → `eval_answer=True` + 来源面键（`sources_compact` 非空才发、
      `sources_ledger_size` 恒发：**`ledger_size` 必填关键字参数**——漏传即
      TypeError，不静默回落 `len(sources)`（后者只是 top_n 切片长度，会让 citation
      账本上界系统性错小））；
    - `target="plan"` → `eval_plan=True`（无来源面键，`ledger_size` 可省）；
    - `eval_mode`：显式 `mode` 优先，缺省取 `state["mode"]`（deep="deep"、travel 将来
      自动="travel"）；两者皆无则键省略（不伪造值）；
    - `user_query`：`state.query` 截断 ≤200（与 fast 口径逐字一致）。
    """
    if target not in _EVAL_TARGETS:
        raise ValueError(f"unknown eval metadata target: {target!r}")
    if target == "answer" and ledger_size is None:
        raise TypeError("ledger_size is required when target='answer'")
    state_map: Mapping[str, Any] = state if isinstance(state, Mapping) else {}

    metadata: dict[str, Any] = {
        "user_query": str(state_map.get("query") or "")[:METADATA_VALUE_MAX_CHARS],
    }
    resolved_mode = mode if mode is not None else state_map.get("mode")
    if isinstance(resolved_mode, str) and resolved_mode:
        metadata["eval_mode"] = resolved_mode

    if target == "answer":
        metadata["eval_answer"] = True
        items = sources if isinstance(sources, list) else []
        if items:
            metadata["sources_compact"] = sources_compact(items, ref_no_key=ref_no_key)
        metadata["sources_ledger_size"] = int(ledger_size)  # type: ignore[arg-type]
    else:
        metadata["eval_plan"] = True

    return merge_config_metadata(config, metadata)
