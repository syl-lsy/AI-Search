"""unit：conflict_check 零 LLM 确定性规则引擎 + conflict_resolve 自动修复回路
（travel 批次 4——钉定书 §五落地，TDD 先红后绿）。

契约锚点（钉定书 docs/research/travel-b4-interface-sheet-20261231.md §五）：
- 11 条规则注册表（立项 §3.4 表序 1:1；r10=天气联动、r11=婴幼午休）——9 hard +
  2 soft；soft 两规则缺省 enabled=false 走 Nacos `travel.conflict.*` 开关
  （weather_rule_enabled / child_rest_enabled，validator StrictBool 已在位）；
- ConflictFinding{rule_id, severity, entities, suggestion, fixable} → state 键
  `travel_conflicts`；soft 产出建议不进 trip_approval 触发条件；
- conflict_resolve 修复动作=按 rule_id 确定性函数 map（零 LLM）：删减超密度
  slot（r3）/ 启用 backups[] 预置替补（r5/r7/r8）/ buffer 拉长（r4）/ 换备选
  酒店（r7）/ 时段后移（r1）/ 时段前移（r2）/ 移除未验证项→转搜索建议卡（r5/r8）；
  复检 ≤3 轮（`travel_conflict_round` 计数，conflict_check 入口 +1；route 判据=
  round < 3 ∧ 存在 fixable 未解冲突）；
- 规则 4 高德真实耗时：`route_time_resolver` 注入缝（单测 mock 零物理外呼）；
  生产缺省=AmapChannel 适配器（registry.acquire_tool_family("amap")——§5.3
  纠正口径，非 acquire_travel_tool）；独立 ToolCallBudget 实例（amap_route=30
  同值内置常量）；amap 缺席/熔断开路 → r4 整条降级跳过（data_tier=unverified
  说明性条目 + errors 留痕，不产 hard 冲突不阻塞）；
- hard 冲突批次 4 行为（§5.4）：不挂起——conflicts[] 载荷留存待批次 5 挂门；
- G3：两 soft 规则缺省关=行为逐字节（同行程、缺省 spec vs 显式关 spec 的
  findings JSON 逐字节一致）。
"""

import asyncio
import json
from typing import Any

import pytest

from app.agent.nodes.travel_conflict import (
    CONFLICT_AMAP_ROUTE_LIMIT,
    CONFLICT_LOOP_MAX,
    RULE_REGISTRY,
    conflict_check_node,
    conflict_resolve,
    default_route_time_resolver,
    route_after_conflict,
)
from app.agent.tools.registry import SearchChainUnavailable
from app.agent.tools.travel.amap import AMAP_EXPOSED_TOOLS
from app.schemas.trip import GeoPoint, TripPlan

# ── 行程构造基座（2027-01-01=周五；01-02=周六；01-05=周二）──

_PROV = {"source": "web", "date": "2027-01-01"}
_BBOX = {"sw": {"lng": 119.9, "lat": 30.0}, "ne": {"lng": 120.5, "lat": 30.6}}


def _coord(lng: float = 120.15, lat: float = 30.28) -> dict[str, float]:
    return {"lng": lng, "lat": lat}


def _geo(lng: float, lat: float) -> GeoPoint:
    return GeoPoint(lng=lng, lat=lat)


def _slot(
    name: str,
    time: str,
    *,
    duration_min: int = 60,
    buffer_min: int = 15,
    lng: float = 120.15,
    lat: float = 30.28,
    period: str = "morning",
) -> dict[str, Any]:
    return {
        "period": period,
        "name": name,
        "time": time,
        "coord": _coord(lng, lat),
        "buffer_min": buffer_min,
        "duration_min": duration_min,
        "research_links": [],
    }


def _day(date: str, slots: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "date": date,
        "weekday": "",
        "archetype": "city",
        "lead_anchor": slots[0]["name"] if slots else "",
        "slots": slots,
        "attractions": [],
        "dining": [],
        "specialties": [],
    }
    base.update(overrides)
    return base


def _plan(days: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "杭州三日",
        "start_date": "2027-01-01",
        "end_date": "2027-01-03",
        "destination": {"name": "杭州", "bbox": _BBOX},
        "pace": "standard",
        "party": {"adults": 2, "children": []},
        "days": days,
    }
    base.update(overrides)
    return base


def _spec(conflict: dict[str, Any] | None = None) -> dict[str, Any]:
    travel: dict[str, Any] = {}
    if conflict is not None:
        travel["conflict"] = conflict
    return {"travel": travel}


def _state(plan: dict[str, Any] | None, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {
        "turn_id": "t1",
        "thread_id": "th1",
        "query": "杭州三日游",
        "mode": "travel",
        "spec": spec if spec is not None else _spec(),
        "travel_conflicts": [],
        "travel_fixed": 0,
    }
    if plan is not None:
        state["travel_plan"] = plan
    return state


def _resolver(minutes: int | None = 10) -> Any:
    """确定性 route_time_resolver 假体（零物理外呼）——固定分钟数或恒 None。"""

    async def resolve(origin: Any, destination: Any) -> int | None:
        return minutes

    return resolve


async def _run_check(state: dict[str, Any], resolver: Any = _resolver()) -> dict[str, Any]:
    return await conflict_check_node(route_time_resolver=resolver)(state)


@pytest.fixture(autouse=True)
def _patch_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.agent.nodes.travel_conflict.emit_stage", lambda *args, **kwargs: None
    )


def _finding_ids(findings: list[dict[str, Any]]) -> list[str]:
    return [f["rule_id"] for f in findings]


