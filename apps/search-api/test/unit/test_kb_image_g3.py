"""unit：KB 图片 G3 黄金 + content_hash 图片排除（REQ-072/A58，KB 图片管线批 2）。

G3 口径（方案 §3.E / §7.1）：`kb.image.enabled=false`（缺省）时既有飞书导入夹具的
IR / ir.json 字节 / parse_meta / kb_chunks 行集与**改动前基线**逐字节一致。基线
`test/fixtures/kb_image_g3_baseline.json` 于改动前（2026-12-08）实跑捕获。

R53（data-model/方案 §3.E 同步 diff 约束）：`document_content_hash` 清单必须排除图片
节点——否则回填成功/失败让同一文档两次拉取 hash 恒异 → 每轮同步恒判「变更」级联重导
死循环。本文件先写红测试锁死（图片节点文本/caption 变化不影响 hash）。
"""

import json
from pathlib import Path
from typing import Any

import pytest

from app.rag.chunker import ChunkingConfig, chunk_forest
from app.rag.feishu_client import SheetValuesData
from app.rag.feishu_mapper import build_document_node, map_blocks
from app.rag.import_worker import (
    PARSER_FEISHU_BLOCKS,
    backfill_sheet_placeholders,
    build_feishu_parse_meta,
)
from app.rag.ir_schema import IrNode, IrNodeType, serialize_ir
from app.rag.tree_assembler import attach_block_tree

_BASELINE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "kb_image_g3_baseline.json"
_USER = "00000000-0000-4000-8000-000000000001"


# ---- 夹具（与基线捕获脚本逐字同构：page + text + heading + image27 + sheet30 + text）----


def _sdk_page(children: list[str]) -> Any:
    return type("B", (), {"block_id": "page1", "parent_id": "", "children": children, "block_type": 1})()


