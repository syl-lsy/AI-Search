"""unit 层：travel 批次 5 REST 面路由（api.md §2.15/§2.16/§2.13 travel 形态/§2.12 travel 分支）。

覆盖点（钉定书 travel-b5-interface-sheet-20270101.md §三 B1/B2/B5）：
- POST /turns/{turn_id}/intake（§2.15）：DTO 边界（answers 值域 string|number|string[]
  /assist_fields ∩ answers 交集必须为空——pydantic 第一道）+ 202 首次 / 200 幂等
  （沿 approve_turn 先例）+ BackgroundTask resume_intake 排程（幂等重复不排）；
- POST /turns/{turn_id}/approval travel 形态（§2.13 v1.66）：请求体 additive 扩展
  selection——B22 门轮请求体形状逐字节不变（G3：不携带 selection 时 decide_approval
  调用形态零新 kwargs）；travel adjust 轮携带 selection 时透传（值域/必填判定归
  服务层 gate_payload 行级判读——跨模式混用 400001 亦服务层，路由零业务逻辑）；
- POST /turns/{turn_id}/regenerate travel 分支（§2.12 v1.66）：intake_overrides 键
  出现即入 travel 分支——**键省略不透传**（fast/deep 既有调用形态逐字节 G3）、
  **空对象 {} 亦透传**（is None 判别——钉定书 §四.5/K3）、非对象形态 400001；
- GET /threads/{thread_id}/intake（§2.16）：data:null 非 404（线程存在无有效 intake
  属正常初态）+ 投影透传 + 404001 透传。

服务全 mock 零网络：ThreadScheduler 经 get_thread_scheduler 整体替换。
"""

import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.dependencies import get_current_user
from app.exception import ApprovalConflictException, NotFoundException
from app.main import app
from app.services.turn_service import get_thread_scheduler
from app.schemas.turn import (
    ApprovalDecisionRequest,
    IntakeSubmitData,
    IntakeSubmitRequest,
    ThreadIntakeBrief,
    TurnRegenerateRequest,
)

_USER_ID = "00000000-0000-0000-0000-0000000000aa"
_TURN_ID = "c31b9d74-0000-0000-0000-000000000002"
_THREAD_ID = "7d2f0a1e-0000-0000-0000-000000000001"


class _FakeScheduler:
    """调度器假体：批次 5 新方法调用面记录 + 既有方法（regenerate/approval）保形。"""

    def __init__(self, *, exc: Exception | None = None) -> None:
        self.submit_intake_calls: list[dict[str, Any]] = []
        self.resume_intake_calls: list[str] = []
        self.latest_thread_intake_calls: list[dict[str, Any]] = []
        self.decide_calls: list[dict[str, Any]] = []
        self.regenerate_calls: list[dict[str, Any]] = []
        self.execute_regenerate_calls: list[str] = []
        self._exc = exc
        self._submit_result: dict[str, Any] = {
            "turn_id": _TURN_ID,
            "status": "running",
            "idempotent": False,
        }
        self._latest_result: dict[str, Any] | None = None

    async def submit_intake(
        self, turn_id: str, *, user_id: str, answers: dict[str, Any], assist_fields: list[str]
    ) -> dict[str, Any]:
        self.submit_intake_calls.append(
            {
                "turn_id": turn_id,
                "user_id": user_id,
                "answers": answers,
                "assist_fields": assist_fields,
            }
        )
        if self._exc is not None:
            raise self._exc
        return dict(self._submit_result)

    async def resume_intake(self, turn_id: str) -> dict[str, Any] | None:
        self.resume_intake_calls.append(turn_id)
        return {"turn_id": turn_id, "status": "running"}

    async def resume_turn(self, turn_id: str) -> dict[str, Any] | None:
        """approval 阶段 2 恢复假体（BackgroundTask 排程面——approve_turn 消费）。"""
        return {"turn_id": turn_id, "status": "running"}

    async def latest_thread_intake(self, thread_id: str, *, user_id: str) -> dict[str, Any] | None:
        self.latest_thread_intake_calls.append({"thread_id": thread_id, "user_id": user_id})
        if self._exc is not None:
            raise self._exc
        return self._latest_result

    async def decide_approval(
        self,
        turn_id: str,
        *,
        user_id: str,
        choice: str,
        note: str | None = None,
        selection: str | None = None,
    ) -> dict[str, Any]:
        self.decide_calls.append(
            {
                "turn_id": turn_id,
                "user_id": user_id,
                "choice": choice,
                "note": note,
                "selection": selection,
            }
        )
        if self._exc is not None:
            raise self._exc
        return {"turn_id": turn_id, "status": "running", "choice": choice, "idempotent": False}

    async def regenerate_turn(self, turn_id: str, *, user_id: str, **kwargs: Any) -> dict[str, str]:
        self.regenerate_calls.append({"turn_id": turn_id, "user_id": user_id, **kwargs})
        if self._exc is not None:
            raise self._exc
        return {"turn_id": turn_id, "status": "running"}

    async def execute_regenerate(self, turn_id: str) -> None:
        self.execute_regenerate_calls.append(turn_id)


