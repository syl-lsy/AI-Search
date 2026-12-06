"""unit 层：管理面 P0 只读三端点（memory-api.md §4.3/§4.4/§4.10，M5 批次 3 MB3）。

外部依赖全替换（settings 面同款 dependency_overrides 形态——test_api_memory_settings
先例）：service 假体承载路由契约面断言，真库流归 integration、真 HTTP 归 e2e。

覆盖点：
- 路由注册面：GET items / GET items/{memory_id} / GET profile 已注册（openapi 路由表）；
- **P1 端点零触碰红线**：本批不新增任何 P1 路由（POST/PATCH/DELETE items、
  clear/export、PUT profile、extraction jobs、restore、conflicts）；
- §4.3 列表信封与响应项 17 键逐键 face；查询参数面 limit/offset/q/category/origin/
  validity 透传与空串归一；limit 封顶（1~50，契约缺省 50 + 50 帽先例）与枚举校验
  （越界 → 400001）；
- §4.4 单条 200 face / 404001（不存在与越权同形，不泄漏存在性）；
- §4.10 profile 查看信封 face（空文档占位 markdown=""+updated_at=null）。
"""
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app import dependencies
from app.main import app
from app.schemas.memory import MemoryItem, MemoryProfileResponse

_SAMPLE_TS = datetime(2026, 12, 5, tzinfo=UTC)
_USER = "00000000-0000-4000-8000-000000000001"

#: memory-api.md §4.3 列表项响应 face（17 键；v1.5 importance/score_eff 在列）
_ITEM_KEYS = {
    "memory_id",
    "text",
    "category",
    "origin",
    "confidence",
    "importance",
    "score_eff",
    "validity",
    "superseded_by",
    "thread_id",
    "turn_id",
    "effective_at",
    "expires_at",
    "usage_count",
    "last_accessed_at",
    "created_at",
    "updated_at",
}


@pytest.fixture
def overrides() -> dict:
    yield app.dependency_overrides  # type: ignore[misc]
    app.dependency_overrides.clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _override_common(overrides: dict) -> None:
    overrides[dependencies.get_db] = lambda: None
    overrides[dependencies.get_store] = lambda: object()
    overrides[dependencies.get_current_user] = lambda: _USER


def _sample_item(**kw: Any) -> MemoryItem:
    base: dict[str, Any] = {
        "memory_id": "0b1f3a2e-1111-4111-8111-111111111111",
        "text": "回答使用中文，代码注释用英文",
        "category": "style",
        "origin": "explicit",
        "confidence": 1.0,
        "importance": 0.9,
        "score_eff": None,
        "validity": "current",
        "superseded_by": None,
        "thread_id": "7d2f0a1e-1111-4111-8111-111111111111",
        "turn_id": "c31b9d74-1111-4111-8111-111111111111",
        "effective_at": None,
        "expires_at": None,
        "usage_count": 3,
        "last_accessed_at": _SAMPLE_TS,
        "created_at": _SAMPLE_TS,
        "updated_at": _SAMPLE_TS,
    }
    base.update(kw)
    return MemoryItem.model_validate(base)


def _fake_list_service(items: list[MemoryItem], total: int, capture: dict) -> Any:
    class _FakeService:
        async def list_items(self, **kwargs: Any) -> tuple[list[MemoryItem], int]:
            capture.update(kwargs)
            return items, total

        async def get_item(self, *, user_id: str, memory_id: str) -> MemoryItem:
            raise AssertionError("测试内按用例覆写")

        async def get_profile(self, user_id: str) -> MemoryProfileResponse:
            raise AssertionError("测试内按用例覆写")

    return _FakeService()


# ---- 路由注册面（含 P1 零触碰红线） ----


def _memory_routes() -> set[tuple[str, tuple[str, ...]]]:
    return {
        (route.path, tuple(sorted(getattr(route, "methods", ()))))
        for route in app.routes
        if "/memory" in getattr(route, "path", "")
    }


