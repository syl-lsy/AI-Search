"""unit：KB 图片服务（REQ-072/A58，KB 图片管线批 2——纯逻辑 + 假 session）。

钉住的面（data-model §1.23 / api.md §4.10 / ARCH §10 R51）：
- lease / content 状态机：pending→fetched→stored；重放/乱序/跨行/过期拒绝；
- 魔数嗅探覆盖六值白名单（SVG/HTML 拒绝——脚本执行面为零）；
- 对象键 `kb/{user}/{doc}/img/{block_id}.{ext}` 与 block_id/扩展名卫生；
- 上传：长度对账、sha256 自计、存储异常归一 store_failed；
- 代理读取：404001 三态同码、Content-Type 白名单回落。
"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.exception import NotFoundException
from app.rag.kb_image_ticket import hash_ticket
from app.services.kb_image_service import (
    ALLOWED_CONTENT_TYPES,
    RELAY_EXTRA_BYTES,
    KbImageService,
    image_object_key,
    original_image_object_key,
    sniff_image_type,
)

_USER = "00000000-0000-4000-8000-000000000001"
_DOC = "11111111-1111-4111-8111-111111111111"
_NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR"
JPEG_HEAD = b"\xff\xd8\xff\xe0" + b"\x00\x00"
GIF_HEAD = b"GIF89a" + b"\x01\x00"
WEBP_HEAD = b"RIFF\x00\x00\x00\x00WEBPVP8 "
BMP_HEAD = b"BM" + b"\x00" * 10
TIFF_HEAD = b"II*\x00" + b"\x00\x00"


class _FakeSession:
    def __init__(self, row=None) -> None:
        self.row = row
        self.commits = 0
        self.rollbacks = 0

    async def scalar(self, _stmt):
        return self.row

    async def get(self, _model, _key):
        return self.row

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def flush(self) -> None:
        pass


class _FakeStorage:
    def __init__(self, *, total_override=None, raise_on_put=False) -> None:
        self.total_override = total_override
        self.raise_on_put = raise_on_put
        self.puts: list[tuple[str, int, str]] = []
        self.opened: list[str] = []
        self.response = _FakeResponse(b"sanitized-bytes")

    async def put_stream(self, object_key, chunks, *, length, content_type):
        if self.raise_on_put:
            raise RuntimeError("minio down")
        digest = hashlib.sha256()
        total = 0
        async for chunk in chunks:
            total += len(chunk)
            digest.update(chunk)
        self.puts.append((object_key, length, content_type))
        if self.total_override is not None:
            return self.total_override, digest.hexdigest()
        return total, digest.hexdigest()

    async def open_stream(self, object_key):
        self.opened.append(object_key)
        return self.response


class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    def read(self, _size):
        data, self._data = self._data, b""
        return data

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        pass


def _row(ticket: str = "T", *, status: str = "pending", user_id: str = _USER) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.UUID(user_id),
        doc_id=uuid.UUID(_DOC),
        node_id="fs:blk:img1",
        block_id="img1",
        image_token="tok-1",
        object_key=None,
        original_object_key=None,
        ext=None,
        content_type=None,
        width=None,
        height=None,
        size_bytes=0,
        sha256=None,
        status=status,
        fail_reason=None,
        ticket_hash=hash_ticket(ticket),
        ticket_expires_at=_NOW + timedelta(seconds=60),
    )


def _service(session, storage=None, *, url_provider=None, max_mb: int = 10) -> KbImageService:
    return KbImageService(
        session,  # type: ignore[arg-type]
        url_provider=url_provider,
        storage=storage or _FakeStorage(),
        max_image_mb=max_mb,
        sandbox_timeout_s=120,
        now=lambda: _NOW,
    )


async def _chunks(*parts: bytes):
    for part in parts:
        yield part


# ---- 魔数嗅探与键卫生 ----


def test_sniff_whitelist_exactly_six_content_types() -> None:
    assert len(ALLOWED_CONTENT_TYPES) == 6
    assert "image/svg+xml" not in ALLOWED_CONTENT_TYPES
    assert sniff_image_type(PNG_HEAD) == ("png", "image/png")
    assert sniff_image_type(JPEG_HEAD) == ("jpg", "image/jpeg")
    assert sniff_image_type(GIF_HEAD) == ("gif", "image/gif")
    assert sniff_image_type(WEBP_HEAD) == ("webp", "image/webp")
    assert sniff_image_type(BMP_HEAD) == ("bmp", "image/bmp")
    assert sniff_image_type(TIFF_HEAD) == ("tiff", "image/tiff")


def test_sniff_rejects_svg_html_and_empty() -> None:
    assert sniff_image_type(b"<svg xmlns=") is None
    assert sniff_image_type(b"<!DOCTYPE html>") is None
    assert sniff_image_type(b"") is None


def test_object_keys_and_validation() -> None:
    assert (
        image_object_key(_USER, _DOC, "img1", "png")
        == f"kb/{_USER}/{_DOC}/img/img1.png"
    )
    assert (
        original_image_object_key(_USER, _DOC, "img1", ".jpg")
        == f"kb/{_USER}/{_DOC}/img/img1.orig.jpg"
    )
    with pytest.raises(ValueError):
        image_object_key(_USER, _DOC, "../etc", "png")  # block_id 卫生
    with pytest.raises(ValueError):
        image_object_key(_USER, _DOC, "img1", "svg")  # 白名单外（SVG 零执行面）
    with pytest.raises(ValueError):
        image_object_key("not-uuid", _DOC, "img1", "png")


def test_relay_margin_constant() -> None:
    assert RELAY_EXTRA_BYTES == 1024 * 1024


# ---- lease ----


async def test_lease_pending_flips_fetched_and_returns_url() -> None:
    row = _row("T")
    session = _FakeSession(row)
    calls: list[str] = []

    async def _provider(token: str) -> str:
        calls.append(token)
        return "https://internal-api-drive-stream.feishu.cn/file/abc"

    service = _service(session, url_provider=_provider)

    url = await service.lease("T")

    assert url == "https://internal-api-drive-stream.feishu.cn/file/abc"
    assert calls == ["tok-1"]  # 目标 token 只来自 DB 行（SSRF 面为零）
    assert row.status == "fetched"
    assert row.ticket_hash == hash_ticket("T")  # content 阶段仍可用
    assert session.commits == 1


async def test_lease_replay_and_wrong_ticket_rejected() -> None:
    session = _FakeSession(_row("T", status="fetched"))
    service = _service(session)
    assert await service.lease("T") is None  # 重放（已 fetched）
    assert session.rollbacks == 1

    session2 = _FakeSession(_row("T"))
    service2 = _service(session2)
    assert await service2.lease("other") is None  # 跨行/伪造
    assert session2.rollbacks == 1


async def test_lease_provider_failure_marks_download_failed() -> None:
    row = _row("T")
    session = _FakeSession(row)

    async def _provider(_token: str) -> str:
        raise RuntimeError("feishu 500")

    service = _service(session, url_provider=_provider)

    assert await service.lease("T") is None
    assert row.status == "failed"
    assert row.fail_reason == "download_failed"
    assert row.ticket_hash is None  # 终态票据置 null
    assert session.commits == 1


async def test_lease_expired_marks_failed() -> None:
    row = _row("T")
    row.ticket_expires_at = _NOW - timedelta(seconds=1)
    session = _FakeSession(row)
    service = _service(session)
    assert await service.lease("T") is None
    assert row.status == "failed"
    assert session.commits == 1


# ---- store_content ----


async def test_store_content_streams_and_records_backend_facts() -> None:
    row = _row("T", status="fetched")
    session = _FakeSession(row)
    storage = _FakeStorage()
    service = _service(session, storage)
    payload = PNG_HEAD + b"payload"

    stored = await service.store_content("T", _chunks(payload), content_length=len(payload))

    assert stored is True
    assert row.status == "stored"
    key, length, content_type = storage.puts[0]
    assert key == f"kb/{_USER}/{_DOC}/img/img1.png"  # 键自 DB 行派生（无请求可控片段）
    assert length == len(payload)
    assert content_type == "image/png"  # 魔数判定覆盖声明值
    assert row.ext == "png" and row.content_type == "image/png"
    assert row.size_bytes == len(payload)
    assert row.sha256 == hashlib.sha256(payload).hexdigest()
    assert row.ticket_hash is None and row.ticket_expires_at is None


async def test_store_content_rejects_out_of_order_and_replay() -> None:
    session = _FakeSession(_row("T", status="pending"))  # 未 lease 先 PUT
    service = _service(session)
    assert await service.store_content("T", _chunks(PNG_HEAD), content_length=16) is False
    assert session.rollbacks == 1


async def test_store_content_rejects_bad_magic() -> None:
    row = _row("T", status="fetched")
    session = _FakeSession(row)
    service = _service(session)
    payload = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    assert (
        await service.store_content("T", _chunks(payload), content_length=len(payload))
        is False
    )
    assert row.status == "failed" and row.fail_reason == "image_invalid"


async def test_store_content_rejects_oversize_declared_length() -> None:
    row = _row("T", status="fetched")
    session = _FakeSession(row)
    service = _service(session, max_mb=1)
    assert (
        await service.store_content("T", _chunks(PNG_HEAD), content_length=2 * 1024 * 1024)
        is False
    )
    assert row.fail_reason == "image_invalid"


async def test_store_content_storage_failure_and_length_mismatch() -> None:
    row = _row("T", status="fetched")
    service = _service(_FakeSession(row), _FakeStorage(raise_on_put=True))
    assert await service.store_content("T", _chunks(PNG_HEAD), content_length=16) is False
    assert row.fail_reason == "store_failed"

    row2 = _row("T", status="fetched")
    service2 = _service(_FakeSession(row2), _FakeStorage(total_override=3))
    assert await service2.store_content("T", _chunks(PNG_HEAD), content_length=16) is False
    assert row2.fail_reason == "store_failed"


# ---- 原图保留（img-OQ-09，D 项：双上传通道）----


async def test_store_original_stores_object_keeps_fetched_and_ticket() -> None:
    """D：原图 PUT 落桶 → status 仍 fetched、票据保持（content 后续仍可用）。"""
    row = _row("T", status="fetched")
    storage = _FakeStorage()
    service = _service(_FakeSession(row), storage)
    payload = PNG_HEAD + b"orig-bytes"

    ok = await service.store_original("T", _chunks(payload), content_length=len(payload))

    assert ok is True
    key, length, content_type = storage.puts[0]
    assert key == f"kb/{_USER}/{_DOC}/img/img1.orig.png"
    assert length == len(payload)
    assert content_type == "image/png"
    assert row.original_object_key == key
    assert row.status == "fetched"  # 不推进状态
    assert row.ticket_hash == hash_ticket("T")  # 票据不被消费（content 仍需）


async def test_store_original_bad_magic_returns_false_without_failing() -> None:
    """D：原图非图片魔数 → 返回 False，状态不变（不阻断后续 content/stored）。"""
    row = _row("T", status="fetched")
    service = _service(_FakeSession(row))
    bad = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    assert await service.store_original("T", _chunks(bad), content_length=len(bad)) is False
    assert row.status == "fetched"
    assert row.original_object_key is None


async def test_store_content_preserves_original_object_key() -> None:
    """D：先 original 后 content → stored 且 original_object_key 保留。"""
    row = _row("T", status="fetched")
    row.original_object_key = f"kb/{_USER}/{_DOC}/img/img1.orig.png"
    service = _service(_FakeSession(row), _FakeStorage())
    payload = PNG_HEAD + b"payload"
    assert await service.store_content("T", _chunks(payload), content_length=len(payload)) is True
    assert row.status == "stored"
    assert row.original_object_key == f"kb/{_USER}/{_DOC}/img/img1.orig.png"


async def test_store_original_rejects_out_of_order() -> None:
    """D：未 lease（pending）先 original → 拒绝（用途绑定 fetched）。"""
    row = _row("T", status="pending")
    service = _service(_FakeSession(row))
    assert await service.store_original("T", _chunks(PNG_HEAD), content_length=16) is False


# ---- 代理读取 ----


async def test_open_image_stored_returns_read_stream() -> None:
    row = _row("T", status="stored")
    row.object_key = f"kb/{_USER}/{_DOC}/img/img1.png"
    row.content_type = "image/png"
    row.sha256 = "a" * 64
    row.size_bytes = 10
    storage = _FakeStorage()
    service = _service(_FakeSession(row), storage)

    image = await service.open_image(str(row.id), user_id=_USER)
    body = b"".join([chunk async for chunk in image.stream()])

    assert image.content_type == "image/png"
    assert image.etag == "a" * 64
    assert body == b"sanitized-bytes"
    assert storage.opened == [row.object_key]


async def test_open_image_three_states_same_code() -> None:
    # 不存在
    service = _service(_FakeSession(None))
    with pytest.raises(NotFoundException):
        await service.open_image(str(uuid.uuid4()), user_id=_USER)

    # 跨用户
    row = _row("T", status="stored")
    row.object_key = "kb/x"
    service = _service(_FakeSession(row))
    with pytest.raises(NotFoundException):
        await service.open_image(str(row.id), user_id="00000000-0000-4000-8000-000000000002")

    # 非 stored
    row2 = _row("T", status="fetched")
    service = _service(_FakeSession(row2))
    with pytest.raises(NotFoundException):
        await service.open_image(str(row2.id), user_id=_USER)

    # 非 uuid
    service = _service(_FakeSession(None))
    with pytest.raises(NotFoundException):
        await service.open_image("not-a-uuid", user_id=_USER)


async def test_open_image_unknown_content_type_falls_back_generic() -> None:
    row = _row("T", status="stored")
    row.object_key = f"kb/{_USER}/{_DOC}/img/img1.png"
    row.content_type = "text/html"  # 行面异常值（历史/篡改）→ 不按原值下发
    service = _service(_FakeSession(row), _FakeStorage())
    image = await service.open_image(str(row.id), user_id=_USER)
    assert image.content_type == "application/octet-stream"


async def test_open_image_storage_failure_maps_not_found() -> None:
    row = _row("T", status="stored")
    row.object_key = f"kb/{_USER}/{_DOC}/img/img1.png"

    class _Boom(_FakeStorage):
        async def open_stream(self, object_key):  # noqa: D401
            raise RuntimeError("missing object")

    service = _service(_FakeSession(row), _Boom())
    with pytest.raises(NotFoundException):
        await service.open_image(str(row.id), user_id=_USER)