# ---- ① 规则注册表（11 条：9 hard + 2 soft） ----


class TestRuleRegistry:
    def test_registry_has_11_rules_in_pinned_order(self) -> None:
        assert [r.rule_id for r in RULE_REGISTRY] == [f"r{i}" for i in range(1, 12)]

    def test_severity_split_9_hard_2_soft(self) -> None:
        hard = {r.rule_id for r in RULE_REGISTRY if r.severity == "hard"}
        soft = {r.rule_id for r in RULE_REGISTRY if r.severity == "soft"}
        assert len(hard) == 9 and len(soft) == 2
        assert soft == {"r10", "r11"}

    def test_fixable_flags_pinned(self) -> None:
        by_id = {r.rule_id: r for r in RULE_REGISTRY}
        assert by_id["r6"].fixable is False  # 预算>15% 须 HITL——MVP 不自动修
        for rule_id in ("r1", "r2", "r3", "r4", "r5", "r7", "r8", "r9", "r10", "r11"):
            assert by_id[rule_id].fixable is True, rule_id

    def test_soft_rules_default_enabled_false(self) -> None:
        by_id = {r.rule_id: r for r in RULE_REGISTRY}
        assert by_id["r10"].enabled is False
        assert by_id["r11"].enabled is False
        for rule in RULE_REGISTRY:
            if rule.rule_id not in {"r10", "r11"}:
                assert rule.enabled is True

    def test_loop_max_pinned_three(self) -> None:
        assert CONFLICT_LOOP_MAX == 3
        assert CONFLICT_AMAP_ROUTE_LIMIT == 30  # amap_route 同值内置常量（键面零新增）

    def test_clean_plan_zero_findings_all_rules(self) -> None:
        """干净行程（每域合法、密度/时刻/预算合规）——全规则零误报。"""
        days = [
            _day("2027-01-01", [
                _slot("西湖", "09:00", lng=120.15),
                _slot("雷峰塔", "11:00", lng=120.16, period="afternoon"),
            ]),
            _day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)]),
            _day("2027-01-03", [_slot("河坊街", "10:00", lng=120.17)], archetype="departure"),
        ]
        plan = _plan(days, budget={"region_band": "华东", "overage_percent": 0.05})
        result = asyncio.run(_run_check(_state(plan)))
        assert result["travel_conflicts"] == []
        assert result["travel_conflict_round"] == 1


# ---- ② 逐规则检出（每规则 ≥2 构造例：必撞车验出 + 干净零误报） ----


