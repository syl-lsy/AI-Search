"""unit 层：TravelSpec 校验（nacos-config.md §3 v1.77/v1.78 travel 节）+ 三源种子 parity。

契约锚点（nacos-config.md :571/:575-613）：
- `travel.enabled` 严格布尔（字符串/数字形态拒收——kill switch 防形态漂移）；
- `travel.approval.on_timeout` 枚举 {cancel} 单值域（枚举外拒收；新值须契约增量批扩域）；
- `travel.intake.fields` ≤20 项，逐项 key 非空且唯一 / tier ∈ {1,2,3}；
- `travel.conflict.weather_rule_enabled` / `child_rest_enabled` 严格布尔；
- `travel` 节整节缺失=合法（回落代码缺省 enabled=false——灰度安全）；
- routing.modes +`"travel": "travel"` 行（v1.77；生效前置=批次 2 子图注册）；
- 三源同步：defaults.py SPEC_CONFIG ≡ scripts/nacos_init.py（TestNacosInitScriptParity
  整份 equality 兜底；本文件补 travel 节显式 parity + 契约规则逐条拒收面）。
"""

import copy
from typing import Any

import pytest

from app.config_center.defaults import BUILTIN_DEFAULTS
from app.config_center.validator import AssetValidationError, validate_asset

SPEC_DATA_ID = "ai_search.agent.spec.json"


def _mutated(mutate) -> dict:
    payload = copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID])
    mutate(payload)
    return payload


def _travel_section() -> dict[str, Any]:
    return copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID]["travel"])


class TestTravelSeedDefaults:
    def test_seed_travel_section_exists_and_disabled(self) -> None:
        """批次 2 前置：三源种子落 spec.travel 全节；enabled 缺省 false=G3 现状逐字节。"""
        travel = _travel_section()
        assert travel["enabled"] is False
        assert travel["turn_timeout_s"] == 600
        assert travel["intake"]["confidence_floor"] == 0.70
        assert travel["intake"]["ask_continue_timeout_s"] == 300
        assert travel["approval"] == {"on_timeout": "cancel", "timeout_s": 600}

    def test_seed_intake_fields_twenty_items_three_tiers(self) -> None:
        """字段注册表 20 项三档（6+6+8——契约 §3 v1.77 表逐项）。"""
        fields = _travel_section()["intake"]["fields"]
        assert len(fields) == 20
        tiers = [f["tier"] for f in fields]
        assert tiers.count(1) == 6 and tiers.count(2) == 6 and tiers.count(3) == 8
        keys = [f["key"] for f in fields]
        assert len(set(keys)) == 20
        assert keys[:6] == [
            "origin",
            "destination",
            "travel_dates",
            "duration_days",
            "party_size",
            "budget",
        ]

    def test_seed_intake_rules_four_components_finalized(self) -> None:
        """L0 抽取规则四组件种子定稿（批次 2 真件批落定——与
        nodes/travel_intake.DEFAULT_INTAKE_RULES 逐字同源〔单测锁在 intake 节点测〕；
        条目形态 `<field_key>::<payload>`；运行态持续热更累积）。"""
        rules = _travel_section()["intake"]["rules"]
        assert set(rules) == {"regexes", "date_rules", "city_lexicon", "synonyms"}
        assert all(isinstance(v, list) for v in rules.values())
        assert any(entry.startswith("travel_dates::") for entry in rules["date_rules"])
        assert any("::destination" in entry for entry in rules["city_lexicon"])

    def test_seed_conflict_weather_soft_rules_disabled(self) -> None:
        conflict = _travel_section()["conflict"]
        assert conflict["density_limits"] == {"leisurely": 3, "standard": 4, "compact": 5}
        assert conflict["min_transfer_buffer_min"] == 15
        assert conflict["weather_rule_enabled"] is False
        assert conflict["weather_pp_threshold"] == 60
        assert conflict["child_rest_enabled"] is False
        assert conflict["child_rest_outdoor_max_min"] == 120

    def test_seed_weather_channel_disabled(self) -> None:
        weather = _travel_section()["weather"]
        assert weather == {"enabled": False, "cache_ttl_s": 600, "forecast_days": 7}

    def test_seed_tool_limits_includes_resource_exhaustion_keys(self) -> None:
        """资源耗尽面（本工单）：tool_limits 扩四键（提案值）——发放面 budget 通用
        计账按键取值自动生效（amap_poi/web_search/url_reader/travel_weather）。"""
        assert _travel_section()["tool_limits"] == {
            "fliggy_search": 10,
            "amap_route": 30,
            "amap_poi": 10,
            "web_search": 10,
            "url_reader": 15,
            "travel_weather": 5,
        }

    def test_seed_retry_max_attempts_within_upper_bound(self) -> None:
        """retry.max_attempts 上界 le=5（与 fast/deep 缺省 3 对齐）——种子 3 合法。"""
        retry = _travel_section()["retry"]
        assert 1 <= retry["max_attempts"] <= 5

    def test_seed_expert_five_keys_v178(self) -> None:
        """v1.78 expert 子节五键（全部提案值、缺省=灰度安全；实施归批次 4 装配）。"""
        expert = _travel_section()["expert"]
        assert expert["model_retry_max"] == 2
        assert expert["model_fallback_chain"] == []
        assert expert["max_model_calls"] == 25
        assert expert["pii_guard_enabled"] is True
        assert expert["pii_guard_strategy"] == "mask"

    def test_seed_orchestrate_recursion_and_budget_keys_b4(self) -> None:
        """批次 4（钉定书 §6.1——本批唯一 spec 键增量）：orchestrate 扩两键提案值
        ——recursion_limit=40（统筹图 recursion_limit，deep 用 25 配三子代理、
        travel 四专家+重派给余量）/ token_budget=500000（镜像 spec.deep.token_budget
        形态，TravelExpertGate task 前查）；既有 redispatch_max=1 不动。"""
        orch = _travel_section()["orchestrate"]
        assert orch["redispatch_max"] == 1
        assert orch["recursion_limit"] == 40
        assert orch["token_budget"] == 500000

    def test_seed_routing_modes_travel_row(self) -> None:
        """routing.modes +travel 行（v1.77；未注册期层②兜底+400001 灰度闸=行为零变化）。"""
        routing = copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID])["routing"]
        assert routing["modes"] == {"fast": "fast", "deep": "deep", "travel": "travel"}

    def test_seed_spec_still_validates(self) -> None:
        assert validate_asset(SPEC_DATA_ID, BUILTIN_DEFAULTS[SPEC_DATA_ID]) == (
            BUILTIN_DEFAULTS[SPEC_DATA_ID]
        )

    def test_nacos_init_seed_travel_parity(self) -> None:
        """scripts/nacos_init.py 双投影 parity（TestNacosInitScriptParity 整份 equality
        的 travel 节显式定位版——单侧漂移时给出可读失败）。"""
        import importlib.util
        from pathlib import Path

        script_path = (
            Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
        )
        spec = importlib.util.spec_from_file_location("nacos_init_travel_parity", script_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        assert script_spec["travel"] == _travel_section()
        assert script_spec["routing"] == copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID])["routing"]


