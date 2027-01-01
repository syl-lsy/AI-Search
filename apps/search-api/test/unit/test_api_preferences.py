"""unit 层：preferences 域路由与 DTO（app/api/v1/preferences.py + app/schemas/preferences.py，
api.md §9.1/§9.2——travel intake「提问后继续」开关，travel 批次 5 REQ-079/OQ-14）。

契约锚点：
- GET 无行回落缺省 false **不建行**（读不写——api.md §9.1；service 侧行为，本文件
  断言路由透传与调用参数）；
- PUT upsert 必填布尔（非布尔/键缺失 → 400001，api.md §9.2——pydantic StrictBool
  边界，ThreadPatchRequest.pinned 先例）；
- REST 键名 ask_continue_enabled ↔ 存储键 enabled 的映射在端点侧（钉定书 §四.4）：
  端点收发 REST 键面、service 收发 bool（get/upsert_travel_intake_ask_continue）；
- 单用户 MVP：user_id=服务端注入（get_current_user 同源），无独立鉴权。

DB/服务全 mock 零网络：PreferenceService 经依赖缝 get_preference_service 整体替换
（该缝函数体内延迟 import——两单交付时序任意，钉定书 §3.3；单测不触真 import）。
"""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.preferences import get_preference_service
from app.dependencies import get_current_user
from app.exception import NotFoundException
from app.main import app
from app.schemas.preferences import AskContinueRead, AskContinueUpsert

_USER_ID = "00000000-0000-0000-0000-0000000000aa"


class _FakePreferenceService:
    """偏好服务假体：记录调用面，按预设返回/抛异常（钉定书 §四.4 签名形态）。"""

    def __init__(self, *, current: bool = False, exc: Exception | None = None) -> None:
        self.get_calls: list[dict[str, Any]] = []
        self.upsert_calls: list[dict[str, Any]] = []
        self._current = current
        self._exc = exc

    async def get_travel_intake_ask_continue(self, user_id: str) -> bool:
        self.get_calls.append({"user_id": user_id})
        if self._exc is not None:
            raise self._exc
        return self._current

    async def upsert_travel_intake_ask_continue(self, user_id: str, enabled: bool) -> bool:
        self.upsert_calls.append({"user_id": user_id, "enabled": enabled})
        if self._exc is not None:
            raise self._exc
        return enabled


@pytest.fixture
def overrides() -> Any:
    yield app.dependency_overrides
    app.dependency_overrides.clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _arm(service: _FakePreferenceService, overrides: dict) -> None:
    app.dependency_overrides[get_preference_service] = lambda: service
    app.dependency_overrides[get_current_user] = lambda: _USER_ID


# ---- DTO 边界（api.md §9.2 请求体形状）----


class TestAskContinueDtos:
    def test_read_shape(self) -> None:
        data = AskContinueRead(ask_continue_enabled=False)
        assert data.model_dump() == {"ask_continue_enabled": False}

    def test_upsert_requires_boolean(self) -> None:
        """必填布尔：True/False 合法。"""
        assert AskContinueUpsert(ask_continue_enabled=True).ask_continue_enabled is True
        assert AskContinueUpsert(ask_continue_enabled=False).ask_continue_enabled is False

    @pytest.mark.parametrize("payload", [None, {}, {"ask_continue_enabled": None}])
    def test_upsert_missing_key_rejected(self, payload: Any) -> None:
        """键缺失/None → 400001（pydantic 必填边界——RequestValidationError 出 400001）。"""
        with pytest.raises(Exception) as exc_info:
            AskContinueUpsert.model_validate(payload)
        assert type(exc_info.value).__name__ == "ValidationError"

    @pytest.mark.parametrize("bad", ['"true"', 1, 0, "yes", None])
    def test_upsert_non_boolean_rejected_strict(self, bad: Any) -> None:
        """非布尔形态（字符串/整数）一律 400001——StrictBool 拒 lax 静默转换
        （api.md §9.2「非布尔 400001」逐字；1/0 不静默收 true/false）。"""
        with pytest.raises(Exception) as exc_info:
            AskContinueUpsert.model_validate({"ask_continue_enabled": bad})
        assert type(exc_info.value).__name__ == "ValidationError"


