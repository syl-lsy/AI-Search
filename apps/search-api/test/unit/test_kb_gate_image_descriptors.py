"""unit：门注入候选挂接 KB 图片描述符（REQ-072 批 3 × B22 enforce 轮缺陷修复）。

活体验证缺陷（2026-12-09）：B22 HITL enforce 态 kb_only 阶段 2 不跑 kb_search
（`route_by_approval` 直达 merge_dedupe），直接复用 `gate_payload.kb_candidates`
注入 state.candidates（约束④）——而描述符挂接原只在 kb_search 节点内，门注入
候选不带 `image`/`child_images` → fuse_rerank.select_images 无图可发 → enforce
轮零出图。修复=把挂接逻辑抽为共享助手，门载荷候选在写 payload 前同口径挂接。

本文件钉住：
- `kb.image.answer_enabled=true`：门载荷候选带路径①（caption chunk 自身
  `image`）与路径②（父节点文本 chunk `child_images`）描述符——与 kb_search
  候选行同形态（都出自 `_candidate_from_row`）；
- `answer_enabled=false`（缺省）：零描述符查询、候选零图片键（G3 逐字节现状）；
- shadow 观测态（无 candidates 注入消费面）：零描述符查询（不白跑 DB）；
- 描述符查询失败吞掉，不阻断门判定（图片是附属面）。
"""

from typing import Any

import pytest

from app.agent.nodes import kb_gate as kb_gate_module
from app.agent.nodes.kb_gate import kb_gate

_DOC = "44444444-4444-4444-8444-000000000001"
_IMG_OWN = {"image_id": "11111111-1111-4111-8111-000000000001", "width": 800, "height": 600}
_IMG_CHILD = {"image_id": "22222222-2222-4222-8222-000000000002", "width": 1200, "height": 900}


class _FakeRetriever:
    """门内双通道 + 图片描述符假体（记录描述符调用，零 DB 零网络）。"""

    def __init__(
        self,
        *,
        bm25_rows: list[dict[str, Any]] | None = None,
        own: dict[str, dict[str, Any]] | None = None,
        by_parent: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
        descriptor_exc: BaseException | None = None,
    ) -> None:
        self.bm25_rows = bm25_rows or []
        self.own = own or {}
        self.by_parent = by_parent or {}
        self.descriptor_exc = descriptor_exc
        self.descriptor_calls: list[list[dict[str, Any]]] = []

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        return list(self.bm25_rows)

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        return []

    async def image_descriptors(
        self, candidates: Any, *, user_id: Any
    ) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], list[dict[str, Any]]]]:
        self.descriptor_calls.append([dict(c) for c in candidates])
        if self.descriptor_exc is not None:
            raise self.descriptor_exc
        return self.own, self.by_parent


class _FakeRerank:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(
        self, query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float | None]:
        self.calls += 1
        return [0.9 - 0.1 * i for i in range(len(documents))]


def _row(
    chunk_id: str,
    *,
    node_id: str,
    heading_path: list[str] | None = None,
    channel: str = "bm25",
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": _DOC,
        "content": f"内容 {chunk_id}",
        "score": 10.0,
        "heading_path": heading_path or ["文档", "第一章"],
        "node_id": node_id,
        "channel": channel,
    }


def _spec(*, answer_enabled: bool, shadow: bool = False) -> dict[str, Any]:
    return {
        "kb": {
            "per_query_top_k": 30,
            "rrf_k": 60,
            "kb_fuse_top_k": 20,
            "dual_channel_timeout_s": 3,
            "type_weights": {"factoid": [0.7, 0.3]},
            "es_enabled": True,
            "embedding_enabled": True,
            "image": {"answer_enabled": answer_enabled},
        },
        "hitl": {
            "enabled": True,
            "shadow": shadow,
            "skip_query_types": ["navigational", "temporal"],
            "preview_count": 3,
            "preview_chars": 200,
            "timeout_s": 120,
            "on_timeout": "hybrid",
            "note_max_chars": 500,
            "noise_floor": {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0},
        },
    }


