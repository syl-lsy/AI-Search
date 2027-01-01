"""unit 层：travel 批次 5 双门服务纯逻辑面——R30 分派表 / 跨模式 choice 矩阵 /
intake 提交校验 / 域卡 map→list 转换 / 偏好判据。

契约锚点（钉定书 §四.1/§四.3/§四.6；api.md §2.13/§2.15/§2.16）：
- R30 kind/schema_version 分派表（K5 第一优先实现缝）：v1 无 kind→KB 形态既有路径；
  v2+kind=trip_approval→travel 路径；未知组合→读不懂不猜（_fail_resumed_payload）；
- 跨模式混用一律 400001（api.md:482）：KB 门轮（kind=None）提交 travel 三值、
  travel 门轮提交 B22 四值同落本码；adjust→selection 必填∧∈transport_options 域；
  approve|cancel 携带 selection→400001；
- intake 提交校验（服务层第二道）：键域 ⊆ 注册表代次键集/值类型 string|number|
  string[]/两键集交集必须空；幂等判读=brief 同源重建比较；
- K9 双形状：DB 列=按域 map、state 键=list[dict]（条目带 domain 键）——读侧
  map→list 转换注入（形状有意不同，防同形状误读）。
"""

from typing import Any

import pytest

from app.db.models.approval import (
    GATE_PAYLOAD_SCHEMA_VERSION,
    TRIP_GATE_PAYLOAD_SCHEMA_VERSION,
)
from app.exception import BadRequestException
from app.services.turn_service import (
    _classify_resume_payload,
    _classify_repeat_decision,
    _contract_intake_brief,
    _intake_submission_matches_brief,
    _normalize_intake_value,
    _resolve_gate_kind,
    _validate_intake_payload,
    _validate_travel_decision,
    domain_cards_map_to_list,
)
from app.agent.nodes.travel_intake import build_assist_brief


# ---- R30 分派表（K5）----


class TestClassifyResumePayload:
    def test_v1_no_kind_is_kb(self) -> None:
        payload = {"schema_version": GATE_PAYLOAD_SCHEMA_VERSION, "rewritten_queries": []}
        assert _classify_resume_payload(payload) == "kb"

    def test_v2_trip_approval_is_travel(self) -> None:
        payload = {
            "schema_version": TRIP_GATE_PAYLOAD_SCHEMA_VERSION,
            "kind": "trip_approval",
            "conflicts": [],
        }
        assert _classify_resume_payload(payload) == "trip_approval"

    def test_unknown_kind_is_unreadable(self) -> None:
        payload = {"schema_version": 2, "kind": "bogus_kind"}
        assert _classify_resume_payload(payload) == "unknown"

    def test_unknown_version_is_unreadable(self) -> None:
        payload = {"schema_version": 99, "kind": "trip_approval"}
        assert _classify_resume_payload(payload) == "unknown"

    def test_v2_without_kind_is_unreadable(self) -> None:
        payload = {"schema_version": 2}
        assert _classify_resume_payload(payload) == "unknown"

    def test_kb_audit_form_is_unreadable(self) -> None:
        """v1.24 审计形态（form="audit"）永不进恢复读取面——防御臂保留（:2682）。"""
        payload = {"schema_version": 1, "form": "audit"}
        assert _classify_resume_payload(payload) == "unknown"


def test_resolve_gate_kind_row_level() -> None:
    """K6 行级判据载体=审批行 gate_payload.kind；None=B22 KB 形态。"""
    assert _resolve_gate_kind(None) == "kb"
    assert _resolve_gate_kind({"schema_version": 1}) == "kb"
    assert _resolve_gate_kind({"kind": "trip_approval"}) == "trip_approval"
    assert _resolve_gate_kind("not-mapping") == "kb"
    assert _resolve_gate_kind({"kind": "bogus"}) == "unknown"


# ---- 跨模式 choice×selection 矩阵（api.md:482 逐字）----


