"""unit：TripPlan 契约模型族（travel 批次 4——钉定书 §二落地，TDD 先红后绿）。

契约锚点（钉定书 docs/research/travel-b4-interface-sheet-20261231.md §二）：
- 模型族落点 `app/schemas/trip.py`（单一事实源——agent→schemas 受控依赖边仅
  trip 族开设，双源禁令随钉定书废止〔仅 trip 族〕）；
- 族结构钉定：TripPlan + TransportCard/HotelCard/AttractionCard/DiningCard/
  SpecialtyCard + days/slots/budget/backups/reminders/dataSources；
- **溯源对 (source, date) 强制**：凡 range/amount/rating/operatingStatus/weather
  一律成对强制（缺一即 ValidationError）；
- **GCJ-02 注记**：GeoPoint docstring 钉坐标系（全链路零转换——高德原生→存储→
  前端 JS API），单测锁 docstring 含 GCJ-02；
- 枚举面：pace 三值 / archetype 六值 / transport.leg 双腿值域封闭；
- **机械断言不进模型校验器**（双腿齐/每日恰一主锚/坐标 ∈ bbox 下沉冲突引擎
  r1/r2/r3/r5——立项 §3.3 钉字，防模型侧校验失败误伤结构化输出回喂）；
- 专家 response_format=域捆绑模型四件（钉定书 §二 Expert bundles）。

字段级明细取立项 §3.3 + 外部技能 trip-data.schema 蓝本口径（钉定书 §二钉字：
字段明细以蓝本为准、族结构/溯源纪律/枚举面以钉定书为准）；蓝本不在本仓，字段级
选择（Slot.duration_min 缺省 60 等）由本文件+实现 docstring 登记为构建决策。
"""

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.trip import (
    AttractionCard,
    AttractionExpertOutput,
    Backup,
    Budget,
    BudgetItem,
    DataSource,
    DayPlan,
    DiningCard,
    DiningExpertOutput,
    GeoPoint,
    HotelCard,
    HotelExpertOutput,
    OperatingStatus,
    PriceInfo,
    Provenance,
    Slot,
    SpecialtyCard,
    TransportCard,
    TransportExpertOutput,
    TripPlan,
    WeatherDay,
    WeatherHint,
)

# ── 构造基座 ──

_PROV = {"source": "fliggy", "date": "2027-01-01"}
_COORD = {"lng": 120.15, "lat": 30.28}
_BBOX = {
    "sw": {"lng": 119.9, "lat": 30.0},
    "ne": {"lng": 120.5, "lat": 30.6},
}


def _slot(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "period": "morning",
        "name": "西湖",
        "time": "09:00",
        "coord": dict(_COORD),
        "buffer_min": 15,
        "duration_min": 90,
    }
    base.update(overrides)
    return base


def _day(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "date": "2027-01-02",
        "weekday": "saturday",
        "archetype": "city",
        "lead_anchor": "西湖",
        "slots": [_slot()],
    }
    base.update(overrides)
    return base


def _plan(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "杭州两日",
        "start_date": "2027-01-01",
        "end_date": "2027-01-03",
        "destination": {"name": "杭州", "bbox": _BBOX},
        "days": [_day()],
    }
    base.update(overrides)
    return base


# ---- ① 溯源对 (source, date) 强制 ----


