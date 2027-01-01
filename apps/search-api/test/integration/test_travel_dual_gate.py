"""integration 层：travel 批次 5 双门服务事务面（真库 requires_db；钉定书 §五.1）。

覆盖点（契约锚点见各用例 docstring）：
- open_intake：turns→awaiting_approval + turn_intakes 行同事务两写；复检回挂=
  UPDATE 既有行重置（K7——UNIQUE(turn_id) 禁 INSERT 第二行）；
- submit_intake 校验矩阵（api.md §2.15）：键域（挂起代次 registry_version 快照——
  intake_requested 事件 fields[] 供料）/值类型/交集空→400001；归属 404001；非挂起
  409008；同载荷幂等 200；赢方合并 brief（source=user/assist）+ intake_resolved
  落 turn_events + 复检预判 status 两值（G3）；
- decide_approval travel 形态矩阵（api.md §2.13 :482/:496）：approve/adjust(selection
  必填∧域内)/cancel 三值；跨模式混用一律 400001；幂等同 choice；cancel=轮 canceled
  (user)；超时收口（travel.approval timeout_s=600/on_timeout={cancel} 红线）后人为
  裁决 409008；
- collect_expired_approvals 双载体（OQ-15/OQ-14）：trip_approval 行超时唯一策略
  cancel（choice="cancel"/decided_by=timeout/轮 canceled+cancel_reason=timeout）；
  KB 行 hybrid 现状逐字节；intake 行偏好开启→timeout_assist/关闭→永不收口；
- latest_thread_intake（api.md §2.16）：无有效行 None；answered 行投影八键；
- regenerate travel 分支（api.md §2.12 v1.66）：overrides 行载体留痕 + fast/deep
  轮带键 409006。
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg2
import pytest

from app.core.config import common_settings
from app.db.models import Turn, TurnApproval
from app.db.session import get_session_factory
from app.exception import BadRequestException, NotFoundException
from app.exception.conflict import ApprovalConflictException
from app.schemas.turn import ThreadIntakeBrief
from app.services.event_bus import EventBus
from app.services.turn_service import (
    ThreadScheduler,
    _ApprovalGateAlreadyResolvedError,
    _RunContext,
)

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id


def _connect(info: Any):
    return psycopg2.connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


def _seed(
    info: Any,
    *,
    turn_id: uuid.UUID,
    thread_id: uuid.UUID | None = None,
    mode: str = "travel",
    status: str = "running",
    travel_domain_cards: dict[str, Any] | None = None,
) -> uuid.UUID:
    """插入 thread+turn（参数绑定，零 SQL 拼接；test_hitl_approval 先例形态）。"""
    thread_id = thread_id or uuid.uuid4()
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO threads (id, user_id, title, mode_summary, turn_count) "
                "VALUES (%s, %s, %s, %s, 1)",
                (str(thread_id), _USER_ID, "travel 双门测试线程", mode),
            )
            cursor.execute(
                "INSERT INTO turns (id, thread_id, user_id, mode, status, query, "
                "rewritten_queries, chat_model_key, model_name, timing, usage, "
                "query_lang, travel_domain_cards) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, "
                "%s::jsonb, %s, %s::jsonb)",
                (
                    str(turn_id),
                    str(thread_id),
                    _USER_ID,
                    mode,
                    status,
                    "5月1日到5月3日从上海出发去杭州玩3天，预算5000元",
                    json.dumps(["杭州 行程规划"]),
                    "qwen",
                    "chat-standard",
                    "{}",
                    "{}",
                    "zh",
                    json.dumps(travel_domain_cards) if travel_domain_cards else None,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return thread_id


def _seed_intake_row(
    info: Any,
    *,
    turn_id: uuid.UUID,
    status: str = "pending",
    brief: dict[str, Any] | None = None,
    missing_fields: list[str] | None = None,
    expires_at: datetime | None = None,
    overrides: dict[str, Any] | None = None,
    resolved_at: datetime | None = None,
) -> None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO turn_intakes (id, turn_id, status, intent, brief, "
                "missing_fields, requested_at, expires_at, resolved_at, overrides) "
                "VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, now(), %s, %s, %s::jsonb)",
                (
                    str(uuid.uuid4()),
                    str(turn_id),
                    status,
                    "new_trip",
                    json.dumps(
                        brief
                        or {
                            "fields": {
                                "origin": {"value": "上海", "source": "extracted"}
                            },
                            "assumptions": [],
                            "registry_version": "f6@test",
                        }
                    ),
                    json.dumps(missing_fields or ["destination"]),
                    expires_at,
                    resolved_at,
                    json.dumps(overrides) if overrides else None,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_intake_requested_event(info: Any, *, turn_id: uuid.UUID, seq: int = 500) -> None:
    """intake_requested 落库事件（键域快照供料面——挂起代次注册表）。"""
    payload = {
        "fields": [
            {"key": "origin", "tier": 1, "type": "string", "required": True},
            {"key": "destination", "tier": 1, "type": "string", "required": True},
            {"key": "travel_dates", "tier": 1, "type": "string", "required": True},
            {"key": "duration_days", "tier": 1, "type": "string", "required": True},
            {"key": "party_size", "tier": 1, "type": "string", "required": True},
            {"key": "budget", "tier": 1, "type": "string", "required": True},
        ],
        "missing_fields": ["destination"],
        "registry_version": "f6@test",
    }
    thread_id = _thread_of(turn_id, info)
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO turn_events (thread_id, turn_id, seq, event_type, payload) "
                "VALUES (%s, %s, %s, %s, %s::jsonb)",
                (str(thread_id), str(turn_id), seq, "intake_requested", json.dumps(payload)),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_approval_row(
    info: Any,
    *,
    turn_id: uuid.UUID,
    status: str = "pending",
    gate_payload: dict[str, Any] | None = None,
    expires_at: datetime | None = None,
    choice: str | None = None,
    decided_by: str | None = None,
) -> None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO turn_approvals (id, turn_id, status, verdict, "
                "hits_summary, previews, gate_payload, choice, decided_by, "
                "requested_at, expires_at) "
                "VALUES (%s, %s, %s, %s, '[]'::jsonb, '[]'::jsonb, %s::jsonb, %s, %s, now(), %s)",
                (
                    str(uuid.uuid4()),
                    str(turn_id),
                    status,
                    "conflict",
                    json.dumps(gate_payload) if gate_payload else None,
                    choice,
                    decided_by,
                    expires_at or (datetime.now(UTC) + timedelta(seconds=600)),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _turn_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, cancel_reason, travel_domain_cards FROM turns "
                "WHERE id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return {"status": row[0], "cancel_reason": row[1], "cards": row[2]}
    finally:
        conn.close()


def _intake_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, brief, missing_fields, overrides, resolved_at "
                "IS NOT NULL, expires_at FROM turn_intakes WHERE turn_id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            keys = ("status", "brief", "missing_fields", "overrides", "resolved", "expires_at")
            return dict(zip(keys, row))
    finally:
        conn.close()


def _event_types(info: Any, turn_id: uuid.UUID) -> list[str]:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT event_type FROM turn_events WHERE turn_id = %s ORDER BY seq",
                (str(turn_id),),
            )
            return [row[0] for row in cursor.fetchall()]
    finally:
        conn.close()


def _scheduler(**kwargs: Any) -> ThreadScheduler:
    return ThreadScheduler(bus=EventBus(), session_factory=get_session_factory(), **kwargs)


def _trip_payload() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "kind": "trip_approval",
        "conflicts": [{"rule_id": "r7", "severity": "hard", "entities": ["attraction:灵隐寺"]}],
        "transport_options": [],
    }


# ---- open_intake：同事务两写 + K7 复检回挂 ----


async def test_open_intake_inserts_pending_row_and_marks_awaiting(
    migrated_db: Any,
) -> None:
    turn_id = uuid.uuid4()
    thread_id = _seed(migrated_db, turn_id=turn_id, status="running")
    result = await _scheduler().open_intake(
        str(turn_id),
        user_id=_USER_ID,
        intent="new_trip",
        brief={"fields": {}, "assumptions": [], "registry_version": "f6@test"},
        missing_fields=["destination"],
        expires_at=None,
    )
    assert result["turn_status"] == "awaiting_approval"
    assert _turn_row(migrated_db, turn_id)["status"] == "awaiting_approval"
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "pending"
    assert row["missing_fields"] == ["destination"]
    assert row["expires_at"] is None  # 偏好关闭缺省 NULL（OQ-14）
    assert thread_id is not None


async def test_open_intake_recheck_reuses_row_reset(migrated_db: Any) -> None:
    """复检回挂=UPDATE 既有行（K7）：状态回 pending、brief/missing/resolved_at 重置。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="running")
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    await scheduler.open_intake(
        str(turn_id),
        user_id=_USER_ID,
        intent="new_trip",
        brief={"fields": {}, "assumptions": [], "registry_version": "f6@test"},
        missing_fields=["destination"],
        expires_at=None,
    )
    # 模拟 submit 推进（轮回 running、行 answered——submit_intake 事务面承担）
    await scheduler.submit_intake(
        str(turn_id),
        user_id=_USER_ID,
        answers={"destination": "青岛", "budget": "5000元"},
        assist_fields=[],
    )
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "answered"
    assert _turn_row(migrated_db, turn_id)["status"] == "running"
    # 复检仍缺项 → open_intake 回挂：UPDATE 既有行（状态回 pending、重置）
    await scheduler.open_intake(
        str(turn_id),
        user_id=_USER_ID,
        intent="new_trip",
        brief={"fields": {"origin": {"value": "上海", "source": "user"}}, "assumptions": [], "registry_version": "f6@test"},
        missing_fields=["origin", "destination", "budget"],
        expires_at=None,
    )
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "pending"
    assert row["missing_fields"] == ["origin", "destination", "budget"]
    assert row["resolved"] is False  # resolved_at 重置
    # 行数恒 1（UNIQUE(turn_id)——禁 INSERT 第二行）
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM turn_intakes WHERE turn_id = %s", (str(turn_id),)
            )
            assert cursor.fetchone()[0] == 1
    finally:
        conn.close()


