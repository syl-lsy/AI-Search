"""integration：M4 批次 3 附图轮真库联装（REQ-025——规格 §4.10 integration 面）。

真依赖口径：`.env.test` 测试库（migrated_db）+ 真 MinIO（缺凭据/不可达逐用 skip——
test_kb_ir_storage 同款纪律）+ b2_runtime 真 EventBus/ThreadScheduler（L4 内置默认
spec：vision.enabled=False 灰度缺省）。LLM 面 unit-mock（transcribe_turn_images
monkeypatch——AI 单元层全 mock 纪律；真模型面归 e2e test_vision_round_contract）。
行种子走 ORM（get_session_factory 直写，零裸 SQL）。

具名验收面（规格 §4.10）：
- 建轮绑定落 MinIO + 行齐（integration 面）；GET 端点归属与信封逃逸（T1 具名用例：
  原始字节逐位一致 + Content-Type 回源 + 响应体无 code 信封键）；删线程清对象；
  并发轮隔离（T10：同线程两带图轮 object_key 前缀互异）；
- F4：vision_note 已落库 + resume=None 重入 → 视觉调用 0 次（计数断言 mock 点钉
  AsyncMock call_count + 重入轮 initial_state 含读回 vision_note——T8）；
- F18 缺省 False：附图轮 errors[] vision_disabled 一次 + 按无图轮继续 + 调用 0 次；
- F14：fast 微图 regenerate 路径断言（vision 调用次数==0 且微图 state 收到读回
  成品块；deep 微图复用存量 stub 假体零 vision 路径——ctx.vision_note 读回面与
  fast 同构注入，unit 面已锁）；
- T6（G3 四面）：① 无图轮 initial_state 键集快照（vision_note 键不存在）
  ② 无图轮 TurnDetail 无 attached_images 键 ③ vision 调用 kwargs 同形
  （litellm base_url/stream_usage=False 与生产链 llm.py:127-133 一致）；
  ② prompt golden 逐字节由 unit test_vision_note_injection 同源承担。
"""

import base64
import hashlib
import importlib
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.core.config import common_settings, litellm_settings, minio_settings
from app.services import turn_service

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id

#: 最小真实 PNG 样张（内容逐位断言用）
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"vision-round-payload"
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()

#: 转写假体产物（原始文字——注入链在 runner 前置步骤完成后成块）
_FAKE_NOTE = "图 1：表格内容 A=1，B=2"


def _turn_images_prefix(turn_id: str) -> str:
    return f"turns/{_USER_ID}/{turn_id}/"


def _minio_client() -> Any:
    minio = importlib.import_module("minio")
    return minio.Minio(
        minio_settings.endpoint,
        access_key=minio_settings.access_key.get_secret_value(),
        secret_key=minio_settings.secret_key.get_secret_value(),
        secure=minio_settings.secure,
    )


def _skip_if_minio_unavailable(client: Any) -> None:
    if (
        not minio_settings.access_key.get_secret_value()
        or not minio_settings.secret_key.get_secret_value()
    ):
        pytest.skip("缺 MINIO_ 凭据——真实 MinIO 用例跳过")
    try:
        client.bucket_exists(minio_settings.bucket_snapshot)
    except Exception as exc:  # noqa: BLE001 —— 网络/容器未起统一 skip 带原因
        pytest.skip(f"MinIO 不可达（{type(exc).__name__}）——真实 MinIO 用例跳过")


def _list_prefix(client: Any, prefix: str) -> list[str]:
    return [
        obj.object_name
        for obj in client.list_objects(
            minio_settings.bucket_snapshot, prefix=prefix, recursive=True
        )
    ]


def _remove_prefix(client: Any, prefix: str) -> None:
    from minio.deleteobjects import DeleteObject

    names = _list_prefix(client, prefix)
    if not names:
        return
    list(
        client.remove_objects(
            minio_settings.bucket_snapshot, [DeleteObject(name) for name in names]
        )
    )


def _rowset(session: Any, stmt: Any) -> Any:
    """scalars 形态行集读取（测试面统一 helper——真 AsyncSession 直接消费）。"""
    return session.scalars(stmt)


