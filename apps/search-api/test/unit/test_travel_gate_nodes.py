"""unit 层：travel 批次 5 双门节点链路——intake 挂起判定 / trip_approval 挂门载荷 /
图条件入口与三叉路由 / OQ-16 域卡注入分区。

契约锚点（钉定书 docs/research/travel-b5-interface-sheet-20270101.md §三 A1~A5）：
- intake 门：tier1 缺 + 执行面在场 → intake_action="await" + intake_requested 载荷
  （api.md §7.2 fields[] 条目形状）；关闸/无执行面=批次 2 直通退化（G3——
  test_travel_stub_graphs 零改动保持绿的承载缝）；复检（intake_resume 在场）
  过门→续跑 / 仍缺→再挂 / timeout_assist 目的地空→「缺目的地未规划」completed
  收尾（不重问不死循环不置 degraded——OQ-14/G2 实施批评审钉字落地面）；
- trip_approval 门：route_after_conflict 三叉（回路不动｜未解 hard→挂点｜writer）；
  挂门载荷 {schema_version:2, kind:"trip_approval", conflicts, budget_overage,
  transport_options} + verdict 触发源（budget=r6 非 fixable／conflict=round≥3 hard
  未解／transport=多解 MVP 不可达空转零键）；
- OQ-16 读侧：travel_domain_cards 注入（list 形态条目带 domain 键）→ 只重派缺失域；
- 图：START 条件入口 route_by_travel_resume（先例 kb_gate.route_by_approval）+
  intake_wait/trip_approval_wait 空操作终结节点。
"""

from typing import Any

import pytest
from langgraph.graph import END

from app.agent.graphs.travel import (
    intake_wait,
    route_by_travel_resume,
    trip_approval_wait,
)
from app.agent.nodes.travel_conflict import (
    CONFLICT_LOOP_MAX,
    assemble_trip_gate_payload,
    route_after_conflict,
    trip_gate_verdict_of,
)
from app.agent.nodes.travel_intake import (
    ASSIST_ASSUMPTION_MARKER,
    MISSING_DESTINATION_WRAPUP_MD,
    build_assist_brief,
    build_intake_requested_payload,
    registry_version_of,
    route_after_intake,
    travel_intake,
)
from app.agent.tools.registry import SearchChain


# ---- 内联 helper（unit 层无共享 helper 模块惯例——本文件自持）----


def _boom_light_model(*_a: Any, **_k: Any) -> Any:
    """L1 缝假体（unit 零网络铁律 4）：build_light_model 假体化——ainvoke 抛错 =
    节点 except 回落 L0 直通。所有走 L1 缝的用例必须 patch（漏 patch 无凭证环境
    真触 build_light_model 会 OpenAIError、有凭证环境会真实外呼——评审 P1）。"""

    class _Chain:
        def with_structured_output(self, *_a: Any, **_k: Any) -> "_Chain":
            return self

        async def ainvoke(self, *_a: Any, **_k: Any) -> None:
            raise RuntimeError("no llm in unit")

    return _Chain()


def tier1_registry() -> list[dict[str, Any]]:
    """DEFAULT_INTAKE_FIELDS 五个 tier1 键的最小注册表镜像。"""
    return [
        {"key": "origin", "tier": 1},
        {"key": "destination", "tier": 1},
        {"key": "travel_dates", "tier": 1},
        {"key": "duration_days", "tier": 1},
        {"key": "party_size", "tier": 1},
        {"key": "budget", "tier": 1},
    ]


def execution_config() -> dict[str, Any]:
    """执行面在场缝（真件判定=configurable.search_chain 为 SearchChain）。"""
    return {
        "configurable": {
            "search_chain": SearchChain(
                sources=["tavily"], backup=None, degraded=False, detail="tavily"
            )
        }
    }


def hard_finding(rule_id: str, *, fixable: bool = True) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "severity": "hard",
        "entities": ["day:2027-01-01"],
        "suggestion": "建议修复",
        "fixable": fixable,
    }


# ---- intake 门：载荷组装纯函数 ----