class TestValidateTravelDecision:
    def test_kb_row_travel_choice_rejected(self) -> None:
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="kb", choice="approve", selection=None, gate_payload=None
            )

    def test_kb_row_selection_rejected(self) -> None:
        """KB 门轮携带 selection→400001（B22 门轮请求体形状逐字节不变）。"""
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="kb", choice="kb_only", selection="opt-1", gate_payload=None
            )

    def test_travel_row_b22_choice_rejected(self) -> None:
        payload = {"kind": "trip_approval", "transport_options": []}
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="trip_approval", choice="kb_only", selection=None, gate_payload=payload
            )

    def test_travel_row_unknown_choice_rejected(self) -> None:
        payload = {"kind": "trip_approval"}
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="trip_approval", choice="web_only", selection=None, gate_payload=payload
            )

    def test_adjust_requires_selection(self) -> None:
        payload = {"kind": "trip_approval", "transport_options": [{"option_id": "opt-1"}]}
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="trip_approval", choice="adjust", selection=None, gate_payload=payload
            )

    def test_adjust_selection_out_of_domain_rejected(self) -> None:
        payload = {"kind": "trip_approval", "transport_options": [{"option_id": "opt-1"}]}
        with pytest.raises(BadRequestException):
            _validate_travel_decision(
                gate_kind="trip_approval", choice="adjust", selection="opt-9", gate_payload=payload
            )

    def test_adjust_valid_selection_passes(self) -> None:
        payload = {"kind": "trip_approval", "transport_options": [{"option_id": "opt-1"}]}
        assert (
            _validate_travel_decision(
                gate_kind="trip_approval", choice="adjust", selection="opt-1", gate_payload=payload
            )
            is None
        )

    def test_approve_cancel_with_selection_rejected(self) -> None:
        payload = {"kind": "trip_approval"}
        for choice in ("approve", "cancel"):
            with pytest.raises(BadRequestException):
                _validate_travel_decision(
                    gate_kind="trip_approval", choice=choice, selection="opt-1", gate_payload=payload
                )

    def test_travel_three_values_pass_without_selection(self) -> None:
        payload = {"kind": "trip_approval"}
        for choice in ("approve", "cancel"):
            assert (
                _validate_travel_decision(
                    gate_kind="trip_approval", choice=choice, selection=None, gate_payload=payload
                )
                is None
            )


def test_repeat_decision_travel_choice_equality() -> None:
    """幂等判读扩 travel 三值按 choice 等值、selection 不参与（契约「同 choice」逐字）。"""
    assert (
        _classify_repeat_decision(
            recorded_status="approved",
            recorded_choice="approve",
            recorded_decided_by="user",
            submitted_choice="approve",
        )
        == "idempotent"
    )
    assert (
        _classify_repeat_decision(
            recorded_status="approved",
            recorded_choice="adjust",
            recorded_decided_by="user",
            submitted_choice="approve",
        )
        == "conflict"
    )
    # 超时收口（choice=cancel/decided_by=timeout）后人为裁决 → conflict
    assert (
        _classify_repeat_decision(
            recorded_status="canceled",
            recorded_choice="cancel",
            recorded_decided_by="timeout",
            submitted_choice="cancel",
        )
        == "conflict"
    )


# ---- intake 提交校验（服务层第二道）----


class TestValidateIntakePayload:
    KEY_DOMAIN = {"origin", "destination", "travel_dates", "budget", "party_size"}

    def test_key_out_of_domain_rejected(self) -> None:
        with pytest.raises(BadRequestException):
            _validate_intake_payload(
                answers={"visa_extra": "x"}, assist_fields=[], key_domain=self.KEY_DOMAIN
            )

    def test_value_type_rejected(self) -> None:
        with pytest.raises(BadRequestException):
            _validate_intake_payload(
                answers={"origin": {"nested": True}}, assist_fields=[], key_domain=self.KEY_DOMAIN
            )

    def test_intersection_rejected(self) -> None:
        with pytest.raises(BadRequestException):
            _validate_intake_payload(
                answers={"origin": "上海"},
                assist_fields=["origin"],
                key_domain=self.KEY_DOMAIN,
            )

    def test_valid_payload_passes_and_normalizes(self) -> None:
        answers, assist = _validate_intake_payload(
            answers={"origin": "上海", "party_size": 3, "travel_dates": ["5-1", "5-3"]},
            assist_fields=["budget"],
            key_domain=self.KEY_DOMAIN,
        )
        # number 归一 str（brief.fields 值形态 string 主导——幂等比较同面）
        assert answers["party_size"] == "3"
        assert answers["origin"] == "上海"
        assert answers["travel_dates"] == ["5-1", "5-3"]
        assert assist == ["budget"]

    def test_bool_value_rejected(self) -> None:
        """bool 不入 number 域（Strict 三值拒 lax——pydantic 同构服务层防线）。"""
        with pytest.raises(BadRequestException):
            _validate_intake_payload(
                answers={"party_size": True}, assist_fields=[], key_domain=self.KEY_DOMAIN
            )


def test_normalize_intake_value() -> None:
    assert _normalize_intake_value("上海") == "上海"
    assert _normalize_intake_value(3) == "3"
    assert _normalize_intake_value(1.5) == "1.5"
    assert _normalize_intake_value(["a", "b"]) == ["a", "b"]