async def test_admin_read_routes_registered() -> None:
    routes = _memory_routes()
    assert ("/api/v1/memory/items", ("GET",)) in routes
    assert ("/api/v1/memory/items/{memory_id}", ("GET",)) in routes
    assert ("/api/v1/memory/profile", ("GET",)) in routes
    # 批次 1 既有 settings 双端点不回退（对齐核验——§4.1/§4.2）
    assert ("/api/v1/memory/settings", ("GET",)) in routes
    assert ("/api/v1/memory/settings", ("PUT",)) in routes


async def test_p1_write_endpoints_absent() -> None:
    """P1 端点零触碰红线（批次 5 交付；本批路由面必须不存在）。

    断言面=路由表全量核对——POST/PATCH/DELETE items、clear/export、PUT profile、
    extraction jobs 族、restore、conflicts 族一个都不在。
    """
    routes = _memory_routes()
    absent = {
        ("/api/v1/memory/items", ("POST",)),
        ("/api/v1/memory/items/{memory_id}", ("PATCH",)),
        ("/api/v1/memory/items/{memory_id}", ("DELETE",)),
        ("/api/v1/memory/items/{memory_id}", ("POST",)),  # restore
        ("/api/v1/memory/clear", ("POST",)),
        ("/api/v1/memory/export", ("GET",)),
        ("/api/v1/memory/profile", ("PUT",)),
        ("/api/v1/memory/extraction/jobs", ("GET",)),
        ("/api/v1/memory/extraction/jobs", ("POST",)),
        ("/api/v1/memory/extraction/jobs/{job_id}", ("GET",)),
        ("/api/v1/memory/conflicts", ("GET",)),
        ("/api/v1/memory/conflicts/{memory_id}/resolve", ("POST",)),
    }
    assert routes.isdisjoint(absent)


# ---- §4.3 列表（信封 face / 参数透传 / 校验） ----


async def test_list_items_envelope_and_item_face(overrides: dict) -> None:
    capture: dict = {}
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    overrides[memory_routes.get_memory_service] = lambda: _fake_list_service(
        [_sample_item()], 23, capture
    )
    async with _client() as client:
        response = await client.get("/api/v1/memory/items")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert set(body["data"].keys()) == {"total", "items"}
    assert body["data"]["total"] == 23
    assert len(body["data"]["items"]) == 1
    assert set(body["data"]["items"][0].keys()) == _ITEM_KEYS


async def test_list_items_params_passthrough(overrides: dict) -> None:
    capture: dict = {}
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    overrides[memory_routes.get_memory_service] = lambda: _fake_list_service([], 0, capture)
    async with _client() as client:
        response = await client.get(
            "/api/v1/memory/items",
            params={
                "q": "排版偏好",
                "category": "style",
                "origin": "explicit",
                "validity": "all",
                "limit": 10,
                "offset": 5,
            },
        )
    assert response.status_code == 200
    assert capture["user_id"] == _USER
    assert capture["q"] == "排版偏好"
    assert capture["category"] == "style"
    assert capture["origin"] == "explicit"
    assert capture["validity"] == "all"
    assert capture["limit"] == 10
    assert capture["offset"] == 5


async def test_list_items_defaults_and_empty_string_normalization(overrides: dict) -> None:
    """缺省形态（契约 §4.3 缺省串）：空串 category/origin=不过滤（None）、validity
    空串=缺省 current、limit/offset=50/0。"""
    capture: dict = {}
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    overrides[memory_routes.get_memory_service] = lambda: _fake_list_service([], 0, capture)
    async with _client() as client:
        response = await client.get("/api/v1/memory/items")
        assert response.status_code == 200
        assert capture["q"] is None
        assert capture["category"] is None
        assert capture["origin"] is None
        assert capture["validity"] == "current"
        assert capture["limit"] == 50
        assert capture["offset"] == 0

        response = await client.get(
            "/api/v1/memory/items",
            params={"q": "", "category": "", "origin": "", "validity": ""},
        )
        assert response.status_code == 200
        assert capture["q"] is None
        assert capture["category"] is None
        assert capture["origin"] is None
        assert capture["validity"] == "current"  # 空串归一缺省 current