# ---- submit_intake 矩阵 ----


def _submit_kwargs() -> dict[str, Any]:
    """全 tier1 键提交（键域=挂起代次事件快照六键——复检预判过门）。"""
    return {
        "answers": {
            "origin": "上海",
            "destination": "青岛",
            "travel_dates": ["2027-01-15", "01-18"],
            "duration_days": "4",
            "party_size": "2",
            "budget": "8000元",
        },
        "assist_fields": [],
    }


async def test_submit_intake_winner_merges_and_publishes(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    result = await _scheduler().submit_intake(
        str(turn_id), user_id=_USER_ID, **_submit_kwargs()
    )
    assert result["idempotent"] is False
    assert result["status"] == "running"  # 键域键全补齐 → 复检预判过门
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "answered"
    assert row["resolved"] is True
    fields = row["brief"]["fields"]
    assert fields["destination"]["source"] == "user"
    assert fields["destination"]["value"] == "青岛"
    # missing_fields 收口后保留供审计（不随复检清空——§1.24）
    assert row["missing_fields"] == ["destination"]
    assert "intake_resolved" in _event_types(migrated_db, turn_id)
    assert _turn_row(migrated_db, turn_id)["status"] == "running"


async def test_submit_intake_partial_answers_predicts_awaiting(migrated_db: Any) -> None:
    """部分提交（仍缺 tier1）→ 响应 status=awaiting_approval（复检预判——G3 两值）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    result = await _scheduler().submit_intake(
        str(turn_id),
        user_id=_USER_ID,
        answers={"origin": "上海"},
        assist_fields=[],
    )
    assert result["status"] == "awaiting_approval"


async def test_submit_intake_assist_marks_assisted(migrated_db: Any) -> None:
    """仅 assist_fields（「帮我建议」）→ 行 assisted + brief assist 补齐+标注。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    result = await _scheduler().submit_intake(
        str(turn_id),
        user_id=_USER_ID,
        answers={},
        assist_fields=["destination", "budget"],
    )
    assert result["status"] == "awaiting_approval"  # destination 不可 assist——仍缺
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "assisted"
    assert row["brief"]["fields"]["budget"]["source"] == "assist"
    assert row["brief"]["assumptions"]


async def test_submit_intake_400001_matrix(migrated_db: Any) -> None:
    """键域外/值类型非法/交集非空 → 400001（服务层第二道）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    with pytest.raises(BadRequestException):
        await scheduler.submit_intake(
            str(turn_id), user_id=_USER_ID, answers={"visa_extra": "x"}, assist_fields=[]
        )
    with pytest.raises(BadRequestException):
        await scheduler.submit_intake(
            str(turn_id), user_id=_USER_ID, answers={"origin": {"nested": 1}}, assist_fields=[]
        )
    with pytest.raises(BadRequestException):
        await scheduler.submit_intake(
            str(turn_id),
            user_id=_USER_ID,
            answers={"origin": "上海"},
            assist_fields=["origin"],
        )


async def test_submit_intake_owner_and_carrier_guards(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    with pytest.raises(NotFoundException):  # 越权（user 不符）→ 404001 不泄漏存在性
        await scheduler.submit_intake(
            str(turn_id),
            user_id="00000000-0000-0000-0000-0000000000bb",
            **_submit_kwargs(),
        )
    turn_no_intake = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_no_intake, status="awaiting_approval")
    with pytest.raises(ApprovalConflictException):  # 无 intake 载体行 → 409008
        await scheduler.submit_intake(
            str(turn_no_intake), user_id=_USER_ID, **_submit_kwargs()
        )


async def test_submit_intake_idempotent_same_payload(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    await scheduler.submit_intake(str(turn_id), user_id=_USER_ID, **_submit_kwargs())
    result = await scheduler.submit_intake(
        str(turn_id), user_id=_USER_ID, **_submit_kwargs()
    )
    assert result["idempotent"] is True
    with pytest.raises(ApprovalConflictException):  # 异载荷 → 409008
        await scheduler.submit_intake(
            str(turn_id),
            user_id=_USER_ID,
            answers={"destination": "厦门"},
            assist_fields=[],
        )


async def test_submit_intake_idempotent_terminal_turn_clamps_running(
    migrated_db: Any,
) -> None:
    """幂等臂终态钳制（评审 P1-B/P2-g——IntakeSubmitData.status G3 两值 Literal）：
    轮终态（completed）后的同载荷网络重试 → 200 幂等且 status="running"
    （真实现态 "completed" 不得出 DTO 面——路由 response_model 校验必 500）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    await scheduler.submit_intake(str(turn_id), user_id=_USER_ID, **_submit_kwargs())
    # 轮被复检推到终态（直接置 completed 模拟）
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE turns SET status = 'completed', finished_at = now() "
                "WHERE id = %s",
                (str(turn_id),),
            )
        conn.commit()
    finally:
        conn.close()
    replay = await scheduler.submit_intake(
        str(turn_id), user_id=_USER_ID, **_submit_kwargs()
    )
    assert replay == {"turn_id": str(turn_id), "status": "running", "idempotent": True}


