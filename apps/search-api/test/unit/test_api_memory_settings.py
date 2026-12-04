"""unit 层：settings 双端点（memory-api.md §4.1/§4.2，P0；外部依赖全替换零网络）。

覆盖点：
- GET 返回统一信封 {"code":"0","message":"ok","data":{四键}}；
- PUT 全量更新返回更新后投影；空请求体（零有效字段）→ 400001；strict 布尔校验
  （「yes」/1 → 400001，沿 feedback DTO 纪律）；
- 路由注册面：GET/PUT /api/v1/memory/settings 均已注册（openapi 路由表）；
- 403001 语义沿 ERROR_MAP 注册（MemoryDisabledException → ("403001", 403)）。
"""
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app import dependencies
from app.exception.handler.errors import ERROR_MAP
from app.exception.memory import MemoryDisabledException
from app.main import app
from app.schemas.memory import MemorySettingsResponse

_SAMPLE_TS = datetime(2026, 12, 4, tzinfo=UTC)


@pytest.fixture
def overrides() -> dict:
    yield app.dependency_overrides  # type: ignore[misc]
    app.dependency_overrides.clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _fake_service(settings: MemorySettingsResponse) -> Any:
    class _FakeService:
        async def get_settings(self, user_id: str) -> MemorySettingsResponse:
            return settings

        async def update_settings(
            self, user_id: str, patch: Any
        ) -> MemorySettingsResponse:
            raise AssertionError("测试内按用例覆写")

    return _FakeService()


async def test_settings_route_registered() -> None:
    paths = {
        (route.path, tuple(sorted(getattr(route, "methods", ()))))
        for route in app.routes
        if "memory/settings" in getattr(route, "path", "")
    }
    assert ("/api/v1/memory/settings", ("GET",)) in paths
    assert ("/api/v1/memory/settings", ("PUT",)) in paths


async def test_error_map_403001_registered() -> None:
    code, status, message = ERROR_MAP[MemoryDisabledException]
    assert code == "403001" and status == 403
    assert message == "记忆功能已关闭"


async def test_get_settings_envelope(overrides: dict) -> None:
    settings = MemorySettingsResponse(
        memory_enabled=True,
        implicit_learning_enabled=True,
        profile_enabled=False,
        updated_at=_SAMPLE_TS,
    )
    app.dependency_overrides[dependencies.get_db] = lambda: None
    app.dependency_overrides[dependencies.get_store] = lambda: object()
    app.dependency_overrides[dependencies.get_current_user] = lambda: "00000000-0000-4000-8000-000000000001"
    from app.api.v1 import memory as memory_routes

    app.dependency_overrides[memory_routes.get_memory_service] = lambda: _fake_service(settings)
    async with _client() as client:
        response = await client.get("/api/v1/memory/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert body["data"]["memory_enabled"] is True
    assert body["data"]["implicit_learning_enabled"] is True
    assert body["data"]["profile_enabled"] is False  # 画像默认关（REQ-068）
    assert body["data"]["updated_at"] is not None


async def test_put_settings_roundtrip(overrides: dict) -> None:
    captured: dict[str, Any] = {}

    class _FakeService:
        async def get_settings(self, user_id: str) -> MemorySettingsResponse:
            return MemorySettingsResponse(
                memory_enabled=False,
                implicit_learning_enabled=True,
                profile_enabled=False,
                updated_at=_SAMPLE_TS,
            )

        async def update_settings(self, user_id: str, patch: Any) -> MemorySettingsResponse:
            captured.update(patch.model_dump())
            return MemorySettingsResponse(
                memory_enabled=patch.memory_enabled or False,
                implicit_learning_enabled=True,
                profile_enabled=patch.profile_enabled or False,
                updated_at=_SAMPLE_TS,
            )

    app.dependency_overrides[dependencies.get_db] = lambda: None
    app.dependency_overrides[dependencies.get_store] = lambda: object()
    app.dependency_overrides[dependencies.get_current_user] = lambda: "00000000-0000-4000-8000-000000000001"
    from app.api.v1 import memory as memory_routes

    app.dependency_overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        response = await client.put(
            "/api/v1/memory/settings", json={"memory_enabled": False}
        )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0"
    assert body["data"]["memory_enabled"] is False
    assert captured == {"memory_enabled": False, "implicit_learning_enabled": None,
                        "profile_enabled": None}


async def test_put_settings_empty_body_rejected_400001(overrides: dict) -> None:
    app.dependency_overrides[dependencies.get_db] = lambda: None
    app.dependency_overrides[dependencies.get_store] = lambda: object()
    app.dependency_overrides[dependencies.get_current_user] = lambda: "00000000-0000-4000-8000-000000000001"

    class _FakeService:
        async def update_settings(self, user_id: str, patch: Any) -> MemorySettingsResponse:
            from app.exception import BadRequestException

            raise BadRequestException("至少提供一个开关字段")

    from app.api.v1 import memory as memory_routes

    app.dependency_overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        response = await client.put("/api/v1/memory/settings", json={})
    assert response.status_code == 400
    assert response.json()["code"] == "400001"


async def test_put_settings_strict_bool_rejects_loose_types(overrides: dict) -> None:
    app.dependency_overrides[dependencies.get_db] = lambda: None
    app.dependency_overrides[dependencies.get_store] = lambda: object()
    app.dependency_overrides[dependencies.get_current_user] = lambda: "00000000-0000-4000-8000-000000000001"

    async def _never(user_id: str, patch: Any) -> MemorySettingsResponse:
        raise AssertionError("strict 校验应在请求边界拦截")

    class _FakeService:
        update_settings = staticmethod(_never)

    from app.api.v1 import memory as memory_routes

    app.dependency_overrides[memory_routes.get_memory_service] = _FakeService
    async with _client() as client:
        for bad in ({"memory_enabled": "yes"}, {"memory_enabled": 1}):
            response = await client.put("/api/v1/memory/settings", json=bad)
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