class TestProvenancePair:
    def test_provenance_requires_both_source_and_date(self) -> None:
        with pytest.raises(ValidationError):
            Provenance(source="fliggy")  # type: ignore[call-arg]  # 缺 date
        with pytest.raises(ValidationError):
            Provenance(date="2027-01-01")  # type: ignore[call-arg]  # 缺 source
        pair = Provenance(source="fliggy", date="2027-01-01")
        assert pair.source == "fliggy" and pair.date == "2027-01-01"

    def test_price_range_carries_four_tuple(self) -> None:
        with pytest.raises(ValidationError):
            PriceInfo(range="800-1200", currency="CNY", source="fliggy")  # type: ignore[call-arg]  # 缺 date
        price = PriceInfo.model_validate(
            {"range": "800-1200", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"}
        )
        assert price.range == "800-1200"

    def test_rating_carries_provenance(self) -> None:
        with pytest.raises(ValidationError):
            from app.schemas.trip import Rating

            Rating(score=4.5)  # type: ignore[call-arg]  # 缺 source/date

    def test_operating_status_carries_provenance(self) -> None:
        with pytest.raises(ValidationError):
            OperatingStatus(verified=True, closed_days=["monday"])  # type: ignore[call-arg]  # 缺 provenance

    def test_budget_item_requires_provenance(self) -> None:
        """B4-06：BudgetItem.amount 一律带溯源对 (source, date)——可空旁路关闭
        （对齐 Provenance/PriceInfo/Rating 已强制面；缺/None 均 ValidationError）。"""
        with pytest.raises(ValidationError):
            BudgetItem(category="交通", amount=100.0)  # type: ignore[call-arg]  # 缺 provenance
        with pytest.raises(ValidationError):
            BudgetItem.model_validate({"category": "交通", "amount": 100.0, "provenance": None})
        item = BudgetItem(
            category="交通",
            amount=100.0,
            provenance=Provenance(source="fliggy", date="2027-01-01"),
        )
        assert item.provenance.source == "fliggy"
        assert item.model_dump(by_alias=True)["provenance"]["source"] == "fliggy"

    def test_weather_carries_provenance(self) -> None:
        with pytest.raises(ValidationError):
            WeatherDay(summary="小雨", temp_range="8-12℃", precip_prob=70, wind="3级")  # type: ignore[call-arg]
        day = WeatherDay.model_validate(
            {
                "summary": "小雨",
                "temp_range": "8-12℃",
                "precip_prob": 70,
                "wind": "3级",
                "provenance": dict(_PROV),
            }
        )
        assert day.precip_prob == 70


# ---- ② GCJ-02 坐标注记 ----


class TestGeoPointGcj02:
    def test_docstring_pins_gcj02(self) -> None:
        assert GeoPoint.__doc__ is not None and "GCJ-02" in GeoPoint.__doc__

    def test_bounds_validated(self) -> None:
        with pytest.raises(ValidationError):
            GeoPoint(lng=200.0, lat=30.0)
        with pytest.raises(ValidationError):
            GeoPoint(lng=120.0, lat=99.0)
        assert GeoPoint(lng=120.15, lat=30.28).lng == 120.15


# ---- ③ 族结构与序列化面（camelCase artifact 形态） ----


class TestTripPlanShape:
    def test_minimal_plan_roundtrip(self) -> None:
        plan = TripPlan.model_validate(_plan())
        assert plan.title == "杭州两日"
        assert plan.pace == "standard"
        assert plan.days[0].slots[0].name == "西湖"
        artifact = plan.to_artifact()
        assert artifact["startDate"] == "2027-01-01"  # camelCase 契约面
        assert artifact["destination"]["bbox"]["sw"]["lng"] == 119.9
        assert artifact["days"][0]["leadAnchor"] == "西湖"
        assert artifact["days"][0]["slots"][0]["bufferMin"] == 15
        assert artifact["days"][0]["slots"][0]["researchLinks"] == []
        assert TripPlan.model_validate(artifact).title == "杭州两日"  # 回灌幂等

    def test_pace_enum_closed(self) -> None:
        with pytest.raises(ValidationError):
            TripPlan.model_validate({**_plan(), "pace": "frantic"})

    def test_archetype_enum_six_values(self) -> None:
        for value in ("arrival", "city", "day-trip", "weather-buffer", "food-day", "departure"):
            TripPlan.model_validate(_plan(days=[_day(archetype=value)]))
        with pytest.raises(ValidationError):
            TripPlan.model_validate(_plan(days=[_day(archetype="museum")]))

    def test_time_format_pinned(self) -> None:
        with pytest.raises(ValidationError):
            Slot.model_validate({**_slot(), "time": "9点"})
        assert Slot.model_validate({**_slot(), "time": "23:59"}).time == "23:59"

    def test_date_format_pinned(self) -> None:
        with pytest.raises(ValidationError):
            DayPlan.model_validate({**_day(), "date": "2027/01/02"})

    def test_budget_block(self) -> None:
        budget = Budget.model_validate(
            {
                "regionBand": "华东二线",
                "categories": [
                    {"category": "住宿", "amount": 1600, "currency": "CNY", "provenance": dict(_PROV)}
                ],
                "hiddenCosts": ["景区接驳"],
                "statedBudget": dict(_PROV),
                "overagePercent": 0.05,
            }
        )
        assert budget.overage_percent == pytest.approx(0.05)
        assert budget.stated_budget is not None
        assert Budget().overage_percent == 0.0  # 缺省零超支

    def test_backups_with_alias(self) -> None:
        payload = {"trigger": "闭园", "replaces": "西湖", "with": "雷峰塔"}
        backup = Backup.model_validate(payload)
        assert backup.with_ == "雷峰塔"
        assert backup.model_dump(by_alias=True)["with"] == "雷峰塔"  # 契约键名 "with"

    def test_data_sources_url_whitelist(self) -> None:
        with pytest.raises(ValidationError):
            DataSource.model_validate(
                {"refNo": 1, "url": "javascript:alert(1)", "title": "x", "date": "2027-01-01"}
            )
        ds = DataSource.model_validate(
            {"refNo": 1, "url": "https://example.com/a", "title": "官网", "date": "2027-01-01"}
        )
        assert ds.ref_no == 1

    def test_plan_holds_domain_card_lists(self) -> None:
        """r7/r8/r9 冲突规则与前端卡片渲染需消费景点/餐饮/特产完整卡对象——TripPlan
        比照 transport/hotels 持有 attractions/dining/specialties 卡列表（钉定书 §二
        骨架未列出的承载位补充——实现 docstring 登记为构建决策，归 architect 批注）。"""
        plan = TripPlan.model_validate(
            _plan(
                attractions=[
                    {
                        "name": "灵隐寺",
                        "city": "杭州",
                        "booking": {"status": "可订"},
                        "coord": {"lng": 120.10, "lat": 30.24},
                    }
                ],
                dining=[
                    {
                        "name": "楼外楼",
                        "city": "杭州",
                        "address": "孤山路30号",
                        "operatingStatus": {"verified": True, "closedDays": [], "provenance": dict(_PROV)},
                    }
                ],
                specialties=[
                    {
                        "name": "龙井",
                        "origin": "杭州",
                        "price": {"range": "80-300", "currency": "CNY", "source": "web", "date": "2027-01-01"},
                        "whereToBuy": "河坊街",
                    }
                ],
            )
        )
        assert plan.attractions[0].name == "灵隐寺"
        assert plan.dining[0].operating_status.verified is True
        artifact = plan.to_artifact()
        assert artifact["attractions"][0]["booking"]["status"] == "可订"
        assert artifact["dining"][0]["operatingStatus"]["verified"] is True


# ---- ④ 五域卡字段族 ----


class TestDomainCards:
    def test_transport_card_leg_enum_and_anchors(self) -> None:
        card = TransportCard.model_validate(
            {
                "leg": "outbound",
                "date": "2027-01-01",
                "fromStation": "上海虹桥",
                "toStation": "杭州东",
                "departTime": "08:00",
                "arriveTime": "09:10",
                "carrier": "G7315",
                "tripNo": "G7315",
                "price": {"range": "73-90", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
                "recommendedArrival": "09:25",
            }
        )
        assert card.leg == "outbound"
        assert card.recommended_arrival == "09:25"
        with pytest.raises(ValidationError):
            TransportCard.model_validate({**card.model_dump(by_alias=True), "leg": "oneway"})

    def test_hotel_card_eight_fields_plus_coord(self) -> None:
        card = HotelCard.model_validate(
            {
                "name": "西湖索菲特",
                "checkIn": "2027-01-01",
                "checkOut": "2027-01-03",
                "address": "杭州上城区",
                "price": {"range": "700-900", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
                "rating": {"score": 4.6, "source": "web", "date": "2027-01-01"},
                "amenities": ["泳池"],
                "booking": {"status": "确认可订", "mustBookBy": "2027-01-01"},
                "coord": dict(_COORD),
            }
        )
        assert card.coord.lat == 30.28

    def test_attraction_card_booking_status(self) -> None:
        card = AttractionCard.model_validate(
            {
                "name": "灵隐寺",
                "city": "杭州",
                "visitDate": "2027-01-02",
                "rating": {"score": 4.7, "source": "web", "date": "2027-01-01"},
                "price": {"range": "30-45", "currency": "CNY", "source": "fliggy", "date": "2027-01-01"},
                "tips": ["早高峰人流大"],
                "booking": {"status": "需提前一日预约"},
                "coord": dict(_COORD),
            }
        )
        assert card.booking.status == "需提前一日预约"

    def test_dining_card_operating_status(self) -> None:
        card = DiningCard.model_validate(
            {
                "name": "楼外楼",
                "city": "杭州",
                "address": "孤山路30号",
                "signature": "西湖醋鱼",
                "operatingStatus": {
                    "verified": True,
                    "closedDays": ["tuesday"],
                    "provenance": dict(_PROV),
                },
            }
        )
        assert card.operating_status.verified is True

    def test_specialty_card(self) -> None:
        card = SpecialtyCard.model_validate(
            {
                "name": "西湖龙井",
                "origin": "杭州",
                "price": {"range": "80-300", "currency": "CNY", "source": "web", "date": "2027-01-01"},
                "rating": None,
                "whereToBuy": "河坊街",
                "shippingNote": "易碎",
                "timingHint": "明前最佳",
                "note": None,
            }
        )
        assert card.where_to_buy == "河坊街"


# ---- ⑤ 专家 response_format 域捆绑模型四件 ----


class TestExpertBundles:
    def test_transport_bundle(self) -> None:
        out = TransportExpertOutput.model_validate({"transport": []})
        assert out.transport == []

    def test_hotel_bundle(self) -> None:
        assert HotelExpertOutput.model_validate({"hotels": []}).hotels == []

    def test_attraction_bundle_carries_weather_hints(self) -> None:
        out = AttractionExpertOutput.model_validate(
            {
                "attractions": [],
                "weatherHints": [
                    {
                        "date": "2027-01-02",
                        "summary": "小雨",
                        "tempRange": "8-12℃",
                        "precipProb": 70,
                        "wind": "3级",
                        "warning": None,
                        "provenance": dict(_PROV),
                    }
                ],
            }
        )
        assert out.weather_hints[0].precip_prob == 70

    def test_dining_bundle_carries_specialties(self) -> None:
        out = DiningExpertOutput.model_validate(
            {
                "dining": [],
                "specialties": [
                    {
                        "name": "龙井",
                        "origin": "杭州",
                        "price": {"range": "80-300", "currency": "CNY", "source": "web", "date": "2027-01-01"},
                        "whereToBuy": "河坊街",
                    }
                ],
            }
        )
        assert out.specialties[0].name == "龙井"

    def test_weather_hint_provenance_mandatory(self) -> None:
        with pytest.raises(ValidationError):
            WeatherHint.model_validate({"date": "2027-01-02", "summary": "多云"})


# ---- ⑥ 机械断言不进模型校验器（下沉冲突引擎 r1/r2/r3/r5） ----


class TestMechanicalAssertionsDeferredToEngine:
    def test_single_leg_accepted_by_model(self) -> None:
        """双腿齐（outbound+return）=冲突引擎 r1/r2 机械断言——模型只锁 leg 值域。"""
        plan = TripPlan.model_validate(_plan(transport=[]))
        assert plan.transport == []  # 单腿/零腿构造合法——不阻塞结构化输出回喂

    def test_lead_anchor_freeform_accepted(self) -> None:
        """每日恰一主锚=引擎 r3 校验面——模型不锁 lead_anchor 与 slot 名匹配。"""
        day = DayPlan.model_validate({**_day(), "leadAnchor": "不存在的主锚"})
        assert day.lead_anchor == "不存在的主锚"

    def test_coord_outside_bbox_accepted_by_model(self) -> None:
        """坐标 ∈ bbox=引擎 r5 校验面——模型只锁经纬度值域。"""
        day = DayPlan.model_validate(_day(slots=[_slot(coord={"lng": 139.0, "lat": 35.0})]))
        assert day.slots[0].coord.lng == 139.0