class TestR1ArrivalAnchor:
    def test_arrival_slot_too_early_detected(self) -> None:
        transport = [{
            "leg": "outbound", "date": "2027-01-01", "from_station": "上海虹桥",
            "to_station": "杭州东", "depart_time": "08:00", "arrive_time": "09:10",
            "carrier": "G7315", "trip_no": "G7315",
            "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "recommended_arrival": "09:25",
        }]
        days = [_day("2027-01-01", [_slot("接机休整", "08:30")], archetype="arrival")]
        plan = _plan(days, transport=transport)
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        r1 = [f for f in findings if f["rule_id"] == "r1"]
        assert r1 and r1[0]["severity"] == "hard" and r1[0]["fixable"] is True

    def test_arrival_slot_after_anchor_clean(self) -> None:
        transport = [{
            "leg": "outbound", "date": "2027-01-01", "from_station": "上海虹桥",
            "to_station": "杭州东", "depart_time": "08:00", "arrive_time": "09:10",
            "carrier": "G7315", "trip_no": "G7315",
            "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "recommended_arrival": "09:25",
        }]
        days = [_day("2027-01-01", [_slot("接机休整", "10:00")], archetype="arrival")]
        plan = _plan(days, transport=transport)
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR2ReturnCutoff:
    def _return_plan(self, last_time: str, duration: int) -> dict[str, Any]:
        transport = [{
            "leg": "return", "date": "2027-01-03", "from_station": "杭州东",
            "to_station": "上海虹桥", "depart_time": "19:00", "arrive_time": "20:15",
            "carrier": "G7316", "trip_no": "G7316",
            "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "hard_cutoff": "18:00",
        }]
        days = [_day("2027-01-03", [_slot("河坊街", last_time, duration_min=duration)], archetype="departure")]
        return _plan(days, transport=transport)

    def test_last_slot_overruns_cutoff_detected(self) -> None:
        findings = asyncio.run(_run_check(_state(self._return_plan("17:00", 90))))["travel_conflicts"]
        r2 = [f for f in findings if f["rule_id"] == "r2"]
        assert r2 and r2[0]["severity"] == "hard"

    def test_last_slot_within_cutoff_clean(self) -> None:
        findings = asyncio.run(_run_check(_state(self._return_plan("16:00", 60))))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR3DailyDensity:
    def _leisurely_plan(self, slot_count: int, lead_anchor: str | None = None) -> dict[str, Any]:
        coords = [120.15, 120.16, 120.17, 120.18, 120.19, 120.20]
        slots = [
            _slot(f"景点{i}", f"{9 + i * 2:02d}:00", lng=coords[i], period="morning" if i < 2 else "afternoon")
            for i in range(slot_count)
        ]
        overrides: dict[str, Any] = {}
        if lead_anchor is not None:
            overrides["lead_anchor"] = lead_anchor
        return _plan([_day("2027-01-01", slots, **overrides)], pace="leisurely")

    def test_over_density_detected(self) -> None:
        findings = asyncio.run(_run_check(_state(self._leisurely_plan(4))))["travel_conflicts"]
        r3 = [f for f in findings if f["rule_id"] == "r3"]
        assert r3 and r3[0]["severity"] == "hard" and r3[0]["fixable"] is True

    def test_lead_anchor_mismatch_detected(self) -> None:
        findings = asyncio.run(
            _run_check(_state(self._leisurely_plan(3, lead_anchor="不存在的主锚")))
        )["travel_conflicts"]
        assert "r3" in _finding_ids(findings)

    def test_clean_leisurely_three_slots(self) -> None:
        findings = asyncio.run(_run_check(_state(self._leisurely_plan(3))))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR4DurationFeasibility:
    def _pair_plan(self, buffer_min: int = 10) -> dict[str, Any]:
        return _plan([
            _day("2027-01-01", [
                _slot("西湖", "09:00", duration_min=60, lng=120.15),
                _slot("灵隐寺", "10:10", duration_min=60, buffer_min=buffer_min, lng=120.10),
            ]),
        ])

    def test_insufficient_transfer_buffer_detected(self) -> None:
        # 10:10 出发，前一 slot 10:00 结束——间隙 10min < 高德实测 40min
        findings = asyncio.run(_run_check(_state(self._pair_plan()), resolver=_resolver(40)))["travel_conflicts"]
        r4 = [f for f in findings if f["rule_id"] == "r4"]
        assert r4 and r4[0]["fixable"] is True
        assert any(entry.startswith("need_min:") for entry in r4[0]["entities"])

    def test_sufficient_buffer_clean(self) -> None:
        findings = asyncio.run(_run_check(_state(self._pair_plan()), resolver=_resolver(5)))["travel_conflicts"]
        assert _finding_ids(findings) == []

    def test_daily_window_overflow_detected_unfixable(self) -> None:
        plan = _plan([_day("2027-01-01", [_slot("夜湖", "20:00", duration_min=240)])])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        r4 = [f for f in findings if f["rule_id"] == "r4"]
        assert r4 and r4[0]["fixable"] is False

    def test_amap_unavailable_degrades_without_hard(self) -> None:
        """resolver 恒 None（装载缺席/熔断开路）→ r4 整条降级跳过：data_tier=unverified
        说明性条目（soft、fixable=False）+ errors 留痕，零 hard 不阻塞。"""
        state = _state(self._pair_plan())
        result = asyncio.run(_run_check(state, resolver=_resolver(None)))
        r4 = [f for f in result["travel_conflicts"] if f["rule_id"] == "r4"]
        assert r4 and r4[0]["severity"] == "soft" and r4[0]["fixable"] is False
        assert "data_tier=unverified" in (r4[0]["suggestion"] or "")
        assert all(f["severity"] != "hard" for f in result["travel_conflicts"])
        assert {"stage": "conflict", "reason": "amap_unavailable"} in result["errors"]

    def test_resolver_called_once_per_pair(self) -> None:
        calls: list[tuple[Any, Any]] = []

        async def spy(origin: Any, destination: Any) -> int | None:
            calls.append((origin, destination))
            return 10

        asyncio.run(_run_check(_state(self._pair_plan()), resolver=spy))
        assert len(calls) == 1  # 两 slot 恰一对相邻对——单测 mock 零物理外呼