# ---- GET /api/v1/preferences/travel-intake（§9.1）----


async def test_get_default_false_no_row(overrides: dict) -> None:
    """GET 无行回落缺省 false（service 返回 False——不建行行为在 service，路由只透传）；
    信封 {code:"0", data:{ask_continue_enabled:false}}。"""
    service = _FakePreferenceService(current=False)
    _arm(service, overrides)
    async with _client() as client:
        response = await client.get("/api/v1/preferences/travel-intake")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert body["data"] == {"ask_continue_enabled": False}
    assert service.get_calls == [{"user_id": _USER_ID}]  # user_id 服务端注入
    assert service.upsert_calls == []  # 读不写（GET 无副作用——不建行路由面零 upsert 调用）


async def test_get_enabled_true(overrides: dict) -> None:
    service = _FakePreferenceService(current=True)
    _arm(service, overrides)
    async with _client() as client:
        response = await client.get("/api/v1/preferences/travel-intake")
    assert response.status_code == 200
    assert response.json()["data"] == {"ask_continue_enabled": True}


# ---- PUT /api/v1/preferences/travel-intake（§9.2 upsert）----


async def test_put_upsert_true_returns_current_value(overrides: dict) -> None:
    """PUT upsert：响应=写入后现值（形态同 §9.1 data）；service 收 bool（REST 键面
    ↔存储键映射在端点侧）。"""
    service = _FakePreferenceService()
    _arm(service, overrides)
    async with _client() as client:
        response = await client.put(
            "/api/v1/preferences/travel-intake", json={"ask_continue_enabled": True}
        )
    assert response.status_code == 200
    assert response.json()["data"] == {"ask_continue_enabled": True}
    assert service.upsert_calls == [{"user_id": _USER_ID, "enabled": True}]


async def test_put_upsert_false(overrides: dict) -> None:
    service = _FakePreferenceService()
    _arm(service, overrides)
    async with _client() as client:
        response = await client.put(
            "/api/v1/preferences/travel-intake", json={"ask_continue_enabled": False}
        )
    assert response.status_code == 200
    assert response.json()["data"] == {"ask_continue_enabled": False}
    assert service.upsert_calls == [{"user_id": _USER_ID, "enabled": False}]


async def test_put_missing_key_400001(overrides: dict) -> None:
    """键缺失 → 400001（pydantic 边界——RequestValidationError 统一出口）。"""
    service = _FakePreferenceService()
    _arm(service, overrides)
    async with _client() as client:
        response = await client.put("/api/v1/preferences/travel-intake", json={})
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert service.upsert_calls == []


@pytest.mark.parametrize("bad", ["true", 1, 0, None])
async def test_put_non_boolean_400001(overrides: dict, bad: Any) -> None:
    """非布尔（字符串/整数/null）→ 400001——api.md §9.2 逐字。"""
    service = _FakePreferenceService()
    _arm(service, overrides)
    async with _client() as client:
        response = await client.put(
            "/api/v1/preferences/travel-intake", json={"ask_continue_enabled": bad}
        )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert service.upsert_calls == []


async def test_get_service_error_propagates(overrides: dict) -> None:
    """service 领域异常透传（统一异常出口；本域无独立 404 面——兜底 500001 语义
    由 handler 承担，这里只验证透传不吞）。"""
    service = _FakePreferenceService(exc=NotFoundException("资源不存在"))
    _arm(service, overrides)
    async with _client() as client:
        response = await client.get("/api/v1/preferences/travel-intake")
    assert response.status_code == 404
    assert response.json()["code"] == "404001"


async def test_preferences_router_mounted() -> None:
    """路由挂载（B4）：两条路由进 app（§6 总表 #51/#52 实装面）。"""
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/preferences/travel-intake" in paths
