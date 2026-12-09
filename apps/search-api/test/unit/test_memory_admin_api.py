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


async def test_p1_write_endpoints_registered() -> None:
    """P1 写面九端点路由注册断言（M6 批次 5；memory-api.md §4.5~4.11/§4.15~4.17
    ——翻改自批次 3 的「零触碰红线」absent 断言：本批九端点必须全部在路由表）。

    §4.12~4.14 extraction jobs 族仍归批次 6——本批不注册（红线保留）。
    """
    routes = _memory_routes()
    present = {
        ("/api/v1/memory/items", ("POST",)),  # §4.5 手工添加
        ("/api/v1/memory/items/{memory_id}", ("PATCH",)),  # §4.6 编辑
        ("/api/v1/memory/items/{memory_id}", ("DELETE",)),  # §4.7 删除
        ("/api/v1/memory/items/{memory_id}/restore", ("POST",)),  # §4.15 restore
        ("/api/v1/memory/clear", ("POST",)),  # §4.8 清空
        ("/api/v1/memory/export", ("GET",)),  # §4.9 导出
        ("/api/v1/memory/profile", ("PUT",)),  # §4.11 profile 编辑
        ("/api/v1/memory/conflicts", ("GET",)),  # §4.16 待裁决冲突列表
        ("/api/v1/memory/conflicts/{memory_id}/resolve", ("POST",)),  # §4.17 冲突裁决
    }
    missing = present - routes
    assert not missing, f"P1 写面路由缺失：{sorted(missing)}"
    # M6 批次 6（MB4 交付）：extraction jobs 三端点已注册（§4.12~4.14 翻面）
    extraction_present = {
        ("/api/v1/memory/extraction/jobs", ("GET",)),
        ("/api/v1/memory/extraction/jobs", ("POST",)),
        ("/api/v1/memory/extraction/jobs/{job_id}", ("GET",)),
    }
    assert extraction_present <= routes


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


# ---- P1 写面九端点（M6 批次 5；路由契约面 unit——service 假体，真库流归
# integration/test_memory_p1_write_admin、真 HTTP 归 e2e/test_memory_admin_api） ----

_CONFLICT_ITEM_KEYS = {"memory_id", "text_head", "against", "review", "policy"}


def _fake_p1_service(capture: dict, **outcomes: Any) -> Any:
    """P1 写面 service 假体：方法名→返回值/异常的可配置映射，业务调用记入 capture。"""

    class _FakeService:
        async def create_manual_item(
            self, *, user_id: str, text: str, category: str
        ) -> MemoryItem:
            capture.update(method="create_manual_item", user_id=user_id, text=text, category=category)
            outcome = outcomes.get("create_manual_item")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def update_item(
            self, *, user_id: str, memory_id: str, patch: Any
        ) -> MemoryItem:
            capture.update(method="update_item", user_id=user_id, memory_id=memory_id, patch=patch)
            outcome = outcomes.get("update_item")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def delete_item(self, *, user_id: str, memory_id: str) -> bool:
            capture.update(method="delete_item", user_id=user_id, memory_id=memory_id)
            outcome = outcomes.get("delete_item")
            if isinstance(outcome, Exception):
                raise outcome
            return True

        async def clear_memories(self, *, user_id: str, scope: str = "all") -> int:
            capture.update(method="clear_memories", user_id=user_id, scope=scope)
            outcome = outcomes.get("clear_memories")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def export_memories(self, *, user_id: str) -> dict[str, Any]:
            capture.update(method="export_memories", user_id=user_id)
            outcome = outcomes.get("export_memories")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def update_profile(self, *, user_id: str, markdown: str) -> MemoryProfileResponse:
            capture.update(method="update_profile", user_id=user_id)
            outcome = outcomes.get("update_profile")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def restore_item(self, *, user_id: str, memory_id: str) -> MemoryItem:
            capture.update(method="restore_item", user_id=user_id, memory_id=memory_id)
            outcome = outcomes.get("restore_item")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def list_conflicts(self, *, user_id: str) -> Any:
            capture.update(method="list_conflicts", user_id=user_id)
            outcome = outcomes.get("list_conflicts")
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def resolve_conflict(
            self, *, user_id: str, memory_id: str, verdict: str, note: str | None
        ) -> bool:
            capture.update(
                method="resolve_conflict", user_id=user_id, memory_id=memory_id,
                verdict=verdict, note=note,
            )
            outcome = outcomes.get("resolve_conflict")
            if isinstance(outcome, Exception):
                raise outcome
            return True

    return _FakeService()