class TestR5GeoConsistency:
    def test_coord_outside_bbox_detected(self) -> None:
        plan = _plan([_day("2027-01-01", [_slot("异地", "09:00", lng=139.0, lat=35.0)])])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        r5 = [f for f in findings if f["rule_id"] == "r5"]
        assert r5 and r5[0]["severity"] == "hard" and r5[0]["fixable"] is True

    def test_sub_50m_collision_detected(self) -> None:
        plan = _plan([
            _day("2027-01-01", [
                _slot("A", "09:00", lng=120.1500),
                _slot("B", "11:00", lng=120.1501, period="afternoon"),
            ]),
        ])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert "r5" in _finding_ids(findings)

    def test_day_trip_day_exempt_from_bbox(self) -> None:
        """跨城 slot 仅限 day-trip archetype——day-trip 日坐标出 bbox 零误报。"""
        plan = _plan([_day("2027-01-01", [_slot("乌镇", "09:00", lng=120.489, lat=30.745)], archetype="day-trip")])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert _finding_ids(findings) == []

    def test_clean_distinct_in_bbox(self) -> None:
        plan = _plan([
            _day("2027-01-01", [
                _slot("西湖", "09:00", lng=120.15),
                _slot("灵隐寺", "11:00", lng=120.10, period="afternoon"),
            ]),
        ])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR6Budget:
    def _budget_plan(self, overage: float) -> dict[str, Any]:
        return _plan(
            [_day("2027-01-01", [_slot("西湖", "09:00")])],
            budget={"region_band": "华东", "overage_percent": overage},
        )

    def test_overage_over_15_percent_hard_unfixable(self) -> None:
        findings = asyncio.run(_run_check(_state(self._budget_plan(0.20))))["travel_conflicts"]
        r6 = [f for f in findings if f["rule_id"] == "r6"]
        assert r6 and r6[0]["severity"] == "hard" and r6[0]["fixable"] is False

    def test_boundary_15_percent_not_triggered(self) -> None:
        findings = asyncio.run(_run_check(_state(self._budget_plan(0.15))))["travel_conflicts"]
        assert "r6" not in _finding_ids(findings)

    def test_within_budget_clean(self) -> None:
        findings = asyncio.run(_run_check(_state(self._budget_plan(0.05))))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR7BookingFeasibility:
    def _attraction(self, **booking: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "name": "灵隐寺",
            "city": "杭州",
            "coord": _coord(120.10, 30.24),
            "booking": {"status": "可订"},
        }
        base["booking"].update(booking)
        return base

    def _plan_with(self, attractions: list[dict[str, Any]]) -> dict[str, Any]:
        days = [_day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)], attractions=["灵隐寺"])]
        return _plan(days, attractions=attractions)

    def test_lapsed_must_book_by_detected(self) -> None:
        plan = self._plan_with([self._attraction(must_book_by="2026-12-25")])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        r7 = [f for f in findings if f["rule_id"] == "r7"]
        assert r7 and r7[0]["severity"] == "hard"

    def test_release_after_visit_detected(self) -> None:
        plan = self._plan_with([self._attraction(release="2027-01-05")])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert "r7" in _finding_ids(findings)

    def test_bookable_clean(self) -> None:
        plan = self._plan_with([self._attraction(must_book_by="2027-01-02", release="2026-12-01")])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert _finding_ids(findings) == []

    def test_hotel_booking_lapsed_detected(self) -> None:
        hotel = {
            "name": "西湖索菲特", "check_in": "2027-01-01", "check_out": "2027-01-03",
            "address": "上城区",
            "price": {"range": "700-900", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "amenities": [],
            "booking": {"status": "待订", "must_book_by": "2026-12-20"},
            "coord": _coord(),
        }
        plan = _plan([_day("2027-01-01", [_slot("西湖", "09:00")])], hotels=[hotel])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert "r7" in _finding_ids(findings)


class TestR8OperatingConflict:
    def _dining(self, verified: bool, closed_days: list[str]) -> dict[str, Any]:
        return {
            "name": "楼外楼", "city": "杭州", "address": "孤山路30号", "signature": "西湖醋鱼",
            "operating_status": {"verified": verified, "closed_days": closed_days, "provenance": dict(_PROV)},
        }

    def _dining_plan(self, dining: list[dict[str, Any]]) -> dict[str, Any]:
        # 2027-01-05=周二（行程延两天覆盖）
        days = [_day("2027-01-05", [_slot("孤山", "09:00")], dining=["楼外楼"])]
        return _plan(days, dining=dining, end_date="2027-01-05")

    def test_unverified_operating_status_detected(self) -> None:
        findings = asyncio.run(_run_check(_state(self._dining_plan([self._dining(False, [])]))))["travel_conflicts"]
        r8 = [f for f in findings if f["rule_id"] == "r8"]
        assert r8 and r8[0]["severity"] == "hard"

    def test_closed_day_collision_detected(self) -> None:
        findings = asyncio.run(
            _run_check(_state(self._dining_plan([self._dining(True, ["tuesday"])])))
        )["travel_conflicts"]
        assert "r8" in _finding_ids(findings)

    def test_chinese_closed_day_alias_matched(self) -> None:
        findings = asyncio.run(
            _run_check(_state(self._dining_plan([self._dining(True, ["周二"])])))
        )["travel_conflicts"]
        assert "r8" in _finding_ids(findings)

    def test_open_days_clean(self) -> None:
        """closed_days 不含任何出行日 weekday → 零误报（撞车例由上两例承载）。"""
        plan = self._dining_plan([self._dining(True, ["wednesday", "monday"])])
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR9Intensity:
    def _plan_self_drive(self, driving_time: int, ceiling_min: int) -> dict[str, Any]:
        days = [_day("2027-01-01", [_slot("莫干山", "09:00")], self_drive={
            "driving_time": driving_time, "ceiling_min": ceiling_min,
        })]
        return _plan(days)

    def test_self_drive_over_ceiling_detected(self) -> None:
        findings = asyncio.run(_run_check(_state(self._plan_self_drive(300, 240))))["travel_conflicts"]
        r9 = [f for f in findings if f["rule_id"] == "r9"]
        assert r9 and r9[0]["severity"] == "hard" and r9[0]["fixable"] is True

    def test_leisurely_high_intensity_detected(self) -> None:
        plan = _plan([_day("2027-01-01", [_slot("日出海上徒步", "05:30")])], pace="leisurely")
        findings = asyncio.run(_run_check(_state(plan)))["travel_conflicts"]
        assert "r9" in _finding_ids(findings)

    def test_moderate_plan_clean(self) -> None:
        findings = asyncio.run(_run_check(_state(self._plan_self_drive(200, 240))))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR10WeatherSoft:
    def _weather_plan(self, precip_prob: int) -> dict[str, Any]:
        days = [_day("2027-01-01", [
            _slot("西湖", "09:00", lng=120.15),
            _slot("博物馆", "13:00", lng=120.18, period="afternoon"),
        ], weather={
            "summary": "小雨", "temp_range": "8-12℃", "precip_prob": precip_prob,
            "wind": "3级", "provenance": dict(_PROV),
        })]
        return _plan(days)

    def test_default_off_byte_identical_g3(self) -> None:
        """G3：两 soft 规则缺省关——缺省 spec vs 显式关 spec vs 完全无 conflict 节，
        findings JSON 逐字节一致且无 r10/r11。"""
        collision = self._weather_plan(80)
        a = asyncio.run(_run_check(_state(collision, _spec({}))))["travel_conflicts"]
        b = asyncio.run(_run_check(_state(collision, {"travel": {}})))["travel_conflicts"]
        c = asyncio.run(_run_check(_state(collision, {})))["travel_conflicts"]
        assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)
        assert json.dumps(b, ensure_ascii=False) == json.dumps(c, ensure_ascii=False)
        assert not ({"r10", "r11"} & set(_finding_ids(a)))

    def test_enabled_precip_over_threshold_detected(self) -> None:
        spec = _spec({"weather_rule_enabled": True, "weather_pp_threshold": 60})
        findings = asyncio.run(_run_check(_state(self._weather_plan(80), spec)))["travel_conflicts"]
        r10 = [f for f in findings if f["rule_id"] == "r10"]
        assert r10 and r10[0]["severity"] == "soft"
        # 户外 slot 撞降水超阈——博物馆（室内标记）不在 entities
        assert all("博物馆" not in e for e in r10[0]["entities"])

    def test_enabled_below_threshold_clean(self) -> None:
        spec = _spec({"weather_rule_enabled": True})
        findings = asyncio.run(_run_check(_state(self._weather_plan(30), spec)))["travel_conflicts"]
        assert _finding_ids(findings) == []


