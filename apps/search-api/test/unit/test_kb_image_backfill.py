"""unit：飞书 image(27) 占位回填编排（REQ-072/A58，KB 图片管线批 2）。

钉住的语义（方案 §3.E 失败矩阵 + §3.F 沙箱纪律 + data-model §1.7 v1.34 ②）：
- 扫描面仅 image(27) 未回填占位；非占位幂等跳过；
- 超 `max_images_per_doc` 截断计 `truncated`（超出保持占位）；
- `SANDBOX_ENABLED=false` → `sandbox:"disabled"` + `failed.sandbox_disabled`，零沙箱零行；
- 沙箱不可用 → `failed.sandbox_unavailable`（不上调文档级失败）；
- 成功：行 stored（中继完成）→ 写宽高 → IR meta 回填（placeholder=false + minio_key +
  width/height/content_type）；失败：保留占位 + fail_reason 计数；
- 宽高越界置 None（仅展示、不参与安全判定）；
- 关闭态（enabled=false）零 IO。
"""

from typing import Any

from app.rag.image_backfill import (
    ImageBackfillReport,
    backfill_image_placeholders,
    collect_image_placeholders,
)
from app.rag.image_sandbox import ImageJobOutcome, ImageJobResult, SandboxJobUnavailable
from app.rag.ir_schema import IrNode

_DOC = "11111111-1111-4111-8111-111111111111"
_USER = "00000000-0000-4000-8000-000000000001"

_SPEC_ON = {
    "kb": {
        "image": {
            "enabled": True,
            "max_images_per_doc": 200,
            "max_image_mb": 10,
            "sandbox_timeout_s": 120,
        }
    }
}


def _image_node(index: int, *, placeholder: bool = True, token: str | None = None) -> IrNode:
    return IrNode(
        id=f"fs:blk:img{index}",
        parent_id="fs:blk:p1",
        type="image",
        meta={
            "raw_type": "feishu.image",
            "placeholder": placeholder,
            "image_token": token if token is not None else f"tok{index}",
        },
    )


def _doc(*children: IrNode) -> IrNode:
    return IrNode(
        id="fs:node:t1",
        parent_id=None,
        type="document",
        title="文档",
        meta={"raw_type": "feishu.page"},
        children=list(children),
    )


class _FakeStore:
    def __init__(self, *, stored_rows: set[str] | None = None) -> None:
        self.prepared: list[dict[str, Any]] = []
        self.stored: list[tuple[str, int | None, int | None]] = []
        self.failed: list[tuple[str, str]] = []
        self._stored_rows = stored_rows or set()

    async def prepare(self, **kwargs) -> str:
        self.prepared.append(kwargs)
        return f"row-{kwargs['node_id']}"

    async def finalize_dimensions(self, row_id, *, width, height):
        self.stored.append((row_id, width, height))
        if row_id in self._stored_rows:
            return None
        return {
            "object_key": f"kb/{_USER}/{_DOC}/img/{row_id}.png",
            "ext": "png",
            "content_type": "image/png",
            "width": width,
            "height": height,
        }

    async def mark_failed(self, row_id, reason) -> None:
        self.failed.append((row_id, reason))


class _FakeSandbox:
    def __init__(self, outcomes, *, error: Exception | None = None) -> None:
        self.outcomes = outcomes
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def run_job(self, items, *, relay_origin, max_image_mb, long_edge_max=2048):
        self.calls.append(
            {
                "items": list(items),
                "relay_origin": relay_origin,
                "max_image_mb": max_image_mb,
                "long_edge_max": long_edge_max,
            }
        )
        if self.error is not None:
            raise self.error
        return ImageJobResult(ok=True, outcomes=tuple(self.outcomes), pillow_version="13.0.0")


def _outcome(node_id: str, **overrides) -> ImageJobOutcome:
    base = dict(
        node_id=node_id,
        ok=True,
        size_bytes=123,
        width=800,
        height=600,
        sha256="a" * 64,
        ext="png",
        content_type="image/png",
    )
    base.update(overrides)
    return ImageJobOutcome(**base)  # type: ignore[arg-type]