async def test_create_item_201_face_and_duplicate_201(overrides: dict) -> None:
    """§4.5：新建与精确去重命中一律 201、data 同 4.4 17 键 face（BE-1 清偿——
    契约仅定义「响应 201」单一形态，未定义 duplicate 200/错误码；去重是 service
    既有幂等语义，REST 面沿契约唯一形态返回既有条目，不引入未登记语义漂移）。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    item = _sample_item(origin="user_manual")
    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, create_manual_item=item
    )
    async with _client() as client:
        response = await client.post(
            "/api/v1/memory/items",
            json={"text": "我的部署环境是 macOS + Docker Desktop", "category": "fact"},
        )
        assert response.status_code == 201
        body = response.json()
        assert body["code"] == "0"
        assert set(body["data"].keys()) == _ITEM_KEYS

        capture.clear()
        response = await client.post("/api/v1/memory/items", json={"text": "重复文本"})
        assert response.status_code == 201  # 去重命中同形态（BE-1 清偿）
        assert response.json()["data"]["memory_id"] == item.memory_id


async def test_create_item_pii_and_disabled_error_faces(overrides: dict) -> None:
    """§4.5/§3.2：PII 门命中=400001「含敏感信息，未保存」（不列举类目）；
    memory_enabled=false=403001（MemoryDisabledException）。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import BadRequestException, MemoryDisabledException

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, create_manual_item=BadRequestException("含敏感信息，未保存")
    )
    async with _client() as client:
        response = await client.post("/api/v1/memory/items", json={"text": "含敏感内容"})
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "400001"
    assert body["message"] == "含敏感信息，未保存"

    capture.clear()
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, create_manual_item=MemoryDisabledException("记忆功能已关闭")
    )
    async with _client() as client:
        response = await client.post("/api/v1/memory/items", json={"text": "任意内容"})
    assert response.status_code == 403
    assert response.json()["code"] == "403001"


async def test_create_item_request_validation_no_service_call(overrides: dict) -> None:
    """§4.5 请求校验：text 1~500 字符、category 七值枚举——越界一律 400001 且
    service 业务方法零调用（边界在路由/DTO 层拦截）。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, create_manual_item=_sample_item(origin="user_manual")
    )
    async with _client() as client:
        for bad in (
            {"text": ""},  # 空串
            {"text": "x" * 501},  # 超 500
            {"text": "合法", "category": "bogus"},  # 枚举越界
            {},  # text 必填
        ):
            response = await client.post("/api/v1/memory/items", json=bad)
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
    assert "method" not in capture  # 业务方法零调用


async def test_patch_item_200_face_and_404(overrides: dict) -> None:
    """§4.6：编辑 200 更新后条目；不存在/越权 404001（ NotFoundException 由全局
    处理器出错误信封）。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import NotFoundException

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, update_item=_sample_item(origin="user_edit")
    )
    async with _client() as client:
        response = await client.patch(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111",
            json={"text": "改后的文本"},
        )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0"
    assert body["data"]["origin"] == "user_edit"
    assert capture["patch"].text == "改后的文本"

    capture.clear()
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, update_item=NotFoundException("记忆条目不存在")
    )
    async with _client() as client:
        response = await client.patch(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111",
            json={"text": "改后的文本"},
        )
    assert response.status_code == 404
    assert response.json()["code"] == "404001"