class TestR11ChildRestSoft:
    def _child_plan(self, children: list[int], outdoor_minutes: int) -> dict[str, Any]:
        slots = [
            _slot("动物园", "09:00", duration_min=outdoor_minutes, lng=120.15),
            _slot("科技馆", "15:00", lng=120.18, period="afternoon"),
        ]
        return _plan(
            [_day("2027-01-01", slots)],
            party={"adults": 2, "children": children},
        )

    def test_enabled_infant_long_outdoor_detected(self) -> None:
        spec = _spec({"child_rest_enabled": True, "child_rest_outdoor_max_min": 120})
        findings = asyncio.run(_run_check(_state(self._child_plan([2], 180), spec)))["travel_conflicts"]
        r11 = [f for f in findings if f["rule_id"] == "r11"]
        assert r11 and r11[0]["severity"] == "soft"

    def test_enabled_school_age_clean(self) -> None:
        spec = _spec({"child_rest_enabled": True})
        findings = asyncio.run(_run_check(_state(self._child_plan([10], 180), spec)))["travel_conflicts"]
        assert _finding_ids(findings) == []

    def test_enabled_short_outdoor_clean(self) -> None:
        spec = _spec({"child_rest_enabled": True})
        findings = asyncio.run(_run_check(_state(self._child_plan([2], 90), spec)))["travel_conflicts"]
        assert _finding_ids(findings) == []

    def test_default_off_g3(self) -> None:
        spec = _spec({"child_rest_enabled": False})
        a = asyncio.run(_run_check(_state(self._child_plan([2], 180), spec)))["travel_conflicts"]
        b = asyncio.run(_run_check(_state(self._child_plan([2], 180), _spec({}))))["travel_conflicts"]
        assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)
        assert "r11" not in _finding_ids(a)


# ---- ③ conflict_resolve 确定性修复动作 ----