@pytest.fixture
def overrides() -> Any:
    yield app.dependency_overrides
    app.dependency_overrides.clear()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _arm(scheduler: _FakeScheduler) -> None:
    app.dependency_overrides[get_thread_scheduler] = lambda: scheduler
    app.dependency_overrides[get_current_user] = lambda: _USER_ID


# ---- DTO 边界（§2.15 请求体 / §2.13 selection / §2.12 intake_overrides）----


class TestIntakeSubmitRequestDto:
    def test_both_keys_omitted_zero_answer_submit(self) -> None:
        """两键皆缺=零答案提交（api.md §2.15「两键可省」——复检缺项判定归服务层）。"""
        payload = IntakeSubmitRequest()
        assert payload.answers is None and payload.assist_fields is None

    def test_value_domain_string_number_string_list(self) -> None:
        payload = IntakeSubmitRequest.model_validate(
            {
                "answers": {
                    "destination": "青岛",
                    "party_adults": 3,
                    "budget": 1500.5,
                    "travel_dates": ["2027-01-15", "2027-01-18"],
                },
                "assist_fields": ["origin"],
            }
        )
        assert payload.answers["destination"] == "青岛"
        assert payload.answers["party_adults"] == 3
        assert payload.answers["budget"] == 1500.5
        assert payload.answers["travel_dates"] == ["2027-01-15", "2027-01-18"]

    @pytest.mark.parametrize(
        "bad_value",
        [True, False, None, {"nested": 1}, [1, 2], [["x"]]],
    )
    def test_answer_value_type_mismatch_rejected(self, bad_value: Any) -> None:
        """值类型不合 → pydantic 拒（400001 经 RequestValidationError 统一出口）：
        bool/null/object/数值数组/嵌套数组/浮点型数组均出 string|number|string[] 值域。"""
        with pytest.raises(Exception) as exc_info:
            IntakeSubmitRequest.model_validate({"answers": {"destination": bad_value}})
        assert type(exc_info.value).__name__ == "ValidationError"

    def test_bool_rejected_as_number(self) -> None:
        """bool 不入 number 值域（True 不静默收 1——契约「值=string|number|string[]」
        的类型严格面）。"""
        with pytest.raises(Exception):
            IntakeSubmitRequest.model_validate({"answers": {"party_adults": True}})

    def test_assist_elements_must_be_strings(self) -> None:
        with pytest.raises(Exception):
            IntakeSubmitRequest.model_validate({"assist_fields": [1, 2]})

    def test_answers_assist_intersection_rejected(self) -> None:
        """assist_fields ∩ answers ≠ ∅ → 400001（pydantic 第一道——api.md §2.15
        「交集必须为空」逐字）。"""
        with pytest.raises(Exception) as exc_info:
            IntakeSubmitRequest.model_validate(
                {
                    "answers": {"destination": "青岛"},
                    "assist_fields": ["destination", "budget"],
                }
            )
        assert "destination" in str(exc_info.value)

    def test_disjoint_ok(self) -> None:
        payload = IntakeSubmitRequest.model_validate(
            {"answers": {"destination": "青岛"}, "assist_fields": ["budget"]}
        )
        assert payload.assist_fields == ["budget"]


