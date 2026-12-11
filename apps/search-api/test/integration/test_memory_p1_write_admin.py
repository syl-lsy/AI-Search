"""integration 层：管理面 P1 写面九端点真库流（memory-api.md §4.5~4.11/§4.15~4.17，
M6 批次 5；requires_db；跑在 .env.test 测试库）。

真库口径同 test_memory_admin_api（真 AsyncPostgresStore + 确定性假嵌入，零网关依赖）
——store 行经 service/store API 产出（不走 e2e 的 SQL 直种），审计/归档走真 public 表。

覆盖面（ask 指定必覆盖点逐一落位）：
- §3.2/§4.5 PII 门 400001 手工路径（正例命中 + 占位词视同命中 + 负例放行）+ 跨用户
  越权负例（PATCH/DELETE/restore/resolve 四写面对他用户条目一律 404001 同形）；
- §4.6 编辑：origin→user_edit、thread/turn 来源列随 §3.2 二分清空、重嵌入（store
  value 更新）、审计 op=update actor=user；
- §4.7 删除：物理删除（store.adelete——§4.7 是「用户显式操作」的物理删除唯一出口，
  系统侧 consolidate 删除才走软失效）+ before 快照审计 + 复删 404001；
- §4.8 清空 scope all|auto（auto 保留显式/手工）+ scope=all 联动清 profile + 不受
  memory_enabled 限制；
- §4.9 导出：下载形态（不走信封）+ schema_version=1 + 全态 items + profile；
- §4.11 profile 编辑：403001 双开关门（memory_enabled/profile_enabled）+ PII 门
  400001 + 空 markdown 清空不受双开关限制；
- §4.15 restore：superseded/stale/expired→current + superseded_by 链上翻转（时间线
  翻转双向审计）+ 归档回植（memory_archive 行迁回 store + 重嵌入）+ current 条目
  400001（无可恢复态=幂等版本语义）；
- §4.16 conflicts 列表：pending 过滤 + 条目 face（against/review/policy）+ status 校验；
- §4.17 resolve 四裁决版本语义（new/old/both/dismiss）+ 幂等（已裁决 400001）+
  审计 op=review reason 附 verdict+note + 403001 门；
- 日志零记忆原文红线（写面全程 loguru 全量扫描）。
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from loguru import logger
from sqlalchemy import select

from app.core.config import common_settings
from test.integration.test_m5_memory_infra import (
    _clean_memory_tables,
    _clean_store_namespace,
    _install_fake_embedder,
)

pytestmark = pytest.mark.requires_db

_OTHER_USER = "00000000-0000-4000-8000-000000000042"

_PII_MOBILE_TEXT = "我的手机号是13812345678请记住"
_CLEAN_TEXT = "部署环境是 macOS + Docker Desktop"


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 已迁移到 head + 真实 store（确定性嵌入）+ app store 依赖注入。"""
    _install_fake_embedder(monkeypatch)
    from app import dependencies
    from app.db.langgraph_store import MemoryStoreRuntime
    from app.main import app

    runtime = MemoryStoreRuntime()
    await runtime.start()
    app.dependency_overrides[dependencies.get_store] = lambda: runtime.store
    try:
        yield runtime
    finally:
        app.dependency_overrides.pop(dependencies.get_store, None)
        await runtime.stop()


@pytest.fixture
async def memory_clean(memory_runtime):
    """store 域 + 记忆四表自清（默认用户 + 越权面第二用户 namespace）。"""
    try:
        yield memory_runtime
    finally:
        await _clean_store_namespace(memory_runtime.store, common_settings.default_user_id)
        await _clean_store_namespace(memory_runtime.store, _OTHER_USER)
        await _clean_memory_tables()


@pytest.fixture
async def memory_clean_with_archive(memory_clean):
    """追加 memory_archive 行清场（restore 回植面）。"""
    try:
        yield memory_clean
    finally:
        from app.db.models import MemoryArchive
        from app.db.session import get_session_factory

        factory = get_session_factory()
        async with factory() as session:
            for row in (await session.scalars(select(MemoryArchive))).all():
                await session.delete(row)
            await session.commit()


async def _call(method: str, path: str, *, json_body: dict | None = None):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=json_body)


async def _mem_count(store, uid: str) -> int:
    items = await store.asearch(("users", uid, "memories"), limit=100)
    return len(items)