class _RecordingGraph:
    """payload 记录假图：脚本序列逐轮回放 + initial_state 全量记录（注入断言面）。"""

    def __init__(self, steps: list[tuple[str, Any]] | None = None) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._steps = steps or []

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        self.payloads.append(dict(payload))
        steps = list(self._steps)

        async def gen():
            for namespace, stream, chunk in steps:
                if stream == "updates":
                    namespace = ()
                yield (namespace, stream, chunk)

        return gen()


def _scripted_steps(*, answer: str = "桩答案") -> list[tuple[str, Any]]:
    from langchain_core.messages import AIMessageChunk

    return [
        (("fast:stub",), "custom", {"type": "stage", "stage_key": "rewrite", "status": "done"}),
        (("fast:stub",), "custom", {"type": "stage", "stage_key": "search", "status": "running"}),
        (("fast:stub",), "custom", {"type": "stage", "stage_key": "search", "status": "done"}),
        (("fast:stub",), "custom", {"type": "sources", "batch": [{
            "ref_no": 1, "source_type": "web", "title": "桩来源",
            "url": "https://example.com/vision", "snippet": "桩", "score": 0.9,
        }], "total": 1}),
        (("fast:stub",), "custom", {"type": "stage", "stage_key": "write", "status": "running", "label": "综合中"}),
        ((), "messages", (AIMessageChunk(content=answer), {"langgraph_node": "synthesis"})),
        (("fast:stub",), "custom", {"type": "stage", "stage_key": "write", "status": "done"}),
        ((), "updates", {"write": {"answer_md": answer, "rewritten_queries": ["q1"], "degraded": False}}),
    ]


@pytest.fixture
def vision_enabled_spec(monkeypatch: pytest.MonkeyPatch):
    """L4 默认 spec 的 vision 节翻 true（灰度缺省 False 的联装翻键面）。

    装载面实证：AssetSnapshot.__post_init__ 对 payload 做**浅拷贝**（顶层 dict
    复制、嵌套节仍为同一对象）——setitem 必须打在嵌套节 dict 上（替换顶层键会被
    快照浅拷贝甩开）；monkeypatch 用后还原该键。"""
    from app.config_center.defaults import SPEC_CONFIG

    monkeypatch.setitem(SPEC_CONFIG["vision"], "enabled", True)
    return SPEC_CONFIG["vision"]


@pytest.fixture
def transcribe_mock(monkeypatch: pytest.MonkeyPatch):
    """transcribe_turn_images 计数假体（AI 单元层全 mock）：返回成功 outcome。"""
    from app.services.vision_service import VisionOutcome

    mock = AsyncMock(
        return_value=VisionOutcome(
            note=_FAKE_NOTE, failed=False, reason_code=None,
            ms=12, images=1,
            prompt_tokens=100, completion_tokens=30,
        )
    )
    monkeypatch.setattr(
        "app.services.turn_service.vision_service.transcribe_turn_images", mock
    )
    return mock


async def _wait_completed(client: httpx.AsyncClient, turn_id: uuid.UUID) -> dict[str, Any]:
    from test.integration.conftest import TURN_COMPLETION_TIMEOUT_S, await_until

    url = f"/api/v1/turns/{turn_id}"

    async def _reached() -> bool:
        resp = await client.get(url)
        return resp.status_code == 200 and resp.json()["data"]["status"] in (
            "completed", "degraded", "failed", "canceled",
        )

    await await_until(_reached, timeout_s=TURN_COMPLETION_TIMEOUT_S, description="轮次终态")
    resp = await client.get(url)
    return resp.json()["data"]


async def _post_thread(
    client: httpx.AsyncClient, *, images: list[str] | None = None,
    mode: str = "fast",
) -> tuple[str, str]:
    body: dict[str, Any] = {"query": "这张图里表格的数值是多少？", "mode": mode}
    if images is not None:
        body["images"] = images
    resp = await client.post("/api/v1/threads", json=body)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    return data["thread_id"], data["turn_id"]


async def _cleanup_user_prefix() -> None:
    _remove_prefix(_minio_client(), f"turns/{_USER_ID}/")