async def test_collect_only_unfilled_image_placeholders() -> None:
    doc = _doc(
        _image_node(1),
        _image_node(2, placeholder=False),
        IrNode(id="fs:blk:p1", parent_id="fs:node:t1", type="paragraph", text="正文", meta={"raw_type": "feishu.text"}),
        IrNode(
            id="fs:blk:other",
            parent_id="fs:node:t1",
            type="image",
            meta={"raw_type": "markdown.image", "placeholder": True},
        ),
    )
    nodes = collect_image_placeholders(doc)
    assert [n.id for n in nodes] == ["fs:blk:img1"]


async def test_disabled_spec_zero_io() -> None:
    store, sandbox = _FakeStore(), _FakeSandbox([])
    doc = _doc(_image_node(1))
    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec={"kb": {"image": {"enabled": False}}},
        row_store=store,
        sandbox_client=sandbox,
    )
    assert report.enabled is False
    assert store.prepared == [] and sandbox.calls == []
    assert doc.children[0].meta["placeholder"] is True  # 占位逐字节现状


async def test_sandbox_disabled_counts_failed_and_keeps_placeholder() -> None:
    store, sandbox = _FakeStore(), _FakeSandbox([])
    doc = _doc(_image_node(1), _image_node(2))
    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
        sandbox_enabled=False,
    )
    assert report.sandbox == "disabled"
    assert report.failed == {"sandbox_disabled": 2}
    assert store.prepared == [] and sandbox.calls == []
    assert all(node.meta["placeholder"] is True for node in doc.children)


async def test_success_path_backfills_row_and_ir_meta() -> None:
    store = _FakeStore()
    sandbox = _FakeSandbox([_outcome("fs:blk:img1"), _outcome("fs:blk:img2", width=9000)])
    doc = _doc(_image_node(1), _image_node(2))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
        relay_origin="http://host.docker.internal:8300",
    )

    assert report.enabled is True and report.total == 2 and report.stored == 2
    assert report.failed == {} and report.truncated == 0
    # 单文档一沙箱：一次调用携带两张票据
    assert len(sandbox.calls) == 1
    assert {item.node_id for item in sandbox.calls[0]["items"]} == {
        "fs:blk:img1",
        "fs:blk:img2",
    }
    assert sandbox.calls[0]["relay_origin"] == "http://host.docker.internal:8300"
    # 行面：两行 pending 带票据摘要/过期时刻
    assert len(store.prepared) == 2
    assert all(row["ticket_hash"] for row in store.prepared)
    # 宽高越界 → None（仅展示、不参与安全判定）
    assert ("row-fs:blk:img2", 9000, 600) in store.stored
    # IR meta 回填
    node1 = doc.children[0]
    assert node1.meta["placeholder"] is False
    assert node1.meta["minio_key"].startswith(f"kb/{_USER}/{_DOC}/img/")
    assert node1.meta["content_type"] == "image/png"
    assert node1.meta["width"] == 800 and node1.meta["height"] == 600


async def test_failure_path_keeps_placeholder_and_counts_reason() -> None:
    store = _FakeStore()
    sandbox = _FakeSandbox(
        [
            _outcome("fs:blk:img1", ok=False, reason="download_failed"),
            _outcome("fs:blk:img2", ok=False, reason="image_invalid"),
        ]
    )
    doc = _doc(_image_node(1), _image_node(2))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )

    assert report.stored == 0
    assert report.failed == {"download_failed": 1, "image_invalid": 1}
    assert all(node.meta["placeholder"] is True for node in doc.children)
    assert {reason for _row, reason in store.failed} == {"download_failed", "image_invalid"}


async def test_missing_manifest_entry_and_non_stored_row_count_store_failed() -> None:
    store = _FakeStore(stored_rows={"row-fs:blk:img2"})
    sandbox = _FakeSandbox([_outcome("fs:blk:img2")])
    doc = _doc(_image_node(1), _image_node(2))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )

    assert report.stored == 0
    assert report.failed == {"store_failed": 2}  # 缺失清单 + 中继未完成
    assert all(node.meta["placeholder"] is True for node in doc.children)


async def test_sandbox_unavailable_marks_all_failed_without_raise() -> None:
    store = _FakeStore()
    sandbox = _FakeSandbox([], error=SandboxJobUnavailable("create failed"))
    doc = _doc(_image_node(1), _image_node(2))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )

    assert report.failed == {"sandbox_unavailable": 2}
    assert {reason for _row, reason in store.failed} == {"sandbox_unavailable"}
    assert all(node.meta["placeholder"] is True for node in doc.children)