class TestResolveFixActions:
    def _arrival_state(self) -> dict[str, Any]:
        transport = [{
            "leg": "outbound", "date": "2027-01-01", "from_station": "上海虹桥",
            "to_station": "杭州东", "depart_time": "08:00", "arrive_time": "09:10",
            "carrier": "G7315", "trip_no": "G7315",
            "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "recommended_arrival": "09:25",
        }]
        days = [_day("2027-01-01", [
            _slot("接机休整", "08:30", lng=120.15),
            _slot("西湖", "10:00", lng=120.18, period="afternoon"),
        ], archetype="arrival")]
        return _state(_plan(days, transport=transport))

    def test_r1_fix_shifts_slots_later(self) -> None:
        state = self._arrival_state()
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        plan = TripPlan.model_validate(result["travel_plan"])
        # available = recommended_arrival(09:25) + min_transfer_buffer(15) = 09:40；
        # delta = 09:40 - 08:30 = 70min，链式平移保间隙
        assert plan.days[0].slots[0].time == "09:40"
        assert plan.days[0].slots[1].time == "11:10"

    def test_r2_fix_shifts_last_day_earlier(self) -> None:
        transport = [{
            "leg": "return", "date": "2027-01-03", "from_station": "杭州东",
            "to_station": "上海虹桥", "depart_time": "19:00", "arrive_time": "20:15",
            "carrier": "G7316", "trip_no": "G7316",
            "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "hard_cutoff": "18:00",
        }]
        days = [_day("2027-01-03", [
            _slot("早茶", "14:00", duration_min=60, lng=120.15, period="morning"),
            _slot("河坊街", "17:00", duration_min=90, lng=120.18, period="afternoon"),
        ], archetype="departure")]
        state = _state(_plan(days, transport=transport))
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        plan = TripPlan.model_validate(result["travel_plan"])
        # delta = (17:00+90+15) - 18:00 = 45min，全天前移：末项 17:00→16:15，
        # 末项结束 17:45 + 行李 15 = 18:00 ≤ cutoff
        assert [s.time for s in plan.days[0].slots] == ["13:15", "16:15"]

    def test_r3_fix_removes_overdensity_slots(self) -> None:
        coords = [120.15, 120.16, 120.17, 120.18]
        slots = [_slot(f"景点{i}", f"{9 + i * 2:02d}:00", lng=coords[i]) for i in range(4)]
        state = _state(_plan([_day("2027-01-01", slots)], pace="leisurely"))
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        plan = TripPlan.model_validate(result["travel_plan"])
        assert len(plan.days[0].slots) == 3  # 保留最早三段（leisurely 上限）

    def test_r4_fix_extends_buffer_and_shifts(self) -> None:
        state = _state(_plan([_day("2027-01-01", [
            _slot("西湖", "09:00", duration_min=60, lng=120.15),
            _slot("灵隐寺", "10:10", duration_min=60, buffer_min=10, lng=120.10),
        ])]))
        state.update(asyncio.run(_run_check(state, resolver=_resolver(40))))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        plan = TripPlan.model_validate(result["travel_plan"])
        day = plan.days[0]
        assert day.slots[1].buffer_min == 40  # buffer 拉长至实测耗时
        assert day.slots[1].time == "10:40"  # 时序平移 30min 亏欠

    def test_r5_fix_removes_unverified_and_discloses(self) -> None:
        state = _state(_plan([_day("2027-01-01", [
            _slot("西湖", "09:00", lng=120.15),
            _slot("异地", "11:00", lng=139.0, lat=35.0, period="afternoon"),
        ])]))
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        plan = TripPlan.model_validate(result["travel_plan"])
        assert [s.name for s in plan.days[0].slots] == ["西湖"]
        assert any("异地" in d for d in plan.disclosures)  # 转搜索建议卡

    def test_r7_fix_enables_backup(self) -> None:
        attraction = {
            "name": "灵隐寺",
            "city": "杭州",
            "coord": _coord(120.10, 30.24),
            "booking": {"status": "可订", "must_book_by": "2026-12-25"},
        }
        days = [_day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)], attractions=["灵隐寺"])]
        plan = _plan(
            days,
            attractions=[attraction],
            backups=[{"trigger": "预订不可行", "replaces": "灵隐寺", "with": "雷峰塔"}],
        )
        state = _state(plan)
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        fixed = TripPlan.model_validate(result["travel_plan"])
        assert [a.name for a in fixed.attractions] == []
        assert any("雷峰塔" in d for d in fixed.disclosures)  # 替补入标注面

    def test_r7_hotel_swap_via_backup(self) -> None:
        hotel = {
            "name": "满房酒店", "check_in": "2027-01-01", "check_out": "2027-01-03",
            "address": "上城区",
            "price": {"range": "700-900", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
            "amenities": [],
            "booking": {"status": "待订", "must_book_by": "2026-12-20"},
            "coord": _coord(),
        }
        plan = _plan(
            [_day("2027-01-01", [_slot("西湖", "09:00")])],
            hotels=[hotel],
            backups=[{"trigger": "预订不可行", "replaces": "满房酒店", "with": "备选酒店"}],
        )
        state = _state(plan)
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        fixed = TripPlan.model_validate(result["travel_plan"])
        assert [h.name for h in fixed.hotels] == []  # 换备选酒店：原卡移除
        assert any("备选酒店" in d for d in fixed.disclosures)

    def test_r8_fix_swaps_dining_via_backup(self) -> None:
        dining = [{
            "name": "楼外楼", "city": "杭州", "address": "孤山路30号", "signature": "西湖醋鱼",
            "operating_status": {"verified": False, "closed_days": [], "provenance": dict(_PROV)},
        }]
        days = [_day("2027-01-05", [_slot("孤山", "09:00")], dining=["楼外楼"])]
        plan = _plan(
            days,
            dining=dining,
            end_date="2027-01-05",
            backups=[{"trigger": "营业未验证", "replaces": "楼外楼", "with": "知味观"}],
        )
        state = _state(plan)
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        fixed = TripPlan.model_validate(result["travel_plan"])
        assert [d.name for d in fixed.dining] == []
        assert any("知味观" in d for d in fixed.disclosures)

    def test_resolve_clean_plan_fixed_zero_no_plan_key(self) -> None:
        days = [_day("2027-01-01", [_slot("西湖", "09:00")])]
        state = _state(_plan(days))
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] == 0
        assert "travel_plan" not in result

    def test_resolve_without_plan_fixed_zero(self) -> None:
        result = conflict_resolve(_state(None))
        assert result["travel_fixed"] == 0
        assert "travel_plan" not in result

    def test_resolve_artifact_form_preserved(self) -> None:
        """camelCase artifact 形态的 travel_plan 修复后仍以同形态回写（writer 消费面）。"""
        plan = TripPlan.model_validate(_plan([_day("2027-01-01", [
            _slot("西湖", "09:00", lng=120.15),
            _slot("异地", "11:00", lng=139.0, lat=35.0, period="afternoon"),
        ])]))
        artifact = plan.to_artifact()  # camelCase
        state = _state(artifact)
        state.update(asyncio.run(_run_check(state)))
        result = conflict_resolve(state)
        assert result["travel_fixed"] >= 1
        assert "leadAnchor" in result["travel_plan"]["days"][0]  # 同形态回写
        assert "lead_anchor" not in result["travel_plan"]["days"][0]


# ---- ④ 回路终止性（≤3 轮）与 hard 冲突批次 5 挂门行为 ----


