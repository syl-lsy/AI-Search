"""unit：KB 图片 caption chunk 发射（REQ-072/A58，KB 图片管线批 3——pipeline 接线）。

钉住的语义：
- `kb.image.text_enabled=false`（缺省）→ 图片文本化阶段零调用，`kb_chunks` 行集
  与切分产物逐字节一致（G3：kb_chunks/ES/向量索引零变更）；
- `text_enabled=true` → 阶段产出的 caption chunk 追加在正文 chunk 之后进同一批
  `replace_chunks`（ES/向量走既有通道零改动），并在替换后写回 `kb_images`
  （text_status/text_source/caption/chunk_id）；
- 图片级失败/空不上调文档失败（阶段异常吞掉只留 WARN，正文照常入库）。
"""

from typing import Any

import pytest

from app.rag import pipeline as kb_pipeline
from app.rag.chunker import Chunk, ChunkingResult
from app.rag.image_text import ImageTextResult

from test.unit.test_kb_pipeline import _DOC_ID, _USER_ID, _FakeMinio, _FakeRepo, _row


class _FakeStage:
    def __init__(self, *, chunks: list[Chunk] | None = None, results: list[Any] | None = None) -> None:
        self.prepare_calls: list[dict[str, Any]] = []
        self.finalize_calls: list[tuple[str, list[Any]]] = []
        self.chunks = chunks or []
        self.results = results or []
        self.raise_on_prepare = False

    async def prepare(self, **kwargs: Any) -> tuple[list[Chunk], list[Any]]:
        self.prepare_calls.append(kwargs)
        if self.raise_on_prepare:
            raise RuntimeError("image text boom")
        return list(self.chunks), list(self.results)

    async def finalize(self, doc_id: str, results: list[Any]) -> None:
        self.finalize_calls.append((doc_id, list(results)))


def _caption_chunk(index: int, image_id: str) -> Chunk:
    return Chunk(
        document_id=_DOC_ID,
        chunk_index=index,
        content="图表：季度营收 1200 万",
        token_count=10,
        heading_path=["文档标题", "第一章"],
        kind="image",
        raw_type="feishu.image",
        node_id="fs:blk:img1",
        loc=None,
        references=[],
        char_start=0,
        char_end=0,
        content_hash="h" * 64,
        image_id=image_id,
    )


def _text_chunk(index: int) -> Chunk:
    return Chunk(
        document_id=_DOC_ID,
        chunk_index=index,
        content=f"正文 {index}",
        token_count=3,
        heading_path=["文档标题"],
        kind="paragraph",
        raw_type="feishu.text",
        node_id=f"fs:blk:p{index}",
        loc=None,
        references=[],
        char_start=0,
        char_end=3,
        content_hash=f"h{index}" * 32,
    )


def _stub_chunk_forest(monkeypatch: pytest.MonkeyPatch) -> None:
    def _chunk_forest(*_args: Any, **_kwargs: Any):
        return [
            ChunkingResult(
                document_id=_DOC_ID,
                chunks=[_text_chunk(0), _text_chunk(1)],
                document_text="正文 0\n\n正文 1",
                document_content_hash="c" * 64,
                skipped_units=0,
                oversized_units=0,
            )
        ]

    monkeypatch.setattr(kb_pipeline, "chunk_forest", _chunk_forest)


async def _seed_ir(minio: _FakeMinio) -> None:
    from app.rag.ir_schema import IrNode

    from app.rag.storage import put_ir_json

    root = IrNode(
        id="fs:node:d",
        parent_id=None,
        type="document",
        title="文档标题",
        meta={"raw_type": "feishu.page"},
        children=[],
    )
    await put_ir_json(_USER_ID, _DOC_ID, root, client=minio)


def _make_pipeline(repo: _FakeRepo, minio: _FakeMinio, spec: dict[str, Any], stage: Any) -> Any:
    return kb_pipeline.KbPipeline(
        repo=repo,
        spec_payload_provider=lambda: spec,
        minio_client=lambda: minio,
        worker_count=0,
        image_caption_stage=stage,
    )


