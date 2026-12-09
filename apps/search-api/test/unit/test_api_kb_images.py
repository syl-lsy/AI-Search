"""unit：KB 图片代理端点 + 沙箱中继端点（REQ-072/A58，api.md §4.10 v1.57）。

钉住的面：
- 用户面 `GET /api/v1/kb/images/{image_id}`：200 原始字节流（**不走成功信封**）、
  `ETag`/`Cache-Control`/`nosniff` 头、`If-None-Match` → 304、404001 错误侧信封；
- 内部 `GET /internal/kb-image/{ticket}/lease`：成功 `{"url"}`，失效统一 404 且不区分
  原因；`PUT …/content`：按 Content-Length 收流（超裕量 413）、空长度 400、
  失败 404（同码）。
"""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.internal import kb_image as internal_route
from app.api.v1 import kb_images as proxy_route
from app.dependencies import get_current_user
from app.exception import NotFoundException
from app.main import app
from app.services.kb_image_service import ImageRead

_USER = "00000000-0000-4000-8000-000000000001"


class _FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.closed = False

    def read(self, _size: int) -> bytes:
        data, self._data = self._data, b""
        return data

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        pass


class _FakeProxyService:
    def __init__(self, *, body: bytes = b"image-bytes", missing: bool = False) -> None:
        self.body = body
        self.missing = missing
        self.opened: list[tuple[str, str]] = []

    async def open_image(self, image_id: str, *, user_id: str) -> ImageRead:
        self.opened.append((image_id, user_id))
        if self.missing:
            raise NotFoundException("资源不存在")
        return ImageRead(
            content_type="image/png",
            etag="a" * 64,
            size_bytes=len(self.body),
            response=_FakeResponse(self.body),
        )


class _FakeInternalService:
    def __init__(self, *, url: str | None = None, stored: bool = True) -> None:
        self.url = url
        self.stored = stored
        self.calls: list[tuple[str, bytes, int]] = []

    async def lease(self, ticket: str) -> str | None:
        self.calls.append(("lease", ticket.encode(), 0))
        return self.url

    async def store_content(self, ticket: str, chunks: AsyncIterator[bytes], *, content_length: int) -> bool:
        body = b"".join([chunk async for chunk in chunks])
        self.calls.append((ticket, body, content_length))
        return self.stored


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app.dependency_overrides[get_current_user] = lambda: _USER
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()


async def test_proxy_returns_raw_stream_with_headers(client: AsyncClient) -> None:
    service = _FakeProxyService()
    app.dependency_overrides[proxy_route.get_kb_image_service] = lambda: service

    response = await client.get("/api/v1/kb/images/11111111-1111-4111-8111-111111111111")

    assert response.status_code == 200
    assert response.content == b"image-bytes"  # 原始字节（非 {"code":"0"} 信封）
    assert response.headers["content-type"] == "image/png"
    assert response.headers["etag"] == '"' + "a" * 64 + '"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "immutable" in response.headers["cache-control"]
    assert service.opened == [("11111111-1111-4111-8111-111111111111", _USER)]


async def test_proxy_if_none_match_returns_304(client: AsyncClient) -> None:
    service = _FakeProxyService()
    app.dependency_overrides[proxy_route.get_kb_image_service] = lambda: service

    response = await client.get(
        "/api/v1/kb/images/11111111-1111-4111-8111-111111111111",
        headers={"If-None-Match": '"' + "a" * 64 + '"'},
    )

    assert response.status_code == 304
    assert response.content == b""


async def test_proxy_404001_for_missing_or_cross_user(client: AsyncClient) -> None:
    app.dependency_overrides[proxy_route.get_kb_image_service] = lambda: _FakeProxyService(
        missing=True
    )
    response = await client.get("/api/v1/kb/images/11111111-1111-4111-8111-111111111111")
    assert response.status_code == 404
    assert response.json() == {"code": "404001", "message": "资源不存在"}


async def test_internal_lease_success_and_failure(client: AsyncClient) -> None:
    ok = _FakeInternalService(url="https://internal-api-drive-stream.feishu.cn/file/x")
    app.dependency_overrides[internal_route.get_kb_image_service] = lambda: ok
    response = await client.get("/internal/kb-image/TICKET/lease")
    assert response.status_code == 200
    assert response.json() == {"url": "https://internal-api-drive-stream.feishu.cn/file/x"}
    assert response.headers["cache-control"] == "no-store"

    bad = _FakeInternalService(url=None)
    app.dependency_overrides[internal_route.get_kb_image_service] = lambda: bad
    response = await client.get("/internal/kb-image/BAD/lease")
    assert response.status_code == 404
    assert response.json() == {"code": "404001", "message": "资源不存在"}


async def test_internal_content_streams_with_length(client: AsyncClient) -> None:
    service = _FakeInternalService(stored=True)
    app.dependency_overrides[internal_route.get_kb_image_service] = lambda: service
    payload = b"\x89PNG\r\n\x1a\npayload"

    response = await client.put(
        "/internal/kb-image/TICKET/content",
        content=payload,
        headers={"Content-Type": "image/png", "Content-Length": str(len(payload))},
    )

    assert response.status_code == 200
    assert response.json() == {"stored": True}
    assert service.calls == [("TICKET", payload, len(payload))]


async def test_internal_content_rejection_paths(client: AsyncClient) -> None:
    service = _FakeInternalService(stored=False)
    app.dependency_overrides[internal_route.get_kb_image_service] = lambda: service

    # 声明长度超裕量（413）
    response = await client.put(
        "/internal/kb-image/TICKET/content",
        content=b"abc",
        headers={"Content-Length": str(12 * 1024 * 1024)},
    )
    assert response.status_code == 413
    assert response.json()["code"] == "413002"

    # service 拒绝（重放/魔数/存储失败）→ 404 同码
    response = await client.put(
        "/internal/kb-image/TICKET/content",
        content=b"\x89PNG\r\n\x1a\npayload",
        headers={"Content-Length": "16"},
    )
    assert response.status_code == 404
    assert response.json() == {"code": "404001", "message": "资源不存在"}


async def test_internal_content_missing_length_400(client: AsyncClient) -> None:
    app.dependency_overrides[internal_route.get_kb_image_service] = lambda: _FakeInternalService()
    response = await client.put(
        "/internal/kb-image/TICKET/content",
        content=b"",
    )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