class TestIntakeRequestedPayload:
    def test_payload_shape_matches_contract_7_2(self) -> None:
        """fields[] 条目 {key, tier, type, required, value?, source?}——缺项条目
        省略两键（键可省沿 v1.12 先例）；registry_version 与 brief 同源。"""
        registry = tier1_registry()
        brief = {
            "intent": "new_trip",
            "fields": {"origin": {"value": "上海", "confidence": 1.0, "source": "l0"}},
            "missing_fields": ["destination"],
            "complete": False,
            "registry_version": registry_version_of(registry),
        }
        payload = build_intake_requested_payload(
            fields_registry=registry, brief=brief, missing_fields=["destination"]
        )
        assert payload["missing_fields"] == ["destination"]
        assert payload["registry_version"] == brief["registry_version"]
        assert "expires_at" not in payload  # 偏好关闭缺省键省略
        by_key = {entry["key"]: entry for entry in payload["fields"]}
        assert set(by_key) == {f["key"] for f in registry}
        origin = by_key["origin"]
        assert origin["value"] == "上海" and origin["source"] == "extracted"
        destination = by_key["destination"]
        assert "value" not in destination and "source" not in destination
        assert destination["required"] is True

    def test_expires_at_carried_when_preference_enabled(self) -> None:
        registry = tier1_registry()
        payload = build_intake_requested_payload(
            fields_registry=registry,
            brief={"fields": {}, "missing_fields": ["origin"], "registry_version": "x"},
            missing_fields=["origin"],
            expires_at="2027-01-01T00:05:00Z",
        )
        assert payload["expires_at"] == "2027-01-01T00:05:00Z"


class TestRegistryVersion:
    def test_version_stable_per_content_and_sensitive_to_change(self) -> None:
        registry = tier1_registry()
        assert registry_version_of(registry) == registry_version_of(registry)
        drifted = registry + [{"key": "visa_extra", "tier": 2}]
        assert registry_version_of(drifted) != registry_version_of(registry)


# ---- intake 门：assist 兜底 brief（OQ-14 超时收尾共享面——service 事件同源）----


class TestAssistBrief:
    def test_assist_fill_marks_missing_tier1_except_destination(self) -> None:
        brief = {
            "intent": "new_trip",
            "fields": {
                "destination": {"value": "杭州", "source": "extracted"},
            },
            "assumptions": [],
            "registry_version": "v1",
        }
        merged = build_assist_brief(brief, ["origin", "travel_dates", "budget"])
        assert merged["fields"]["origin"]["source"] == "assist"
        assert merged["fields"]["destination"]["source"] == "extracted"
        assert merged["assumptions"], "assumptions 醒目标注必须出现"
        assert any(ASSIST_ASSUMPTION_MARKER in a for a in merged["assumptions"])

    def test_destination_not_assumed(self) -> None:
        """目的地为空不可假设——assist 填充面跳过 destination 键（OQ-14 红线）。"""
        merged = build_assist_brief(
            {"fields": {}, "assumptions": [], "registry_version": "v1"},
            ["destination", "origin"],
        )
        assert "destination" not in merged["fields"]
        assert merged["fields"]["origin"]["source"] == "assist"


# ---- intake 门：节点挂起判定（执行面缝）----


@pytest.fixture(autouse=True)
def _patch_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    """非 real_emit 测试统一 patch 节点内 emit_stage（节点直调无 runnable 上下文
    ——test_travel_intake_node.py:108 同款先例）。"""
    monkeypatch.setattr(
        "app.agent.nodes.travel_intake.emit_stage", lambda key, status, **_: None
    )
    monkeypatch.setattr(
        "app.agent.nodes.travel_conflict.emit_stage", lambda key, status, **_: None
    )