def _sdk_text(bid: str, content: str, parent: str) -> Any:
    run = type("R", (), {"content": content, "text_element_style": None})()
    elem = type("El", (), {"text_run": run, "mention_doc": None})()
    payload = type("T", (), {"elements": [elem], "style": None})()
    return type("B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 2, "text": payload})()


def _sdk_heading(bid: str, content: str, parent: str, level: int = 1) -> Any:
    run = type("R", (), {"content": content, "text_element_style": None})()
    elem = type("El", (), {"text_run": run, "mention_doc": None})()
    payload = type("T", (), {"elements": [elem], "style": None})()
    return type(
        "B",
        (),
        {
            "block_id": bid,
            "parent_id": parent,
            "children": [],
            "block_type": 2 + level,
            f"heading{level}": payload,
        },
    )()


def _sdk_sheet(bid: str, parent: str, token: str = "shT0kEn") -> Any:
    payload = type("Sheet", (), {"token": token, "row_size": 3, "column_size": 2})()
    return type("B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 30, "sheet": payload})()


def _sdk_image(bid: str, parent: str, token: str = "imgT0kEn") -> Any:
    payload = type("Img", (), {"token": token})()
    return type("B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 27, "image": payload})()


def _baseline_blocks() -> list[Any]:
    return [
        _sdk_page(["b0", "h1", "img1", "sh1", "b2"]),
        _sdk_text("b0", "开头段落。", "page1"),
        _sdk_heading("h1", "小节一", "page1"),
        _sdk_image("img1", "page1"),
        _sdk_sheet("sh1", "page1"),
        _sdk_text("b2", "结尾段落。", "page1"),
    ]


def _baseline() -> dict[str, Any]:
    return json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))


def _chunks_projection(root: IrNode) -> list[dict[str, Any]]:
    result = chunk_forest(root, config=ChunkingConfig())[0]
    return [
        {
            "chunk_index": c.chunk_index,
            "content": c.content,
            "node_id": c.node_id,
            "heading_path": c.heading_path,
            "kind": c.kind,
            "raw_type": c.raw_type,
            "char_start": c.char_start,
            "char_end": c.char_end,
            "content_hash": c.content_hash,
        }
        for c in result.chunks
    ]


async def _build_baseline_tree() -> tuple[IrNode, dict[str, Any]]:
    blocks = _baseline_blocks()
    mapping = map_blocks(blocks, space_id="sp1", node_token="d1")
    doc = build_document_node(
        node_token="d1", title="G3 基线文档", obj_type="docx", obj_edit_time=100, space_id="sp1"
    )
    doc.catalog_ids = ["fs:node:d1"]
    doc.catalog_path = ["G3 基线文档"]
    attach_block_tree(doc, mapping.refs, root_order=mapping.root_order)

    async def _fetch(_token: str) -> SheetValuesData:
        return SheetValuesData(rows=[["列甲", "列乙"], ["甲1", "乙1"]])

    backfill = await backfill_sheet_placeholders(doc, _fetch)
    parse_meta: dict[str, Any] = {
        "pages": None,
        "tables": sum(1 for ref in mapping.refs if ref.node.type.value == "table"),
        "code_blocks": sum(1 for ref in mapping.refs if ref.node.type.value == "code"),
        "parser": PARSER_FEISHU_BLOCKS,
        "feishu": build_feishu_parse_meta(
            space_id="sp1",
            node_token="d1",
            obj_type="docx",
            obj_edit_time=100,
            degraded_blocks=dict(mapping.degraded_blocks),
        ),
    }
    block = backfill.parse_meta_block()
    if block:
        parse_meta["feishu"]["sheet_backfill"] = block
    return doc, parse_meta


# ---- G3 黄金（改动前基线逐字节）----


async def test_g3_primitives_match_pre_change_baseline() -> None:
    """IR / ir.json 字节 / parse_meta / chunks 与改动前基线逐字节一致。"""
    baseline = _baseline()
    doc, parse_meta = await _build_baseline_tree()

    ir_json = serialize_ir(doc)
    assert ir_json == baseline["ir_json"]  # 逐字节（标题/顺序/转义全同）
    assert len(ir_json.encode("utf-8")) == len(baseline["ir_json"].encode("utf-8"))
    assert parse_meta == baseline["parse_meta"]
    assert _chunks_projection(doc) == baseline["chunks"]
    result = chunk_forest(doc, config=ChunkingConfig())[0]
    assert result.document_content_hash == baseline["document_content_hash"]


async def test_g3_image_node_keeps_placeholder_and_absent_from_chunks() -> None:
    """关闭态：图片节点仍是占位（placeholder=true + image_token），不进 chunks。"""
    doc, _meta = await _build_baseline_tree()
    images = [n for n in doc.children if n.type is IrNodeType.IMAGE]
    assert len(images) == 1
    assert images[0].meta["placeholder"] is True
    assert images[0].meta["image_token"] == "imgT0kEn"
    assert all("minio_key" not in n.meta for n in images)
    assert all(chunk.node_id != "fs:blk:img1" for chunk in chunk_forest(doc)[0].chunks)


# ---- R53：content_hash 排除图片节点 ----


def _doc_with_image(text: str | None, meta_extra: dict[str, Any] | None = None) -> IrNode:
    image_meta: dict[str, Any] = {
        "raw_type": "feishu.image",
        "placeholder": True,
        "image_token": "tok",
    }
    image_meta.update(meta_extra or {})
    return IrNode(
        id="fs:node:d",
        parent_id=None,
        type="document",
        title="文档",
        meta={"raw_type": "feishu.page"},
        children=[
            IrNode(id="fs:blk:p1", parent_id="fs:node:d", type="paragraph", text="正文段落。", meta={"raw_type": "feishu.text"}),
            IrNode(id="fs:blk:img1", parent_id="fs:node:d", type="image", text=text, meta=image_meta),
        ],
    )


def test_hash_excludes_image_node_text_and_meta() -> None:
    """图片节点文本（未来 caption）/回填 meta 变化 → document_content_hash 不变（R53）。"""
    base = chunk_forest(_doc_with_image(None))[0].document_content_hash
    caption = chunk_forest(_doc_with_image("图表：季度营收 1200 万"))[0].document_content_hash
    backfilled = chunk_forest(
        _doc_with_image(
            None,
            {"placeholder": False, "minio_key": "kb/u/d/img/img1.png", "width": 800, "height": 600},
        )
    )[0].document_content_hash

    assert base == caption == backfilled
    # 正文变化仍须扰动 hash（排除只针对图片节点，不是整段失聪）
    changed = IrNode(
        id="fs:node:d",
        parent_id=None,
        type="document",
        title="文档",
        meta={"raw_type": "feishu.page"},
        children=[IrNode(id="fs:blk:p1", parent_id="fs:node:d", type="paragraph", text="改了正文。", meta={"raw_type": "feishu.text"})],
    )
    assert chunk_forest(changed)[0].document_content_hash != base


def test_hash_image_only_document_is_stable() -> None:
    """纯图文档：图片节点（有无文本）不影响 hash（无死循环扰动源）。"""
    def _only_image(text: str | None) -> IrNode:
        return IrNode(
            id="fs:node:d",
            parent_id=None,
            type="document",
            title="文档",
            meta={"raw_type": "feishu.page"},
            children=[
                IrNode(
                    id="fs:blk:img1",
                    parent_id="fs:node:d",
                    type="image",
                    text=text,
                    meta={"raw_type": "feishu.image", "placeholder": True, "image_token": "tok"},
                )
            ],
        )

    assert (
        chunk_forest(_only_image(None))[0].document_content_hash
        == chunk_forest(_only_image("caption 文本"))[0].document_content_hash
    )


# ---- P1-1：非飞书 IMAGE 节点（markdown.image 带文本载荷）恢复原路径成 chunk ----


def _doc_with_markdown_image() -> IrNode:
    """markdown 含图文档（评审复现形态：`# 标题 / ![架构图](url) / 正文段落。`）。"""
    return IrNode(
        id="loc:doc:1",
        parent_id=None,
        type="document",
        title="Markdown 文档",
        meta={"raw_type": "markdown.document"},
        children=[
            IrNode(
                id="loc:blk:h1",
                parent_id="loc:doc:1",
                type="heading",
                title="标题",
                level=1,
                meta={"raw_type": "markdown.heading"},
                children=[
                    IrNode(
                        id="loc:blk:img1",
                        parent_id="loc:blk:h1",
                        type="image",
                        text="![架构图](https://example.com/a.png)",
                        meta={"raw_type": "markdown.image", "placeholder": True},
                    )
                ],
            ),
            IrNode(
                id="loc:blk:p1",
                parent_id="loc:doc:1",
                type="paragraph",
                text="正文段落。",
                meta={"raw_type": "markdown.paragraph"},
            ),
        ],
    )


def _doc_without_markdown_image() -> IrNode:
    doc = _doc_with_markdown_image()
    doc.children[0].children = []
    return doc


def test_markdown_image_node_produces_chunk_and_participates_in_hash() -> None:
    """P1-1：仅 `raw_type=="feishu.image"` 排除；markdown.image（带文本载荷）成 chunk
    并计入 document_text/hash（评审已复现 HEAD/工作树差异）。"""
    result = chunk_forest(_doc_with_markdown_image(), config=ChunkingConfig())[0]
    image_chunks = [c for c in result.chunks if c.node_id == "loc:blk:img1"]
    assert len(image_chunks) == 1
    assert "架构图" in image_chunks[0].content
    assert "架构图" in result.document_text
    # 图片行参与 hash：移除后 hash 变化（收窄判定不是整段失聪）
    without = chunk_forest(_doc_without_markdown_image(), config=ChunkingConfig())[0]
    assert without.document_content_hash != result.document_content_hash


# ---- worker 关闭态接线（零图片副作用）----


async def test_worker_disabled_spec_never_touches_image_backfill_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`kb.image.enabled=false`：worker 走关闭报告（零行/零沙箱），输出不变。"""
    from app.rag import import_worker as iw
    from test.unit.test_kb_import_worker import (
        _FakeClient,
        _FakeDocsRepo,
        _FakeJobsRepo,
        _FakePipeline,
        _make_worker,
        _node,
        _pending_job,
    )

    client = _FakeClient(
        [_node("t1", title="G3 基线文档")], blocks_by_obj={"obj-t1": _baseline_blocks()}
    )
    docs = _FakeDocsRepo()
    worker = _make_worker(
        _FakeJobsRepo({"job-1": _pending_job()}), docs, client, pipeline=_FakePipeline(), spec={}
    )
    captured: dict[str, Any] = {}

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        captured["root"] = root
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    row = docs.created_rows[0]
    assert "image_backfill" not in row["parse_meta"]["feishu"]  # 关闭态零块
    image_nodes = [n for n in captured["root"].children if n.type is IrNodeType.IMAGE]
    assert image_nodes and image_nodes[0].meta["placeholder"] is True
    assert "minio_key" not in image_nodes[0].meta
