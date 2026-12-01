"""判分输入装配（D5/OQ-39 拍板口径——装配两函数签名定案）。

- `assemble_judging_input(capture, item)`：判分输入全集（item_ref/query/query_type/
  search_strategy/answer_md/retrieval_context/sources/expected_output/expected_docs/
  instructions/trajectory）——retrieval_context ← final_state["fused"]（条目正文
  字段=snippet，2026-11-30 fuse_rerank.py 实证）；
- `build_compact_projection(capture)`：紧凑投影（仅 query + answer_md + sources
  [{ref_no,title,url,source_type}] 白名单键；不含 turn_events/trace/检索原文）。

污染过滤挂点（D8）：`assemble_judging_input` 内执行块名单过滤（产品链路零改动）
——命中条目剔除、命中 URL 记入 JudgingInput.contamination_hits（eval_items.meta.
contamination 载体形状）。
"""

from dataclasses import dataclass, field
from typing import Any, Mapping

from app.benchmarks.contamination import filter_retrieval_context, load_blocklist

#: fused 条目正文字段名（fuse_rerank.py:101/199/211 实证——snippet 承载检索正文）
FUSED_TEXT_FIELD: str = "snippet"

#: 紧凑投影 sources 白名单四键（api.d.ts Source 投影同形；防泄漏面）
_COMPACT_SOURCE_KEYS: tuple[str, ...] = ("ref_no", "title", "url", "source_type")


@dataclass
class JudgingInput:
    """判分输入全集（六维度判分函数族 s3 的统一入参形状）。"""

    item_ref: str
    query: str
    query_type: str | None
    search_strategy: str | None
    answer_md: str
    retrieval_context: list[Any]
    sources: list[dict[str, Any]]
    expected_output: str | None
    expected_docs: list[Any]
    instructions: str | None
    trajectory: list[Any]
    # D8 污染过滤命中记录（块名单剔除的 url；eval_items.meta.contamination 载体）
    contamination_hits: list[str] = field(default_factory=list)


@dataclass
class CompactProjection:
    """紧凑投影（OQ-39：仅 query + answer_md + sources 白名单四键）。"""

    query: str
    answer_md: str
    sources: list[dict[str, Any]]


def assemble_judging_input(capture: Mapping[str, Any], item: Mapping[str, Any]) -> JudgingInput:
    """capture（sink.record 载荷的 final_state 投影）+ dataset item → 判分输入。

    防御形态：capture 非 Mapping / 键缺省 → 空值兜底（历史畸形轮不炸装配面）。
    """
    if not isinstance(capture, Mapping):
        capture = {}
    if not isinstance(item, Mapping):
        item = {}
    fused = capture.get("fused")
    retrieval_context = list(fused) if isinstance(fused, list) else []
    sources_raw = capture.get("sources")
    sources = list(sources_raw) if isinstance(sources_raw, list) else []
    query_type_raw = capture.get("query_type")
    strategy_raw = capture.get("search_strategy")
    # D8 污染过滤（过滤点=本函数；产品链路零改动）：块名单前缀命中剔除+记录
    retrieval_context, contamination_hits = filter_retrieval_context(
        retrieval_context, load_blocklist()
    )
    return JudgingInput(
        item_ref=str(item.get("id", "")),
        query=str(capture.get("query") or item.get("input") or ""),
        query_type=str(query_type_raw) if isinstance(query_type_raw, str) else None,
        search_strategy=str(strategy_raw) if isinstance(strategy_raw, str) else None,
        answer_md=str(capture.get("answer_md") or ""),
        retrieval_context=retrieval_context,
        sources=sources,
        expected_output=(
            str(expected) if (expected := item.get("expected_output")) is not None else None
        ),
        expected_docs=list(item.get("expected_docs") or []),
        instructions=(
            str(instructions) if (instructions := item.get("instructions")) is not None else None
        ),
        trajectory=list(capture.get("trajectory") or []),
        contamination_hits=contamination_hits,
    )


def build_compact_projection(capture: Mapping[str, Any]) -> CompactProjection:
    """紧凑投影（sources 白名单四键；其余键一律不出——防泄漏面同 D4 口径）。"""
    if not isinstance(capture, Mapping):
        capture = {}
    sources: list[dict[str, Any]] = []
    sources_raw = capture.get("sources")
    for entry in sources_raw if isinstance(sources_raw, list) else []:
        if not isinstance(entry, Mapping):
            continue
        sources.append({key: entry.get(key) for key in _COMPACT_SOURCE_KEYS})
    return CompactProjection(
        query=str(capture.get("query") or ""),
        answer_md=str(capture.get("answer_md") or ""),
        sources=sources,
    )