class TestTravelIntakeSuspension:
    @pytest.mark.asyncio
    async def test_tier1_missing_with_surface_sets_await_and_payload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """tier1 缺 + 执行面在场 → intake_action=await + intake_requested 载荷。"""
        # L1 失败兜底（确定性——防真 light 模型外呼；ainvoke 抛错→节点回落 L0 空
        # =全 tier1 缺；build_light_model 在 try 外，故假体抛点在 ainvoke）
        monkeypatch.setattr(
            "app.agent.nodes.travel_intake.build_light_model",
            _boom_light_model,
        )
        state: dict[str, Any] = {
            "query": "想去玩几天",  # L0 零命中——tier1 全缺
            "spec": {"travel": {"enabled": True}},
            "turn_id": "t",
            "thread_id": "th",
            "user_id": "u",
        }
        config = execution_config()
        update = await travel_intake(state, config)
        assert update["intake_action"] == "await"
        payload = update["intake_requested"]
        assert payload["missing_fields"]  # tier1 缺项清单非空
        assert payload["registry_version"]
        assert update["travel_brief"]["complete"] is False
        assert "answer_md" not in update

    @pytest.mark.asyncio
    async def test_tier1_missing_without_surface_keeps_passthrough_g3(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """关闸/无执行面=批次 2 直通退化（G3）：无 intake_action 键、轮照常下传。

        unit 零网络（铁律 4）：query「想去玩几天」L0 零命中 → tier1 缺会走 L1 缝——
        build_light_model 必须假体化（评审 P1：漏 patch 会真触 build_light_model，
        无凭证环境 OpenAIError、有凭证环境真实 LLM 外呼；上例 _BoomChain 同款先例
        ——ainvoke 抛错 → 节点回落 L0 直通，本用例断言面不变）。"""
        monkeypatch.setattr(
            "app.agent.nodes.travel_intake.build_light_model",
            _boom_light_model,
        )
        state: dict[str, Any] = {
            "query": "想去玩几天",
            "spec": {"travel": {"enabled": True}},
            "turn_id": "t",
            "thread_id": "th",
            "user_id": "u",
        }
        update = await travel_intake(state, None)
        assert "intake_action" not in update
        assert "intake_requested" not in update
        assert update["travel_brief"]["complete"] is False

    @pytest.mark.asyncio
    async def test_tier1_complete_with_surface_no_suspension(self) -> None:
        """L0 全命中（免 L1）→ 齐备直通——零挂起键。"""
        state: dict[str, Any] = {
            "query": "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元",
            "spec": {"travel": {"enabled": True}},
            "turn_id": "t",
            "thread_id": "th",
            "user_id": "u",
        }
        update = await travel_intake(state, execution_config())
        assert "intake_action" not in update
        assert update["travel_brief"]["complete"] is True
        # 落库形态必带 registry_version（ARCH §4.4 批次 5 登记注）
        assert update["travel_brief"]["registry_version"]


# ---- intake 门：复检（intake_resume）三臂 ----


def _resume_state(
    fields: dict[str, Any], *, timeout_assist: bool = False, **extra: Any
) -> dict[str, Any]:
    registry = tier1_registry()
    return {
        "query": "想去玩",
        "spec": {"travel": {"enabled": True}},
        "turn_id": "t",
        "thread_id": "th",
        "user_id": "u",
        "travel_brief": {
            "intent": "new_trip",
            "fields": dict(fields),
            "assumptions": [],
            "registry_version": registry_version_of(registry),
        },
        "intake_resume": {
            "registry_fields": registry,
            "timeout_assist": timeout_assist,
            **extra,
        },
    }


class TestIntakeRecheck:
    @pytest.mark.asyncio
    async def test_recheck_pass_gate_proceeds_without_resuspend(self) -> None:
        """复检过门：tier1 齐 → 无挂起键 → route 过门进 orchestrate。"""
        fields = {
            "origin": {"value": "上海", "source": "user"},
            "destination": {"value": "杭州", "source": "user"},
            "travel_dates": {"value": "2027-05-01~05-03", "source": "user"},
            "duration_days": {"value": "3", "source": "user"},
            "party_size": {"value": "2", "source": "user"},
            "budget": {"value": "5000元", "source": "user"},
        }
        update = await travel_intake(_resume_state(fields), execution_config())
        assert "intake_action" not in update
        assert update["travel_brief"]["complete"] is True

    @pytest.mark.asyncio
    async def test_recheck_still_missing_resuspends(self) -> None:
        """提交后仍缺硬必答 → 再挂 intake_requested（行回 pending 重置——api.md
        §2.15 复检语义；重问由用户提交驱动，非死循环）。"""
        fields = {"origin": {"value": "上海", "source": "user"}}
        update = await travel_intake(_resume_state(fields), execution_config())
        assert update["intake_action"] == "await"
        assert "destination" in update["intake_requested"]["missing_fields"]

    @pytest.mark.asyncio
    async def test_timeout_assist_fills_and_proceeds(self) -> None:
        """偏好开启超时收尾：目的地在场、其余 tier1 空 → assist 兜底继续
        （assumptions 醒目标注；不重问不挂起）。"""
        fields = {"destination": {"value": "杭州", "source": "extracted"}}
        update = await travel_intake(
            _resume_state(fields, timeout_assist=True), execution_config()
        )
        assert "intake_action" not in update
        brief = update["travel_brief"]
        assert brief["fields"]["origin"]["source"] == "assist"
        assert any(ASSIST_ASSUMPTION_MARKER in a for a in brief["assumptions"])

    @pytest.mark.asyncio
    async def test_timeout_assist_destination_missing_wraps_up(self) -> None:
        """目的地空不可假设 → 「缺目的地未规划」completed 收尾（不重问不死循环
        不置 degraded——OQ-14/G2）。"""
        fields = {"origin": {"value": "上海", "source": "user"}}
        update = await travel_intake(
            _resume_state(fields, timeout_assist=True), execution_config()
        )
        assert update.get("intake_wrapup") is True
        assert "intake_action" not in update
        assert "缺目的地" in update["answer_md"]
        assert MISSING_DESTINATION_WRAPUP_MD == update["answer_md"]
        assert not update.get("degraded")

    @pytest.mark.asyncio
    async def test_recheck_emits_self_paired_stage_frames(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """复检执行 TurnRunner 不发首 stage——节点自持 running/done 配对帧。"""
        frames: list[tuple[str, str]] = []

        def _capture(stage_key: str, status: str, **_kwargs: Any) -> None:
            frames.append((stage_key, status))

        monkeypatch.setattr("app.agent.nodes.travel_intake.emit_stage", _capture)
        fields = {"origin": {"value": "上海", "source": "user"}}
        await travel_intake(_resume_state(fields), execution_config())
        assert ("intake", "running") in frames
        assert frames[-1] == ("intake", "done")


# ---- 图路由 ----


class TestRoutes:
    def test_route_by_travel_resume_no_keys_goes_intake(self) -> None:
        assert route_by_travel_resume({}) == "travel_intake"

    def test_route_by_travel_resume_intake_resume_rechecks(self) -> None:
        assert route_by_travel_resume({"intake_resume": {"brief": {}}}) == "travel_intake"

    def test_route_by_travel_resume_approve_adjust_go_writer(self) -> None:
        assert route_by_travel_resume({"approval_choice": "approve"}) == "travel_writer"
        assert route_by_travel_resume(
            {"approval_choice": "adjust", "selection": "opt-1"}
        ) == "travel_writer"

    def test_route_after_intake_three_way(self) -> None:
        assert route_after_intake({"travel_brief": {"intent": "non_travel"}}) == END
        # wrapup 收尾轮与 non_travel 同臂 END（不进规划管道）
        assert (
            route_after_intake(
                {"travel_brief": {"intent": "new_trip"}, "intake_wrapup": True}
            )
            == END
        )
        assert (
            route_after_intake(
                {"travel_brief": {"intent": "new_trip"}, "intake_action": "await"}
            )
            == "intake_wait"
        )
        assert route_after_intake({"travel_brief": {"intent": "new_trip"}}) == (
            "travel_orchestrate"
        )

    def test_wait_nodes_are_noop(self) -> None:
        assert intake_wait({}, None) == {}
        assert trip_approval_wait({}, None) == {}


# ---- trip_approval 门：verdict 与挂门载荷 ----


class TestTripGate:
    def test_verdict_budget_when_r6_present(self) -> None:
        findings = [hard_finding("r6", fixable=False), hard_finding("r3")]
        assert trip_gate_verdict_of(findings, transport_options=[]) == "budget"

    def test_verdict_conflict_when_round_capped_hard_remains(self) -> None:
        findings = [hard_finding("r7", fixable=True)]
        assert trip_gate_verdict_of(findings, transport_options=[]) == "conflict"

    def test_verdict_transport_when_options_present(self) -> None:
        findings = [hard_finding("r7", fixable=True)]
        options = [{"option_id": "opt-1", "summary": "高铁"}]
        assert trip_gate_verdict_of(findings, transport_options=options) == "transport"

    def test_assemble_payload_none_when_no_hard(self) -> None:
        snapshot = {
            "travel_conflicts": [
                {"rule_id": "r10", "severity": "soft", "fixable": False, "entities": []}
            ],
            "travel_plan": {},
            "travel_conflict_round": 1,
        }
        assert assemble_trip_gate_payload(snapshot) == (None, "")

    def test_assemble_payload_nonfixable_hard_gates_any_round(self) -> None:
        snapshot = {
            "travel_conflicts": [hard_finding("r6", fixable=False)],
            "travel_plan": {"budget": {"overage_percent": 0.2}},
            "travel_conflict_round": 1,
        }
        payload, verdict = assemble_trip_gate_payload(snapshot)
        assert payload is not None
        assert payload["schema_version"] == 2
        assert payload["kind"] == "trip_approval"
        assert payload["conflicts"][0]["rule_id"] == "r6"
        assert payload["budget_overage"] == pytest.approx(0.2)
        assert payload["transport_options"] == []
        assert set(payload) == {
            "schema_version",
            "kind",
            "conflicts",
            "transport_options",
            "budget_overage",
        }
        assert verdict == "budget"

    def test_assemble_payload_round_cap_gates(self) -> None:
        snapshot = {
            "travel_conflicts": [hard_finding("r7", fixable=True)],
            "travel_plan": {},
            "travel_conflict_round": CONFLICT_LOOP_MAX,
        }
        payload, verdict = assemble_trip_gate_payload(snapshot)
        assert payload is not None
        assert payload["conflicts"][0]["rule_id"] == "r7"
        assert verdict == "conflict"

    def test_assemble_payload_mid_round_fixable_no_gate(self) -> None:
        snapshot = {
            "travel_conflicts": [hard_finding("r3", fixable=True)],
            "travel_plan": {},
            "travel_conflict_round": 1,
        }
        assert assemble_trip_gate_payload(snapshot) == (None, "")

    def test_route_after_conflict_three_way(self) -> None:
        # 回路（既有判据不动）：fixable 未解 hard ∧ round<3
        loop_state = {
            "travel_conflict_round": 1,
            "travel_conflicts": [hard_finding("r3", fixable=True)],
        }
        assert route_after_conflict(loop_state) == "conflict_check"
        # 挂点：round≥3 hard 未解
        gate_state = {
            "travel_conflict_round": CONFLICT_LOOP_MAX,
            "travel_conflicts": [hard_finding("r3", fixable=True)],
        }
        assert route_after_conflict(gate_state) == "trip_approval_wait"
        # 挂点：仅 non-fixable hard（如 r6）
        gate_state_r6 = {
            "travel_conflict_round": 1,
            "travel_conflicts": [hard_finding("r6", fixable=False)],
        }
        assert route_after_conflict(gate_state_r6) == "trip_approval_wait"
        # writer：零 hard
        clean_state = {
            "travel_conflict_round": 2,
            "travel_conflicts": [],
        }
        assert route_after_conflict(clean_state) == "travel_writer"


# ---- OQ-16：域卡注入分区（只重派缺失域）----


class TestDomainCardInjection:
    def test_partition_of_injected_cards(self) -> None:
        from app.agent.nodes.travel_orchestrate import partition_injected_cards

        injected = [
            {"domain": "transport", "status": "ok", "card": {"transport": []}},
            {"domain": "hotel", "status": "failed", "card": None},
        ]
        done, todo = partition_injected_cards(injected)
        assert done == {"transport"}
        # 缺席域（attraction/dining）与失败域（hotel）一律重派
        assert todo == ["hotel", "attraction", "dining"]

    def test_partition_empty_or_malformed(self) -> None:
        from app.agent.nodes.travel_orchestrate import partition_injected_cards

        # None/空列表=无注入（fresh 轮 state 键重置 []）→ 全量重派（四域 todo）
        assert partition_injected_cards(None) == (set(), ["transport", "hotel", "attraction", "dining"])
        assert partition_injected_cards([]) == (set(), ["transport", "hotel", "attraction", "dining"])
        done, todo = partition_injected_cards([{"domain": "hotel"}])  # 无 card 无 status
        assert done == set() and "hotel" in todo