async def test_submit_intake_empty_payload_after_resolved_409008(
    migrated_db: Any,
) -> None:
    """空载荷幂等判读封死（评审 P2-c——api.md §2.15「异载荷→409008」）：已收口行
    （原始载荷非空）收到空载荷（两键皆缺）重复提交不判同载荷 → 409008。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(migrated_db, turn_id=turn_id)
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    await scheduler.submit_intake(
        str(turn_id), user_id=_USER_ID, answers={"destination": "青岛"}, assist_fields=[]
    )
    with pytest.raises(ApprovalConflictException):  # 空载荷 ≠ 同载荷 → 409008
        await scheduler.submit_intake(
            str(turn_id), user_id=_USER_ID, answers={}, assist_fields=[]
        )


# ---- decide_approval travel 矩阵 ----


async def test_decide_travel_approve_and_adjust_selection(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_approval_row(migrated_db, turn_id=turn_id, gate_payload=_trip_payload())
    scheduler = _scheduler()
    result = await scheduler.decide_approval(
        str(turn_id), user_id=_USER_ID, choice="approve"
    )
    assert result["status"] == "running" and result["idempotent"] is False
    assert _turn_row(migrated_db, turn_id)["status"] == "running"
    # 幂等：同 choice 重复 → idempotent
    again = await scheduler.decide_approval(
        str(turn_id), user_id=_USER_ID, choice="approve"
    )
    assert again["idempotent"] is True
    # adjust：本载荷 transport_options 空 → selection 域校验 400001（api.md:482
    # 「取值不在 transport_options 域 → 400001」；409008 冲突面由跨模式/超时用例覆盖）
    with pytest.raises(BadRequestException):
        await scheduler.decide_approval(
            str(turn_id), user_id=_USER_ID, choice="adjust", selection="opt-1"
        )


async def test_decide_travel_adjust_requires_selection_in_domain(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    payload = _trip_payload()
    payload["transport_options"] = [{"option_id": "opt-1", "summary": "高铁"}]
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_approval_row(migrated_db, turn_id=turn_id, gate_payload=payload)
    scheduler = _scheduler()
    with pytest.raises(BadRequestException):  # adjust 缺 selection → 400001
        await scheduler.decide_approval(
            str(turn_id), user_id=_USER_ID, choice="adjust"
        )
    with pytest.raises(BadRequestException):  # selection 域外 → 400001
        await scheduler.decide_approval(
            str(turn_id), user_id=_USER_ID, choice="adjust", selection="opt-9"
        )
    result = await scheduler.decide_approval(
        str(turn_id), user_id=_USER_ID, choice="adjust", selection="opt-1"
    )
    assert result["status"] == "running"
    # selection 落行内 gate_payload（R-T6 零 DDL 载体——resume 重建链读取源）
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT gate_payload FROM turn_approvals WHERE turn_id = %s",
                (str(turn_id),),
            )
            stored = cursor.fetchone()[0]
    finally:
        conn.close()
    assert stored["selection"] == "opt-1"


async def test_decide_travel_cancel_closes_turn(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_approval_row(migrated_db, turn_id=turn_id, gate_payload=_trip_payload())
    result = await _scheduler().decide_approval(
        str(turn_id), user_id=_USER_ID, choice="cancel"
    )
    assert result["status"] == "canceled"
    turn = _turn_row(migrated_db, turn_id)
    assert turn["status"] == "canceled"
    assert turn["cancel_reason"] == "user"
    events = _event_types(migrated_db, turn_id)
    assert "approval_resolved" in events and "done" in events
    # 审批行 canceled 收口（评审 P2-a——api.md §2.5「status=canceled 的审批行
    # approval 键整体省略」；置 approved 会投影出自相矛盾形态并误判重复幂等）
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, choice, decided_by FROM turn_approvals "
                "WHERE turn_id = %s",
                (str(turn_id),),
            )
            approval = cursor.fetchone()
    finally:
        conn.close()
    assert approval[0] == "canceled"
    assert approval[1] == "cancel" and approval[2] == "user"
    # §2.5 canceled 行投影省略口径：审批行 canceled → get_turn_detail approval 键
    # 不投影（单元面 test_get_turn_approval_omitted_* 已锁形状——此处锁行态语义）
    with pytest.raises(ApprovalConflictException):  # 取消后重复裁决 → 409008
        await _scheduler().decide_approval(
            str(turn_id), user_id=_USER_ID, choice="cancel"
        )


async def test_decide_cross_mode_mixing_400001(migrated_db: Any) -> None:
    """跨模式混用一律 400001（api.md:482——KB 门轮三值 / travel 门轮四值）。"""
    kb_turn = uuid.uuid4()
    _seed(migrated_db, turn_id=kb_turn, mode="fast", status="awaiting_approval")
    _seed_approval_row(migrated_db, turn_id=kb_turn, gate_payload=None)
    scheduler = _scheduler()
    with pytest.raises(BadRequestException):
        await scheduler.decide_approval(
            str(kb_turn), user_id=_USER_ID, choice="approve"
        )
    with pytest.raises(BadRequestException):  # KB 门轮携带 selection → 400001
        await scheduler.decide_approval(
            str(kb_turn), user_id=_USER_ID, choice="kb_only", selection="opt-1"
        )
    travel_turn = uuid.uuid4()
    _seed(migrated_db, turn_id=travel_turn, status="awaiting_approval")
    _seed_approval_row(migrated_db, turn_id=travel_turn, gate_payload=_trip_payload())
    with pytest.raises(BadRequestException):
        await scheduler.decide_approval(
            str(travel_turn), user_id=_USER_ID, choice="both"
        )


async def test_decide_after_timeout_cancel_conflict(migrated_db: Any) -> None:
    """超时收口后再到的人为裁决 → 409008（含同 choice——红线负例面）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_approval_row(
        migrated_db,
        turn_id=turn_id,
        gate_payload=_trip_payload(),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    collected = await _scheduler().collect_expired_approvals()
    assert len(collected) == 1
    item = collected[0]
    assert item["choice"] == "cancel" and item["decided_by"] == "timeout"
    turn = _turn_row(migrated_db, turn_id)
    assert turn["status"] == "canceled" and turn["cancel_reason"] == "timeout"
    with pytest.raises(ApprovalConflictException):  # 超时后再到 → 409008
        await _scheduler().decide_approval(
            str(turn_id), user_id=_USER_ID, choice="approve"
        )


# ---- open_approval 幂等防线（防御层——同 turn 既有行不得盲 INSERT）----


async def test_open_approval_reuses_existing_pending_row(migrated_db: Any) -> None:
    """同 turn 已有 pending 审批行 → 复用既有行原位更新（禁二次 INSERT 撞
    uq_turn_approvals_turn），一轮仍恰一行。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="running")
    stale_payload = {
        "schema_version": 2,
        "kind": "trip_approval",
        "conflicts": [],
        "transport_options": [],
    }
    _seed_approval_row(
        migrated_db, turn_id=turn_id, status="pending", gate_payload=stale_payload
    )
    expires_at = datetime.now(UTC) + timedelta(seconds=600)
    scheduler = _scheduler()
    result = await scheduler.open_approval(
        str(turn_id),
        user_id=_USER_ID,
        verdict="budget",
        hits_summary=[],
        previews=[],
        gate_payload=_trip_payload(),
        expires_at=expires_at,
    )
    assert result["turn_status"] == "awaiting_approval"
    assert _turn_row(migrated_db, turn_id)["status"] == "awaiting_approval"
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT count(*), status, verdict, gate_payload, expires_at FROM "
                "turn_approvals WHERE turn_id = %s GROUP BY status, verdict, "
                "gate_payload, expires_at",
                (str(turn_id),),
            )
            rows = cursor.fetchall()
    finally:
        conn.close()
    assert len(rows) == 1 and rows[0][0] == 1  # 恰一行（无第二行 INSERT）
    _, status, verdict, payload, stored_expires = rows[0]
    assert status == "pending" and verdict == "budget"
    assert payload["kind"] == "trip_approval"
    assert payload["conflicts"][0]["rule_id"] == "r7"  # 更新为新载荷
    assert stored_expires == expires_at


async def test_open_approval_decided_row_raises_signal_no_insert(
    migrated_db: Any,
) -> None:
    """同 turn 已有已裁决/审计行（approved/expired/canceled）→ 不盲 INSERT、不翻转
    轮状态、不覆写既有裁决——上抛内部信号，由挂起收口方按既有裁决语义收口。"""
    for status, choice, decided_by in (
        ("approved", "approve", "user"),
        ("canceled", "cancel", "user"),
        ("canceled", "cancel", "timeout"),
        ("expired", "both", "timeout"),
    ):
        turn_id = uuid.uuid4()
        _seed(migrated_db, turn_id=turn_id, status="running")
        _seed_approval_row(
            migrated_db,
            turn_id=turn_id,
            status=status,
            gate_payload=_trip_payload(),
            choice=choice,
            decided_by=decided_by,
        )
        scheduler = _scheduler()
        with pytest.raises(_ApprovalGateAlreadyResolvedError) as exc_info:
            await scheduler.open_approval(
                str(turn_id),
                user_id=_USER_ID,
                verdict="budget",
                hits_summary=[],
                previews=[],
                gate_payload=_trip_payload(),
                expires_at=datetime.now(UTC) + timedelta(seconds=600),
            )
        assert exc_info.value.status == status
        assert exc_info.value.choice == choice
        # 轮不翻转（仍 running——未被置 awaiting）
        assert _turn_row(migrated_db, turn_id)["status"] == "running"
        # 既有裁决行原样（不改 status/choice/decided_by）
        conn = _connect(migrated_db)
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*), status, choice, decided_by FROM turn_approvals "
                    "WHERE turn_id = %s GROUP BY status, choice, decided_by",
                    (str(turn_id),),
                )
                rows = cursor.fetchall()
        finally:
            conn.close()
        assert len(rows) == 1 and rows[0] == (1, status, choice, decided_by)


# ---- collect 双载体（OQ-14/OQ-15）----


async def test_collect_intake_timeout_assist_with_preference_on(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(
        migrated_db,
        turn_id=turn_id,
        # 缺项面含非目的地键（budget）——assist 兜底有实料可写回（目的地空不可假设
        # G2，destination 永不入兜底；单缺项 destination 行 assist 面无差异）
        missing_fields=["destination", "budget"],
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    async def _provider(user_id: str) -> bool:
        return True

    # 单实例 scheduler（进程内单例 seq 盖章契约——EventBus 线程级 seq 跨调用递增，
    # 双实例会让 resume 侧从 1 重排撞 uq(thread_id, seq)）
    scheduler = _scheduler(ask_continue_provider=_provider)
    collected = await scheduler.collect_expired_approvals()
    assert [item["carrier"] for item in collected] == ["intake"]
    item = collected[0]
    assert item["on_timeout"] == "timeout_assist"
    row = _intake_row(migrated_db, turn_id)
    assert row["status"] == "assisted" and row["resolved"] is True
    assert _turn_row(migrated_db, turn_id)["status"] == "running"
    assert "intake_resolved" in _event_types(migrated_db, turn_id)
    # 行载体同源（评审 P2-b/i）：assist 兜底合并 brief 写回 turn_intakes.brief，
    # SSE intake_resolved 事件 brief 与行 brief 同形（防两源漂移兑现断言）；
    # 目的地空不可假设（G2）——缺项 destination 不入 assist 兜底字段
    merged_fields = row["brief"]["fields"]
    assert merged_fields["origin"]["source"] == "extracted"  # 在档字段零触碰
    assert "destination" not in merged_fields
    assert merged_fields["budget"]["source"] == "assist"  # 兜底字段入行（写回同源）
    assert any("帮我建议" in a for a in row["brief"]["assumptions"])
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM turn_events WHERE turn_id = %s AND "
                "event_type = 'intake_resolved'",
                (str(turn_id),),
            )
            event_payload = cursor.fetchone()[0]
    finally:
        conn.close()
    assert event_payload["brief"] == row["brief"]
    # resume_turn 分派 intake 复检路径（timeout_assist 臂）——本面只验分派不 None
    resumed = await scheduler.resume_turn(str(turn_id))
    assert resumed is not None and resumed["status"] == "running"


async def test_collect_intake_never_collects_when_preference_off(migrated_db: Any) -> None:
    """偏好关闭（缺省）→ expires_at 到期行也**永不收口**（NULL 行与关闭态行同构）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="awaiting_approval")
    _seed_intake_row(
        migrated_db,
        turn_id=turn_id,
        expires_at=datetime.now(UTC) - timedelta(seconds=30),
    )
    collected = await _scheduler().collect_expired_approvals()  # 无 provider=关闭
    assert collected == []
    assert _intake_row(migrated_db, turn_id)["status"] == "pending"