async def test_truncation_over_max_images() -> None:
    store = _FakeStore()
    sandbox = _FakeSandbox([_outcome("fs:blk:img1")])
    spec = {"kb": {"image": dict(_SPEC_ON["kb"]["image"], max_images_per_doc=1)}}
    doc = _doc(_image_node(1), _image_node(2), _image_node(3))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=spec,
        row_store=store,
        sandbox_client=sandbox,
    )

    assert report.total == 1 and report.stored == 1 and report.truncated == 2
    assert len(store.prepared) == 1
    # 超限部分保持占位
    assert doc.children[1].meta["placeholder"] is True
    assert doc.children[2].meta["placeholder"] is True


async def test_empty_token_counts_image_invalid() -> None:
    store = _FakeStore()
    sandbox = _FakeSandbox([])
    doc = _doc(_image_node(1, token=""))
    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )
    assert report.failed == {"image_invalid": 1}
    assert store.prepared == [] and sandbox.calls == []


async def test_invalid_image_token_charset_counts_image_invalid() -> None:
    """Security P2-3：token 不在 `^[A-Za-z0-9_-]{1,128}$` → image_invalid（零建行）。"""
    store = _FakeStore()
    sandbox = _FakeSandbox([])
    doc = _doc(_image_node(1, token="bad token/../x"))
    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )
    assert report.failed == {"image_invalid": 1}
    assert store.prepared == [] and sandbox.calls == []


def test_sanitize_block_id_ascii_and_collision_free() -> None:
    """P3：block_id ASCII 判定 + 非法值加随机后缀（不归一成同名 'image'）。"""
    from app.rag.image_backfill import _is_block_id, _sanitize_block_id

    assert _is_block_id("abc123")
    assert not _is_block_id("中文块")
    assert not _is_block_id("a-b")
    first = _sanitize_block_id("中文块")
    second = _sanitize_block_id("中文块")
    assert first != second  # 随机后缀防对象键碰撞
    assert first.isascii() and first.isalnum()


async def test_prepare_row_failure_does_not_break_other_images() -> None:
    class _PartiallyBrokenStore(_FakeStore):
        async def prepare(self, **kwargs):
            if kwargs["node_id"] == "fs:blk:img1":
                raise RuntimeError("db down")
            return await super().prepare(**kwargs)

    store = _PartiallyBrokenStore()
    sandbox = _FakeSandbox([_outcome("fs:blk:img2")])
    doc = _doc(_image_node(1), _image_node(2))

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
    )

    assert report.stored == 1
    assert report.failed == {"store_failed": 1}
    assert len(sandbox.calls[0]["items"]) == 1


def test_report_parse_meta_block_shape_and_zero_omission() -> None:
    report = ImageBackfillReport(enabled=True, total=3, stored=1, truncated=1)
    report.count_failed("download_failed")
    block = report.parse_meta_block()
    assert block == {
        "enabled": True,
        "total": 3,
        "stored": 1,
        "failed": {"download_failed": 1},
        "truncated": 1,
    }
    assert "sandbox" not in block

    disabled = ImageBackfillReport(enabled=True, total=1, sandbox="disabled")
    disabled.count_failed("sandbox_disabled")
    assert disabled.parse_meta_block()["sandbox"] == "disabled"


def test_report_unknown_reason_falls_back_store_failed() -> None:
    report = ImageBackfillReport(enabled=True, total=1)
    report.count_failed("weird_reason")
    assert report.failed == {"store_failed": 1}


async def test_worker_backfill_images_uses_spec_provider() -> None:
    """worker 缝：`_backfill_images` 走 spec 快照供给（关闭态零 IO 直返关闭报告）。"""
    from test.unit.test_kb_import_worker import (
        _FakeClient,
        _FakeDocsRepo,
        _FakeJobsRepo,
        _make_worker,
    )

    worker = _make_worker(
        _FakeJobsRepo({}), _FakeDocsRepo(), _FakeClient([]), spec={}
    )
    doc = _doc(_image_node(1))
    report = await worker._backfill_images(doc, doc_id=_DOC, user_id=_USER)
    assert report.enabled is False
    assert doc.children[0].meta["placeholder"] is True


# ---- P1-3：parent_node_id = 先序紧邻前一个文本类块（真 feishu mapper 夹具）----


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
        {"block_id": bid, "parent_id": parent, "children": [], "block_type": 2 + level, f"heading{level}": payload},
    )()