class TestTravelSpecValidation:
    def test_section_missing_is_legal(self) -> None:
        """travel 节整节缺失=合法（回落代码缺省 enabled=false——灰度安全）。"""
        payload = _mutated(lambda p: p.pop("travel"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_enabled_strict_bool(self) -> None:
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, _mutated(lambda p: p["travel"].update({"enabled": "true"})))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, _mutated(lambda p: p["travel"].update({"enabled": 1})))

    def test_approval_on_timeout_single_value_domain(self) -> None:
        """on_timeout ∈ {cancel} 单值域（枚举外拒收——裁决门禁止静默放行红线）。"""
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["approval"].update({"on_timeout": "hybrid"})),
            )

    def test_intake_fields_over_twenty_rejected(self) -> None:
        def _overflow(p: dict) -> None:
            p["travel"]["intake"]["fields"] = p["travel"]["intake"]["fields"] + [
                {"key": f"extra_{i}", "tier": 3} for i in range(3)
            ]

        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, _mutated(_overflow))

    def test_intake_field_tier_out_of_domain_rejected(self) -> None:
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["intake"]["fields"][0].update({"tier": 4})),
            )

    def test_intake_field_key_empty_rejected(self) -> None:
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["intake"]["fields"][0].update({"key": ""})),
            )

    def test_intake_field_key_duplicate_rejected(self) -> None:
        def _dup(p: dict) -> None:
            p["travel"]["intake"]["fields"][1]["key"] = p["travel"]["intake"]["fields"][0]["key"]

        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, _mutated(_dup))

    def test_intake_rules_regex_redos_rejected(self) -> None:
        """rules.regexes 逐条 check_regex_rule（B15 同族第五处——compile 失败与灾难性
        回溯（ReDoS）形态静态拒收；评审 P2 清偿：条目形态 `<field_key>::<pattern>`
        取 payload 段校验，键段不参与正则校验；合法种子逐条过校验零误拒）。"""
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["intake"]["rules"].update(
                    {"regexes": ["origin::(a+)+$"]})),
            )
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["intake"]["rules"].update(
                    {"regexes": ["origin::[未闭合"]})),
            )
        # 合法种子整份过校验（零误拒负向锁）
        assert validate_asset(SPEC_DATA_ID, _mutated(lambda p: None)) is not None

    def test_conflict_soft_rules_strict_bool(self) -> None:
        """conflict 两 soft 规则开关严格布尔（字符串/数字形态拒收——kill switch）。"""
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["conflict"].update({"weather_rule_enabled": "true"})),
            )
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["conflict"].update({"child_rest_enabled": 0})),
            )

    def test_retry_max_attempts_upper_bound(self) -> None:
        """残余 #12/本工单：retry.max_attempts 上界 le=5（对齐 fast/deep 缺省 3）——
        超大值（Nacos 热更）发布口拒收。"""
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["retry"].update({"max_attempts": 6})),
            )
        assert validate_asset(
            SPEC_DATA_ID,
            _mutated(lambda p: p["travel"]["retry"].update({"max_attempts": 5})),
        ) is not None

    def test_tool_limits_extended_keys_validate(self) -> None:
        """四新键经校验面（dict[str,int] 开放键席）；非整数形态拒收。"""
        payload = _mutated(
            lambda p: p["travel"]["tool_limits"].update(
                {"amap_poi": 10, "web_search": 10, "url_reader": 15, "travel_weather": 5}
            )
        )
        assert validate_asset(SPEC_DATA_ID, payload) is not None
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["tool_limits"].update({"web_search": "ten"})),
            )

    def test_orchestrate_recursion_and_budget_validation(self) -> None:
        """批次 4 扩两键校验面（钉定书 §6.1 Field 形态：recursion_limit ge=1 /
        token_budget ge=1）——零值/非数值串/带小数浮点发布口拒收；合法种子整份过
        校验。注：pydantic 宽类型对数值字符串（"40"）做强制接受，与全库 int 键
        口径一致（tool_limits 同判据——非数值串拒收、数值串强制）。"""
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["orchestrate"].update({"recursion_limit": 0})),
            )
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["orchestrate"].update({"token_budget": 0})),
            )
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["orchestrate"].update({"recursion_limit": "abc"})),
            )
        with pytest.raises(AssetValidationError):
            validate_asset(
                SPEC_DATA_ID,
                _mutated(lambda p: p["travel"]["orchestrate"].update({"token_budget": 50.5})),
            )
        payload = _mutated(
            lambda p: p["travel"]["orchestrate"].update({"recursion_limit": 1, "token_budget": 1})
        )
        assert validate_asset(SPEC_DATA_ID, payload) is not None