async def test_collect_kb_row_hybrid_untouched_by_travel(migrated_db: Any) -> None:
    """KB 门行（kind=None）hybrid 缺省现状逐字节（travel 行级分派零波及）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, mode="fast", status="awaiting_approval")
    _seed_approval_row(
        migrated_db,
        turn_id=turn_id,
        gate_payload=None,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    collected = await _scheduler().collect_expired_approvals()
    assert collected[0]["on_timeout"] == "hybrid"
    # B22 既有 collected 形状逐字节（零 carrier 键——批次 5 只给 intake 项加标记）
    assert "carrier" not in collected[0]


# ---- latest_thread_intake（api.md §2.16）----


async def test_latest_thread_intake_none_and_projection(migrated_db: Any) -> None:
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, thread_id=thread_id, status="completed")
    scheduler = _scheduler()
    assert await scheduler.latest_thread_intake(str(thread_id), user_id=_USER_ID) is None
    _seed_intake_row(
        migrated_db,
        turn_id=turn_id,
        status="answered",
        resolved_at=datetime.now(UTC),
    )
    brief = await scheduler.latest_thread_intake(str(thread_id), user_id=_USER_ID)
    assert brief is not None
    assert set(brief) == {
        "turn_id",
        "status",
        "intent",
        "brief",
        "missing_fields",
        "requested_at",
        "resolved_at",
    }
    assert brief["status"] == "answered"
    with pytest.raises(NotFoundException):  # 越权线程 → 404001
        await scheduler.latest_thread_intake(
            str(thread_id), user_id="00000000-0000-0000-0000-0000000000bb"
        )


# ---- regenerate travel 分支 ----


async def test_regenerate_travel_writes_overrides_and_seeds(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    cards_map = {"transport": {"transport": [{"trip_no": "G1"}]}}
    _seed(
        migrated_db,
        turn_id=turn_id,
        status="completed",
        travel_domain_cards=cards_map,
    )
    _seed_intake_row(migrated_db, turn_id=turn_id, status="answered")
    scheduler = _scheduler()
    result = await scheduler.regenerate_turn(
        str(turn_id), user_id=_USER_ID, intake_overrides={"destination": "苏州"}
    )
    assert result == {"turn_id": str(turn_id), "status": "running"}
    assert _turn_row(migrated_db, turn_id)["status"] == "running"
    row = _intake_row(migrated_db, turn_id)
    assert row["overrides"] == {"destination": "苏州"}
    # completed 轮 regenerate 不注 D1 种子（全量重跑——附 D1 建议钉法）
    assert turn_id not in scheduler._travel_replan_failed_seeds
    with pytest.raises(Exception):  # 并发双击/非终态再推 → 409006 族
        await scheduler.regenerate_turn(
            str(turn_id), user_id=_USER_ID, intake_overrides={}
        )


async def test_regenerate_failed_turn_seeds_d1(migrated_db: Any) -> None:
    turn_id = uuid.uuid4()
    cards_map = {"hotel": {"hotels": [{"name": "西湖国宾馆"}]}}
    _seed(
        migrated_db,
        turn_id=turn_id,
        status="failed",
        travel_domain_cards=cards_map,
    )
    _seed_intake_row(migrated_db, turn_id=turn_id, status="answered")
    scheduler = _scheduler()
    await scheduler.regenerate_turn(
        str(turn_id), user_id=_USER_ID, intake_overrides={}
    )
    assert str(turn_id) in scheduler._travel_replan_failed_seeds


async def test_regenerate_fast_with_key_conflicts(migrated_db: Any) -> None:
    """fast/deep 轮带 intake_overrides 键 → 409006（api.md:444 零新错误码）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, mode="fast", status="degraded")
    scheduler = _scheduler()
    with pytest.raises(Exception) as excinfo:
        await scheduler.regenerate_turn(
            str(turn_id), user_id=_USER_ID, intake_overrides={"origin": "上海"}
        )
    from app.exception import TurnNotRegenerableException

    assert isinstance(excinfo.value, TurnNotRegenerableException)