class TestConflictLoop:
    def _drive_loop(self, state: dict[str, Any], resolver: Any = _resolver()) -> dict[str, Any]:
        """按图拓扑手工驱动回路：conflict_check → conflict_resolve → route_after_conflict。

        批次 5 三叉（钉定书 §三 A1）：回路 conflict_check ｜ trip_approval_wait 挂点
        ｜ travel_writer——批次 4「hard 未解直通 writer 出票带标注」形态随挂点启用
        退役（A3 钉定），终止臂=挂点或 writer 两者。"""
        rounds = 0
        for _ in range(10):  # 远超帽值——证明终止靠帽不靠运气
            state.update(asyncio.run(_run_check(state, resolver)))
            rounds += 1
            state.update(conflict_resolve(state))
            nxt = route_after_conflict(state)
            if nxt in ("travel_writer", "trip_approval_wait"):
                return {"state": state, "rounds": rounds, "next": nxt}
        return {"state": state, "rounds": rounds, "next": "loop"}

    def test_unfixable_hard_terminates_within_three_rounds(self) -> None:
        """r6（fixable=False）唯一 hard——无 fixable 未解冲突 → 单轮即出挂点；
        conflicts[] 载荷留存 + trip_approval 挂门载荷组装（批次 5 A3——批次 4
        「直通 writer 出票带标注」形态退役）。"""
        plan = _plan(
            [_day("2027-01-01", [_slot("西湖", "09:00")])],
            budget={"region_band": "华东", "overage_percent": 0.30},
        )
        outcome = self._drive_loop(_state(plan))
        assert outcome["next"] == "trip_approval_wait"
        assert outcome["rounds"] == 1
        assert any(f["rule_id"] == "r6" for f in outcome["state"]["travel_conflicts"])
        payload = outcome["state"]["trip_gate_payload"]
        assert payload["kind"] == "trip_approval"
        assert payload["schema_version"] == 2
        assert outcome["state"]["trip_gate_verdict"] == "budget"

    def test_unresolvable_fixable_terminates_at_cap(self) -> None:
        """fixable=true 但无 backups 可换——帽值终止（3 轮），不无限回路；
        帽值出回路=挂点 trip_approval_wait（批次 5 A1 三叉）。"""
        attraction = {
            "name": "灵隐寺",
            "city": "杭州",
            "coord": _coord(120.10, 30.24),
            "booking": {"status": "可订", "must_book_by": "2026-12-25"},
        }
        days = [_day("2027-01-02", [_slot("灵隐寺", "09:30", lng=120.10)], attractions=["灵隐寺"])]
        state = _state(_plan(days, attractions=[attraction]))  # 零 backups
        outcome = self._drive_loop(state)
        assert outcome["next"] == "trip_approval_wait"
        assert outcome["rounds"] == CONFLICT_LOOP_MAX
        assert outcome["state"]["travel_conflict_round"] == CONFLICT_LOOP_MAX
        assert outcome["state"]["trip_gate_verdict"] == "conflict"

    def test_fixable_conflict_fixed_then_exits(self) -> None:
        """r3 超密度（leisurely×4）——首轮修复删 slot，次轮零冲突出 writer；
        修复处数与 plan 变更落 state；出回路前一轮挂点残留载荷被显式清空
        （conflict_resolve 恒写两键——LastValue 通道清残留语义）。"""
        coords = [120.15, 120.16, 120.17, 120.18]
        slots = [_slot(f"景点{i}", f"{9 + i * 2:02d}:00", lng=coords[i]) for i in range(4)]
        state = _state(_plan([_day("2027-01-01", slots)], pace="leisurely"))
        outcome = self._drive_loop(state)
        assert outcome["next"] == "travel_writer"
        assert outcome["rounds"] <= CONFLICT_LOOP_MAX
        fixed_plan = TripPlan.model_validate(outcome["state"]["travel_plan"])
        assert len(fixed_plan.days[0].slots) == 3
        # 零 hard 终态：挂点载荷 None（writer 直通——零误挂门）
        assert outcome["state"]["trip_gate_payload"] is None

    def test_route_after_conflict_writer_without_conflicts(self) -> None:
        assert route_after_conflict({"travel_conflicts": [], "travel_conflict_round": 1}) == "travel_writer"

    def test_hard_conflicts_retained_gate_engages(self) -> None:
        """批次 5 挂点（A3——批次 4 无门形态退役）：未解 hard → route 出
        trip_approval_wait，conflicts[] 留存进挂门载荷。"""
        plan = _plan(
            [_day("2027-01-01", [_slot("西湖", "09:00")])],
            budget={"region_band": "华东", "overage_percent": 0.30},
        )
        state = _state(plan)
        state.update(asyncio.run(_run_check(state)))
        assert route_after_conflict(state) == "trip_approval_wait"
        assert state["travel_conflicts"]  # 载荷留存（挂门 conflicts 源）


# ---- ⑤ 坏形态防御（plan 缺席/非法 → 零冲突 + errors 留痕，不阻塞） ----


class TestDegenerateInputs:
    def test_missing_plan_zero_conflicts_with_trail(self) -> None:
        result = asyncio.run(_run_check(_state(None)))
        assert result["travel_conflicts"] == []
        assert {"stage": "conflict", "reason": "plan_missing"} in result["errors"]

    def test_invalid_plan_zero_conflicts_with_trail(self) -> None:
        result = asyncio.run(_run_check(_state({"title": None})))
        assert result["travel_conflicts"] == []
        assert {"stage": "conflict", "reason": "plan_invalid"} in result["errors"]


# ---- ⑥ 规则 4 生产适配器（default_route_time_resolver——registry/mcp 快照构造） ----