async def test_list_items_limit_cap_and_paging_validation(overrides: dict) -> None:
    """api.md §0 家族分页约定（memory-api.md:10 沿用条款）：limit 默认 50、**上限
    200**——limit=0/201 与 offset=-1 一律 400001；limit=200 边界值合法。"""
    capture: dict = {}
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    overrides[memory_routes.get_memory_service] = lambda: _fake_list_service([], 0, capture)
    async with _client() as client:
        for bad in ({"limit": 0}, {"limit": 201}, {"offset": -1}):
            response = await client.get("/api/v1/memory/items", params=bad)
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
        assert capture == {}  # 越界面校验在边界拦截，service 零调用
        # 上限边界值合法（§0 上限 200——kb 导入任务列表 Query(ge=1, le=200) 同款）
        response = await client.get("/api/v1/memory/items", params={"limit": 200})
        assert response.status_code == 200
        assert capture["limit"] == 200


async def test_list_items_enum_validation(overrides: dict) -> None:
    capture: dict = {}
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    overrides[memory_routes.get_memory_service] = lambda: _fake_list_service([], 0, capture)
    async with _client() as client:
        for bad in (
            {"category": "bogus"},
            {"origin": "bogus"},
            {"validity": "bogus"},
        ):
            response = await client.get("/api/v1/memory/items", params=bad)
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
    assert capture == {}


# ---- §4.4 单条（200 face / 404001 同形） ----


async def test_get_item_envelope(overrides: dict) -> None:
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    class _FakeService:
        async def get_item(self, *, user_id: str, memory_id: str) -> MemoryItem:
            assert user_id == _USER
            assert memory_id == "0b1f3a2e-1111-4111-8111-111111111111"
            return _sample_item()

    overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        response = await client.get(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111"
        )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0"
    assert set(body["data"].keys()) == _ITEM_KEYS


async def test_get_item_missing_and_cross_user_same_404001(overrides: dict) -> None:
    """不存在与越权一律 404001 同形（§4.4——不泄漏存在性；namespace 隔离）。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import NotFoundException

    class _FakeService:
        async def get_item(self, *, user_id: str, memory_id: str) -> MemoryItem:
            raise NotFoundException("记忆条目不存在")

    overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        for path in (
            "/api/v1/memory/items/00000000-0000-4000-8000-999999999999",
            "/api/v1/memory/items/not-a-uuid",
        ):
            response = await client.get(path)
            assert response.status_code == 404, path
            body = response.json()
            assert body["code"] == "404001", path
            assert body["message"] == "记忆条目不存在"


# ---- §4.10 profile 查看（空文档占位 / 既有文档） ----


async def test_profile_envelope_doc(overrides: dict) -> None:
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    class _FakeService:
        async def get_profile(self, user_id: str) -> MemoryProfileResponse:
            assert user_id == _USER
            return MemoryProfileResponse(markdown="后端工程师", updated_at=_SAMPLE_TS)

    overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        response = await client.get("/api/v1/memory/profile")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert body["data"]["markdown"] == "后端工程师"
    assert body["data"]["updated_at"] is not None


async def test_profile_empty_placeholder(overrides: dict) -> None:
    """§4.10：未生成过即空文档占位——markdown="" 且 updated_at=null。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    class _FakeService:
        async def get_profile(self, user_id: str) -> MemoryProfileResponse:
            return MemoryProfileResponse(markdown="", updated_at=None)

    overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        response = await client.get("/api/v1/memory/profile")
    assert response.status_code == 200
    body = response.json()
    assert body["data"]["markdown"] == ""
    assert body["data"]["updated_at"] is None