def test_intake_submission_matches_brief_idempotency() -> None:
    brief = {
        "fields": {
            "origin": {"value": "上海", "source": "user"},
            "budget": {"value": "（帮我建议：系统兜底，待你确认调整）", "source": "assist"},
        }
    }
    assert _intake_submission_matches_brief(
        answers={"origin": "上海"}, assist_fields=["budget"], brief=brief
    )
    assert not _intake_submission_matches_brief(
        answers={"origin": "北京"}, assist_fields=["budget"], brief=brief
    )
    assert not _intake_submission_matches_brief(
        answers={"origin": "上海"}, assist_fields=["travel_dates"], brief=brief
    )


def test_intake_submission_matches_brief_empty_payload_is_different_payload() -> None:
    """空载荷（两键皆缺）恒异载荷（评审 P2-c——api.md §2.15「异载荷→409008」）：
    已收口行（原始载荷非空）收到空载荷重复提交不判同载荷幂等，两循环零迭代的
    恒真路径必须封死；返回 False → submit_intake 走 409008 冲突面。"""
    brief = {
        "fields": {
            "origin": {"value": "上海", "source": "user"},
            "destination": {"value": "杭州", "source": "assist"},
        }
    }
    assert not _intake_submission_matches_brief(
        answers={}, assist_fields=[], brief=brief
    )
    # 恒真路径封死与 brief 形状无关（fields 缺席同样 False——既有防御保留）
    assert not _intake_submission_matches_brief(answers={}, assist_fields=[], brief={})


def test_contract_intake_brief_normalizes_l0_l1_and_strips_confidence() -> None:
    """brief 契约形状归一（评审 P1-A——data-model §1.24 fields 条目 {value, source}
    两键同形面）：source 内部值 l0/l1 → extracted、confidence 内部键剥离；
    user/assist 原样保留；非 Mapping 条目/非 Mapping brief 防御透传。"""
    raw = {
        "fields": {
            "origin": {"value": "上海", "confidence": 1.0, "source": "l0"},
            "budget": {"value": "5000", "confidence": 0.8, "source": "l1"},
            "travel_dates": {"value": "5月1日", "source": "user"},
            "pace": {"value": "轻松", "source": "assist"},
            "weird": "not-a-mapping",
        },
        "assumptions": ["假设 A"],
        "registry_version": "f20@cafe",
    }
    out = _contract_intake_brief(raw)
    assert out["fields"]["origin"] == {"value": "上海", "source": "extracted"}
    assert out["fields"]["budget"] == {"value": "5000", "source": "extracted"}
    assert out["fields"]["travel_dates"] == {"value": "5月1日", "source": "user"}
    assert out["fields"]["pace"] == {"value": "轻松", "source": "assist"}
    assert out["fields"]["weird"] == "not-a-mapping"
    assert out["assumptions"] == ["假设 A"]
    assert out["registry_version"] == "f20@cafe"
    # 非 Mapping brief / None 防御面
    assert _contract_intake_brief(None) == {}
    assert _contract_intake_brief("not-mapping") == {}
    # 原 brief 未被原地修改（浅拷贝面——fields 换新 dict）
    assert raw["fields"]["origin"]["source"] == "l0"


# ---- K9 双形状转换（map→list）----


class TestDomainCardsMapToList:
    def test_map_to_list_conversion(self) -> None:
        cards_map = {
            "transport": {"transport": [{"trip_no": "G7301"}]},
            "hotel": {"hotels": [{"name": "西湖国宾馆"}]},
            # attraction/dining 缺席=缺失域（重派）
        }
        entries = domain_cards_map_to_list(cards_map)
        assert [e["domain"] for e in entries] == ["transport", "hotel"]
        assert all(e["status"] == "ok" for e in entries)
        assert entries[0]["card"] == {"transport": [{"trip_no": "G7301"}]}

    def test_empty_or_malformed_map(self) -> None:
        assert domain_cards_map_to_list(None) == []
        assert domain_cards_map_to_list({}) == []
        assert domain_cards_map_to_list({"transport": "not-mapping"}) == []
        # 空域（{}）不计在档（缺失域重派）
        assert domain_cards_map_to_list({"hotel": {}}) == []


# ---- OQ-14：偏好开启/关闭判据的 assist 事件 brief（service 同源消费）----


def test_timeout_assist_event_brief_shares_node_helper() -> None:
    """collect timeout_assist 事件 brief 与节点复检共用 build_assist_brief（防两源漂移）。"""
    brief = {"fields": {"destination": {"value": "杭州", "source": "extracted"}}, "assumptions": []}
    filled = build_assist_brief(brief, ["origin", "destination"])
    assert filled["fields"]["origin"]["source"] == "assist"
    # 已有 destination 条目原样保留（extracted 来源不被覆盖）；assist 补面只跳过
    # 「无值的 destination 键」（不可假设）——build_assist_brief 对在档条目零触碰
    assert filled["fields"]["destination"] == {"value": "杭州", "source": "extracted"}
    assert filled["assumptions"]