async def test_patch_item_body_validation(overrides: dict) -> None:
    """§4.6：至少一个字段、text 不可为空串——{} 与 {"text": ""} 一律 400001。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, update_item=_sample_item()
    )
    async with _client() as client:
        for bad in ({}, {"text": ""}, {"category": "bogus"}):
            response = await client.patch(
                "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111", json=bad
            )
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
    assert "method" not in capture


async def test_delete_and_clear_contract_faces(overrides: dict) -> None:
    """§4.7 删除 200 {"deleted": true} + 404001；§4.8 清空 200 {"deleted": N}，
    scope 缺省 all、非法枚举 400001 零 service 调用。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import NotFoundException

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(capture)
    async with _client() as client:
        response = await client.delete(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111"
        )
        assert response.status_code == 200
        assert response.json()["data"] == {"deleted": True}
        assert capture["method"] == "delete_item"

        capture.clear()
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, delete_item=NotFoundException("记忆条目不存在")
        )
        response = await client.delete(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111"
        )
        assert response.status_code == 404
        assert response.json()["code"] == "404001"

        # 清空：scope 缺省 all
        capture.clear()
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, clear_memories=23
        )
        response = await client.post("/api/v1/memory/clear")
        assert response.status_code == 200
        assert response.json()["data"] == {"deleted": 23}
        assert capture["scope"] == "all"

        response = await client.post("/api/v1/memory/clear", json={"scope": "auto"})
        assert response.status_code == 200
        assert capture["scope"] == "auto"

        # 非法 scope → 400001 零调用
        capture.clear()
        response = await client.post("/api/v1/memory/clear", json={"scope": "bogus"})
        assert response.status_code == 400
        assert response.json()["code"] == "400001"
        assert "method" not in capture