async def _events():
    from app.db.models import MemoryEvent
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryEvent))).all()


async def _archives():
    from app.db.models import MemoryArchive
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryArchive))).all()


async def _set_memory_enabled(enabled: bool) -> None:
    """settings 行直接翻转（requests 级；用例内自恢复由 memory_clean 兜底还原）。"""
    from app.db.models import UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(UserMemorySettings, uuid.UUID(common_settings.default_user_id))
        if row is None:
            row = UserMemorySettings(user_id=uuid.UUID(common_settings.default_user_id))
            session.add(row)
        row.memory_enabled = enabled
        await session.commit()


async def _set_profile_enabled(enabled: bool) -> None:
    from app.db.models import UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(UserMemorySettings, uuid.UUID(common_settings.default_user_id))
        if row is None:
            row = UserMemorySettings(user_id=uuid.UUID(common_settings.default_user_id))
            session.add(row)
        row.profile_enabled = enabled
        await session.commit()


async def _seed_current_and_pending(
    store, uid: str, *, old_text: str = "用户喜欢喝咖啡", new_text: str = "用户讨厌喝咖啡"
) -> tuple[str, str]:
    """冲突面种子：旧条 current + 新条 pending_review（review.against=旧条）。"""
    ns = ("users", uid, "memories")
    old_key = str(uuid.uuid4())
    await store.aput(ns, old_key, {
        "text": old_text, "category": "fact", "origin": "extracted",
        "confidence": 0.9, "importance": 0.9, "validity": "current",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()), "usage_count": 0,
        # v1.8（OQ-49）证据链：extracted 必填 source_turn_ids（管线落库形态必带）
        "source_turn_ids": [str(uuid.uuid4())],
    })
    new_key = str(uuid.uuid4())
    await store.aput(ns, new_key, {
        "text": new_text, "category": "fact", "origin": "extracted",
        "confidence": 0.9, "importance": 0.9, "validity": "pending_review",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()),
        "source_turn_ids": [str(uuid.uuid4())],
        "review": {
            "against": old_key,
            "created_at": "2026-12-05T00:00:00+00:00",
            "deadline": "2026-12-12T00:00:00+00:00",
        },
        "usage_count": 0,
    })
    return old_key, new_key


# ---- §4.5 手工添加（PII 门 400001 手工路径 / 去重 / 403001 / 审计） ----