async def test_resume_turn_none_arms(migrated_db: Any) -> None:
    """resume 分派防御臂：canceled 轮 / intake 行非收口态 → None 零副作用。"""
    turn_canceled = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_canceled, status="canceled")
    _seed_approval_row(migrated_db, turn_id=turn_canceled, gate_payload=_trip_payload())
    assert await _scheduler().resume_turn(str(turn_canceled)) is None
    turn_pending_intake = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_pending_intake, status="running")
    _seed_intake_row(migrated_db, turn_id=turn_pending_intake, status="pending")
    assert await _scheduler().resume_turn(str(turn_pending_intake)) is None


def _thread_of(turn_id: uuid.UUID, info: Any) -> uuid.UUID:
    """turn→thread 反查（事件行 thread_id 列 NOT NULL 供料面）。"""
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT thread_id FROM turns WHERE id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
            return uuid.UUID(row[0]) if row else uuid.uuid4()
    finally:
        conn.close()


# ---- 评审修复轮补充面（P1-A/P1-D/P2-d/P2-h——钉定书 §五.1 双门事务面延伸）----


async def test_latest_thread_intake_normalizes_l0_brief(migrated_db: Any) -> None:
    """brief 契约形状归一（评审 P1-A——§2.16 读面）：l0/l1 内部 source 值 →
    extracted、confidence 内部键不出读面；**端点 500 面回归锁**——原始 l0 形态
    过 ThreadIntakeBrief（IntakeFieldValue.source Literal）校验必 ValidationError
    （GET /threads/{id}/intake 响应组装面），归一后校验必过。"""
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, thread_id=thread_id, status="completed")
    _seed_intake_row(
        migrated_db,
        turn_id=turn_id,
        status="answered",
        brief={
            "fields": {
                "origin": {"value": "上海", "confidence": 1.0, "source": "l0"},
                "budget": {"value": "5000", "confidence": 0.8, "source": "l1"},
            },
            "assumptions": [],
            "registry_version": "f6@test",
        },
        resolved_at=datetime.now(UTC),
    )
    scheduler = _scheduler()
    brief = await scheduler.latest_thread_intake(str(thread_id), user_id=_USER_ID)
    assert brief is not None
    fields = brief["brief"]["fields"]
    assert fields["origin"] == {"value": "上海", "source": "extracted"}
    assert fields["budget"] == {"value": "5000", "source": "extracted"}
    # REST 响应组装面（threads.py:190 model_validate）零 ValidationError——归一后
    # 契约 Literal 三值必过
    ThreadIntakeBrief.model_validate(brief)