async def test_export_contract_face_no_envelope(overrides: dict) -> None:
    """§4.9：200 下载端点不走成功信封（schema_version 在顶层）；attachment 文件名
    memories_{YYYYMMDD}_{HHmm}.json。"""
    _override_common(overrides)
    from datetime import UTC, datetime

    from app.api.v1 import memory as memory_routes

    capture: dict = {}
    payload = {
        "schema_version": 1,
        "exported_at": datetime(2026, 12, 7, 8, 30, tzinfo=UTC),  # service 契约=datetime
        "user_id": _USER,
        "items": [],
        "profile": {"markdown": ""},
    }
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, export_memories=payload
    )
    async with _client() as client:
        response = await client.get("/api/v1/memory/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    disposition = response.headers["content-disposition"]
    assert "attachment" in disposition and "memories_20261207_0830.json" in disposition
    body = response.json()
    assert set(body.keys()) == {"schema_version", "exported_at", "user_id", "items", "profile"}
    assert body["schema_version"] == 1  # 信封外顶层键——未走 /api/ 包装


async def test_put_profile_200_gates_and_validation(overrides: dict) -> None:
    """§4.11：200 data 同 4.10；markdown >2000 / 缺 markdown → 400001；
    403001（画像未开启）由 service 异常出错误信封。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import MemoryDisabledException

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, update_profile=MemoryProfileResponse(markdown="后端画像", updated_at=_SAMPLE_TS)
    )
    async with _client() as client:
        response = await client.put("/api/v1/memory/profile", json={"markdown": "后端画像"})
        assert response.status_code == 200
        body = response.json()
        assert body["code"] == "0"
        assert set(body["data"].keys()) == {"markdown", "updated_at"}
        assert body["data"]["markdown"] == "后端画像"

        for bad in ({"markdown": "x" * 2001}, {}):
            response = await client.put("/api/v1/memory/profile", json=bad)
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
        capture.clear()
        response = await client.put("/api/v1/memory/profile", json={"markdown": "x" * 2001})
        assert response.status_code == 400
        assert "method" not in capture  # DTO 校验拦截在 service 之前

    capture.clear()
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, update_profile=MemoryDisabledException("画像功能未开启")
    )
    async with _client() as client:
        response = await client.put("/api/v1/memory/profile", json={"markdown": "内容"})
    assert response.status_code == 403
    assert response.json()["code"] == "403001"


async def test_restore_conflicts_resolve_contract_faces(overrides: dict) -> None:
    """§4.15 restore 200 data 同 4.4 / 400001 / 404001；§4.16 conflicts 列表 face
    与 status 校验；§4.17 resolve 200 {"resolved": true} 与 verdict 枚举校验。"""
    _override_common(overrides)
    from app.api.v1 import memory as memory_routes
    from app.exception import BadRequestException, NotFoundException
    from app.schemas.memory import MemoryConflictListResponse

    capture: dict = {}
    overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
        capture, restore_item=_sample_item(validity="current")
    )
    async with _client() as client:
        response = await client.post(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111/restore"
        )
        assert response.status_code == 200
        assert set(response.json()["data"].keys()) == _ITEM_KEYS

        capture.clear()
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, restore_item=BadRequestException("当前条目无可恢复态")
        )
        response = await client.post(
            "/api/v1/memory/items/0b1f3a2e-1111-4111-8111-111111111111/restore"
        )
        assert response.status_code == 400
        assert response.json()["code"] == "400001"

        capture.clear()
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, restore_item=NotFoundException("记忆条目不存在")
        )
        response = await client.post(
            "/api/v1/memory/items/00000000-0000-4000-8000-999999999999/restore"
        )
        assert response.status_code == 404
        assert response.json()["code"] == "404001"

        # §4.16 conflicts 列表 face
        capture.clear()
        conflict_payload = MemoryConflictListResponse(
            total=1,
            items=[
                {
                    "memory_id": "bbbbbbbb-1111-4111-8111-111111111111",
                    "text_head": "用户讨厌喝咖啡",
                    "against": {
                        "memory_id": "aaaaaaaa-1111-4111-8111-111111111111",
                        "text_head": "用户喜欢喝咖啡",
                    },
                    "review": {
                        "created_at": _SAMPLE_TS,
                        "deadline": _SAMPLE_TS,
                    },
                    "policy": "hybrid",
                }
            ],
        )
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, list_conflicts=conflict_payload
        )
        response = await client.get("/api/v1/memory/conflicts")
        assert response.status_code == 200
        body = response.json()
        assert body["code"] == "0"
        assert set(body["data"].keys()) == {"total", "items"}
        assert set(body["data"]["items"][0].keys()) == _CONFLICT_ITEM_KEYS
        assert set(body["data"]["items"][0]["against"].keys()) == {"memory_id", "text_head"}
        assert set(body["data"]["items"][0]["review"].keys()) == {"created_at", "deadline"}
        assert body["data"]["items"][0]["policy"] == "hybrid"

        # status 参数：仅 pending（缺省）合法，越界 400001 零调用
        capture.clear()
        response = await client.get("/api/v1/memory/conflicts", params={"status": "bogus"})
        assert response.status_code == 400
        assert response.json()["code"] == "400001"
        assert "method" not in capture

        # §4.17 resolve：200 {"resolved": true}
        capture.clear()
        overrides[memory_routes.get_memory_service] = lambda: _fake_p1_service(
            capture, resolve_conflict=True
        )
        response = await client.post(
            "/api/v1/memory/conflicts/bbbbbbbb-1111-4111-8111-111111111111/resolve",
            json={"verdict": "new", "note": "以新的为准"},
        )
        assert response.status_code == 200
        assert response.json()["data"] == {"resolved": True}
        assert capture["verdict"] == "new"
        assert capture["note"] == "以新的为准"

        # verdict 枚举越界 / 缺 verdict → 400001 零调用
        for bad in ({"verdict": "bogus"}, {"note": "无 verdict"}, {}):
            response = await client.post(
                "/api/v1/memory/conflicts/bbbbbbbb-1111-4111-8111-111111111111/resolve",
                json=bad,
            )
            assert response.status_code == 400, bad
            assert response.json()["code"] == "400001", bad
        assert capture.get("method") == "resolve_conflict"  # 仅首个合法调用进过 service