async def test_text_disabled_never_calls_stage_and_chunks_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：text_enabled=false → 阶段零调用，行集与切分产物逐字节一致。"""
    _stub_chunk_forest(monkeypatch)
    minio = _FakeMinio()
    await _seed_ir(minio)
    repo = _FakeRepo(_row("chunking"))
    stage = _FakeStage(chunks=[_caption_chunk(2, "11111111-1111-4111-8111-000000000001")])
    stage.raise_on_prepare = True  # 若被调用即失败
    pipeline = _make_pipeline(
        repo, minio, {"kb": {"image": {"enabled": True, "text_enabled": False}}}, stage
    )

    count, content_hash = await pipeline._run_chunking(_row("chunking"))

    assert stage.prepare_calls == [] and stage.finalize_calls == []
    assert count == 2 and content_hash == "c" * 64
    assert [c.chunk_index for c in repo.chunk_replacements[0]["chunks"]] == [0, 1]


async def test_text_enabled_appends_caption_chunk_and_finalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_chunk_forest(monkeypatch)
    minio = _FakeMinio()
    await _seed_ir(minio)
    repo = _FakeRepo(_row("chunking"))
    image_id = "11111111-1111-4111-8111-000000000001"
    result = ImageTextResult(
        image_id=image_id,
        text_status="done",
        text_source="ocr",
        ocr_text="图表显示季度营收 1200 万",
        caption="图表显示季度营收 1200 万",
    )
    stage = _FakeStage(chunks=[_caption_chunk(2, image_id)], results=[result])
    pipeline = _make_pipeline(
        repo, minio, {"kb": {"image": {"enabled": True, "text_enabled": True}}}, stage
    )

    count, _hash = await pipeline._run_chunking(_row("chunking"))

    assert count == 3
    chunks = repo.chunk_replacements[0]["chunks"]
    assert [c.chunk_index for c in chunks] == [0, 1, 2]
    assert chunks[2].image_id == image_id
    assert stage.prepare_calls and stage.prepare_calls[0]["start_index"] == 2
    assert stage.finalize_calls == [(str(_DOC_ID), [result])]


async def test_chunk_row_meta_adds_image_id_only_for_caption_chunk() -> None:
    """data-model §1.8 第八可选键：仅图片 caption chunk 写 `meta.image_id`（不置 null）。"""
    from app.rag.pipeline import chunk_row_meta

    meta = chunk_row_meta(_caption_chunk(0, "11111111-1111-4111-8111-000000000001"))
    assert meta["image_id"] == "11111111-1111-4111-8111-000000000001"
    plain = chunk_row_meta(_text_chunk(0))
    assert "image_id" not in plain


async def test_stage_failure_does_not_fail_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """图片文本化阶段异常 → 吞掉（正文 chunk 照常替换，不上调文档失败）。"""
    _stub_chunk_forest(monkeypatch)
    minio = _FakeMinio()
    await _seed_ir(minio)
    repo = _FakeRepo(_row("chunking"))
    stage = _FakeStage()
    stage.raise_on_prepare = True
    pipeline = _make_pipeline(
        repo, minio, {"kb": {"image": {"enabled": True, "text_enabled": True}}}, stage
    )

    count, _hash = await pipeline._run_chunking(_row("chunking"))

    assert count == 2
    assert len(repo.chunk_replacements[0]["chunks"]) == 2
    assert stage.finalize_calls == []


async def test_embedding_inputs_include_caption_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    """embedding_enabled=true 时向量与 chunk 行同序（caption 走普通行通道）。"""
    _stub_chunk_forest(monkeypatch)
    minio = _FakeMinio()
    await _seed_ir(minio)
    repo = _FakeRepo(_row("chunking"))
    image_id = "11111111-1111-4111-8111-000000000001"
    stage = _FakeStage(
        chunks=[_caption_chunk(2, image_id)],
        results=[
            ImageTextResult(
                image_id=image_id,
                text_status="done",
                text_source="ocr",
                ocr_text="x",
                caption="x",
            )
        ],
    )
    seen: list[list[str]] = []

    async def _fake_embed(texts: list[str], mapping: Any = None) -> list[list[float]]:
        seen.append(list(texts))
        return [[0.0] * 1024 for _ in texts]

    monkeypatch.setattr(kb_pipeline, "embed_texts", _fake_embed)
    pipeline = _make_pipeline(
        repo,
        minio,
        {"kb": {"image": {"enabled": True, "text_enabled": True}, "embedding_enabled": True}},
        stage,
    )

    await pipeline._run_chunking(_row("chunking"))

    assert len(seen[0]) == 3
    assert "季度营收" in seen[0][2]
    assert len(repo.chunk_replacements[0]["embeddings"]) == 3