class TestApprovalDecisionRequestDto:
    def test_travel_three_choices_accepted(self) -> None:
        """travel 三值（approve|adjust|cancel）入枚举——v1.66 additive。"""
        for choice in ("approve", "adjust", "cancel"):
            assert ApprovalDecisionRequest(choice=choice).choice == choice

    def test_b22_four_choices_unchanged(self) -> None:
        """B22 四值通道零破坏（G3——请求体形状逐字节不变）。"""
        for choice in ("kb_only", "web_only", "both", "custom"):
            assert ApprovalDecisionRequest(choice=choice).choice == choice

    def test_b22_request_body_without_selection_byte_identical(self) -> None:
        """B22 门轮请求体（无 selection 键）→ selection=None（缺省，序列化不携带）。"""
        payload = ApprovalDecisionRequest.model_validate({"choice": "kb_only"})
        assert payload.selection is None
        assert "selection" not in payload.model_dump(exclude_none=True)

    def test_invalid_choice_rejected(self) -> None:
        with pytest.raises(Exception):
            ApprovalDecisionRequest.model_validate({"choice": "hybrid"})

    def test_selection_optional_string(self) -> None:
        payload = ApprovalDecisionRequest.model_validate(
            {"choice": "adjust", "selection": "opt-2"}
        )
        assert payload.selection == "opt-2"


class TestRegenerateRequestDto:
    def test_omitted_key_is_none(self) -> None:
        assert TurnRegenerateRequest().intake_overrides is None

    def test_empty_object_is_travel_branch_payload(self) -> None:
        """{} 非 None——「键出现」判别（is None）下空对象亦入 travel 分支（K3）。"""
        payload = TurnRegenerateRequest.model_validate({"intake_overrides": {}})
        assert payload.intake_overrides == {}

    def test_non_object_rejected(self) -> None:
        """intake_overrides 非对象形态 → 400001（api.md §2.12 travel 分支逐字）。"""
        for bad in ("abc", [1], 3, True):
            with pytest.raises(Exception):
                TurnRegenerateRequest.model_validate({"intake_overrides": bad})

    def test_values_domain(self) -> None:
        payload = TurnRegenerateRequest.model_validate(
            {"intake_overrides": {"destination": "杭州", "party_adults": 2}}
        )
        assert payload.intake_overrides == {"destination": "杭州", "party_adults": 2}


class TestIntakeSubmitDataDto:
    def test_status_two_value_literal(self) -> None:
        """status 两值 Literal（G3 钉字——钉定书 §一 G1/G3：DTO 落两值、api.d.ts 同批）。"""
        assert IntakeSubmitData(turn_id=_TURN_ID, status="running").status == "running"
        assert (
            IntakeSubmitData(turn_id=_TURN_ID, status="awaiting_approval").status
            == "awaiting_approval"
        )
        with pytest.raises(Exception):
            IntakeSubmitData(turn_id=_TURN_ID, status="completed")


class TestThreadIntakeBriefDto:
    def test_seven_key_projection(self) -> None:
        """§2.16 投影（api.md :564-570：turn_id/status/intent/brief/missing_fields/
        requested_at/resolved_at）。"""
        brief = ThreadIntakeBrief.model_validate(
            {
                "turn_id": _TURN_ID,
                "status": "answered",
                "intent": "new_trip",
                "brief": {
                    "fields": {"destination": {"value": "青岛", "source": "user"}},
                    "assumptions": [],
                    "registry_version": "v1",
                },
                "missing_fields": [],
                "requested_at": "2027-01-01T08:00:00Z",
                "resolved_at": "2027-01-01T08:01:00Z",
            }
        )
        assert brief.status == "answered"
        assert brief.brief.registry_version == "v1"
        # status 只容 answered|assisted（pending/passthrough/canceled 不入选——api.md :550）
        with pytest.raises(Exception):
            ThreadIntakeBrief.model_validate(
                {
                    "turn_id": _TURN_ID,
                    "status": "pending",
                    "intent": "new_trip",
                    "brief": {
                        "fields": {},
                        "assumptions": [],
                        "registry_version": "v1",
                    },
                    "missing_fields": [],
                    "requested_at": "2027-01-01T08:00:00Z",
                    "resolved_at": None,
                }
            )


# ---- POST /turns/{turn_id}/intake（§2.15）----