async def _turn_row(turn_id: str) -> Any:
    from app.db.session import get_session_factory

    from app.db.models import Turn

    factory = get_session_factory()
    async with factory() as session:
        return (
            await session.scalars(select(Turn).where(Turn.id == uuid.UUID(turn_id)))
        ).first()


# ---- T1 具名用例：建轮绑定落 MinIO + GET 端点字节回源 + 信封逃逸 ----


async def test_create_turn_binds_images_and_get_endpoint_returns_exact_bytes(
    b2_runtime, async_client, migrated_db
) -> None:
    client = _minio_client()
    _skip_if_minio_unavailable(client)
    thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        # 行齐（position 升序 + size/sha 对齐解码后字节）
        from app.db.session import get_session_factory

        from app.db.models import TurnImage

        factory = get_session_factory()
        async with factory() as session:
            rows = list(
                (
                    await _rowset(
                        session,
                        select(TurnImage)
                        .where(TurnImage.turn_id == uuid.UUID(turn_id))
                        .order_by(TurnImage.position.asc()),
                    )
                ).all()
            )
        assert len(rows) == 1
        row = rows[0]
        assert row.content_type == "image/png" and row.ext == "png"
        assert row.size_bytes == len(PNG_BYTES)
        assert row.sha256 == hashlib.sha256(PNG_BYTES).hexdigest()
        assert row.object_key.startswith(_turn_images_prefix(turn_id))

        # MinIO 对象存在且字节逐位一致
        objects = _list_prefix(client, _turn_images_prefix(turn_id))
        assert len(objects) == 1
        response = client.get_object(minio_settings.bucket_snapshot, row.object_key)
        stored = response.read()
        response.close()
        assert stored == PNG_BYTES

        # GET 端点（T1 具名断言面）：原始字节逐位一致 + Content-Type 回源 +
        # 响应体无 code 信封键 + Cache-Control: private
        url = f"/api/v1/turns/{turn_id}/images/{row.id}"
        resp = await async_client.get(url)
        assert resp.status_code == 200
        assert resp.content == PNG_BYTES  # 原始字节逐位一致
        assert resp.headers["content-type"] == "image/png"  # Content-Type 回源
        assert resp.headers.get("cache-control") == "private"
        with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
            json.loads(resp.content)  # 字节体非 JSON 信封（逃逸成功——非 {"code":...}）
        assert b'"code"' not in resp.content  # 无 code 信封键（T1）

        # §2.5 attached_images 投影：四键恰齐 + url 相对路径
        detail = (await async_client.get(f"/api/v1/turns/{turn_id}")).json()["data"]
        attached = detail["attached_images"]
        assert set(attached[0]) == {"image_id", "url", "content_type", "size_bytes"}
        assert attached[0]["image_id"] == str(row.id)
        assert attached[0]["url"] == url
    finally:
        await _cleanup_user_prefix()


async def test_get_image_endpoint_ownership_404001(
    b2_runtime, async_client, migrated_db
) -> None:
    client = _minio_client()
    _skip_if_minio_unavailable(client)
    _thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        from app.db.session import get_session_factory

        from app.db.models import TurnImage

        factory = get_session_factory()
        async with factory() as session:
            row = (
                await _rowset(
                    session,
                    select(TurnImage).where(TurnImage.turn_id == uuid.UUID(turn_id)),
                )
            ).first()
        # 不存在的图片 / 不存在的轮 / 非法 UUID → 统一 404001（不泄漏存在性）
        for url in (
            f"/api/v1/turns/{turn_id}/images/{uuid.uuid4()}",
            f"/api/v1/turns/{uuid.uuid4()}/images/{row.id}",
            f"/api/v1/turns/{turn_id}/images/not-a-uuid",
        ):
            resp = await async_client.get(url)
            assert resp.status_code == 404, url
            assert resp.json()["code"] == "404001", url
    finally:
        await _cleanup_user_prefix()


# ---- 前置步骤接线：F18 disabled / 成功落库注入 / G3 四面 / F4 重入零调用 ----


