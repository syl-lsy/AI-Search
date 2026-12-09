"""integration：KB 图片文本化 DB 面（REQ-072/A58，KB 图片管线批 3）。

真库验证（.env.test）：
- `KbImageTextRepository.apply_text_results` 写回 text_status/text_source/caption +
  按 `kb_chunks.meta->>'image_id'` 回填 chunk_id；
- `KbRetriever.image_descriptors` 路径①（chunk_id）与路径②（doc_id,parent_node_id）
  真 SQL 投影，user_id 归属与 stored 门生效。

**测试隔离（批 5 门禁甄别修复）**：每用例自造唯一 UUID（uuid4）+ finally 自清理
（逆 FK 序），避免固定 id 跨运行残留污染共享测试库；配合 conftest
`_truncate_core_tables` 补齐 kb 域三表，清库后整文件连跑恒绿。
"""

import uuid
from dataclasses import dataclass

import pytest

from app.rag.image_text import ImageTextResult, KbImageTextRepository
from app.rag.retrieval import KbRetriever

_USER = "00000000-0000-4000-8000-000000000001"  # .env.test DEFAULT_USER_ID（迁移 seed）


@dataclass(frozen=True)
class _Ids:
    doc: uuid.UUID
    chunk: uuid.UUID
    image: uuid.UUID


async def _cleanup(ids: _Ids) -> None:
    """逆 FK 序清场（kb_images → kb_chunks → kb_documents）。"""
    from sqlalchemy import delete

    from app.db.models.kb import KbChunk, KbDocument
    from app.db.models.kb_image import KbImage
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        await session.execute(delete(KbImage).where(KbImage.id == ids.image))
        await session.execute(delete(KbChunk).where(KbChunk.id == ids.chunk))
        await session.execute(delete(KbDocument).where(KbDocument.id == ids.doc))
        await session.commit()


async def _seed() -> _Ids:
    """自造唯一 id 播种（doc → chunk → image 顺序落行）。"""
    from app.db.models.kb import KbChunk, KbDocument
    from app.db.models.kb_image import KbImage
    from app.db.session import get_session_factory

    ids = _Ids(doc=uuid.uuid4(), chunk=uuid.uuid4(), image=uuid.uuid4())
    async with get_session_factory()() as session:
        session.add(
            KbDocument(
                id=ids.doc,
                user_id=uuid.UUID(_USER),
                doc_type="docx",
                title="图片文档",
                status="ready",
            )
        )
        await session.flush()  # kb_chunks/kb_images FK → kb_documents 须先落行
        session.add(
            KbChunk(
                id=ids.chunk,
                kb_doc_id=ids.doc,
                user_id=uuid.UUID(_USER),
                chunk_index=0,
                content="图表：季度营收 1200 万",
                token_count=10,
                embedding=[0.0] * 1024,
                meta={
                    "node_id": "fs:blk:img1",
                    "heading_path": ["图片文档"],
                    "image_id": str(ids.image),
                },
            )
        )
        await session.flush()  # kb_images.chunk_id FK → kb_chunks 须先落行
        session.add(
            KbImage(
                id=ids.image,
                user_id=uuid.UUID(_USER),
                doc_id=ids.doc,
                node_id="fs:blk:img1",
                parent_node_id="fs:blk:p1",
                block_id="img1",
                image_token="tok",
                object_key=f"kb/{_USER}/{ids.doc}/img/img1.png",
                ext="png",
                content_type="image/png",
                width=800,
                height=600,
                status="stored",
                chunk_id=ids.chunk,
            )
        )
        await session.commit()
    return ids


@pytest.mark.requires_db
async def test_apply_text_results_links_chunk_and_updates_row(migrated_db) -> None:
    ids = await _seed()
    try:
        repo = KbImageTextRepository()
        result = ImageTextResult(
            image_id=str(ids.image),
            text_status="done",
            text_source="ocr",
            ocr_text="图表：季度营收 1200 万",
            caption="图表：季度营收 1200 万",
        )
        await repo.apply_text_results(str(ids.doc), [result])

        from app.db.models.kb_image import KbImage
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            row = await session.get(KbImage, ids.image)
            assert row is not None
            assert row.text_status == "done"
            assert row.text_source == "ocr"
            assert row.caption == "图表：季度营收 1200 万"
            assert row.chunk_id == ids.chunk
    finally:
        await _cleanup(ids)


@pytest.mark.requires_db
async def test_image_descriptors_own_and_parent_paths(migrated_db) -> None:
    ids = await _seed()
    try:
        from app.db.session import get_session_factory

        retriever = KbRetriever(session_factory=get_session_factory())
        own, by_parent = await retriever.image_descriptors(
            [
                {"chunk_id": str(ids.chunk), "kb_doc_id": str(ids.doc), "node_id": "fs:blk:img1"},
                {"chunk_id": str(uuid.uuid4()), "kb_doc_id": str(ids.doc), "node_id": "fs:blk:p1"},
            ],
            user_id=_USER,
        )
        assert own[str(ids.chunk)] == {
            "image_id": str(ids.image),
            "width": 800,
            "height": 600,
        }
        assert by_parent[(str(ids.doc), "fs:blk:p1")] == [
            {"image_id": str(ids.image), "width": 800, "height": 600}
        ]
    finally:
        await _cleanup(ids)


@pytest.mark.requires_db
async def test_image_descriptors_scoped_by_user(migrated_db) -> None:
    ids = await _seed()
    try:
        from app.db.session import get_session_factory

        retriever = KbRetriever(session_factory=get_session_factory())
        own, by_parent = await retriever.image_descriptors(
            [{"chunk_id": str(ids.chunk), "kb_doc_id": str(ids.doc), "node_id": "fs:blk:p1"}],
            user_id=str(uuid.uuid4()),  # 跨用户 → 零描述符
        )
        assert own == {} and by_parent == {}
    finally:
        await _cleanup(ids)