class TestMcpPlaceholderEntriesContractShape:
    """残余 #15/本工单：契约 §2 mcp.json 12306/variflight 占位条目补 role/
    timeout_s/circuit/command_env 后可过 validator（消除照契约形态发布被拒收的矛盾）。"""

    MCP_DATA_ID = "ai_search.agent.mcp.json"

    @staticmethod
    def _placeholder_entries() -> dict[str, Any]:
        return {
            "12306": {
                "enabled": False,
                "role": "travel_booking",
                "transport": "stdio",
                "command_env": "RAILWAY_MCP_COMMAND",
                "timeout_s": 30,
                "circuit": {"failure_threshold": 3, "cooldown_s": 60},
            },
            "variflight": {
                "enabled": False,
                "role": "travel_booking",
                "transport": "stdio",
                "command_env": "VARIFLIGHT_MCP_COMMAND",
                "timeout_s": 30,
                "circuit": {"failure_threshold": 3, "cooldown_s": 60},
            },
        }

    def test_placeholder_entries_pass_mcp_validation(self) -> None:
        payload = copy.deepcopy(BUILTIN_DEFAULTS[self.MCP_DATA_ID])
        payload["servers"].update(self._placeholder_entries())
        assert validate_asset(self.MCP_DATA_ID, payload) == payload

    def test_bare_placeholder_form_is_rejected(self) -> None:
        """契约旧形态（仅 enabled+transport）确被 validator 拒收——钉正必要性锚。"""
        payload = copy.deepcopy(BUILTIN_DEFAULTS[self.MCP_DATA_ID])
        payload["servers"]["12306"] = {"enabled": False, "transport": "stdio"}
        with pytest.raises(AssetValidationError):
            validate_asset(self.MCP_DATA_ID, payload)