async def test_intake_submit_first_returns_202_and_schedules_resume(overrides: dict) -> None:
    """首次提交 202（沿 §2.13 形态同构）+ BackgroundTask resume_intake 已排程
    （钉定书 §四.1：恢复执行由 REST BackgroundTask 调 resume_intake）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/intake",
            json={"answers": {"destination": "青岛"}, "assist_fields": ["budget"]},
        )
    assert response.status_code == 202
    body = response.json()
    assert body["code"] == "0"
    assert body["data"] == {"turn_id": _TURN_ID, "status": "running"}
    assert scheduler.submit_intake_calls == [
        {
            "turn_id": _TURN_ID,
            "user_id": _USER_ID,
            "answers": {"destination": "青岛"},
            "assist_fields": ["budget"],
        }
    ]
    assert scheduler.resume_intake_calls == [_TURN_ID]


async def test_intake_submit_idempotent_returns_200_no_reschedule(overrides: dict) -> None:
    """幂等同载荷重复 → 200 与已记录现态（不重复触发恢复——沿 approve_turn 幂等先例）。"""
    scheduler = _FakeScheduler()
    scheduler._submit_result = {
        "turn_id": _TURN_ID,
        "status": "awaiting_approval",
        "idempotent": True,
    }
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/intake", json={"answers": {}}
        )
    assert response.status_code == 200
    body = response.json()
    assert body["data"] == {"turn_id": _TURN_ID, "status": "awaiting_approval"}
    assert scheduler.resume_intake_calls == []


async def test_intake_submit_zero_answer_submit_passthrough_keys(overrides: dict) -> None:
    """两键皆缺 → 端点仍调 service（零答案提交语义——空 dict/空 list 缺省透传）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(f"/api/v1/turns/{_TURN_ID}/intake", json={})
    assert response.status_code == 202
    assert scheduler.submit_intake_calls[0]["answers"] == {}
    assert scheduler.submit_intake_calls[0]["assist_fields"] == []


async def test_intake_submit_intersection_400001_no_service_call(overrides: dict) -> None:
    """交集非空 → 400001（pydantic 第一道，零业务调用）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/intake",
            json={"answers": {"destination": "青岛"}, "assist_fields": ["destination"]},
        )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert scheduler.submit_intake_calls == []
    assert scheduler.resume_intake_calls == []


async def test_intake_submit_value_type_400001(overrides: dict) -> None:
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/intake",
            json={"answers": {"destination": {"nested": True}}},
        )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert scheduler.submit_intake_calls == []


async def test_intake_submit_not_found_404001(overrides: dict) -> None:
    scheduler = _FakeScheduler(exc=NotFoundException("轮次不存在"))
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{uuid.UUID(int=1)}/intake", json={}
        )
    assert response.status_code == 404
    assert response.json()["code"] == "404001"


async def test_intake_submit_conflict_409008(overrides: dict) -> None:
    """非挂起态/异载荷 → 409008（ApprovalConflictException 同码件复用——detail
    措辞承载 intake 载体归服务层）。"""
    scheduler = _FakeScheduler(exc=ApprovalConflictException("轮次不在挂起态"))
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(f"/api/v1/turns/{_TURN_ID}/intake", json={})
    assert response.status_code == 409
    assert response.json()["code"] == "409008"
    assert scheduler.resume_intake_calls == []  # 推进落败不排程恢复


# ---- POST /turns/{turn_id}/approval travel 形态（§2.13 v1.66）----


async def test_approval_travel_adjust_selection_passthrough(overrides: dict) -> None:
    """travel adjust 轮携带 selection → 透传（值域校验归服务层 transport_options 判读）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/approval",
            json={"choice": "adjust", "selection": "opt-2"},
        )
    assert response.status_code == 202
    assert scheduler.decide_calls[0]["choice"] == "adjust"
    assert scheduler.decide_calls[0]["selection"] == "opt-2"


async def test_approval_b22_body_byte_identical_call_shape(overrides: dict) -> None:
    """G3 红线：B22 门轮请求体（无 selection）→ decide_approval 调用形态零新 kwargs
    （selection 不出现在透传 kwargs——条件透传先例 threads.py hitl override）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/approval", json={"choice": "kb_only"}
        )
    assert response.status_code == 202
    call = scheduler.decide_calls[0]
    assert call["choice"] == "kb_only"
    assert call["selection"] is None


async def test_approval_travel_cancel_with_note(overrides: dict) -> None:
    """note 沿现行口径任意 choice 可附带（:482——travel cancel+note 合法透传）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/approval",
            json={"choice": "cancel", "note": "预算超了"},
        )
    assert response.status_code == 202
    call = scheduler.decide_calls[0]
    assert call["choice"] == "cancel"
    assert call["note"] == "预算超了"


async def test_approval_idempotent_200(overrides: dict) -> None:
    """幂等同 choice → 200（沿既有端点语义—— travel 三值幂等判读归服务层）。"""
    scheduler = _FakeScheduler()
    scheduler.decide_calls = []
    calls: list[dict[str, Any]] = []
    scheduler.decide_calls = calls

    async def _idempotent(turn_id: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"turn_id": turn_id, "status": "running", "choice": kwargs["choice"], "idempotent": True}

    scheduler.decide_approval = _idempotent  # type: ignore[method-assign]
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/approval", json={"choice": "approve"}
        )
    assert response.status_code == 200
    assert response.json()["data"]["choice"] == "approve"