class _FakeAmapTool:
    """amap family 假工具（ainvoke 假体——零 MCP 零物理外呼）。"""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    async def ainvoke(self, args: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        return dict(self._payload)


class _FakeRegistry:
    """registry 假体：acquire_tool_family 返回白名单全量假族。"""

    def __init__(self, family: dict[str, Any] | None = None, *, fail: bool = False) -> None:
        self._family = family
        self._fail = fail
        self.family_calls = 0

    async def acquire_tool_family(self, source: str) -> dict[str, Any]:
        self.family_calls += 1
        if self._fail:
            raise SearchChainUnavailable("amap 凭证/连接指针缺失")
        assert self._family is not None
        return self._family


_DRIVING_PAYLOAD = {"route": {"paths": [{"duration": "2700"}]}}  # 45min


def _fake_family(driving: _FakeAmapTool | None = None) -> dict[str, Any]:
    tool = driving if driving is not None else _FakeAmapTool(dict(_DRIVING_PAYLOAD))
    family: dict[str, Any] = {}
    for name in AMAP_EXPOSED_TOOLS:
        family[name] = _FakeAmapTool({})
    family["maps_direction_driving"] = tool
    return family


class TestDefaultRouteTimeResolver:
    def test_resolves_driving_minutes_from_family(self) -> None:
        registry = _FakeRegistry(_fake_family())
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        minutes = asyncio.run(resolver(_geo(120.15, 30.28), _geo(120.35, 30.28)))  # ~19km → driving
        assert minutes == 45

    def test_g3_gate_disabled_snapshot_returns_none(self) -> None:
        registry = _FakeRegistry(_fake_family())
        snapshot = {"servers": {"amap": {"enabled": False, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        assert asyncio.run(resolver(_geo(120.15, 30.28), _geo(120.35, 30.28))) is None
        assert registry.family_calls == 0  # 零装载

    def test_family_load_failure_returns_none(self) -> None:
        registry = _FakeRegistry(None, fail=True)
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        assert asyncio.run(resolver(_geo(120.15, 30.28), _geo(120.35, 30.28))) is None

    def test_walking_mode_extension_absent_degrades(self) -> None:
        """近距对（步行档）——amap.py walking=扩展位注册不实装，明确失败→None 降级。"""
        registry = _FakeRegistry(_fake_family())
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        near = asyncio.run(resolver(_geo(120.1500, 30.2800), _geo(120.1510, 30.2800)))  # ~95m
        assert near is None

    def test_budget_independent_cap(self) -> None:
        """独立 ToolCallBudget（amap_route=30 内置常量）——第 31 次 None，不占专家配额。"""
        driving = _FakeAmapTool(dict(_DRIVING_PAYLOAD))
        registry = _FakeRegistry(_fake_family(driving))
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        a, b = _geo(120.15, 30.28), _geo(120.35, 30.28)
        results = [asyncio.run(resolver(a, b)) for _ in range(CONFLICT_AMAP_ROUTE_LIMIT + 1)]
        assert results[:CONFLICT_AMAP_ROUTE_LIMIT] == [45] * CONFLICT_AMAP_ROUTE_LIMIT
        assert results[-1] is None
        assert driving.calls == CONFLICT_AMAP_ROUTE_LIMIT

    def test_r4_end_to_end_with_production_adapter(self) -> None:
        """接入生产适配器的 conflict_check——真 registry 假族（零物理外呼）全链路。"""
        registry = _FakeRegistry(_fake_family())
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        resolver = default_route_time_resolver(registry=registry, mcp_snapshot=snapshot)  # type: ignore[arg-type]
        plan = _plan([_day("2027-01-01", [
            _slot("西湖", "09:00", duration_min=60, lng=120.15),
            _slot("灵隐寺", "10:10", duration_min=60, buffer_min=10, lng=120.10),
        ])])
        findings = asyncio.run(_run_check(_state(plan), resolver=resolver))["travel_conflicts"]
        # 120.15→120.10 ≈ 4.7km → transit 档（扩展位未实装）→ r4 降级，零 hard
        assert all(f["severity"] != "hard" for f in findings)
        assert any(f["rule_id"] == "r4" and f["fixable"] is False for f in findings)


class TestProductionConfigurableWiring:
    """B4-02/F1 回归锁（评审 P1）：生产路不注 resolver 缝——conflict_check 经
    TurnRunner 形态 configurable 取 registry/mcp_snapshot。键名=``tools_registry``
    （turn_service.py 生产注入同名面，deep_research/deep_supplement/web_search 同缝
    消费者），键名再漂移（如回落 'registry'）即本测红。"""

    def test_turnrunner_configurable_loads_family_and_resolves_r4(self) -> None:
        registry = _FakeRegistry(_fake_family())
        snapshot = {"servers": {"amap": {"enabled": True, "timeout_s": 5}}}
        plan = _plan([_day("2027-01-01", [
            _slot("西湖", "09:00", duration_min=60, lng=120.15),
            _slot("乐园", "10:40", duration_min=60, buffer_min=10, lng=120.35),
        ])])
        node = conflict_check_node()  # 生产缺省：零 resolver 直注——configurable 缝
        result = asyncio.run(
            node(
                _state(plan),
                {"configurable": {"tools_registry": registry, "mcp_snapshot": snapshot}},
            )
        )
        assert registry.family_calls == 1  # family 装载（键名错配 → 0 装载即红）
        r4 = [f for f in result["travel_conflicts"] if f["rule_id"] == "r4"]
        # 120.15→120.35 ≈ 19km → driving 档（实装）45min：gap 40 < need 45 → hard 检出
        assert r4 and r4[0]["fixable"] is True
        assert not any(
            e.get("reason") == "amap_unavailable" for e in result.get("errors") or []
        )

    def test_unwired_configurable_still_degrades_not_crashes(self) -> None:
        """注入缺席（如单测直调无 configurable）→ r4 降级路径——不崩、留痕。"""
        plan = _plan([_day("2027-01-01", [
            _slot("西湖", "09:00", duration_min=60, lng=120.15),
            _slot("乐园", "10:40", duration_min=60, buffer_min=10, lng=120.35),
        ])])
        result = asyncio.run(conflict_check_node()(_state(plan)))
        assert any(f["rule_id"] == "r4" and f["fixable"] is False for f in result["travel_conflicts"])
        assert {"stage": "conflict", "reason": "amap_unavailable"} in result["errors"]