async def test_create_manual_item_pii_gate_400001(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    # 正例命中：手机号 → 400001「含敏感信息，未保存」（message 不列举类目）
    resp = await _call("POST", "/api/v1/memory/items", json_body={"text": _PII_MOBILE_TEXT})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "400001"
    assert body["message"] == "含敏感信息，未保存"
    assert "手机号" not in body["message"] or "类目" not in body["message"]
    assert await _mem_count(store, uid) == 0  # 硬拦零落库
    assert await _events() == []  # PII 拦截不落审计（§4.3 注）
    # 占位词视同命中（ADR-M6 通则）
    resp = await _call("POST", "/api/v1/memory/items", json_body={"text": "联系我 [手机号]"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"
    assert await _mem_count(store, uid) == 0
    # 负例放行：干净文本正常写入
    resp = await _call("POST", "/api/v1/memory/items", json_body={"text": _CLEAN_TEXT})
    assert resp.status_code == 201
    body = resp.json()
    assert body["code"] == "0"
    assert body["data"]["origin"] == "user_manual"
    assert body["data"]["confidence"] == 1.0
    assert body["data"]["thread_id"] is None and body["data"]["turn_id"] is None
    assert await _mem_count(store, uid) == 1
    events = await _events()
    assert len(events) == 1
    assert events[0].op == "add" and events[0].actor == "user"


async def test_create_manual_item_duplicate_and_disabled(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    first = await _call("POST", "/api/v1/memory/items", json_body={"text": _CLEAN_TEXT})
    assert first.status_code == 201
    first_id = first.json()["data"]["memory_id"]
    # 精确去重：同文本再次添加 → 既有条目 201（BE-1 清偿：契约 §4.5 仅定义 201 单一形态）
    dup = await _call("POST", "/api/v1/memory/items", json_body={"text": _CLEAN_TEXT})
    assert dup.status_code == 201
    assert dup.json()["data"]["memory_id"] == first_id
    assert await _mem_count(store, uid) == 1
    # memory_enabled=false → 403001
    await _set_memory_enabled(False)
    try:
        resp = await _call("POST", "/api/v1/memory/items", json_body={"text": "另一个文本"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "403001"
    finally:
        await _set_memory_enabled(True)


# ---- §4.6 编辑（origin=user_edit / 来源列清空 / 重嵌入 / PII 门 / 越权） ----


async def test_patch_item_updates_value_origin_and_audit(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    thread_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    ns = ("users", uid, "memories")
    key = str(uuid.uuid4())
    await store.aput(ns, key, {
        "text": "原始文本", "category": "fact", "origin": "explicit",
        "confidence": 1.0, "importance": 1.0, "validity": "current",
        "thread_id": thread_id, "turn_id": turn_id, "usage_count": 3,
    })
    resp = await _call(
        "PATCH", f"/api/v1/memory/items/{key}", json_body={"text": "编辑后的文本"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0"
    assert body["data"]["text"] == "编辑后的文本"
    assert body["data"]["origin"] == "user_edit"  # 编辑后 origin 置 user_edit（§4.6）
    # §3.2 二分：user_edit 来源列恒 null——explicit 的 thread/turn 随编辑清空
    assert body["data"]["thread_id"] is None and body["data"]["turn_id"] is None
    assert body["data"]["usage_count"] == 3  # 非编辑字段保留
    # store 终值落库（重嵌入随 aput 执行——假嵌入下 value 更新可断言）
    item = await store.aget(ns, key)
    assert item is not None and dict(item.value)["text"] == "编辑后的文本"
    assert dict(item.value)["origin"] == "user_edit"
    # 审计 op=update actor=user，before/after 快照在列（种子直种 aput 不经 service 无审计）
    events = await _events()
    assert len(events) == 1
    update_events = [e for e in events if e.op == "update" and e.actor == "user"]
    assert len(update_events) == 1
    assert update_events[0].before["text"] == "原始文本"
    assert update_events[0].after["text"] == "编辑后的文本"
    # category 局部编辑（text 不动）
    resp = await _call("PATCH", f"/api/v1/memory/items/{key}", json_body={"category": "style"})
    assert resp.status_code == 200
    assert resp.json()["data"]["category"] == "style"
    assert resp.json()["data"]["text"] == "编辑后的文本"


async def test_patch_item_pii_404_and_validation_faces(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    key = str(uuid.uuid4())
    await store.aput(ns, key, {
        "text": "原始文本", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    other_key = str(uuid.uuid4())
    await store.aput(("users", _OTHER_USER, "memories"), other_key, {
        "text": "他人条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    # PII 门：新 text 命中 → 400001 直拒（条目原值不动）
    resp = await _call("PATCH", f"/api/v1/memory/items/{key}", json_body={"text": _PII_MOBILE_TEXT})
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"
    assert resp.json()["message"] == "含敏感信息，未保存"
    item = await store.aget(ns, key)
    assert dict(item.value)["text"] == "原始文本"  # 原值未动
    # 跨用户越权 → 404001 同形（不泄漏存在性）
    resp = await _call("PATCH", f"/api/v1/memory/items/{other_key}", json_body={"text": "改"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "404001"
    # 不存在 → 404001
    resp = await _call("PATCH", f"/api/v1/memory/items/{uuid.uuid4()}", json_body={"text": "改"})
    assert resp.status_code == 404
    # 校验：空体 / 空串 text → 400001
    for bad in ({}, {"text": ""}):
        resp = await _call("PATCH", f"/api/v1/memory/items/{key}", json_body=bad)
        assert resp.status_code == 400, bad
        assert resp.json()["code"] == "400001", bad


async def test_patch_item_disabled_403001_delete_still_ok(memory_clean) -> None:
    """A21 GWT⑥ 编辑门控（memory-api.md v1.12 §4.6）：memory_enabled=false 时
    PATCH items 被拒=403001（非 400001——门在 PII/长度校验之前）；同开关下
    删除/查看仍成功（§4.7/§2 零扩面，PRD A21 GWT⑥「删除/清空/导出/查看均成功」）。"""
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    key = str(uuid.uuid4())
    await store.aput(ns, key, {
        "text": "待编辑条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    await _set_memory_enabled(False)
    try:
        # 干净文本编辑 → 403001（门在 PII/长度校验前，先于写库）
        resp = await _call("PATCH", f"/api/v1/memory/items/{key}", json_body={"text": "改后文本"})
        assert resp.status_code == 403
        body = resp.json()
        assert body["code"] == "403001"
        assert body["message"] == "记忆功能已关闭"
        assert dict((await store.aget(ns, key)).value)["text"] == "待编辑条目"  # 原值未动
        assert [e for e in await _events() if e.op == "update"] == []  # 零审计落痕
        # 门序锁死：命中 PII 的新 text 在关闭态返回 403001 而非 400001
        resp = await _call(
            "PATCH", f"/api/v1/memory/items/{key}", json_body={"text": _PII_MOBILE_TEXT}
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == "403001"
        # category-only 编辑同样被门（§4.6 全端点面，非仅 text 通道）
        resp = await _call("PATCH", f"/api/v1/memory/items/{key}", json_body={"category": "style"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "403001"
        # 零扩面：同一关闭态下查看仍 200、删除仍 200（§4.7 不受 memory_enabled 限制）
        resp = await _call("GET", "/api/v1/memory/items?limit=10")
        assert resp.status_code == 200
        resp = await _call("DELETE", f"/api/v1/memory/items/{key}")
        assert resp.status_code == 200
        assert resp.json()["data"] == {"deleted": True}
        assert await store.aget(ns, key) is None
    finally:
        await _set_memory_enabled(True)


# ---- §4.7 删除（物理删除 + before 快照审计 + 复删/越权 404001） ----


async def test_delete_item_physical_audit_and_404(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    key = str(uuid.uuid4())
    await store.aput(ns, key, {
        "text": "待删条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    other_key = str(uuid.uuid4())
    await store.aput(("users", _OTHER_USER, "memories"), other_key, {
        "text": "他人条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    # 跨用户越权负例：404001 且他人条目仍在
    resp = await _call("DELETE", f"/api/v1/memory/items/{other_key}")
    assert resp.status_code == 404
    assert resp.json()["code"] == "404001"
    assert await store.aget(("users", _OTHER_USER, "memories"), other_key) is not None
    # 删除：物理删除（§4.7 用户显式操作出口）+ 审计 before 快照
    resp = await _call("DELETE", f"/api/v1/memory/items/{key}")
    assert resp.status_code == 200
    assert resp.json()["data"] == {"deleted": True}
    assert await store.aget(ns, key) is None
    events = await _events()
    delete_events = [e for e in events if e.op == "delete" and e.actor == "user"]
    assert len(delete_events) == 1
    assert delete_events[0].before["text"] == "待删条目"
    assert delete_events[0].after is None
    # 复删 → 404001
    resp = await _call("DELETE", f"/api/v1/memory/items/{key}")
    assert resp.status_code == 404


# ---- §4.8 清空（scope all|auto / profile 联动 / 不受 memory_enabled 限制） ----


async def test_clear_scope_auto_all_and_profile_linkage(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    await store.aput(ns, str(uuid.uuid4()), {
        "text": "手工条目一", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    await store.aput(ns, str(uuid.uuid4()), {
        "text": "手工条目二", "category": "style", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    await store.aput(ns, str(uuid.uuid4()), {
        "text": "抽取条目", "category": "fact", "origin": "extracted",
        "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
        "confidence": 0.9, "importance": 0.8, "validity": "current",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()), "usage_count": 0,
    })
    await store.aput(("users", uid, "profile"), "main", {
        "kind": "profile", "markdown": "画像内容", "updated_at": "2026-12-05T00:00:00+00:00",
    })
    # scope=auto：仅 origin=extracted，显式/手工与 profile 保留
    resp = await _call("POST", "/api/v1/memory/clear", json_body={"scope": "auto"})
    assert resp.status_code == 200
    assert resp.json()["data"] == {"deleted": 1}
    assert await _mem_count(store, uid) == 2
    profile = await store.aget(("users", uid, "profile"), "main")
    assert profile is not None
    # scope=all：全部 + 联动清空 profile 文档（v1.6）
    resp = await _call("POST", "/api/v1/memory/clear")
    assert resp.status_code == 200  # 缺省 body → scope=all
    assert resp.json()["data"] == {"deleted": 2}
    assert await _mem_count(store, uid) == 0
    assert await store.aget(("users", uid, "profile"), "main") is None
    # 逐条审计：op=delete reason=clear_scope_*
    reasons = [e.reason for e in await _events()]
    assert "clear_scope_auto" in reasons and "clear_scope_all" in reasons


async def test_clear_not_gated_by_memory_enabled(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    await store.aput(("users", uid, "memories"), str(uuid.uuid4()), {
        "text": "关闭态下仍可清空", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    await _set_memory_enabled(False)
    try:
        resp = await _call("POST", "/api/v1/memory/clear", json_body={"scope": "all"})
        assert resp.status_code == 200  # §4.8：清空不受 memory_enabled 限制
        assert resp.json()["data"] == {"deleted": 1}
    finally:
        await _set_memory_enabled(True)


# ---- §4.9 导出（下载形态 / 全态 items / profile / 不走信封） ----


async def test_export_face_all_states_and_profile(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    await store.aput(ns, str(uuid.uuid4()), {
        "text": "current 条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    await store.aput(ns, str(uuid.uuid4()), {
        "text": "superseded 条目", "category": "style", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "superseded", "usage_count": 0,
    })
    await store.aput(("users", uid, "profile"), "main", {
        "kind": "profile", "markdown": "导出画像", "updated_at": "2026-12-05T00:00:00+00:00",
    })
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/memory/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.headers["content-disposition"].startswith("attachment; filename=\"memories_")
    body = resp.json()
    assert body["schema_version"] == 1  # 顶层键=未走 /api/ 成功信封
    assert body["user_id"] == uid
    assert body["exported_at"]
    assert body["profile"] == {"markdown": "导出画像"}
    texts = {i["text"]: i["validity"] for i in body["items"]}
    assert texts == {"current 条目": "current", "superseded 条目": "superseded"}
    assert all(set(i.keys()) == {
        "memory_id", "text", "category", "origin", "confidence", "importance", "score_eff",
        "validity", "superseded_by", "thread_id", "turn_id", "effective_at", "expires_at",
        "usage_count", "last_accessed_at", "created_at", "updated_at",
    } for i in body["items"])


# ---- §4.11 profile 编辑（双开关门 / PII 门 / 空 markdown 清空不受限） ----


async def test_put_profile_gates_pii_and_clear(memory_clean) -> None:
    store = memory_clean.store
    # profile_enabled 缺省 false：非空 markdown → 403001 画像功能未开启
    resp = await _call("PUT", "/api/v1/memory/profile", json_body={"markdown": "用户画像内容"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "403001"
    # 开启后写入成功
    await _set_profile_enabled(True)
    try:
        resp = await _call("PUT", "/api/v1/memory/profile", json_body={"markdown": "用户画像内容"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == "0"
        assert body["data"]["markdown"] == "用户画像内容"
        assert body["data"]["updated_at"] is not None
        item = await store.aget(("users", common_settings.default_user_id, "profile"), "main")
        assert dict(item.value)["markdown"] == "用户画像内容"
        # PII 门：命中直拒不落库（保留旧版）
        resp = await _call(
            "PUT", "/api/v1/memory/profile", json_body={"markdown": "邮箱是foo@bar.com备查"}
        )
        assert resp.status_code == 400
        assert resp.json()["code"] == "400001"
        item = await store.aget(("users", common_settings.default_user_id, "profile"), "main")
        assert dict(item.value)["markdown"] == "用户画像内容"
        # memory_enabled=false：非空拒绝（总开关关=全停）
        await _set_memory_enabled(False)
        resp = await _call("PUT", "/api/v1/memory/profile", json_body={"markdown": "新画像"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "403001"
        # 空 markdown=清空画像：不受 memory_enabled 与 profile_enabled 限制（§4.2）
        resp = await _call("PUT", "/api/v1/memory/profile", json_body={"markdown": ""})
        assert resp.status_code == 200
        assert resp.json()["data"]["markdown"] == ""
        assert await store.aget(("users", common_settings.default_user_id, "profile"), "main") is None
    finally:
        await _set_memory_enabled(True)
        await _set_profile_enabled(False)


# ---- §4.15 restore（状态恢复 / 链上翻转 / 归档回植 / 版本幂等语义） ----


async def test_restore_superseded_flips_chain_and_audits(memory_clean_with_archive) -> None:
    store = memory_clean_with_archive.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    old_key = str(uuid.uuid4())
    new_key = str(uuid.uuid4())
    await store.aput(ns, old_key, {
        "text": "旧事实", "category": "fact", "origin": "extracted",
        "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
        "confidence": 0.9, "importance": 0.9, "validity": "superseded",
        "superseded_by": new_key, "thread_id": str(uuid.uuid4()),
        "turn_id": str(uuid.uuid4()), "usage_count": 0,
    })
    await store.aput(ns, new_key, {
        "text": "新事实", "category": "fact", "origin": "extracted",
        "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
        "confidence": 0.9, "importance": 0.9, "validity": "current",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()), "usage_count": 0,
    })
    resp = await _call("POST", f"/api/v1/memory/items/{old_key}/restore")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0"
    assert body["data"]["memory_id"] == old_key
    assert body["data"]["validity"] == "current"
    assert body["data"]["superseded_by"] is None
    # 链上翻转：新条置 superseded（superseded_by=被恢复条）——时间线翻转
    flipped = await store.aget(ns, new_key)
    assert dict(flipped.value)["validity"] == "superseded"
    assert dict(flipped.value)["superseded_by"] == old_key
    # 双向审计 actor=user
    events = [e for e in await _events() if e.actor == "user"]
    assert len(events) == 2
    assert {e.memory_key for e in events} == {uuid.UUID(old_key), uuid.UUID(new_key)}
    assert all(e.op == "update" for e in events)
    # 幂等/版本语义：已 current 条目再次 restore → 400001（无可恢复态）
    resp = await _call("POST", f"/api/v1/memory/items/{old_key}/restore")
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"
    # stale 条目恢复
    stale_key = str(uuid.uuid4())
    await store.aput(ns, stale_key, {
        "text": "陈旧条目", "category": "interest", "origin": "extracted",
        "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
        "confidence": 0.8, "importance": 0.7, "validity": "stale",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()), "usage_count": 0,
    })
    resp = await _call("POST", f"/api/v1/memory/items/{stale_key}/restore")
    assert resp.status_code == 200
    assert resp.json()["data"]["validity"] == "current"


async def test_restore_missing_and_cross_user_404(memory_clean_with_archive) -> None:
    other_key = str(uuid.uuid4())
    await memory_clean_with_archive.store.aput(("users", _OTHER_USER, "memories"), other_key, {
        "text": "他人条目", "category": "fact", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "superseded", "usage_count": 0,
    })
    for probe in (other_key, str(uuid.uuid4())):
        resp = await _call("POST", f"/api/v1/memory/items/{probe}/restore")
        assert resp.status_code == 404, probe
        assert resp.json()["code"] == "404001", probe


async def test_restore_from_archive_replant(memory_clean_with_archive) -> None:
    """归档条目按原 key 回植 + 重嵌入；归档行迁出；PII 命中归档条目拒绝回植
    （写入口终检含 restore 回植——fail-close 宁可漏写不可误写）。"""
    from app.db.models import MemoryArchive
    from app.db.session import get_session_factory

    store = memory_clean_with_archive.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    archived_key = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(MemoryArchive(
            memory_key=archived_key,
            user_id=uuid.UUID(uid),
            value={
                "text": "归档旧条目", "category": "interest", "origin": "extracted",
                "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
                "confidence": 0.8, "importance": 0.6, "validity": "stale",
                "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()),
                "usage_count": 0,
            },
            created_at=datetime.now(UTC) - timedelta(days=200),
            updated_at=datetime.now(UTC) - timedelta(days=190),
            last_accessed_at=datetime.now(UTC) - timedelta(days=190),
        ))
        await session.commit()

    resp = await _call("POST", f"/api/v1/memory/items/{archived_key}/restore")
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"]["memory_id"] == str(archived_key)
    assert body["data"]["validity"] == "current"
    # store 回植（重嵌入随 aput）+ 归档行迁出
    item = await store.aget(ns, str(archived_key))
    assert item is not None and dict(item.value)["text"] == "归档旧条目"
    assert dict(item.value)["validity"] == "current"
    assert await _archives() == []
    # PII 命中归档条目：终检 fail-close 拒绝回植
    pii_key = uuid.uuid4()
    async with factory() as session:
        session.add(MemoryArchive(
            memory_key=pii_key,
            user_id=uuid.UUID(uid),
            value={
                "text": _PII_MOBILE_TEXT, "category": "fact", "origin": "extracted",
                "source_turn_ids": [str(uuid.uuid4())],  # v1.8 证据链（extracted 必填）
                "confidence": 0.8, "importance": 0.6, "validity": "stale",
                "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()),
                "usage_count": 0,
            },
            created_at=datetime.now(UTC) - timedelta(days=200),
            updated_at=datetime.now(UTC) - timedelta(days=190),
        ))
        await session.commit()
    resp = await _call("POST", f"/api/v1/memory/items/{pii_key}/restore")
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"
    assert await store.aget(ns, str(pii_key)) is None  # 零回植
    assert len(await _archives()) == 1  # 归档行保留（数据零丢失）


# ---- §4.16 conflicts 列表（pending 过滤 / face / status 校验） ----


async def test_conflicts_list_pending_filter_and_face(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    old_key, new_key = await _seed_current_and_pending(store, uid)
    # 非 pending 条目不入列
    await store.aput(("users", uid, "memories"), str(uuid.uuid4()), {
        "text": "普通 current", "category": "style", "origin": "user_manual",
        "confidence": 1.0, "importance": 1.0, "validity": "current", "usage_count": 0,
    })
    resp = await _call("GET", "/api/v1/memory/conflicts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0"
    assert body["data"]["total"] == 1
    conflict = body["data"]["items"][0]
    assert set(conflict.keys()) == {"memory_id", "text_head", "against", "review", "policy"}
    assert conflict["memory_id"] == new_key
    assert conflict["text_head"] == "用户讨厌喝咖啡"
    assert conflict["against"] == {"memory_id": old_key, "text_head": "用户喜欢喝咖啡"}
    assert conflict["review"]["created_at"].startswith("2026-12-05T00:00:00")
    assert conflict["review"]["deadline"].startswith("2026-12-12T00:00:00")
    assert conflict["policy"] == "hybrid"  # spec 缺省（快照缺失回落契约初值）
    # 显式 status=pending 同形态
    resp = await _call("GET", "/api/v1/memory/conflicts?status=pending")
    assert resp.status_code == 200
    assert resp.json()["data"]["total"] == 1
    # 越界 status → 400001
    resp = await _call("GET", "/api/v1/memory/conflicts?status=bogus")
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"


# ---- §4.17 resolve（四裁决版本语义 / 幂等 / 审计 / 门与越权） ----


async def test_resolve_verdict_new_flips_old_and_idempotent(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    old_key, new_key = await _seed_current_and_pending(store, uid)
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{new_key}/resolve",
        json_body={"verdict": "new", "note": "以新的为准"},
    )
    assert resp.status_code == 200
    assert resp.json()["data"] == {"resolved": True}
    # 版本语义 new：新条 current、旧条 superseded（superseded_by=新条）
    ns = ("users", uid, "memories")
    old_value = dict((await store.aget(ns, old_key)).value)
    new_value = dict((await store.aget(ns, new_key)).value)
    assert new_value["validity"] == "current" and new_value.get("review") is None
    assert old_value["validity"] == "superseded"
    assert old_value["superseded_by"] == new_key
    # 审计 op=review actor=user，reason 附 verdict+note
    review_events = [e for e in await _events() if e.op == "review" and e.actor == "user"]
    assert len(review_events) == 2  # 新条 + 旧条双向
    assert all("verdict=new" in (e.reason or "") for e in review_events)
    assert all("以新的为准" in (e.reason or "") for e in review_events)
    # 幂等：已裁决条目再 resolve → 400001（不处于待裁决状态）
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{new_key}/resolve", json_body={"verdict": "old"}
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "400001"


async def test_resolve_verdict_old_both_dismiss_semantics(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    # verdict=old：新条 superseded（superseded_by=旧条），旧条保持 current
    old_key, new_key = await _seed_current_and_pending(store, uid, new_text="新说法A")
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{new_key}/resolve", json_body={"verdict": "old"}
    )
    assert resp.status_code == 200
    new_value = dict((await store.aget(ns, new_key)).value)
    old_value = dict((await store.aget(ns, old_key)).value)
    assert new_value["validity"] == "superseded" and new_value["superseded_by"] == old_key
    assert old_value["validity"] == "current"

    # verdict=both：判定非真冲突——两条均 current、解除关联
    old_key, new_key = await _seed_current_and_pending(store, uid, new_text="新说法B")
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{new_key}/resolve", json_body={"verdict": "both"}
    )
    assert resp.status_code == 200
    new_value = dict((await store.aget(ns, new_key)).value)
    old_value = dict((await store.aget(ns, old_key)).value)
    assert new_value["validity"] == "current" and new_value.get("review") is None
    assert old_value["validity"] == "current"

    # verdict=dismiss：新条丢弃（软失效 stale——系统侧零物理删除，物理删除唯一出口=§4.7/§4.8）
    old_key, new_key = await _seed_current_and_pending(store, uid, new_text="新说法C")
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{new_key}/resolve", json_body={"verdict": "dismiss"}
    )
    assert resp.status_code == 200
    new_value = dict((await store.aget(ns, new_key)).value)
    old_value = dict((await store.aget(ns, old_key)).value)
    assert new_value["validity"] == "stale" and new_value.get("review") is None
    assert old_value["validity"] == "current"
    assert await _mem_count(store, uid) >= 6  # 软失效非物理删除（条目仍在 store）


async def test_resolve_gates_and_cross_user(memory_clean) -> None:
    store = memory_clean.store
    _, new_key = await _seed_current_and_pending(store, common_settings.default_user_id)
    # memory_enabled=false → 403001（§4.17 错误面）
    await _set_memory_enabled(False)
    try:
        resp = await _call(
            "POST", f"/api/v1/memory/conflicts/{new_key}/resolve",
            json_body={"verdict": "new"},
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == "403001"
    finally:
        await _set_memory_enabled(True)
    # 跨用户越权 → 404001 同形
    await store.aput(("users", _OTHER_USER, "memories"), str(uuid.uuid4()), {
        "text": "他人待裁决", "category": "fact", "origin": "extracted",
        "confidence": 0.9, "importance": 0.9, "validity": "pending_review",
        "thread_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4()),
        "source_turn_ids": [str(uuid.uuid4())],
        "review": {
            "against": str(uuid.uuid4()),
            "created_at": "2026-12-05T00:00:00+00:00",
            "deadline": "2026-12-12T00:00:00+00:00",
        },
        "usage_count": 0,
    })
    other_pending = await store.asearch(("users", _OTHER_USER, "memories"),
                                        filter={"validity": "pending_review"}, limit=1)
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{other_pending[0].key}/resolve",
        json_body={"verdict": "new"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "404001"
    # 不存在 → 404001
    resp = await _call(
        "POST", f"/api/v1/memory/conflicts/{uuid.uuid4()}/resolve",
        json_body={"verdict": "new"},
    )
    assert resp.status_code == 404


# ---- 红线：日志零记忆原文（写面全程 loguru 全量扫描） ----


async def test_write_flow_logs_zero_memory_content(memory_clean) -> None:
    """日志零记忆原文红线：手工添加/PII 拦截/编辑/resolve 全程，条目原文与 PII 数字串
    不进任何日志记录（审计快照落 memory_events 表属契约面，非日志）。"""
    records: list[object] = []
    sink_id = logger.add(lambda m: records.append(m.record), format="{message}", level=0)
    try:
        await _call("POST", "/api/v1/memory/items", json_body={"text": _CLEAN_TEXT})
        await _call("POST", "/api/v1/memory/items", json_body={"text": _PII_MOBILE_TEXT})
        resp = await _call("POST", "/api/v1/memory/items", json_body={"text": "第二条干净文本"})
        key = resp.json()["data"]["memory_id"]
        await _call("PATCH", f"/api/v1/memory/items/{key}", json_body={"text": "编辑文本"})
        old_key, new_key = await _seed_current_and_pending(memory_clean.store,
                                                           common_settings.default_user_id)
        await _call(
            "POST", f"/api/v1/memory/conflicts/{new_key}/resolve",
            json_body={"verdict": "new", "note": "备注内容"},
        )
    finally:
        try:
            logger.remove(sink_id)
        except ValueError:  # setup_logging 已清空 sink 属预期
            pass
    leaked = [
        str(r["message"]) for r in records
        if any(secret in str(r["message"]) for secret in (
            _PII_MOBILE_TEXT, "13812345678", _CLEAN_TEXT, "第二条干净文本",
            "编辑文本", "用户讨厌喝咖啡", "用户喜欢喝咖啡", "备注内容",
        ))
    ]
    assert leaked == [], f"日志泄漏记忆原文：{leaked[:3]}"