def _sdk_image(bid: str, parent: str, token: str = "imgTok") -> Any:
    payload = type("Img", (), {"token": token})()
    return type("B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 27, "image": payload})()


def _real_feishu_tree(blocks: list[Any], *, title: str = "真夹具文档") -> IrNode:
    from app.rag.feishu_mapper import build_document_node, map_blocks
    from app.rag.tree_assembler import attach_block_tree

    mapping = map_blocks(blocks, space_id="sp1", node_token="d1")
    doc = build_document_node(
        node_token="d1", title=title, obj_type="docx", obj_edit_time=100, space_id="sp1"
    )
    doc.catalog_ids = ["fs:node:d1"]
    doc.catalog_path = [title]
    attach_block_tree(doc, mapping.refs, root_order=mapping.root_order)
    return doc


async def test_parent_node_id_is_immediately_preceding_text_block() -> None:
    """真 feishu mapper 产出：图片 parent_node_id = 先序紧邻前一个文本类块（heading）。"""
    blocks = [
        _sdk_page(["b0", "h1", "img1", "b2"]),
        _sdk_text("b0", "开头段落。", "page1"),
        _sdk_heading("h1", "小节一", "page1"),
        _sdk_image("img1", "page1"),
        _sdk_text("b2", "结尾段落。", "page1"),
    ]
    doc = _real_feishu_tree(blocks)
    store = _FakeStore()
    sandbox = _FakeSandbox([_outcome("fs:blk:img1")])

    report = await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
        sandbox_enabled=True,
    )

    assert report.stored == 1
    prepared = {row["node_id"]: row for row in store.prepared}
    # 先序：b0 → h1(heading) → img1，紧邻前一个文本块 = heading h1
    assert prepared["fs:blk:img1"]["parent_node_id"] == "fs:blk:h1"


async def test_parent_node_id_null_when_image_first() -> None:
    """图片在文档最前（无文本前驱）→ parent_node_id 置 null。"""
    blocks = [
        _sdk_page(["img1", "b2"]),
        _sdk_image("img1", "page1"),
        _sdk_text("b2", "正文。", "page1"),
    ]
    doc = _real_feishu_tree(blocks)
    store = _FakeStore()
    sandbox = _FakeSandbox([_outcome("fs:blk:img1")])

    await backfill_image_placeholders(
        doc,
        doc_id=_DOC,
        user_id=_USER,
        spec=_SPEC_ON,
        row_store=store,
        sandbox_client=sandbox,
        sandbox_enabled=True,
    )

    prepared = {row["node_id"]: row for row in store.prepared}
    assert prepared["fs:blk:img1"]["parent_node_id"] is None


# ---- P1-2/P2-1：mark_failed 状态守卫（stored 拒绝覆盖 = 行锁 CAS 语义）----


class _RowStoreSession:
    def __init__(self, row: Any) -> None:
        self._row = row
        self.commits = 0
        self.rollbacks = 0

    async def __aenter__(self) -> "_RowStoreSession":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def scalar(self, _stmt: Any) -> Any:
        return self._row

    async def get(self, _model: Any, _key: Any) -> Any:
        return self._row

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _row_store_with(row: Any) -> Any:
    from app.rag.image_backfill import KbImageRowStore

    return KbImageRowStore(session_factory=lambda: _RowStoreSession(row))


def _kb_image_row(*, status: str) -> Any:
    from app.db.models.kb_image import KbImage

    return KbImage(
        id=__import__("uuid").uuid4(),
        user_id=__import__("uuid").uuid4(),
        doc_id=__import__("uuid").uuid4(),
        node_id="fs:blk:img1",
        block_id="img1",
        image_token="tok",
        status=status,
        object_key="kb/u/d/img/img1.png" if status == "stored" else None,
    )


async def test_mark_failed_rejects_overwrite_when_already_stored() -> None:
    """P1-2：PUT 在途竞态——中继已置 stored，迟到的 mark_failed 不得覆盖（CAS 守卫）。"""
    row = _kb_image_row(status="stored")
    store = _row_store_with(row)
    await store.mark_failed(str(row.id), "store_failed")
    assert row.status == "stored"
    assert row.fail_reason is None


async def test_mark_failed_sets_failed_for_pending_row() -> None:
    row = _kb_image_row(status="pending")
    store = _row_store_with(row)
    await store.mark_failed(str(row.id), "download_failed")
    assert row.status == "failed"
    assert row.fail_reason == "download_failed"