async def test_vision_disabled_records_diagnostic_and_continues(
    b2_runtime, async_client, migrated_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F18 缺省 False：附图轮跳过转写 → errors[] vision_disabled 一次 + 按无图轮
    继续 + 转写调用 0 次（MinIO/行不受影响；timing.vision 零键）。"""
    never = AsyncMock(side_effect=AssertionError("vision.enabled=false 不得转写"))
    monkeypatch.setattr(
        "app.services.turn_service.vision_service.transcribe_turn_images", never
    )
    _thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        payload = await _wait_completed(async_client, uuid.UUID(turn_id))
        assert never.call_count == 0
        assert payload["status"] == "completed"  # 不置 degraded
        codes = [e["code"] for e in (payload.get("errors") or [])]
        assert "vision_disabled" in codes
        disabled = next(e for e in payload["errors"] if e["code"] == "vision_disabled")
        assert disabled["stage"] == "vision" and disabled["count"] == 1
        assert "attached_images" in payload  # 行已登记（MinIO 落对象不受影响）
        assert "vision" not in payload  # disabled 轮 timing.vision 零键
    finally:
        await _cleanup_user_prefix()


async def test_vision_prestep_transcribes_persists_injects_and_g3_state_keys(
    b2_runtime, async_client, migrated_db, vision_enabled_spec,
    transcribe_mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功正例链：前置步骤转写 → 成品块落库 + state 注入 → stage extra.vision 三键
    + timing.vision 三键；G3-① 无图轮 initial_state 无 vision_note 键；F4/T8 重入
    零重复调用 + 读回直注入。"""
    from app.agent.external_content import external_content

    graph = _RecordingGraph(steps=_scripted_steps())
    # 直接替换调度器持有的图实例（conftest autouse 已在 b2_runtime 构造期捕获
    # ModeRoutingFakeGraph——模块属性替换不影响已构造调度器）
    scheduler = turn_service.get_thread_scheduler()
    monkeypatch.setattr(scheduler, "_graph", graph)

    async def _fake_load(object_key: str, *, client_factory: Any = None) -> bytes:
        return PNG_BYTES  # 装载假体（bind 真对象面由 T1 用例承担）

    monkeypatch.setattr(
        "app.services.turn_service.vision_service.turn_image_service.load_object_bytes",
        _fake_load,
    )
    client = _minio_client()
    _skip_if_minio_unavailable(client)
    _thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        payload = await _wait_completed(async_client, uuid.UUID(turn_id))
        assert transcribe_mock.call_count == 1  # 单次转写
        assert payload["status"] == "completed"
        # timing.vision 三键（api.md §2.5 v1.49 逐字）
        vision = payload["vision"]
        assert set(vision) == {"image_count", "note_chars", "ms"}
        assert vision["image_count"] == 1
        # 成品块落库：turns.vision_note == 包裹后成品块（F8）
        turn_orm = await _turn_row(turn_id)
        expected_block = external_content(
            _FAKE_NOTE, source="vision_note", kind="image_transcript"
        )
        assert turn_orm.vision_note == expected_block
        # stage(rewrite,done).extra.vision 三键（观测载体）
        rewrite_extra = next(
            s.get("extra", {}) for s in payload["stages"]
            if s["stage_key"] == "rewrite" and s["status"] == "done"
        )
        assert rewrite_extra["vision"] == vision

        # G3-①：无图轮 initial_state 快照（批次 2a ADR-M3 后键恒在——每轮通道
        # 重置面注入 vision_note=""，前轮附图转写块不泄漏进无图轮；行为等价：
        # 消费面 `or ""` 对缺键/空串同值，G3 语义=无图轮零转写块内容）
        graph.payloads.clear()
        _t2_thread, plain_turn = await _post_thread(async_client)
        await _wait_completed(async_client, uuid.UUID(plain_turn))
        plain_state = graph.payloads[0]
        assert plain_state["vision_note"] == ""  # 无图轮零转写块（空串=机制迁移后形态）
        assert plain_state["images"] == []

        # F4/T8：vision_note 已落库 + resume=None 重入 → 视觉调用 0 次 + 读回注入
        transcribe_mock.reset_mock()
        turn_again = await _turn_row(turn_id)
        await scheduler._execute_turn(turn_again)
        assert transcribe_mock.call_count == 0  # F4：零重复调用
        rerun_state = graph.payloads[-1]
        assert rerun_state["vision_note"] == expected_block  # 读回直注入零二次处理
    finally:
        await _cleanup_user_prefix()


# ---- F14：regenerate 路径零重复转写（fast 微图）----


async def test_regenerate_fast_path_never_retranscribes(
    b2_runtime, migrated_db, transcribe_mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F14（fast 微图）：vision 调用次数==0 且微图 state 收到读回成品块。
    （deep 微图同构面：ctx.vision_note 读回注入与 fast 同一 _build_regenerate_context
    通道，unit 已锁注入面；deep stub 复用存量假体零 vision 路径。）"""
    from app.db.session import get_session_factory

    from app.db.models import Source, Thread, Turn

    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    note_block = (
        '<external_content source="vision_note" type="image_transcript">\n旧转写\n'
        "</external_content>"
    )
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Thread(
                id=thread_id,
                user_id=uuid.UUID(_USER_ID),
                title="vision regenerate 线程",
                mode_summary="fast",
                turn_count=1,
            )
        )
        session.add(
            Turn(
                id=turn_id,
                thread_id=thread_id,
                user_id=uuid.UUID(_USER_ID),
                mode="fast",
                status="degraded",
                query="带图的降级轮",
                chat_model_key="qwen",
                model_name="chat-standard",
                answer_md="旧答案",
                timing={"stages": []},
                usage={},
                duration_ms=1000,
                error={"code": "500101", "message": "旧失败", "stage_key": None},
                query_lang="zh",
                vision_note=note_block,
            )
        )
        await session.flush()
        session.add(
            Source(
                id=uuid.uuid4(),
                turn_id=turn_id,
                user_id=uuid.UUID(_USER_ID),
                ref_no=1,
                source_type="web",
                title="旧来源",
                url="https://example.com/old",
                snippet="旧片段",
                score=0.5,
            )
        )
        await session.commit()

    scheduler = turn_service.get_thread_scheduler()
    micro_graph = _RecordingGraph(steps=_scripted_steps())
    # 微图在构造期捕获（同 _graph 面）：直接替换调度器持有的微图实例
    monkeypatch.setattr(scheduler, "_regenerate_graph", micro_graph)
    monkeypatch.setattr(scheduler, "_graph", _RecordingGraph())

    result = await scheduler.regenerate_turn(str(turn_id), user_id=_USER_ID)
    assert result["status"] == "running"
    # regenerate 执行体（REST 路由经 BackgroundTask 触发；直调面在此显式执行）
    await scheduler.execute_regenerate(str(turn_id))
    from test.integration.conftest import await_until

    async def _done() -> bool:
        async with factory() as session:
            row = (
                await _rowset(session, select(Turn.status).where(Turn.id == turn_id))
            ).first()
        return row in ("completed", "degraded", "failed", "canceled")

    await await_until(_done, timeout_s=60, description="regenerate 终态")
    assert transcribe_mock.call_count == 0  # F14：regenerate 零重复转写
    micro_state = micro_graph.payloads[0]
    assert micro_state["vision_note"] == note_block  # 读回成品块直注入


async def test_regenerate_deep_path_never_retranscribes(
    b2_runtime, migrated_db, transcribe_mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F14（deep 微图）：deep_regenerate 路径 vision 调用次数==0 且微图 state
    收到读回成品块（规格 §4.5 明文「fast 微图与 deep 两条 regenerate 路径各一
    断言」——fast 面见上一条，此前 deep 面仅 docstring 自述无断言）。"""
    from app.db.session import get_session_factory

    from app.db.models import Source, Thread, Turn

    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    note_block = (
        '<external_content source="vision_note" type="image_transcript">\n旧转写\n'
        "</external_content>"
    )
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Thread(
                id=thread_id,
                user_id=uuid.UUID(_USER_ID),
                title="deep vision regenerate 线程",
                mode_summary="deep",
                turn_count=1,
            )
        )
        session.add(
            Turn(
                id=turn_id,
                thread_id=thread_id,
                user_id=uuid.UUID(_USER_ID),
                mode="deep",
                status="degraded",
                query="带图的 deep 降级轮",
                chat_model_key="qwen",
                model_name="chat-standard",
                answer_md="旧 deep 答案",
                timing={"stages": []},
                usage={},
                duration_ms=1000,
                error={"code": "500101", "message": "旧失败", "stage_key": None},
                query_lang="zh",
                vision_note=note_block,
            )
        )
        await session.flush()
        session.add(
            Source(
                id=uuid.uuid4(),
                turn_id=turn_id,
                user_id=uuid.UUID(_USER_ID),
                ref_no=1,
                source_type="web",
                title="旧来源",
                url="https://example.com/old-deep",
                snippet="旧片段",
                score=0.5,
            )
        )
        await session.commit()

    scheduler = turn_service.get_thread_scheduler()
    micro_graph = _RecordingGraph(
        steps=[((), "updates", {"writer": {"answer_md": "deep 重生成答案"}})]
    )
    monkeypatch.setattr(scheduler, "_deep_regenerate_graph", micro_graph)

    result = await scheduler.regenerate_turn(str(turn_id), user_id=_USER_ID)
    assert result["status"] == "running"
    await scheduler.execute_regenerate(str(turn_id))
    from test.integration.conftest import await_until

    async def _done() -> bool:
        async with factory() as session:
            row = (
                await _rowset(session, select(Turn.status).where(Turn.id == turn_id))
            ).first()
        return row in ("completed", "degraded", "failed", "canceled")

    await await_until(_done, timeout_s=60, description="deep regenerate 终态")
    assert transcribe_mock.call_count == 0  # F14：deep regenerate 零重复转写
    micro_state = micro_graph.payloads[0]
    assert micro_state["mode"] == "deep"
    assert micro_state["vision_note"] == note_block  # 读回成品块直注入（writer 消费面）
    turn_orm = await _turn_row(str(turn_id))
    assert turn_orm.status == "completed"
    assert turn_orm.answer_md == "deep 重生成答案"


# ---- T9：HITL awaiting 带图恢复一条（与纯 resume 用例区分）----


class _GatedThenCompleteGraph:
    """两阶段门图假体：首跑发门判定帧（kb_gate_action=await）→ awaiting 挂起；
    二跑（阶段 2 恢复）走脚本完成序列。payload 全量记录（注入断言面）。"""

    def __init__(self, gate_payload: dict[str, Any]) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._gate_payload = gate_payload

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        self.payloads.append(dict(payload))
        if len(self.payloads) == 1:
            steps: list[tuple[str, Any]] = [
                (("fast:stub",), "custom", {"type": "stage", "stage_key": "rewrite", "status": "done",
                                            "extra": {"strategy": "web"}}),
                ((), "updates", {"write": {
                    "kb_gate_action": "await",
                    "kb_gate_verdict": "has_hit",
                    "kb_gate_subqueries": [],
                    "kb_gate_previews": [],
                    "kb_gate_payload": self._gate_payload,
                    "rewritten_queries": ["门轮改写"],
                }}),
            ]
        else:
            steps = _scripted_steps(answer="门轮阶段 2 答案")

        async def gen():
            for namespace, stream, chunk in steps:
                if stream == "updates":
                    namespace = ()
                yield (namespace, stream, chunk)

        return gen()


async def test_t9_hitl_awaiting_with_images_resume_no_retranscribe(
    b2_runtime, async_client, migrated_db, vision_enabled_spec,
    transcribe_mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T9：阶段 1 已转写 → awaiting 挂起（零 done）→ 裁决后 resume **不重转写**
    （call_count 恒 1——F4 守卫判据 turns.vision_note 已落库）且下游（阶段 2 图）
    收到读回 note；timing.vision 经 awaiting 快照+merge 贯穿终态（F3）。"""
    from app.db.models.approval import GATE_PAYLOAD_SCHEMA_VERSION
    from app.db.models import Turn

    gate_payload = {"schema_version": GATE_PAYLOAD_SCHEMA_VERSION, "kb_candidates": []}
    graph = _GatedThenCompleteGraph(gate_payload)
    scheduler = turn_service.get_thread_scheduler()
    monkeypatch.setattr(scheduler, "_graph", graph)

    async def _fake_load(object_key: str, *, client_factory: Any = None) -> bytes:
        return PNG_BYTES

    monkeypatch.setattr(
        "app.services.turn_service.vision_service.turn_image_service.load_object_bytes",
        _fake_load,
    )
    client = _minio_client()
    _skip_if_minio_unavailable(client)
    _thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        # 阶段 1（BackgroundTask 由 ASGI transport 驱动）→ awaiting
        from test.integration.conftest import await_until

        async def _awaiting() -> bool:
            resp = await async_client.get(f"/api/v1/turns/{turn_id}")
            data = resp.json().get("data") or {}
            return data.get("status") == "awaiting_approval"

        await await_until(_awaiting, timeout_s=30, description="阶段 1 awaiting 挂起")
        assert transcribe_mock.call_count == 1  # 阶段 1 已转写一次
        from app.agent.external_content import external_content

        expected_block = external_content(
            _FAKE_NOTE, source="vision_note", kind="image_transcript"
        )
        phase1_state = graph.payloads[0]
        assert phase1_state["vision_note"] == expected_block  # 阶段 1 注入成品块

        # 裁决 → 阶段 2 恢复
        decision = await scheduler.decide_approval(
            turn_id, user_id=_USER_ID, choice="both", note=None
        )
        assert decision["idempotent"] is False
        resume = await scheduler.resume_turn(turn_id)
        assert resume is not None and resume["status"] == "running"
        payload = await _wait_completed(async_client, uuid.UUID(turn_id))
        # F4：resume 不重转写（判据=turns.vision_note 已落库，弃用 resume is None）
        assert transcribe_mock.call_count == 1
        assert payload["status"] == "completed"
        assert payload["answer_md"] == "门轮阶段 2 答案"  # 下游吃到文字继续成文
        # 阶段 2 图收到读回 note（零二次处理直注入）
        assert graph.payloads[1]["vision_note"] == expected_block
        # timing.vision 贯穿终态（awaiting 快照落键 + 终态 merge 保留——F3）
        vision = payload["vision"]
        assert set(vision) == {"image_count", "note_chars", "ms"}
        turn_orm = await _turn_row(turn_id)
        assert turn_orm.vision_note == expected_block
    finally:
        await _cleanup_user_prefix()


async def test_gated_disabled_vision_resume_keeps_zero_vision_keys(
    b2_runtime, async_client, migrated_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-A 回归（api.md:301「转写失败轮零键」+ 规格 §4.5）：disabled 附图轮 →
    HITL awaiting 挂起 → resume 阶段 2 → 终态 turns.timing 无 vision 键、§2.5
    投影零键。修复前：resume 行计数兜底按 turn_images 行伪造
    `{image_count:N, note_chars:0, ms:0}` 幻影载体并落库（原本只在 :338 非 gated
    路径断言过零键，gated 恢复路径无覆盖）。"""
    from app.db.models.approval import GATE_PAYLOAD_SCHEMA_VERSION

    never = AsyncMock(side_effect=AssertionError("vision.enabled=false 不得转写"))
    monkeypatch.setattr(
        "app.services.turn_service.vision_service.transcribe_turn_images", never
    )
    gate_payload = {"schema_version": GATE_PAYLOAD_SCHEMA_VERSION, "kb_candidates": []}
    graph = _GatedThenCompleteGraph(gate_payload)
    scheduler = turn_service.get_thread_scheduler()
    monkeypatch.setattr(scheduler, "_graph", graph)
    client = _minio_client()
    _skip_if_minio_unavailable(client)
    _thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    try:
        from test.integration.conftest import await_until

        async def _awaiting() -> bool:
            resp = await async_client.get(f"/api/v1/turns/{turn_id}")
            data = resp.json().get("data") or {}
            return data.get("status") == "awaiting_approval"

        await await_until(_awaiting, timeout_s=30, description="阶段 1 awaiting 挂起")
        assert never.call_count == 0
        # 阶段 1 快照（_finish_awaiting）本就零键（ctx.vision_timing=None）
        assert "vision" not in ((await _turn_row(turn_id)).timing or {})

        decision = await scheduler.decide_approval(
            turn_id, user_id=_USER_ID, choice="both", note=None
        )
        assert decision["idempotent"] is False
        resume = await scheduler.resume_turn(turn_id)
        assert resume is not None and resume["status"] == "running"
        payload = await _wait_completed(async_client, uuid.UUID(turn_id))
        assert payload["status"] == "completed"
        # §2.5 投影零键（修复前幻影 {image_count:1, note_chars:0, ms:0}）
        assert "vision" not in payload
        turn_orm = await _turn_row(turn_id)
        assert "vision" not in (turn_orm.timing or {})  # turns.timing 无 vision 键
    finally:
        await _cleanup_user_prefix()


# ---- T10：同线程两带图轮 object_key 前缀互异 ----


async def test_consecutive_image_turns_have_distinct_prefixes(
    b2_runtime, async_client, migrated_db
) -> None:
    client_obj = _minio_client()
    _skip_if_minio_unavailable(client_obj)
    from app.db.session import get_session_factory

    from app.db.models import TurnImage

    factory = get_session_factory()
    turn_ids: list[str] = []
    thread_id = ""
    try:
        thread_id, first = await _post_thread(async_client, images=[PNG_DATA_URL])
        turn_ids.append(first)
        body = {"query": "第二张图追问", "mode": "fast", "images": [PNG_DATA_URL]}
        resp = await async_client.post(f"/api/v1/threads/{thread_id}/turns", json=body)
        assert resp.status_code == 200, resp.text
        turn_ids.append(resp.json()["data"]["turn_id"])
        for tid in turn_ids:
            await _wait_completed(async_client, uuid.UUID(tid))
        async with factory() as session:
            rows = list(
                (
                    await _rowset(
                        session,
                        select(TurnImage)
                        .where(TurnImage.turn_id.in_([uuid.UUID(t) for t in turn_ids]))
                        .order_by(TurnImage.turn_id.asc(), TurnImage.position.asc()),
                    )
                ).all()
            )
        assert len(rows) == 2  # 每轮 1 行（≤3 行帽内）
        prefixes = {row.object_key.rsplit("/", 1)[0] for row in rows}
        assert len(prefixes) == 2  # 前缀互异（turn 段不同）
    finally:
        await _cleanup_user_prefix()


# ---- 删线程级联清对象（用户裁决④）----


async def test_delete_thread_purges_turn_image_objects(
    b2_runtime, async_client, migrated_db
) -> None:
    client_obj = _minio_client()
    _skip_if_minio_unavailable(client_obj)
    thread_id, turn_id = await _post_thread(async_client, images=[PNG_DATA_URL])
    prefix = _turn_images_prefix(turn_id)
    try:
        assert len(_list_prefix(client_obj, prefix)) == 1
        resp = await async_client.delete(f"/api/v1/threads/{thread_id}")
        assert resp.status_code == 200
        assert _list_prefix(client_obj, prefix) == []  # 级联清理
    finally:
        await _cleanup_user_prefix()


# ---- G3-③：无图轮 TurnDetail 无 attached_images 键（键省略逐字节）----


async def test_no_image_turn_detail_omits_attached_images(
    b2_runtime, async_client, migrated_db
) -> None:
    _thread_id, turn_id = await _post_thread(async_client)
    payload = await _wait_completed(async_client, uuid.UUID(turn_id))
    assert "attached_images" not in payload  # 键整体省略（不置 null 不置空数组）
    assert "vision" not in payload  # timing.vision 零键投影面同省略


# ---- G3-④：vision 模型构造 kwargs 同形（litellm 形态与 llm.py:127-133 一致）----


def test_vision_model_kwargs_shape_matches_llm_factory(migrated_db) -> None:
    from app.services import vision_service

    model = vision_service.build_vision_model("chat-multimodal-glm", thinking="on")
    assert getattr(model, "stream_usage", None) is False  # 非流式单发
    assert getattr(model, "max_tokens", None) == 2048
    base_url = str(
        getattr(model, "openai_api_base", "")
        or getattr(model, "openai_api_base_url", "")
    )
    assert base_url == str(litellm_settings.base_url)  # 同网关