async def test_trip_gate_prewrite_brief_row_and_rebuild_reads_it(
    migrated_db: Any, monkeypatch: Any
) -> None:
    """trip 门挂起前 brief 行预写（评审 P2-d——K7 挂门前时机）：零缺项直通轮在
    trip 门挂起时落 passthrough brief 行 → approve 重建链 `_resume_trip_approval_
    turn` 经行读 brief 不落空（plan 重建含 destination，不出 writer 兜底降级）。"""
    turn_id = uuid.uuid4()
    thread_id = _seed(migrated_db, turn_id=turn_id, status="running")
    scheduler = _scheduler()
    complete_brief = {
        "fields": {
            "origin": {"value": "上海", "source": "extracted"},
            "destination": {"value": "杭州", "source": "extracted"},
        },
        "assumptions": [],
        "registry_version": "f6@test",
        "complete": True,
        "intent": "new_trip",
    }
    ctx = _RunContext(turn_id=str(turn_id), thread_id=str(thread_id), user_id=_USER_ID)
    await scheduler._finish_trip_approval_awaiting(
        ctx,
        {
            "trip_gate_payload": _trip_payload(),
            "trip_gate_verdict": "conflict",
            "travel_brief": complete_brief,
        },
    )
    assert _turn_row(migrated_db, turn_id)["status"] == "awaiting_approval"
    row = _intake_row(migrated_db, turn_id)
    assert row is not None and row["status"] == "passthrough"
    assert row["brief"]["fields"]["destination"]["value"] == "杭州"
    # 模拟用户 approve 裁决落行（decide_approval 事务面单测已锁——此处只供重建链输入）
    conn = _connect(migrated_db)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE turn_approvals SET choice = 'approve', decided_by = 'user', "
                "status = 'approved', responded_at = now() WHERE turn_id = %s",
                (str(turn_id),),
            )
        conn.commit()
    finally:
        conn.close()
    # approve 重建链读行 brief（resume 注入 trip_rebuild.brief 非空）
    from sqlalchemy import select as sa_select

    async with get_session_factory()() as session:
        turn_orm = await session.get(Turn, turn_id)
        approval_orm = (
            await session.scalars(
                sa_select(TurnApproval).where(TurnApproval.turn_id == turn_id)
            )
        ).first()
    captured: dict[str, Any] = {}

    async def _capture_execute(turn: Any, *, resume: dict[str, Any] | None = None) -> None:
        captured["resume"] = resume

    monkeypatch.setattr(scheduler, "_execute_turn", _capture_execute)
    result = await scheduler._resume_trip_approval_turn(
        turn_orm, approval_orm, {}, awaiting_ms=0
    )
    assert result is not None and result["status"] == "running"
    brief_in = captured["resume"]["trip_rebuild"]["brief"]
    assert brief_in["fields"]["destination"]["value"] == "杭州"
    assert captured["resume"]["approval_choice"] == "approve"