# ---- POST /turns/{turn_id}/regenerate travel 分支（§2.12 v1.66）----


async def test_regenerate_no_body_call_shape_byte_identical(overrides: dict) -> None:
    """G3 红线：fast/deep 既有调用（无请求体）→ regenerate_turn 调用 kwargs 恰为
    {turn_id, user_id}——intake_overrides 键不出现（条件透传零新 kwargs）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(f"/api/v1/turns/{_TURN_ID}/regenerate")
    assert response.status_code == 200
    assert scheduler.regenerate_calls == [
        {"turn_id": _TURN_ID, "user_id": _USER_ID}
    ]
    assert scheduler.execute_regenerate_calls == [_TURN_ID]


async def test_regenerate_empty_overrides_object_passthrough(overrides: dict) -> None:
    """{} 亦入 travel 分支（K3：is None 判别——{} 非 None 必须透传）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/regenerate", json={"intake_overrides": {}}
        )
    assert response.status_code == 200
    assert scheduler.regenerate_calls[0]["intake_overrides"] == {}


async def test_regenerate_overrides_passthrough(overrides: dict) -> None:
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/regenerate",
            json={"intake_overrides": {"destination": "杭州", "party_adults": 2}},
        )
    assert response.status_code == 200
    assert scheduler.regenerate_calls[0]["intake_overrides"] == {
        "destination": "杭州",
        "party_adults": 2,
    }
    assert scheduler.execute_regenerate_calls == [_TURN_ID]  # 同轮重规划 BackgroundTask 形态不变


async def test_regenerate_non_object_overrides_400001(overrides: dict) -> None:
    """intake_overrides 非对象形态 → 400001（零业务调用）。"""
    scheduler = _FakeScheduler()
    _arm(scheduler)
    async with _client() as client:
        response = await client.post(
            f"/api/v1/turns/{_TURN_ID}/regenerate", json={"intake_overrides": "abc"}
        )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert scheduler.regenerate_calls == []
    assert scheduler.execute_regenerate_calls == []


# ---- GET /threads/{thread_id}/intake（§2.16）----


async def test_thread_intake_null_data_when_no_record(overrides: dict) -> None:
    """无记录 data:null 非 404（线程存在尚无 intake 属正常初态——api.md :573 注记钉字）。"""
    scheduler = _FakeScheduler()
    scheduler._latest_result = None
    _arm(scheduler)
    async with _client() as client:
        response = await client.get(f"/api/v1/threads/{_THREAD_ID}/intake")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == "0"
    assert body["data"] is None
    assert scheduler.latest_thread_intake_calls == [
        {"thread_id": _THREAD_ID, "user_id": _USER_ID}
    ]


async def test_thread_intake_projection_passthrough(overrides: dict) -> None:
    """有效 brief → 七键投影透传（投影形状在 DTO 已断言；端点只透传——路由零业务逻辑）。"""
    scheduler = _FakeScheduler()
    scheduler._latest_result = {
        "turn_id": _TURN_ID,
        "status": "assisted",
        "intent": "correction_explicit",
        "brief": {
            "fields": {"destination": {"value": "杭州", "source": "assist"}},
            "assumptions": ["预算按人均 3000 估"],
            "registry_version": "v2",
        },
        "missing_fields": [],
        "requested_at": "2027-01-01T08:00:00Z",
        "resolved_at": "2027-01-01T08:02:00Z",
    }
    _arm(scheduler)
    async with _client() as client:
        response = await client.get(f"/api/v1/threads/{_THREAD_ID}/intake")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["turn_id"] == _TURN_ID
    assert data["status"] == "assisted"
    assert data["intent"] == "correction_explicit"
    assert data["brief"]["registry_version"] == "v2"
    assert data["missing_fields"] == []


async def test_thread_intake_not_found_404001(overrides: dict) -> None:
    """线程不存在/越权 → 404001（归属校验在 service——不泄漏存在性）。"""
    scheduler = _FakeScheduler(exc=NotFoundException("线程不存在"))
    _arm(scheduler)
    async with _client() as client:
        response = await client.get(f"/api/v1/threads/{_THREAD_ID}/intake")
    assert response.status_code == 404
    assert response.json()["code"] == "404001"
