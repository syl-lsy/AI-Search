"""integration 层：travel 批次 5 双挂起-恢复验收链（真编译主图+turn_service+真库 requires_db）。

钉定口径：docs/research/travel-b5-interface-sheet-20270101.md §五（双挂起-恢复链分段）
+ §5.4 超时收尾两用例（``now`` 注入固定时钟）。形态沿两先例拼合：

- ``test_hitl_two_phase.py``（真库 + ThreadScheduler 直构 + ``_execute_turn`` 相位驱动
  + ``decide_approval``/``resume_turn`` 服务面——门边界经 turn_service 恢复载荷
  （intake_resume / trip_rebuild）注入，TurnRunner 生产形态逐字节）；
- ``test_travel_conflict_loop_graph.py``（真编译 travel 子图 + scripted 假体先例——
  冲突引擎确定性真跑、r7 不可修 fixture 同源）。

链路（每段覆盖形态见各行内注）：
缺项 → intake 问询挂起（open_intake 同事务两写+intake_requested 落库）
→ submit_intake 表单补全（条件 UPDATE+brief 合并+intake_resolved）
→ resume 复检过门（真图 intake_resume 臂）→ 统筹规划（真 orchestrate+域卡真落盘）
→ r7 硬冲突 3 轮回路（真确定性引擎）→ trip_approval 挂起（open_approval+gate_payload
v2）→ approve 裁决 → resume 重建链出票（map→list+_assemble_plan 确定性重装配→
真图 START 条件入口直达 writer→trip JSON 落盘 artifacts_dir）。

LLM 缝假体面（integration 纪律：真依赖面=可注入缝，物理外呼归 e2e——本文件零物理
外呼、零真实 LLM 调用段，故无凭证 skip 段；真 LLM 真链路判据归钉定书 §5.3 e2e
凭证 skip 面）：
- intake L1 结构化解析 → 假结构化 chain（test_travel_intake_node 先例形态）；
- safety_check grey 区 LLM / summarize 压缩 LLM → 抛错假体（fail-open 直通语义，
  真实行为归 requires_llm 冒烟）；
- orchestrate 统筹/四专家 LLM → scripted 模型+假编译子代理（dual-gate graph 先例）；
- writer 流式 LLM/artifact 登记 → 假流式模型+假 register（loop-graph 先例）；
  artifacts_dir 一律 patch tmp_path（K2 纪律——防污染真实产物目录）。
真跑面（零假体）：intake L0/rules/复检、persist_domain_card 真库落盘、conflict 引擎
11 规则、门事务面（open_intake/open_approval/submit/decide/collect/resume）、
真主图壳路由（safety→summarize→route_by_mode→travel 子图）。

**历史注记**：``persist_domain_card`` 缺省装配工厂形态错配曾在本文件验收探针实证
（``_default_session_factory`` 多调用一层 → 调用点二次调用恒 TypeError）；已修复，
回归锁定于 ``test_travel_domain_persist.py::test_default_assembly_path_regression``。
本文件经 ``persist_domain_card`` 签名注入缝补供 session_factory 真跑写侧。

偏好供料：``ask_continue`` 注入缝 provider（钉定书 §四.4——True=开启 / 缺省 None=
关闭）；超时扫描用例按 §5.4 以 ``collect_expired_approvals(now=…)`` 注入时钟。
"""

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg2
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app.agent.graphs.main import graph as _REAL_MAIN_GRAPH  # 真主图壳（绕过 stub 假图 patch——构造注入优先）
from app.agent.nodes import travel_experts as experts_module
from app.agent.nodes import travel_intake as intake_module
from app.agent.nodes import travel_orchestrate as orch
from app.agent.nodes import travel_writer as writer_module
from app.agent.nodes.travel_intake import IntakeFieldValue, IntakeParseOutput
from app.agent.tools.travel.persist import persist_domain_card as _real_persist_domain_card
from app.agent.nodes.travel_conflict import CONFLICT_LOOP_MAX
from app.config_center.defaults import BUILTIN_DEFAULTS
from app.core.config import common_settings
from app.db.models import Turn
from app.db.session import get_session_factory
from app.exception.conflict import ApprovalConflictException
from app.services.event_bus import EventBus
from app.services.turn_service import ThreadScheduler, _RunContext
from app.schemas.trip import (
    AttractionCard,
    AttractionExpertOutput,
    BookingInfo,
    DiningCard,
    DiningExpertOutput,
    GeoPoint,
    HotelCard,
    HotelExpertOutput,
    OperatingStatus,
    PriceInfo,
    Provenance,
    TransportCard,
    TransportExpertOutput,
)

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id
_SPEC_DATA_ID = "ai_search.agent.spec.json"
_MAPPING_DATA_ID = "ai_search.model.mapping.json"
_MCP_DATA_ID = "ai_search.agent.mcp.json"

_QUERY_MISSING = "去杭州玩，帮我规划一下行程"  # L0 仅命中目的地——tier1 其余五键缺
_TIER1_KEYS = ["origin", "destination", "travel_dates", "duration_days", "party_size", "budget"]


# ---- 假体（LLM 缝——见模块 docstring 分工）----


class _FakeLightChain:
    """假 intake L1 结构化 chain：with_structured_output 返回自身、ainvoke 返回
    include_raw 信封（unit test_travel_intake_node 先例形态）。"""

    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def with_structured_output(self, *_a: Any, **_k: Any) -> "_FakeLightChain":
        return self

    async def ainvoke(self, prompt: str, config: Any = None, **_: Any) -> Any:
        return self._result