def _state(spec: dict[str, Any], queries: list[str]) -> dict[str, Any]:
    return {
        "spec": spec,
        "rewritten_queries": queries,
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "00000000-0000-4000-8000-000000000001",
        "correction_round": 0,
    }


def _config(retriever: _FakeRetriever) -> dict[str, Any]:
    return {"configurable": {"kb_retriever": retriever, "model_mapping": {"rerank": "qwen3-rerank"}}}


def _hit_retriever(*, answer_enabled: bool, descriptor_exc: BaseException | None = None) -> _FakeRetriever:
    """单子问题两行：图片 caption chunk（路径①）+ 父节点文本 chunk（路径②）。

    heading_path 顶层相异——绕开 `rrf_fuse_kb` 同章节兄弟归并（去叶端同前缀仅留
    最高分），保证载荷并集两行都在。
    """
    return _FakeRetriever(
        bm25_rows=[
            _row("img-chunk", node_id="fs:blk:img1", heading_path=["文档甲", "图"]),
            _row("parent-chunk", node_id="fs:blk:p1", heading_path=["文档乙", "父段"]),
        ],
        own={"img-chunk": _IMG_OWN} if answer_enabled else {},
        by_parent={(_DOC, "fs:blk:p1"): [_IMG_CHILD]} if answer_enabled else {},
        descriptor_exc=descriptor_exc,
    )


def _patch_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank())
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)


async def test_gate_payload_candidates_attach_image_descriptors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """answer_enabled=true：门载荷候选带路径①`image` 与路径②`child_images`。"""
    _patch_gate(monkeypatch)
    retriever = _hit_retriever(answer_enabled=True)

    update = await kb_gate(_state(_spec(answer_enabled=True), ["问题一"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    assert retriever.descriptor_calls, "门候选应触发一次描述符批量查询"
    payload = update["kb_gate_payload"]
    by_chunk = {card["chunk_id"]: card for card in payload["kb_candidates"]}
    # 路径①：caption chunk 自身
    assert by_chunk["img-chunk"]["image"] == _IMG_OWN
    # 路径②：父节点文本 chunk 带出其下图片；自身非 caption chunk 不写 image
    assert by_chunk["parent-chunk"]["child_images"] == [_IMG_CHILD]
    assert "image" not in by_chunk["parent-chunk"]
    # 门注入源即 state.candidates（turn_service 原样注入 list）——chunk_id 齐全
    assert set(by_chunk) == {"img-chunk", "parent-chunk"}


async def test_gate_payload_g3_without_answer_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：answer_enabled=false → 零描述符查询、候选零图片键（逐字节现状）。"""
    _patch_gate(monkeypatch)
    retriever = _hit_retriever(answer_enabled=False)

    update = await kb_gate(_state(_spec(answer_enabled=False), ["问题一"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    assert retriever.descriptor_calls == []
    cards = update["kb_gate_payload"]["kb_candidates"]
    assert all("image" not in card and "child_images" not in card for card in cards)


async def test_gate_shadow_skips_descriptor_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """shadow 观测态无 candidates 注入消费面 → 零描述符查询（不白跑 DB）。"""
    _patch_gate(monkeypatch)
    retriever = _hit_retriever(answer_enabled=True)

    update = await kb_gate(
        _state(_spec(answer_enabled=True, shadow=True), ["问题一"]), _config(retriever)
    )

    assert update["kb_gate_action"] == "hybrid"
    assert retriever.descriptor_calls == []


async def test_gate_descriptor_failure_never_breaks_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """描述符查询异常 → 吞掉（图片是附属面），门判定照常 await。"""
    _patch_gate(monkeypatch)
    retriever = _hit_retriever(answer_enabled=True, descriptor_exc=RuntimeError("db down"))

    update = await kb_gate(_state(_spec(answer_enabled=True), ["问题一"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    cards = update["kb_gate_payload"]["kb_candidates"]
    assert {card["chunk_id"] for card in cards} == {"img-chunk", "parent-chunk"}
    assert all("image" not in card and "child_images" not in card for card in cards)