async def test_default_ask_continue_assembly_wired(migrated_db: Any, monkeypatch: Any) -> None:
    """默认装配缝（评审 P1-D——钉定书 §四.4「集成装配随 B3 端点批接线」）：
    start_thread_scheduler 生产装配 provider 非恒 None；provider 读真偏好表
    （upsert true→True / 未写偏好→False）；偏好开启 → 挂起行 expires_at 非空 →
    到期扫描收口 assisted（PUT true 运行态消费链全通）。"""
    import app.services.turn_service as ts_module
    from app.services.preference_service import PreferenceService

    monkeypatch.setattr(ts_module, "_thread_scheduler", None)  # 用后还原（teardown）
    scheduler = ts_module.start_thread_scheduler(bus=EventBus())
    assert scheduler._ask_continue_provider is ts_module._default_ask_continue_provider
    async with get_session_factory()() as session:
        await PreferenceService(session).upsert_travel_intake_ask_continue(
            _USER_ID, True
        )
        # service 层只 flush 不 commit（BaseService 范式）——测试自持事务边界
        await session.commit()
    assert await scheduler._ask_continue_enabled(_USER_ID) is True
    # 运行态消费链：偏好开启 → 挂起行 expires_at 非空
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="running")
    timeout_s = scheduler._intake_ask_continue_timeout_s({})
    await scheduler.open_intake(
        str(turn_id),
        user_id=_USER_ID,
        intent="new_trip",
        brief={"fields": {}, "assumptions": [], "registry_version": "f6@test"},
        missing_fields=["destination"],
        expires_at=datetime.now(UTC) + timedelta(seconds=timeout_s),
    )
    assert _intake_row(migrated_db, turn_id)["expires_at"] is not None
    # 到期扫描（默认装配 provider 供料）→ assisted 收口
    collected = await scheduler.collect_expired_approvals(
        now=datetime.now(UTC) + timedelta(seconds=timeout_s + 5)
    )
    matched = [item for item in collected if item["turn_id"] == str(turn_id)]
    assert matched and matched[0]["on_timeout"] == "timeout_assist"
    assert _intake_row(migrated_db, turn_id)["status"] == "assisted"
    # 未写偏好的用户 → False（provider 读表判定面）
    assert (
        await scheduler._ask_continue_enabled("00000000-0000-0000-0000-0000000000bb")
        is False
    )


async def test_regenerate_overrides_out_of_domain_400001(migrated_db: Any) -> None:
    """overrides 键域校验（评审 P2-h——data-model §1.24 注册表子集不变式第二道）：
    域外键 → 400001（与 submit_intake 同面复用）；校验前置 → 轮状态零半开态。
    键域供料=挂起代次事件快照（intake_requested 事件 fields[]——零 AssetCenter
    依赖面）。"""
    turn_id = uuid.uuid4()
    _seed(migrated_db, turn_id=turn_id, status="completed")
    _seed_intake_row(migrated_db, turn_id=turn_id, status="answered")
    _seed_intake_requested_event(migrated_db, turn_id=turn_id)
    scheduler = _scheduler()
    with pytest.raises(BadRequestException):
        await scheduler.regenerate_turn(
            str(turn_id),
            user_id=_USER_ID,
            intake_overrides={"not_a_registry_key": "x"},
        )
    assert _turn_row(migrated_db, turn_id)["status"] == "completed"
    # 值类型非法同面（_validate_intake_payload 第二道——bool ∉ string|number|string[]）
    with pytest.raises(BadRequestException):
        await scheduler.regenerate_turn(
            str(turn_id), user_id=_USER_ID, intake_overrides={"destination": True}
        )