class _BoomChain:
    """抛错假 chain：safety grey/summarize 缝 fail-open 直通（零真实 LLM 依赖）。"""

    def with_structured_output(self, *_a: Any, **_k: Any) -> "_BoomChain":
        return self

    async def ainvoke(self, *_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no llm in integration")


class _BoomModel:
    def bind_tools(self, *_a: Any, **_k: Any) -> "_BoomModel":
        return self

    async def ainvoke(self, *_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no llm in integration")


class _ScriptedOrchestratorModel(BaseChatModel):
    """脚本化统筹模型（dual-gate graph 先例同款——首轮 task 工具调用、收齐
    ToolMessage 后收尾；roles 参数化供只派缺失域断言）。"""

    bound_tools: list[Any] = []
    roles: list[Any] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_ScriptedOrchestratorModel":
        self.bound_tools = list(tools)
        return self

    @property
    def _llm_type(self) -> str:
        return "scripted-travel-orchestrator"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Any:
        from langchain_core.outputs import ChatGeneration, ChatResult

        recent = messages[-4:] if messages else []
        if any(isinstance(m, ToolMessage) for m in recent):
            message = AIMessage(content="域回收完毕，按已有卡收尾。")
        else:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {
                            "description": f"调研 {role} 域",
                            "subagent_type": f"travel-{role}",
                        },
                        "id": f"call_{role}",
                        "type": "tool_call",
                    }
                    for role in self.roles
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


class _FakeCompiled:
    """假编译子代理：按域脚本化回卡（structured_response 供 gate 校验+落盘）。"""

    def __init__(self, spec: Any, scripted: dict[str, Any]) -> None:
        self.spec = dict(spec)
        self._scripted = scripted

    async def ainvoke(self, state: Any, config: Any = None, **kwargs: Any) -> dict[str, Any]:  # noqa: ARG002
        role = str(self.spec.get("name") or "").removeprefix("travel-")
        return {
            "messages": [AIMessage(f"{role} 卡完成")],
            "structured_response": self._scripted.get(role),
        }


class _FakeWriterModel:
    """假流式 writer：astream 产 markdown 答案，记录 prompt 供重建链/标注断言。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def astream(self, prompt_text: str, config: Any = None, **kwargs: Any):
        self.prompts.append(prompt_text)
        for chunk in (
            "# 杭州 行程规划\n\n",
            "## 交通\n\n| 车次 | 出发 | 到达 |\n| --- | --- | --- |\n"
            "| G7301 | 上海虹桥 | 杭州东 |\n",
        ):
            yield AIMessage(content=chunk)


class _FakeRegister:
    """假 trip 登记行（loop-graph 先例——文件落盘由 writer 真跑、登记面假体）。"""

    async def __call__(self, session_factory: Any, **kwargs: Any) -> list[dict[str, Any]]:
        artifact = kwargs["artifacts"][0]
        return [
            {
                "artifact_id": "22222222-2222-4222-8222-222222222222",
                "artifact_type": "trip",
                "filename": artifact.filename,
                "size_bytes": artifact.size_bytes,
                "content_type": artifact.content_type,
            }
        ]


# ---- 域卡捆绑（真件面回卡——real_chain_round 同源 + r7 变体）----


def _bundles_clean() -> dict[str, Any]:
    """零冲突四域卡（real_chain_round 全链同源：往返双腿+酒店+三景点+verified 餐饮）。"""
    return {
        "transport": TransportExpertOutput(
            transport=[
                TransportCard(
                    leg="outbound",
                    date="2027-05-01",
                    from_station="上海虹桥",
                    to_station="杭州东",
                    depart_time="08:00",
                    arrive_time="09:15",
                    carrier="中国铁路上海局",
                    trip_no="G7301",
                    price=PriceInfo(range="70-90", currency="CNY", source="12306", date="2026-12-31"),
                    recommended_arrival="09:15",
                ),
                TransportCard(
                    leg="return",
                    date="2027-05-03",
                    from_station="杭州东",
                    to_station="上海虹桥",
                    depart_time="17:30",
                    arrive_time="18:40",
                    carrier="中国铁路上海局",
                    trip_no="G7308",
                    price=PriceInfo(range="70-90", currency="CNY", source="12306", date="2026-12-31"),
                    hard_cutoff="17:00",
                ),
            ]
        ),
        "hotel": HotelExpertOutput(
            hotels=[
                HotelCard(
                    name="西湖假日",
                    check_in="2027-05-01",
                    check_out="2027-05-03",
                    address="杭州市西湖区南山路 1 号",
                    price=PriceInfo(range="400-500", currency="CNY", source="fliggy", date="2026-12-31"),
                    coord=GeoPoint(lng=120.15, lat=30.24),
                )
            ]
        ),
        "attraction": AttractionExpertOutput(
            attractions=[
                AttractionCard(
                    name="西湖",
                    city="杭州",
                    visit_date="2027-05-01",
                    booking=BookingInfo(status="可当日购票"),
                    coord=GeoPoint(lng=120.13, lat=30.25),
                ),
                AttractionCard(
                    name="灵隐寺",
                    city="杭州",
                    visit_date="2027-05-02",
                    booking=BookingInfo(status="可当日购票"),
                    coord=GeoPoint(lng=120.10, lat=30.24),
                ),
                AttractionCard(
                    name="西溪湿地",
                    city="杭州",
                    visit_date="2027-05-03",
                    booking=BookingInfo(status="可当日购票"),
                    coord=GeoPoint(lng=120.07, lat=30.27),
                ),
            ]
        ),
        "dining": DiningExpertOutput(
            dining=[
                DiningCard(
                    name="楼外楼",
                    city="杭州",
                    address="杭州市西湖区孤山路 30 号",
                    operating_status=OperatingStatus(
                        verified=True,
                        provenance=Provenance(source="amap", date="2026-12-31"),
                    ),
                )
            ]
        ),
    }


def _bundles_r7() -> dict[str, Any]:
    """r7 不可修变体：灵隐寺 booking.must_book_by 早于出行日且 plan 无 backups
    （卡面无替补源——_apply_backup_swap 恒 0 → 3 轮回路出帽值 → trip_approval 挂门；
    loop-graph 先例 ``_unresolvable_r7_plan`` 的真件卡面形态）。"""
    bundles = _bundles_clean()
    attraction = bundles["attraction"].attractions[1]
    attraction.booking = BookingInfo(status="需提前预约", must_book_by="2026-04-01")
    return bundles


# ---- 夹具与调度器工厂 ----


@pytest.fixture
def fake_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> dict[str, Any]:
    """LLM 缝假体环境：intake L1 / safety grey / summarize / writer 流式+登记+落盘目录
    （artifacts_dir→tmp_path，K2）；orchestrate 模型在此装配，子代理按用例注入。

    域卡落盘走真件 ``persist_domain_card``（真库行锁+单键合并）——session_factory 经
    **签名注入缝**补供（缺省装配缺陷见模块尾「已知缺陷上报」注；测试只补缝不改
    产品代码，真跑语义不变）。"""
    writer_model = _FakeWriterModel()
    monkeypatch.setattr(writer_module, "build_chat_model", lambda alias, **kw: writer_model)
    monkeypatch.setattr(writer_module, "register_code_artifacts", _FakeRegister())
    monkeypatch.setattr(writer_module.sandbox_settings, "artifacts_dir", str(tmp_path))
    monkeypatch.setattr(
        orch,
        "build_chat_model",
        lambda alias, **kw: _ScriptedOrchestratorModel(
            roles=["transport", "hotel", "attraction", "dining"]
        ),
    )
    monkeypatch.setattr(
        intake_module,
        "build_light_model",
        lambda *_a, **_k: _FakeLightChain(
            {
                "raw": None,
                "parsed": IntakeParseOutput(
                    intent="new_trip",
                    fields={
                        # tier2 富信息（L1 接收面全字段）——tier1 仍缺 → 挂起面
                        "hotel_pref": IntakeFieldValue(value="西湖景观房", confidence=0.9),
                    },
                    missing_fields=[],
                    assumptions=[],
                ),
            }
        ),
    )
    monkeypatch.setattr(
        "app.agent.nodes.safety_check.build_light_model", lambda *_a, **_k: _BoomChain()
    )
    monkeypatch.setattr(
        "app.agent.nodes.summarize.build_chat_model", lambda *_a, **_k: _BoomModel()
    )
    # 域卡落盘真件（persist.py:74 session_factory 签名注入缝——默认装配路径缺陷
    # 的测试侧补偿，真跑语义不变：行锁取行+单键合并+整体赋值+单事务 commit 全真跑。
    # 注入值=async_sessionmaker 本体（factory()→AsyncSession，与 async with 形态契约同构）
    monkeypatch.setattr(
        experts_module,
        "persist_domain_card",
        lambda turn_id, domain, card: _real_persist_domain_card(
            turn_id, domain, card, session_factory=get_session_factory()
        ),
    )
    return {"writer_model": writer_model, "tmp_path": tmp_path}


def _travel_spec() -> dict[str, Any]:
    spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
    spec["travel"]["enabled"] = True  # 灰度总闸开（travel.enabled 消费面=writer 真件门）
    return spec


def _make_scheduler(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ask_continue_provider: Any = None,
    checkpointer_provider: Any = None,
) -> ThreadScheduler:
    """真主图壳调度器（test_hitl_two_phase._make_scheduler 先例——快照三面 monkeypatch，
    graph=真主图壳构造注入优先于 stub autouse 假图 patch）。

    checkpointer_provider 缺省 None（无跨轮持久面——存量用例口径）；回归用例注入
    MemorySaver 复现生产 checkpointer 通道（跨 `_execute_turn` 调用状态持久）。"""
    scheduler = ThreadScheduler(
        bus=EventBus(),
        session_factory=get_session_factory(),
        graph=_REAL_MAIN_GRAPH,
        ask_continue_provider=ask_continue_provider,
        checkpointer_provider=checkpointer_provider,
    )
    monkeypatch.setattr(scheduler, "_capture_spec_payload", lambda: _travel_spec())
    monkeypatch.setattr(
        scheduler, "_capture_mapping_payload", lambda: BUILTIN_DEFAULTS[_MAPPING_DATA_ID]
    )
    monkeypatch.setattr(
        scheduler, "_capture_mcp_payload", lambda: BUILTIN_DEFAULTS[_MCP_DATA_ID]
    )
    return scheduler


async def _run_phase1(scheduler: ThreadScheduler, turn_id: uuid.UUID) -> None:
    """阶段 1（缺项挂起）驱动——test_hitl_two_phase._run_phase1 先例形态。"""
    async with get_session_factory()() as session:
        row = await session.get(Turn, turn_id)
        assert row is not None
        await scheduler._execute_turn(row)


async def _drive_to_trip_gate(
    migrated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    fake_env: dict[str, Any],
    *,
    turn_id: uuid.UUID,
    thread_id: uuid.UUID,
    checkpointer_provider: Any = None,
) -> ThreadScheduler:
    """缺项→intake 挂起→补全→复检过门→统筹→r7 三轮回路→trip_approval 挂起
    （主链 S1+S2 段——主链/超时 cancel 两用例共用前置；查询=L0 仅命中目的地——
    tier1 其余五键缺 → intake 门挂起面）。"""
    _seed_turn(migrated_db, turn_id=turn_id, thread_id=thread_id, query=_QUERY_MISSING)
    scheduler = _make_scheduler(
        monkeypatch, checkpointer_provider=checkpointer_provider
    )
    monkeypatch.setattr(
        orch, "create_sub_agent", lambda spec: _FakeCompiled(spec, _bundles_r7())
    )
    await _run_phase1(scheduler, turn_id)

    async def _answers() -> dict[str, Any]:
        return {
            "origin": "上海",
            "destination": "杭州",
            "travel_dates": "2027-05-01~2027-05-03",
            "duration_days": "3",
            "party_size": "2",
            "budget": "5000元",
        }

    result = await scheduler.submit_intake(
        str(turn_id), user_id=_USER_ID, answers=await _answers(), assist_fields=[]
    )
    assert result["status"] == "running" and result["idempotent"] is False
    resumed = await scheduler.resume_intake(str(turn_id))
    assert resumed is not None and resumed["status"] == "running"
    return scheduler


# ---- 播种与行读面（test_travel_dual_gate 先例形态——参数绑定零 SQL 拼接）----


def _seed_turn(
    info: Any,
    *,
    turn_id: uuid.UUID,
    thread_id: uuid.UUID,
    query: str,
    mode: str = "travel",
    status: str = "running",
) -> None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO threads (id, user_id, title, mode_summary, turn_count) "
                "VALUES (%s, %s, %s, %s, 1)",
                (str(thread_id), _USER_ID, "travel 验收链测试线程", mode),
            )
            cursor.execute(
                "INSERT INTO turns (id, thread_id, user_id, mode, status, query, "
                "rewritten_queries, chat_model_key, model_name, timing, usage, "
                "query_lang, started_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, "
                "%s::jsonb, %s, %s)",
                (
                    str(turn_id),
                    str(thread_id),
                    _USER_ID,
                    mode,
                    status,
                    query,
                    "[]",
                    "qwen",
                    "chat-standard",
                    "{}",
                    "{}",
                    "zh",
                    datetime.now(UTC),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _connect(info: Any):
    return psycopg2.connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


def _turn_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, cancel_reason, answer_md, error FROM turns "
                "WHERE id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            keys = ("status", "cancel_reason", "answer_md", "error")
            return dict(zip(keys, row))
    finally:
        conn.close()


def _intake_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, brief, missing_fields, resolved_at IS NOT NULL, "
                "expires_at FROM turn_intakes WHERE turn_id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            keys = ("status", "brief", "missing_fields", "resolved", "expires_at")
            return dict(zip(keys, row))
    finally:
        conn.close()


def _approval_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, verdict, choice, decided_by, gate_payload, "
                "requested_at, expires_at FROM turn_approvals WHERE turn_id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            keys = (
                "status",
                "verdict",
                "choice",
                "decided_by",
                "gate_payload",
                "requested_at",
                "expires_at",
            )
            return dict(zip(keys, row))
    finally:
        conn.close()


def _cards_map(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT travel_domain_cards FROM turns WHERE id = %s", (str(turn_id),)
            )
            row = cursor.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


def _events(info: Any, turn_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT event_type, payload FROM turn_events WHERE turn_id = %s "
                "ORDER BY seq ASC",
                (str(turn_id),),
            )
            return [(row[0], row[1]) for row in cursor.fetchall()]
    finally:
        conn.close()


def _frames(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, str, Any]]:
    frames: list[tuple[str, str, Any]] = []
    for etype, payload in events:
        if etype == "stage" and isinstance(payload, dict):
            frames.append(
                (str(payload.get("stage_key")), str(payload.get("status")), payload.get("extra"))
            )
    return frames


def _event_payloads(
    events: list[tuple[str, dict[str, Any]]], etype: str
) -> list[dict[str, Any]]:
    return [dict(p) for t, p in events if t == etype and isinstance(p, dict)]


# ══════════ 主链：缺项→intake 挂起→补全→过门→规划→硬冲突→trip_approval 挂起→
# approve→resume→出票（writer 落盘）══════════


async def test_dual_gate_acceptance_chain_missing_to_ticket(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """批次 5 交付判据链（钉定书 §〇.1）：缺项→问询挂起→表单补全 resume→复检过门进
    统筹→规划→r7 硬冲突→trip_approval 挂起→approve→resume→出票（trip JSON 落盘）。

    覆盖形态：缺项判定/intake 挂起事务/submit 事务/复检过门/统筹派发（LLM 假体）/
    域卡真落盘/冲突引擎+回路（真跑）/挂门开行/approve 裁决/重建链出票（writer LLM
    与登记假体、文件落盘真跑）。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    scheduler = await _drive_to_trip_gate(
        info, monkeypatch, fake_env, turn_id=turn_id, thread_id=thread_id
    )

    # ── S2 终态：trip_approval 挂起 ──
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "awaiting_approval"
    approval = _approval_row(info, turn_id)
    assert approval is not None
    assert approval["status"] == "pending"
    assert approval["verdict"] == "conflict"
    payload = approval["gate_payload"]
    assert payload["schema_version"] == 2 and payload["kind"] == "trip_approval"
    assert [c["rule_id"] for c in payload["conflicts"]] == ["r7"]
    assert payload["transport_options"] == []
    assert "budget_overage" not in payload  # 680 ≤ 5000 → 零超支键省略
    assert approval["decided_by"] is None and approval["choice"] is None

    # 域卡真落盘（persist_domain_card 真库——OQ-16 写侧；四域 map 形态）
    cards = _cards_map(info, turn_id)
    assert set(cards or {}) == {"transport", "hotel", "attraction", "dining"}
    names = [a["name"] for a in cards["attraction"]["attractions"]]
    assert "灵隐寺" in names

    # 冲突回路真跑证据：conflict 恰 3 轮 running/done、fixed 恒 0（r7 无替补不可修）
    frames = _frames(_events(info, turn_id))
    conflict_running = [f for f in frames if f[0] == "conflict" and f[1] == "running"]
    conflict_done = [f for f in frames if f[0] == "conflict" and f[1] == "done"]
    assert len(conflict_running) == CONFLICT_LOOP_MAX
    assert [f[2] for f in conflict_done] == [{"fixed": 0}] * CONFLICT_LOOP_MAX
    # write 段结构性不出现（挂点退役——hard 不直通 writer）
    assert not [f for f in frames if f[0] == "write"]

    # intake 载体行保持 answered（挂 trip 门不清 intake 行）；intake_requested 恰一次
    intake_row = _intake_row(info, turn_id)
    assert intake_row["status"] == "answered"
    assert len(_event_payloads(_events(info, turn_id), "intake_requested")) == 1

    # approval_requested 落库事件（gate_kind 判别键 + conflicts）
    requested = _event_payloads(_events(info, turn_id), "approval_requested")
    assert len(requested) == 1
    assert requested[0]["gate_kind"] == "trip_approval"
    assert requested[0]["conflicts"][0]["rule_id"] == "r7"

    # ── S3：approve 裁决（decide_approval 条件 UPDATE）──
    decision = await scheduler.decide_approval(str(turn_id), user_id=_USER_ID, choice="approve")
    assert decision == {
        "turn_id": str(turn_id),
        "status": "running",
        "choice": "approve",
        "idempotent": False,
    }
    assert _turn_row(info, turn_id)["status"] == "running"
    approval = _approval_row(info, turn_id)
    assert approval["status"] == "approved"
    assert approval["choice"] == "approve" and approval["decided_by"] == "user"
    resolved = _event_payloads(_events(info, turn_id), "approval_resolved")
    assert resolved[-1]["choice"] == "approve"
    assert resolved[-1]["next_stage"] == "write"  # travel 门轮直达 writer 重建链

    # ── S4：resume→出票（重建链 map→list+_assemble_plan→真图直达 writer）──
    resumed = await scheduler.resume_turn(str(turn_id))
    assert resumed is not None and resumed["status"] == "running"
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "completed"
    assert turn["answer_md"] and "杭州" in turn["answer_md"]

    # writer 落盘（出票段真跑面）：trip JSON 文件在 patched artifacts_dir 恰 1 份
    files = list(fake_env["tmp_path"].rglob("trip_*.json"))
    assert len(files) == 1

    # done 帧 artifacts 面（travel 登记行旁路捕获→done.artifacts）
    done_events = _event_payloads(_events(info, turn_id), "done")
    assert len(done_events) == 1
    assert done_events[0]["finish"] == "completed"
    artifacts = done_events[0].get("artifacts") or []
    assert artifacts and artifacts[0]["artifact_type"] == "trip"

    # 重建链进 writer 提示词：plan（灵隐寺）+ conflicts 标注（r7 留痕）
    prompt = fake_env["writer_model"].prompts[0]
    assert "灵隐寺" in prompt
    assert "r7" in prompt

    # 阶段 3 帧序：approval_resolved → write(running) → write(done) → done（零
    # orchestrate/conflict 复跑——approve 直达 writer）
    events = _events(info, turn_id)
    resolved_pos = max(i for i, (t, _) in enumerate(events) if t == "approval_resolved")
    write_running_pos = next(
        i
        for i, (t, p) in enumerate(events)
        if t == "stage"
        and isinstance(p, dict)
        and p.get("stage_key") == "write"
        and p.get("status") == "running"
    )
    assert write_running_pos > resolved_pos  # 出票晚于裁决
    frames = _frames(events)
    write_running_idx = next(
        i for i, f in enumerate(frames) if f[0] == "write" and f[1] == "running"
    )
    assert not [f for f in frames[write_running_idx:] if f[0] in ("orchestrate", "conflict")]


# ══════════ 回归：checkpointer 持久通道下 approve resume 不得重入 conflict/二次挂门 ══════════


async def test_approve_resume_with_checkpointer_no_regate(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P0 回归（生产 checkpointer 通道）：intake 复检 resume 注入的 ``intake_resume``
    经根图 checkpointer 持久残留，若 ``_execute_turn`` 初态未重置则 trip_approval
    approve 后的 resume 会先命中 ``route_by_travel_resume`` 的 ``intake_resume`` 分支
    → 重入 intake→orchestrate→conflict（同一 r7 hard 冲突）→ trip_approval_wait →
    ``_finish_trip_approval_awaiting`` 二次 ``open_approval`` INSERT 撞
    ``uq_turn_approvals_turn`` → 后台任务崩、轮永卡 running、零出票。

    生产路径复现（非图级 aupdate_state 注入）：ThreadScheduler + 真主图壳 +
    MemorySaver 借出（``CONFIG_KEY_CHECKPOINTER`` 通道——与生产
    ``get_checkpointer`` 同拓扑）→ 全链至 trip_approval 挂起 → ``decide_approval``
    approve → ``resume_turn``。断言：轮终态 completed、无二次挂门（approval_requested
    恰一次、审批行保持 approved）、done 帧 + trip artifact 在、阶段 3 无
    orchestrate/conflict 复跑。"""
    from langgraph.checkpoint.memory import MemorySaver

    saver = MemorySaver()

    async def _provider() -> Any:
        return saver

    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    scheduler = await _drive_to_trip_gate(
        info,
        monkeypatch,
        fake_env,
        turn_id=turn_id,
        thread_id=thread_id,
        checkpointer_provider=_provider,
    )
    # 前置：trip_approval 门挂起（pending 行）
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "awaiting_approval"
    approval = _approval_row(info, turn_id)
    assert approval is not None and approval["status"] == "pending"

    # approve 裁决 → resume（生产路径）
    decision = await scheduler.decide_approval(str(turn_id), user_id=_USER_ID, choice="approve")
    assert decision["status"] == "running"
    resumed = await scheduler.resume_turn(str(turn_id))
    assert resumed is not None and resumed["status"] == "running"

    # ① 轮终态 completed（非永卡 running）
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "completed", f"approve resume 后轮未 completed：{turn}"
    assert turn["answer_md"] and "杭州" in turn["answer_md"]

    # ② 无二次挂门：审批行保持 approved 唯一行；approval_requested 恰一次；无 error 帧
    approval = _approval_row(info, turn_id)
    assert approval is not None
    assert approval["status"] == "approved" and approval["choice"] == "approve"
    events = _events(info, turn_id)
    assert len(_event_payloads(events, "approval_requested")) == 1
    assert not _event_payloads(events, "error")

    # ③ done 帧 + trip artifact 在（出票完成）
    done_events = _event_payloads(events, "done")
    assert len(done_events) == 1
    assert done_events[0]["finish"] == "completed"
    artifacts = done_events[0].get("artifacts") or []
    assert artifacts and artifacts[0]["artifact_type"] == "trip"
    files = list(fake_env["tmp_path"].rglob("trip_*.json"))
    assert len(files) == 1

    # ④ 阶段 3 帧序：裁决后无 orchestrate/conflict 复跑（直达 writer 出票）
    resolved_pos = max(i for i, (t, _) in enumerate(events) if t == "approval_resolved")
    write_running_pos = next(
        i
        for i, (t, p) in enumerate(events)
        if t == "stage"
        and isinstance(p, dict)
        and p.get("stage_key") == "write"
        and p.get("status") == "running"
    )
    assert write_running_pos > resolved_pos
    # 阶段 3（裁决之后）零 orchestrate/conflict 帧——直达 writer 出票
    tail_frames: list[tuple[str, str, Any]] = []
    seen_events = 0
    for t, p in events:
        if t == "approval_resolved":
            seen_events = 1
        elif seen_events and t == "stage" and isinstance(p, dict):
            tail_frames.append(
                (str(p.get("stage_key")), str(p.get("status")), p.get("extra"))
            )
    assert tail_frames and all(f[0] == "write" for f in tail_frames), tail_frames


# ══════════ 防御层：同 turn 已有已裁决审批行 → 不盲 INSERT，按既有裁决语义收口 ══════════


async def test_trip_gate_existing_approved_row_redispatches_writer(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防御层（幂等）：若挂门收口时同 turn 审批行已 approved（如二次挂门回归场景），
    不得盲 INSERT 撞唯一约束——跳过挂门并按既有 approve 裁决语义续跑（重进阶段 2
    重建链直达 writer 出票），轮 completed。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    scheduler = await _drive_to_trip_gate(
        info, monkeypatch, fake_env, turn_id=turn_id, thread_id=thread_id
    )
    await scheduler.decide_approval(str(turn_id), user_id=_USER_ID, choice="approve")
    approval = _approval_row(info, turn_id)
    assert approval is not None and approval["status"] == "approved"

    ctx = _RunContext(
        turn_id=str(turn_id),
        thread_id=str(thread_id),
        user_id=_USER_ID,
        mode="travel",
        spec_payload=_travel_spec(),
    )
    await scheduler._finish_trip_approval_awaiting(
        ctx,
        {
            "trip_gate_payload": approval["gate_payload"],
            "trip_gate_verdict": approval["verdict"],
        },
    )

    turn = _turn_row(info, turn_id)
    assert turn["status"] == "completed", turn
    assert turn["answer_md"] and "杭州" in turn["answer_md"]
    approval = _approval_row(info, turn_id)
    assert approval["status"] == "approved" and approval["choice"] == "approve"
    events = _events(info, turn_id)
    assert len(_event_payloads(events, "approval_requested")) == 1  # 无二次挂门
    done_events = _event_payloads(events, "done")
    assert done_events and done_events[-1]["finish"] == "completed"
    artifacts = done_events[-1].get("artifacts") or []
    assert artifacts and artifacts[0]["artifact_type"] == "trip"


async def test_trip_gate_existing_canceled_row_closes_turn_canceled(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """防御层（幂等）：同 turn 审批行已 canceled（既有裁决=cancel）→ 不二次挂门、
    不盲 INSERT——按既有裁决语义收口 canceled 终态（cancel_reason 按 decided_by）。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    _seed_turn(info, turn_id=turn_id, thread_id=thread_id, query=_QUERY_MISSING)
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO turn_approvals (id, turn_id, status, verdict, "
                "hits_summary, previews, gate_payload, choice, decided_by, "
                "requested_at, expires_at) "
                "VALUES (%s, %s, 'canceled', 'conflict', '[]'::jsonb, "
                "'[]'::jsonb, %s::jsonb, 'cancel', 'user', now(), "
                "now() + interval '600 seconds')",
                (
                    str(uuid.uuid4()),
                    str(turn_id),
                    json.dumps(
                        {
                            "schema_version": 2,
                            "kind": "trip_approval",
                            "conflicts": [],
                            "transport_options": [],
                        }
                    ),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    scheduler = _make_scheduler(monkeypatch)
    ctx = _RunContext(
        turn_id=str(turn_id),
        thread_id=str(thread_id),
        user_id=_USER_ID,
        mode="travel",
        spec_payload=_travel_spec(),
    )
    await scheduler._finish_trip_approval_awaiting(
        ctx,
        {
            "trip_gate_payload": {
                "schema_version": 2,
                "kind": "trip_approval",
                "conflicts": [],
                "transport_options": [],
            },
            "trip_gate_verdict": "conflict",
        },
    )
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "canceled" and turn["cancel_reason"] == "user"
    approval = _approval_row(info, turn_id)
    assert approval["status"] == "canceled" and approval["choice"] == "cancel"
    events = _events(info, turn_id)
    assert not _event_payloads(events, "approval_requested")
    done_events = _event_payloads(events, "done")
    assert done_events and done_events[-1]["finish"] == "canceled"
    assert done_events[-1]["cancel_reason"] == "user"


# ══════════ 轮僵尸面：收尾段未处理异常必须收口 failed（不永卡 running）══════════


async def test_execute_turn_finalize_exception_fails_turn_not_stuck_running(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """收尾段（挂门开行/终态落库）未处理异常不得外泄——后台任务不崩、轮不永卡
    running：`_execute_turn` 收尾兜底走 `_fail_turn` 落 failed 终态 + error 帧。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    _seed_turn(info, turn_id=turn_id, thread_id=thread_id, query=_QUERY_MISSING)
    scheduler = _make_scheduler(monkeypatch)
    monkeypatch.setattr(
        orch, "create_sub_agent", lambda spec: _FakeCompiled(spec, _bundles_r7())
    )
    await _run_phase1(scheduler, turn_id)
    assert _turn_row(info, turn_id)["status"] == "awaiting_approval"

    async def _boom(ctx: Any, final_state: Any) -> None:  # noqa: ARG001
        raise RuntimeError("finalize boom")

    # 替身化 trip 门挂起收口（模拟收尾段未处理异常——原 IntegrityError 场景同型）
    monkeypatch.setattr(scheduler, "_finish_trip_approval_awaiting", _boom)

    result = await scheduler.submit_intake(
        str(turn_id),
        user_id=_USER_ID,
        answers={
            "origin": "上海",
            "destination": "杭州",
            "travel_dates": "2027-05-01~2027-05-03",
            "duration_days": "3",
            "party_size": "2",
            "budget": "5000元",
        },
        assist_fields=[],
    )
    assert result["status"] == "running"
    await scheduler.resume_intake(str(turn_id))

    turn = _turn_row(info, turn_id)
    assert turn["status"] == "failed", f"收尾异常后轮未收口 failed：{turn}"
    assert turn["error"] is not None
    events = _events(info, turn_id)
    error_events = _event_payloads(events, "error")
    assert len(error_events) == 1
    assert error_events[0]["code"] == "500001"
    assert not _event_payloads(events, "done")  # 零内容 failed：error 后直接关闭无 done


# ══════════ 超时收尾用例 1：intake ask-continue 超时 → 空字段兜底继续 ══════════


async def test_intake_ask_continue_timeout_assists_then_continues(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """钉定书 §5.4-1：偏好开启（provider 注入 True）→ 挂起行 expires_at=now+300s
    （spec 快照 travel.intake.ask_continue_timeout_s）→ 扫描（now 注入）收口
    timeout_assist → resume 真图复检 assist 兜底过门 → 续跑至 completed。
    空字段兜底继续=缺项 tier1 由 assist 假设模式补齐（assumptions 醒目标注进 writer
    提示词）；assist 占位日期不可解析 → TripPlan 诚实缺席（反编造铁律正确面）。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    _seed_turn(info, turn_id=turn_id, thread_id=thread_id, query=_QUERY_MISSING)
    async def _ask_continue_on(user_id: str) -> bool:  # noqa: ARG001 —— provider 签名
        return True

    scheduler = _make_scheduler(monkeypatch, ask_continue_provider=_ask_continue_on)
    monkeypatch.setattr(
        orch, "create_sub_agent", lambda spec: _FakeCompiled(spec, _bundles_clean())
    )
    await _run_phase1(scheduler, turn_id)

    # 挂起面：expires_at 已按偏好写入（300s 档）；intake_requested 载荷携带 expires_at
    intake_row = _intake_row(info, turn_id)
    assert intake_row["status"] == "pending"
    assert intake_row["expires_at"] is not None
    delta_s = (intake_row["expires_at"] - datetime.now(UTC)).total_seconds()
    assert 290 <= delta_s <= 305  # spec 快照 300s（±时钟噪声）
    requested = _event_payloads(_events(info, turn_id), "intake_requested")
    assert len(requested) == 1 and requested[0].get("expires_at")

    # 扫描收口（now 注入固定时钟——§5.4 口径）
    collected = await scheduler.collect_expired_approvals(
        now=intake_row["expires_at"] + timedelta(seconds=1)
    )
    assert [item["carrier"] for item in collected] == ["intake"]
    assert collected[0]["on_timeout"] == "timeout_assist"
    assert collected[0]["decided_by"] == "timeout"
    intake_row = _intake_row(info, turn_id)
    assert intake_row["status"] == "assisted" and intake_row["resolved"] is True
    assert _turn_row(info, turn_id)["status"] == "running"
    resolved = _event_payloads(_events(info, turn_id), "intake_resolved")
    assert resolved[-1]["resolution"] == "timeout_assist"
    # 收口事件 brief=assist 兜底（服务层 build_assist_brief 同源——目的地为空才跳过；
    # 本轮 destination 已 L0 命中 → 保持原解析源（l0）不被 assist 覆盖——OQ-14 红线）
    brief = resolved[-1]["brief"]
    assert brief["fields"]["origin"]["source"] == "assist"
    assert brief["fields"]["destination"]["source"] != "assist"

    # resume（timeout_assist 臂）→ 真图复检 assist 兜底过门 → 规划→出票 completed
    resumed = await scheduler.resume_turn(str(turn_id))
    assert resumed is not None and resumed["status"] == "running"
    turn = _turn_row(info, turn_id)
    assert turn["status"] == "completed"
    assert turn["answer_md"] and "杭州" in turn["answer_md"]
    # TripPlan 诚实缺席（反编造契约正确行为）：travel_dates=assist 占位文案不可解析
    # ISO 日期 → plan 缺席 → 零 trip artifact 落盘（出票=非空答案，不编造结构化行程）
    assert not list(fake_env["tmp_path"].rglob("trip_*.json"))

    # 空字段兜底标注进 writer 提示词（assumptions 醒目标注锚——OQ-14）
    prompt = fake_env["writer_model"].prompts[0]
    assert "帮我建议" in prompt
    assert "杭州" in prompt

    # 不重问不回挂：intake_requested 恰一次、行不回 pending（防死循环收口面）
    assert len(_event_payloads(_events(info, turn_id), "intake_requested")) == 1
    assert _intake_row(info, turn_id)["status"] == "assisted"


# ══════════ 超时收尾用例 2：trip_approval 超时 → cancel（红线：不得静默放行）══════════


async def test_trip_approval_timeout_cancels_no_silent_pass(
    fake_env: dict[str, Any], migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """钉定书 §5.4-2：挂起行 expires_at=now+600s（spec 快照 travel.approval.timeout_s）
    → on_timeout 值域 {cancel} 唯一策略 → choice=cancel/decided_by=timeout/轮
    canceled+cancel_reason=timeout+done 关通道；红线负例面：超时后再到人为裁决
    409008、resume_turn 零恢复（不静默放行）、writer/出票结构性不出现。"""
    info = migrated_db
    turn_id = uuid.uuid4()
    thread_id = uuid.uuid4()
    scheduler = await _drive_to_trip_gate(
        info, monkeypatch, fake_env, turn_id=turn_id, thread_id=thread_id
    )

    approval = _approval_row(info, turn_id)
    assert approval["expires_at"] is not None
    delta_s = (approval["expires_at"] - datetime.now(UTC)).total_seconds()
    assert 590 <= delta_s <= 605  # spec 快照 travel.approval.timeout_s=600

    # 扫描收口（now 注入）：travel 门行唯一策略 cancel（红线——无 hybrid 无 approve 分支）
    collected = await scheduler.collect_expired_approvals(
        now=approval["expires_at"] + timedelta(seconds=1)
    )
    assert len(collected) == 1
    item = collected[0]
    assert item["choice"] == "cancel"
    assert item["decided_by"] == "timeout"
    assert item["on_timeout"] == "cancel"
    assert "carrier" not in item  # B22 collected 形态逐字节（carrier 仅 intake 项）

    turn = _turn_row(info, turn_id)
    assert turn["status"] == "canceled"
    assert turn["cancel_reason"] == "timeout"
    approval = _approval_row(info, turn_id)
    assert approval["status"] == "canceled"
    assert approval["choice"] == "cancel" and approval["decided_by"] == "timeout"
    events = _events(info, turn_id)
    resolved = _event_payloads(events, "approval_resolved")
    assert resolved[-1]["choice"] == "cancel" and resolved[-1]["decided_by"] == "timeout"
    done_events = _event_payloads(events, "done")
    assert done_events[-1]["finish"] == "canceled"
    assert done_events[-1]["cancel_reason"] == "timeout"

    # 红线负例①：超时后再到人为裁决 → 409008（含同语义 approve）
    with pytest.raises(ApprovalConflictException):
        await scheduler.decide_approval(str(turn_id), user_id=_USER_ID, choice="approve")

    # 红线负例②：resume_turn 零恢复（cancel 收口轮——不静默放行不续跑）
    assert await scheduler.resume_turn(str(turn_id)) is None

    # 红线负例③：writer/出票结构性不出现——零 write 帧、零 done(completed)、零
    # trip 文件、answer 恒空、轮不再离开终态
    assert not [f for f in _frames(events) if f[0] == "write"]
    assert _turn_row(info, turn_id)["status"] == "canceled"
    assert _turn_row(info, turn_id)["answer_md"] is None
    assert not list(fake_env["tmp_path"].rglob("trip_*.json"))
