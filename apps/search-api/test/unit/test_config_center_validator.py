"""unit 层：config_center/validator.py——五 dataId 结构校验 + 密钥嗅探（nacos-config.md §1~§3）。

钉住的语义：
- 校验范围 = 键位结构 + §3 数值范围规则 + 顶层信封（schema_version/updated_at 必带）；
  prompts 键缺失不拒收（§1「Nacos 键缺失时回落默认」）；
- 密钥嗅探：值中出现疑似密钥形态（`^(sk-|tvly-|fc-|as_sk-)`）或敏感字段名（key/secret/
  token/password）带非 env 名值 → 整版拒收（§2 ADR-005 安全条款）；错误信息只含字段
  定位路径，绝不含值本身（密钥内容不入日志）；
- 单条规则与契约逐条对应（见各用例 docstring 的 § 标注）。
"""
import copy
import json
import re
from typing import Any

import pytest

from app.config_center.defaults import BUILTIN_DEFAULTS
from app.config_center.validator import (
    SAFETY_FIELD_TOKEN,
    SAFETY_REPLY_LINE_PREFIXES,
    AssetValidationError,
    SYNTHESIS_VARIANT_PREFIXES,
    safety_token_warnings,
    sniff_secret_violations,
    synthesis_grounding_warnings,
    validate_asset,
)

SPEC_DATA_ID = "ai_search.agent.spec.json"
MCP_DATA_ID = "ai_search.agent.mcp.json"
PROMPTS_DATA_ID = "ai_search.agent.prompts.json"
SKILLS_DATA_ID = "ai_search.agent.skills.json"
MODEL_DATA_ID = "ai_search.model.mapping.json"


def _mutated(data_id: str, mutate) -> dict:
    payload = copy.deepcopy(BUILTIN_DEFAULTS[data_id])
    mutate(payload)
    return payload


class TestDefaultsValidate:
    def test_all_five_defaults_validate(self):
        """L4 内置默认必须全部过校验——降级阶梯的最低一级自身合法。"""
        for data_id, payload in BUILTIN_DEFAULTS.items():
            assert validate_asset(data_id, payload) == payload

    def test_unknown_data_id_rejected(self):
        with pytest.raises(AssetValidationError):
            validate_asset("ai_search.agent.unknown.json", {"schema_version": 1})


class TestEnvelope:
    def test_missing_schema_version_rejected(self):
        payload = _mutated(MCP_DATA_ID, lambda p: p.pop("schema_version"))
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_empty_updated_at_rejected(self):
        payload = _mutated(MCP_DATA_ID, lambda p: p.update({"updated_at": ""}))
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)


class TestSecretSniffing:
    @pytest.mark.parametrize(
        "literal",
        ["sk-abc123", "tvly-real-key-9", "fc-live-1", "as_sk-xyz"],
    )
    def test_secret_literal_in_any_value_rejected(self, literal):
        """密钥字面量出现在任何字符串值中 → 整版拒收（§2 安全条款）。"""
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"auth": literal}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_sensitive_field_with_non_env_value_rejected(self):
        """字段名含 key/secret/token/password 且值非 env 名 → 拒收（§2）。"""
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"api_key": "hunter2"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_sniff_violations_report_paths_not_values(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"auth": "tvly-secret-value"}),
        )
        violations = sniff_secret_violations(payload)
        assert violations, "应检出违规"
        assert all("tvly-secret-value" not in v for v in violations), "违规描述只含路径不含值"
        joined = "\n".join(violations)
        assert "tavily" in joined and "auth" in joined

    def test_env_name_values_pass(self):
        """env 指针值（TAVILY_API_KEY 等）不是密钥——放行（§2「值只能是指针」）。"""
        assert sniff_secret_violations(BUILTIN_DEFAULTS[MCP_DATA_ID]) == []

    def test_nested_secret_in_prompts_rejected(self):
        """嗅探按契约锚定口径（匹配 `^(sk-|tvly-|fc-|as_sk-)`）——值以前缀开头的深层字符串也拒收。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"fast.rewrite": "sk-abc123def456"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_mid_string_dash_not_false_positive(self):
        """非开头子串（如 task-xxx）不误伤——契约正则为开头锚定。

        注：v1.20 起 fast.rewrite 覆盖值须含 `"search_strategy"`（§3 校验条 1）、v1.27 起
        还须含**枚举串本体**（`"search_strategy":"direct|verify|web|recall"` 与
        `|navigational|other"`，散文提及不算），故本用例取值带上两处契约形态
        （本用例只验密钥嗅探不误伤，与内容规则正交）。
        """
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.rewrite": (
                        '前缀 task-123 "search_strategy":"direct|verify|web|recall" '
                        '"query_type":"factoid|how_to|navigational|other" 后缀'
                    )
                }
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload


class TestMcpRules:
    def test_env_pointer_must_be_env_name(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"url_env": "https://evil.example/mcp"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_http_transport_requires_url_env(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"url_env": ""}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_stdio_transport_requires_command_env(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["bocha"].update({"command_env": ""}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_unknown_role_rejected(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"role": "backup_search"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_unknown_transport_rejected(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"transport": "grpc"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)


class TestMcpSearxngChain:
    """§2 v1.18：搜索兜底链式化——searxng（fallback_search 链首）→ anysearch
    （fallback_search_secondary 次级）。客户端（validator/defaults）必须先于 v1.18
    mcp.json 发布同步，否则发布时整份配置被校验拒收（契约 §8 init 顺序红线）。"""

    def test_defaults_full_mcp_list_passes_validator(self):
        """L4 内置默认 mcp 清单（v1.18 六源）全量过校验——发布前置条件。"""
        payload = BUILTIN_DEFAULTS[MCP_DATA_ID]
        assert validate_asset(MCP_DATA_ID, payload) == payload

    def test_searxng_entry_matches_contract(self):
        """§2 v1.18 searxng 条目逐字对齐：stdio 指针 + timeout 5 + 无 auth
        （自部署环回无密钥——auth 指针不得出现）。"""
        entry = BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"].get("searxng")
        assert entry is not None, "searxng 条目缺失"
        assert entry["enabled"] is True
        assert entry["role"] == "fallback_search"
        assert entry["transport"] == "stdio"
        assert entry["command_env"] == "SEARXNG_MCP_COMMAND"
        assert entry["args_env"] == "SEARXNG_MCP_ARGS"
        assert entry["timeout_s"] == 5
        assert entry["circuit"] == {"failure_threshold": 3, "cooldown_s": 60}
        assert "auth" not in entry, "自部署环回无密钥——searxng 条目不得带 auth 字段"

    def test_searxng_precedes_anysearch_in_chain_order(self):
        """链序锁死：searxng（fallback_search 链首）在 anysearch（次级）之前。"""
        order = list(BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"])
        assert "searxng" in order and "anysearch" in order
        assert order.index("searxng") < order.index("anysearch")

    def test_anysearch_role_is_fallback_search_secondary(self):
        """§2 v1.18：anysearch 降为链上次级——role=fallback_search_secondary，
        其余字段不动（链序 searxng→anysearch）。"""
        entry = BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"]["anysearch"]
        assert entry["role"] == "fallback_search_secondary"

    def test_fallback_search_secondary_role_accepted(self):
        """validator 枚举已扩 fallback_search_secondary——v1.18 mcp.json 可发布的前提。"""
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"role": "fallback_search_secondary"}),
        )
        assert validate_asset(MCP_DATA_ID, payload) == payload


class TestMcpTravelFliggy:
    """§2 v1.77 travel 四通道——fliggy（飞猪AI）条目键面锁定（travel 批次 3 工具层）。

    契约溯源（nacos-config.md §2 fliggy 条目注记 + McpRole 枚举发布次序钉字）：
    flyai-cli（npm，stdout 单行 JSON）→ 自研薄 stdio MCP wrapper（沿 searxng_mcp.py
    先例）；enabled=false 灰度=关闸期现状逐字节 G3；无 auth 字段=FLYAI_API_KEY 仅
    增强、零配置可用；wrapper 实装=apps/search-api/app/agent/tools/travel/fliggy.py
    （护栏单测 test_travel_fliggy_mcp.py——畸形输出同失败处置入降级链 R-T1）。
    """

    def test_fliggy_entry_matches_contract(self):
        """fliggy 条目逐字对齐契约 §2 JSON：stdio 双指针 + timeout 30 + 无 auth
        （FLYAI_API_KEY 仅增强结果零配置可用——不进 mcp.json 键面）。"""
        entry = BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"].get("fliggy")
        assert entry is not None, "fliggy 条目缺失（批次 3 mcp.json 三源同步欠账）"
        assert entry["enabled"] is False
        assert entry["role"] == "travel_booking"
        assert entry["transport"] == "stdio"
        assert entry["command_env"] == "FLIGGY_MCP_COMMAND"
        assert entry["args_env"] == "FLIGGY_MCP_ARGS"
        assert entry["timeout_s"] == 30
        assert entry["circuit"] == {"failure_threshold": 3, "cooldown_s": 60}
        assert "auth" not in entry, "FLYAI_API_KEY 仅增强零配置可用——fliggy 条目不得带 auth 字段"

    def test_travel_booking_role_accepted(self):
        """validator McpRole 已扩 travel_booking——fliggy mcp.json 可发布的前提
        （§2 发布次序钉字：先同步 validator 再发 mcp.json）。"""
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["tavily"].update({"role": "travel_booking"}),
        )
        assert validate_asset(MCP_DATA_ID, payload) == payload

    def test_fliggy_wrapper_command_env_pointer_shape(self):
        """stdio 指针形态：command_env/args_env 为 .env 变量名形态（wrapper 启动指针
        非密钥——flyai-cli 真实命令在 .env 的 FLYAI_CLI_COMMAND/FLYAI_CLI_ARGS，
        wrapper 子进程经进程环境读取，不进本文件）。"""
        entry = BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"]["fliggy"]
        assert entry["command_env"].isupper() and "_" in entry["command_env"]
        assert entry["args_env"].isupper() and "_" in entry["args_env"]


class TestPromptsRules:
    def test_prompt_value_must_be_string(self):
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"fast.rewrite": 123}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_suggest_pool_over_eight_rejected(self):
        """§1 v1.11：数组长度 0~8，越界拒收。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"home.suggest_pool": [f"问题{i}" for i in range(9)]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_suggest_pool_empty_string_entry_rejected(self):
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"home.suggest_pool": ["合法问题", ""]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_suggest_pool_overlong_entry_rejected(self):
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"home.suggest_pool": ["x" * 201]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_suggest_pool_empty_array_legal(self):
        """§1 v1.11：空数组合法（前端聚焦态不渲染面板）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"home.suggest_pool": []}),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_missing_prompt_key_allowed(self):
        """§1：Nacos 键缺失回落内置默认——缺键不拒收。"""
        payload = _mutated(PROMPTS_DATA_ID, lambda p: p["prompts"].pop("fast.rewrite"))
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload


class TestSpecRules:
    def test_type_query_map_missing_other_rejected(self):
        """§3：type_query_map 键必须覆盖 7 类枚举（缺 other 拒收）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["fast"]["type_query_map"].pop("other"))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("pair", [[3, 2], [0, 1], [2, 5]])
    def test_type_query_map_range_rejected(self, pair):
        """§3：各区间 1≤min≤max≤4。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["fast"]["type_query_map"].update({"other": pair}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_read_min_over_read_max_rejected(self):
        """§3：read_min ≤ read_max。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"read_min": 6}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_reflect_rounds_over_max_rejected(self):
        """§3：reflect_rounds ≤ max_reflect_rounds。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"reflect_rounds": 4}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_recursion_limit_zero_rejected(self):
        """§3：recursion_limit > 0。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["fast"].update({"recursion_limit": 0}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_retry_backoff_factor_below_one_rejected(self):
        """§3：retry.initial_interval_s > 0 且 backoff_factor ≥ 1。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["fast"]["retry"].update({"backoff_factor": 0.5}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_compact_fraction_order_rejected(self):
        """§3：0 < keep_fraction < trigger_fraction < 1。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["deep"]["compact"].update({"keep_fraction": 0.9}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_code_exec_cpu_limit_over_four_rejected(self):
        """§3 v1.5：0 < code_exec_cpu_limit ≤ 4（核）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"code_exec_cpu_limit": 5}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_code_exec_mem_limit_out_of_range_rejected(self):
        """§3 v1.5：256 ≤ code_exec_mem_limit_mb ≤ 8192（MB）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"code_exec_mem_limit_mb": 128}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_max_search_calls_defaults_five_and_missing_key_legal(self):
        """§3 v1.54（deep web_search 预算帽）：种子 5；键缺失合法（缺省回落=裁决值，
        零 Nacos 发布即生效）。"""
        from app.config_center.validator import DeepSpec

        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]["max_search_calls"] == 5
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].pop("max_search_calls"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload
        assert DeepSpec.model_validate(payload["deep"]).max_search_calls == 5

    def test_max_search_calls_override_accepted(self):
        """§3 v1.54：≥1 的整数值合法（调值 = 单键热更）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"max_search_calls": 3}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("value", [0, -1])
    def test_max_search_calls_below_one_rejected(self, value):
        """§3 v1.54：int ≥ 1（非法拒收——沿既有键同款）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["deep"].update({"max_search_calls": value}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_turn_conflict_invalid_value_rejected(self):
        """§3 v1.6：default_on_conflict ∈ {reject, enqueue, interrupt, rollback}。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["turn"].update({"default_on_conflict": "bogus"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_turn_section_missing_allowed(self):
        """§3 v1.6：turn 节整节缺失 → 回落代码内置默认（组装层告警），校验不拒收。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p.pop("turn"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_followups_count_over_five_rejected(self):
        """§3 v1.10：1 ≤ followups.count ≤ 5（与 turns.followups ≤5 对齐）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["followups"].update({"count": 6}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_followups_hold_window_margin_rejected(self):
        """§3 v1.10 P1：sse_hold_window_ms ≥ generate_timeout_ms + 2000（强制裕量）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["followups"].update({"sse_hold_window_ms": 8_500}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_routing_default_mode_not_in_modes_rejected(self):
        """§3 v1.13：default_mode 须存在于 modes（经 modes[default_mode] 解析为图名）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["routing"].update({"default_mode": "ultra"}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_routing_empty_modes_rejected(self):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["routing"].update({"modes": {}}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_max_answer_chars_zero_rejected(self):
        """§3 v1.14：max_answer_chars 为正整数（>0）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["fast"].update({"max_answer_chars": 0}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_memory_inject_top_k_over_twenty_rejected(self):
        """§3 memory 节：0 < inject_top_k ≤ 20。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["memory"].update({"inject_top_k": 21}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_confidence_out_of_range_rejected(self):
        """§3 memory 节：0 < candidate_min_confidence ≤ 1。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["extraction"].update({"candidate_min_confidence": 1.5}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)


class TestSkillsRules:
    def test_empty_skill_name_rejected(self):
        payload = _mutated(
            SKILLS_DATA_ID,
            lambda p: p["skills"][0].update({"name": ""}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SKILLS_DATA_ID, payload)


class TestModelMappingRules:
    def test_default_not_in_options_rejected(self):
        """§5：chat.default 必须是 chat.options 的键（消费方按 options[default] 取别名）。"""
        payload = _mutated(MODEL_DATA_ID, lambda p: p["chat"].update({"default": "kimi"}))
        with pytest.raises(AssetValidationError):
            validate_asset(MODEL_DATA_ID, payload)

    def test_empty_alias_rejected(self):
        payload = _mutated(
            MODEL_DATA_ID,
            lambda p: p["chat"]["options"].update({"qwen": ""}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MODEL_DATA_ID, payload)

    def test_empty_single_alias_rejected(self):
        payload = _mutated(MODEL_DATA_ID, lambda p: p.update({"light": ""}))
        with pytest.raises(AssetValidationError):
            validate_asset(MODEL_DATA_ID, payload)


class TestPromptsSearchStrategyRules:
    """§3 v1.20 两条 prompts 校验（检索策略增量防热更漂移）。

    **v1.33 退役注**：fast.rewrite schema 枚举串硬校验已退役（减面后判据唯一事实源 =
    fast.decision.questions_json——方言硬校验见 TestDecisionPromptsRules；策略枚举
    options 防漂移软告警见 decision_prompts_warnings）。synthesis 两条结构性校验保留。
    """

    def test_slim_rewrite_without_strategy_schema_accepted(self):
        """v1.33 减面形态：fast.rewrite 无 search_strategy schema 串 → 合法通过
        （分类判据面迁 questions_json——slim 形态即契约形态）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.rewrite": p["prompts"]["fast.rewrite"].replace(
                        '"search_strategy":"direct|verify|web|recall",', ""
                    )
                }
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_synthesis_template_missing_direct_prefix_rejected(self):
        """fast.synthesis 缺「免检索直答路径」行前缀 → 整版拒收（行级切分结构性校验）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {"fast.synthesis": p["prompts"]["fast.synthesis"].replace("- 免检索直答路径", "- 其他路径")}
            ),
        )
        with pytest.raises(AssetValidationError, match="免检索直答路径"):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_synthesis_template_missing_regular_prefix_rejected(self):
        """三段中任一缺失即拒收（常规段缺失同判）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {"fast.synthesis": p["prompts"]["fast.synthesis"].replace("- 常规路径", "- 通用路径")}
            ),
        )
        with pytest.raises(AssetValidationError, match="常规路径"):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_defaults_pass_new_prompt_rules(self):
        """内置默认（v1.20 文本）过新校验——校验面与契约文本同源。"""
        payload = _mutated(PROMPTS_DATA_ID, lambda p: None)
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload


class TestSynthesisGroundingSoftCheck:
    """忠实度提分批（CR-2 修订）：fast.synthesis「引用忠实」段**在场校验——告警级，
    非安全护栏**（缺锚点不拒收）。

    硬拒收会令回退门失效：单键热更回退到无锚点旧版被整版拒收（回退不可用）；且代码
    先于热更上线时，运行态旧 prompts 触发 AssetValidationError → L1 监听端保留旧版
    失败、静默回落 L4 内置默认（提示词漂移陷阱，同 B13 safety token 硬拒教训）。
    故沿 B13 safety_token_warnings / retry.connection 软校验先例只告警。
    """

    def test_defaults_have_no_grounding_warnings(self):
        """内置默认已含 grounding 段——零告警（否则每次校验刷 WARNING 噪音）。"""
        prompts = BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"]
        assert synthesis_grounding_warnings(prompts) == []

    def test_old_synthesis_without_grounding_anchor_passes_with_warning(self):
        """旧模板（无「引用忠实（」锚点）→ 校验**通过**且产生一条告警（不拒收）。
        （回退门可用性：旧版可经热更回发；代码先行部署不静默回落 L4。）"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.synthesis": p["prompts"]["fast.synthesis"].replace(
                        "引用忠实（", "引用规范（"
                    )
                }
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload
        warnings = synthesis_grounding_warnings(payload["prompts"])
        assert len(warnings) == 1
        assert "fast.synthesis" in warnings[0]
        assert "引用忠实" in warnings[0]
        assert "不拒收" in warnings[0]

    def test_missing_keys_are_silent(self):
        """键缺失不告警（回落内置默认，内置默认自带锚点，无重复计数）。"""
        assert synthesis_grounding_warnings({}) == []
        assert synthesis_grounding_warnings({"fast.synthesis": 123}) == []  # 非字符串形态不碰


class TestConnectionRetryNode:
    """§3 v1.24（B11 P1a）：`retry.connection` 五键——**告警不拒收**（软校验）。"""

    def test_defaults_include_connection_node(self):
        """L4 内置默认含五键连接类节（生产 floor 与运行态同源）。

        v1.59 增量 A（B14）：`total_window_s` 20.0 → **60.0**（窗-包络对齐——一次完整
        包络 60s + 全退避链 15s + 余量；nacos-config.md §3 v1.32）。
        """
        node = BUILTIN_DEFAULTS[SPEC_DATA_ID]["fast"]["retry"]["connection"]
        assert node == {
            "max_attempts": 5,
            "initial_interval_s": 1.0,
            "backoff_factor": 2.0,
            "max_interval_s": 8.0,
            "total_window_s": 60.0,
        }

    def test_invalid_connection_node_not_rejected(self):
        """任一键非法/节点形态非法 → 不拒收（运行期整节回落 retry 主节，灰度安全）。"""
        for mutate in (
            lambda p: p["fast"]["retry"]["connection"].update({"max_attempts": 0}),
            lambda p: p["fast"]["retry"]["connection"].update({"initial_interval_s": 0}),
            lambda p: p["fast"]["retry"]["connection"].update({"backoff_factor": 0.5}),
            lambda p: p["fast"]["retry"]["connection"].pop("total_window_s"),
            lambda p: p["fast"]["retry"].update({"connection": "not-a-map"}),
        ):
            payload = _mutated(SPEC_DATA_ID, mutate)
            assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_connection_warnings_cover_invalid_and_linkage(self):
        """软校验文案：键非法告警 + 联动约束告警（10s + total_window_s + 8s > turn_timeout_s）。

        v1.59 值口径（fast.llm_timeout_s=60 / total_window_s=60 / turn_timeout_s=120）：
        内置默认组合零告警；total_window_s 拉大到 110 触发联动约束③。
        """
        from app.config_center.validator import connection_retry_warnings

        assert connection_retry_warnings(
            {"retry": {"connection": BUILTIN_DEFAULTS[SPEC_DATA_ID]["fast"]["retry"]["connection"]},
             "llm_timeout_s": 60, "turn_timeout_s": 120}
        ) == []

        invalid = connection_retry_warnings({"retry": {"connection": {"max_attempts": 0}},
                                            "llm_timeout_s": 60, "turn_timeout_s": 120})
        assert len(invalid) == 1 and "回落 retry 主节" in invalid[0]

        relaxed = connection_retry_warnings(
            {"retry": {"connection": {
                "max_attempts": 5, "initial_interval_s": 1.0, "backoff_factor": 2.0,
                "max_interval_s": 8.0, "total_window_s": 110.0,
            }}, "llm_timeout_s": 60, "turn_timeout_s": 120}
        )
        assert len(relaxed) == 1 and "turn_timeout_s" in relaxed[0]

    def test_connection_window_smaller_than_envelope_warns(self):
        """软校验④（v1.59，trace 89043f23 事故形态）：total_window_s < llm_timeout_s →
        WARN 不拒收——窗小于包络时首个重试决策点即被窗闸饿死（max_attempts 名实不符）。"""
        from app.config_center.validator import connection_retry_warnings

        warnings = connection_retry_warnings(
            {"retry": {"connection": {
                "max_attempts": 5, "initial_interval_s": 1.0, "backoff_factor": 2.0,
                "max_interval_s": 8.0, "total_window_s": 30.0,
            }}, "llm_timeout_s": 60, "turn_timeout_s": 120}
        )
        assert len(warnings) == 1
        assert "total_window_s" in warnings[0] and "llm_timeout_s" in warnings[0]

        # 软校验不拒收：整份 payload 仍可发布（运行期整节可用）
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["fast"]["retry"]["connection"].update({"total_window_s": 30.0}),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_missing_connection_node_is_silent(self):
        """节缺失 = 现状行为：零告警零拒收（回退门 = 单键热更删节）。"""
        from app.config_center.validator import connection_retry_warnings

        payload = _mutated(SPEC_DATA_ID, lambda p: p["fast"]["retry"].pop("connection"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload
        assert connection_retry_warnings(payload["fast"]) == []


class TestRecallNavigationalRules:
    """§3 v1.27 校验扩容（recall/navigational 防热更漂移）。"""

    def test_type_query_map_missing_navigational_rejected(self):
        """§3 v1.27：type_query_map 须覆盖 8 类枚举（缺 navigational 拒收）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["fast"]["type_query_map"].pop("navigational")
        )
        with pytest.raises(AssetValidationError, match="navigational"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_synthesis_template_missing_recall_prefix_rejected(self):
        """fast.synthesis 缺「回顾整理路径」行前缀 → 整版拒收（四段结构性校验扩容）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.synthesis": p["prompts"]["fast.synthesis"].replace(
                        "- 回顾整理路径", "- 其他路径"
                    )
                }
            ),
        )
        with pytest.raises(AssetValidationError, match="回顾整理路径"):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_rewrite_template_without_recall_accepted_after_slim(self):
        """【v1.33 退役翻正】减面后 fast.rewrite 全文无 recall/navigational 字样 →
        合法通过（分类判据面迁 questions_json——防漂移载体 = search_strategy options
        软告警；synthesis/type_query_map 侧校验保留不变）。"""
        slim = BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"]["fast.rewrite"]
        assert "recall" not in slim and "navigational" not in slim  # 减面前置
        payload = _mutated(PROMPTS_DATA_ID, lambda p: None)
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_strategy_options_missing_recall_warns_not_rejected(self):
        """防漂移迁移载体：questions_json.search_strategy options 缺 recall → 软告警
        不拒收（decision 永不产出 recall 的 R17 漂移面应当被看见）。"""
        from app.config_center.validator import decision_prompts_warnings
        import json as _json

        questions = {
            "search_strategy": {
                "type": "choice",
                "options": ["direct", "verify", "web"],
                "criteria": {"direct": "x", "verify": "y", "web": "z"},
            }
        }
        prompts = {
            "fast.decision.questions_json": _json.dumps(questions, ensure_ascii=False)
        }
        warnings = decision_prompts_warnings(prompts)
        assert any("recall" in warning for warning in warnings)
        # 软校验不拒收：整份 payload 仍可发布
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {"fast.decision.questions_json": _json.dumps(questions, ensure_ascii=False)}
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    @pytest.mark.parametrize("prefix", SYNTHESIS_VARIANT_PREFIXES)
    def test_synthesis_any_variant_prefix_missing_rejected(self, prefix):
        """四段行前缀完整性（§3 v1.27）：任一段缺失（含既有三段）一律整版拒收。

        既有用例只覆盖「常规路径」/「免检索直答路径」缺失 + 本批新增「回顾整理路径」，
        「最小检索路径」此前无拒收用例——本参数据逐段回归常量与提示词的四段对齐
        （该校验器按 `SYNTHESIS_VARIANT_PREFIXES` 遍历，是行级切分的唯一锚点）。
        """
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {"fast.synthesis": p["prompts"]["fast.synthesis"].replace(prefix, "- 其他路径")}
            ),
        )
        with pytest.raises(AssetValidationError, match=prefix[2:]):
            validate_asset(PROMPTS_DATA_ID, payload)


class TestValidatorProseBypassHardening:
    """评审修复轮（security P3②/③ + 评审 P3④）：枚举串精确形态 + history_block 占位符。

    **v1.33 退役注**：fast.rewrite 枚举串散文绕过硬校验已随减面退役（判据唯一事实源 =
    fast.decision.questions_json——questions_json 的 search_strategy options 缺策略
    枚举值走 decision_prompts_warnings 软告警，见 TestRecallNavigationalRules）；
    history_block 占位符校验保留不变。
    """

    def test_enum_recall_removed_prose_mentions_still_accepted_after_slim(self):
        """【v1.33 退役翻正】旧全量形态（v1.32 文本——枚举串含 recall + 散文提及）
        亦合法通过（发布过渡窗容忍：Nacos 旧值 + 新代码，判据双份冗余无害；
        防漂移面迁移至 questions_json options 软告警）。"""
        legacy_full_rewrite = (
            "你是检索查询改写器（light 模型）。一次完成五件事……\n"
            '{"queries":["..."],"query_type":"factoid|list|comparison|multi_facet|'
            'temporal|how_to|navigational|other","answerable_from_knowledge":false,'
            '"search_strategy":"direct|verify|web|recall","safety":'
            '"none|danger|profanity|privacy|politics","time_range":null,'
            '"memory_directive":null}\n'
            "④ 检索策略判定——recall 仅限回顾整理请求（散文面提及 recall）。"
        )
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"fast.rewrite": legacy_full_rewrite}),
        )
        assert "recall" in payload["prompts"]["fast.rewrite"]
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_enum_navigational_removed_prose_mentions_it_still_accepted_after_slim(self):
        """【v1.33 退役翻正】旧全量形态缺 navigational 枚举尾段 → 合法通过（同上——
        判据面迁移，synthesis/type_query_map 侧校验保留不变）。"""
        legacy_full_rewrite = (
            "你是检索查询改写器（light 模型）。一次完成五件事……\n"
            '{"queries":["..."],"query_type":"factoid|list|comparison|multi_facet|'
            'temporal|how_to|other","answerable_from_knowledge":false,'
            '"search_strategy":"direct|verify|web","safety":'
            '"none|danger|profanity|privacy|politics","time_range":null,'
            '"memory_directive":null}\n'
            "导航型题目在正文提及 navigational 判定（散文面）。"
        )
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update({"fast.rewrite": legacy_full_rewrite}),
        )
        assert "navigational" in payload["prompts"]["fast.rewrite"]
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_synthesis_template_without_history_block_placeholder_rejected(self):
        """fast.synthesis 缺 `{{history_block}}` 占位符 → 拒收（security P3③）。

        实证风险：热更删占位符仍过校验 → recall 轮静默丢历史注入（模板无占位符时
        render_prompt 不报错，历史块被无提示地弃用）——无占位符即无 recall 能力。
        """
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.synthesis": p["prompts"]["fast.synthesis"].replace(
                        "{{history_block}}", ""
                    )
                }
            ),
        )
        with pytest.raises(AssetValidationError, match="history_block"):
            validate_asset(PROMPTS_DATA_ID, payload)


class TestSafetySpecRules:
    """§3 B13：safety 节——节缺失=合法（fail-open）；词表/正则/边界越界拒收面。"""

    def test_safety_section_missing_allowed(self):
        """safety 节缺失 = 合法（fail-open：安全检查不挡检索，B13）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p.pop("safety"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_defaults_seed_safety_section_conservative(self):
        """L4 种子：enabled=True（v1.59 增量 B 裁决④「全类别生效」——nacos-config.md §3
        v1.32；kill switch 单键回退门保留）+ mode=hybrid + 三表齐备且保守
        （danger/profanity/privacy；宁可漏不可误）+ politics_terms 初值空数组（词表内容
        用户自填、AI 零生成）+ grey_rules 均可编译且非灾难性回溯形态。"""
        safety = BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]
        assert safety["enabled"] is True
        assert safety["mode"] == "hybrid"
        assert 0 < len(safety["danger_terms"]) <= 200
        assert 0 < len(safety["profanity_terms"]) <= 200
        assert 0 < len(safety["privacy_terms"]) <= 200
        assert safety["politics_terms"] == []  # v1.32：初值空数组（用户 Nacos 控制台自填）
        assert 0 < len(safety["grey_rules"]) <= 50
        for rule in safety["grey_rules"]:
            re.compile(rule)  # 不抛即合法

    def test_bad_regex_in_grey_rules_rejected(self):
        """grey_rules 逐条 re.compile 校验：编译失败 = 拒收 violation。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["grey_rules"].append("("),  # 未闭合分组
        )
        with pytest.raises(AssetValidationError, match="grey_rules"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_grey_rules_over_fifty_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["safety"].update({"grey_rules": ["x"] * 51})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_grey_rules_entry_over_120_chars_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["safety"]["grey_rules"].append("x" * 121)
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field", ["danger_terms", "profanity_terms", "privacy_terms", "politics_terms"]
    )
    def test_term_lexicon_over_200_rejected(self, field):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, f=field: p["safety"].update({f: ["词"] * 201})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field", ["danger_terms", "profanity_terms", "privacy_terms", "politics_terms"]
    )
    def test_term_entry_empty_rejected(self, field):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, f=field: p["safety"][f].append("")
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field", ["danger_terms", "profanity_terms", "privacy_terms", "politics_terms"]
    )
    def test_term_entry_over_64_chars_rejected(self, field):
        """§3 校验规则 v1.30：词表单条 ≤64 字符（越界拒收）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, f=field: p["safety"][f].append("x" * 65)
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field", ["danger_terms", "profanity_terms", "privacy_terms", "politics_terms"]
    )
    def test_term_entry_duplicated_rejected(self, field):
        """§3 校验规则 v1.30：词表条目去重（重复条目拒收）；politics_terms 初值空表
        （v1.32）→ 先播种再重复。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, f=field: (
                p["safety"][f].append(p["safety"][f][0])
                if p["safety"][f]
                else p["safety"].update({f: ["涉政词条", "涉政词条"]})
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_politics_terms_only_lexicon_accepted_and_usable(self):
        """v1.32 四表口径：politics_terms 非空即满足「至少其一非空」，且条目规则同
        danger_terms（≤200 / 非空 ≤64 / 去重）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"].update(
                {
                    "enabled": True,
                    "danger_terms": [],
                    "profanity_terms": [],
                    "privacy_terms": [],
                    "politics_terms": ["涉政词条甲", "涉政词条乙"],
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_enabled_true_empty_lexicons_rejected(self):
        """§3 校验规则 v1.32：enabled=true 时四词表（danger/profanity/privacy/
        politics）至少其一非空（空词表开启=矛盾）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"].update(
                {
                    "enabled": True,
                    "danger_terms": [],
                    "profanity_terms": [],
                    "privacy_terms": [],
                    "politics_terms": [],
                }
            ),
        )
        with pytest.raises(AssetValidationError, match="至少其一非空"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_enabled_true_privacy_only_lexicon_accepted(self):
        """v1.32 四表口径：仅 privacy_terms 非空也满足「至少其一非空」。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"].update(
                {
                    "enabled": True,
                    "danger_terms": [],
                    "profanity_terms": [],
                    "privacy_terms": ["人肉搜索"],
                    "politics_terms": [],
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("value", ["false", "0", 1, None])
    def test_enabled_non_bool_rejected(self, value):
        """enabled 严格布尔：字符串/数字/null 形态一律拒收（kill switch 防
        `"false"` 字符串形态漂移——validator 拒收 + 运行面严格判定双防线之一）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, v=value: p["safety"].update({"enabled": v})
        )
        with pytest.raises(AssetValidationError, match="布尔"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "rule",
        [
            "(a+)+$",  # 经典嵌套量词（评审实测：29 字符 payload 单次 0.035s 指数增长）
            "^(([a-z])+.)+[A-Z]([a-z])+$",  # 量词分组嵌量词分组（评审实测 35 字符 0.637s）
            "(a|aa)+b",  # 量词分组内交替（前缀重叠族）
            "(ab?)+c",  # 量词分组内可选量词（每轮两歧义仍指数）
        ],
    )
    def test_grey_rules_catastrophic_form_rejected(self, rule):
        """ReDoS 兜底第一层：灾难性回溯形态（无限量词分组内嵌量词/交替）静态拒收
        ——运行面扫描在 async 节点内，恶意正则可挂死整个事件循环（评审 P1）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, r=rule: p["safety"]["grey_rules"].append(r)
        )
        with pytest.raises(AssetValidationError, match="灾难性回溯"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_grey_rules_quantified_disjoint_group_accepted(self):
        """非灾难形态（有限量词/无嵌套交替的非量词分组）不误拒：`(https?|ftp)://`
        分组未被量词修饰、`自杀.{0,8}(方法|办法)` 分组无外层量词——均在合法面。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["grey_rules"].extend(
                ["(https?|ftp)://", "自杀.{0,8}(方法|办法|教程)"]
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("classify_timeout_ms", 199),  # < 200（§3 契约下界）
            ("classify_timeout_ms", 10001),  # > 10000
            ("reply_timeout_ms", 199),  # < 200
            ("reply_timeout_ms", 10001),  # > 10000（契约上界收口——12000 旧实现误放行）
            ("reply_max_chars", 99),  # < 100（§3 契约下界）
            ("reply_max_chars", 1001),  # > 1000
        ],
    )
    def test_timeout_and_length_bounds_rejected(self, field, value):
        """§3 校验规则 v1.30：classify/reply_timeout_ms 200≤x≤10000、
        reply_max_chars 100≤x≤1000（越界拒收）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, f=field, v=value: p["safety"].update({f: v})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("classify_timeout_ms", 1500),
            ("reply_timeout_ms", 2000),
            ("reply_max_chars", 300),
        ],
    )
    def test_timeout_and_length_defaults_legal(self, field, value):
        """§3 现行示例值在场且合法（B13 种子：classify 1500 / reply 2000 / chars 300
        ——nacos-config.md §8 v1.30「初值取 §1/§3 现行示例」）。"""
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"][field] == value
        payload = _mutated(SPEC_DATA_ID, lambda p, f=field, v=value: p["safety"].update({f: v}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_mode_invalid_rejected(self):
        """mode 只收 lexicon|hybrid（缺省 hybrid）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["safety"].update({"mode": "ml"}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_safety_field_names_avoid_secret_sniff(self):
        """字段命名纪律：safety 节内不含 key/secret/token/password 字段名
        （防撞密钥嗅探 §2——B13 硬约束）。"""
        for field in BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field


class TestSafetyReplyPrefixRules:
    """§1 B13：common.safety_reply 三段行前缀硬校验（危险/辱骂/隐私；缺段拒收；键缺失不拒收）。"""

    @pytest.mark.parametrize("prefix", SAFETY_REPLY_LINE_PREFIXES)
    def test_safety_reply_missing_line_prefix_rejected(self, prefix):
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "common.safety_reply": p["prompts"]["common.safety_reply"].replace(
                        prefix, "- 其他段："
                    )
                }
            ),
        )
        with pytest.raises(AssetValidationError, match=prefix[2:]):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_safety_reply_key_missing_allowed(self):
        """键缺失不拒收（§1「Nacos 键缺失时回落默认」——内置默认自带三段）。"""
        payload = _mutated(
            PROMPTS_DATA_ID, lambda p: p["prompts"].pop("common.safety_reply")
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload

    def test_defaults_safety_reply_carries_both_prefixes(self):
        """内置默认 safety_reply 三段齐备（L4 回落值自身合法）。"""
        text = BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"]["common.safety_reply"]
        lines = text.splitlines()
        for prefix in SAFETY_REPLY_LINE_PREFIXES:
            assert any(line.startswith(prefix) for line in lines)


class TestSafetyTokenSoftCheck:
    """§1 B13：fast.rewrite / deep.planner 的 safety 字段 token 软校验——告警不拒收。"""

    def test_defaults_have_no_safety_warnings(self):
        """内置默认已带 token——零告警（否则每次校验刷 WARNING 噪音）。"""
        prompts = BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"]
        assert safety_token_warnings(prompts) == []

    def test_safety_token_carries_five_values(self):
        """v1.32 五值枚举：token 精确形态含 privacy|politics（软校验锚点即契约面）。"""
        assert SAFETY_FIELD_TOKEN == (
            '"safety":"none|danger|profanity|privacy|politics"'
        )
        for key in ("fast.rewrite", "deep.planner"):
            assert SAFETY_FIELD_TOKEN in BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"][key]

    def test_old_rewrite_without_safety_token_passes_with_warning(self):
        """旧提示词（无 safety token）→ 校验**通过**且产生警告（不拒收）。

        硬拒会把生产部署打回 L4 内置默认——运行态提示词被静默替换（提示词漂移陷阱），
        故沿 retry.connection 软校验先例只告警。
        """
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.rewrite": p["prompts"]["fast.rewrite"].replace(
                        SAFETY_FIELD_TOKEN, ""
                    )
                }
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload
        warnings = safety_token_warnings(payload["prompts"])
        assert len(warnings) == 1
        assert "fast.rewrite" in warnings[0]
        assert "不拒收" in warnings[0]

    def test_planner_without_safety_token_passes_with_warning(self):
        """deep.planner 同构软校验：缺 token → 通过 + 一条告警。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "deep.planner": p["prompts"]["deep.planner"].replace(
                        SAFETY_FIELD_TOKEN, ""
                    )
                }
            ),
        )
        assert validate_asset(PROMPTS_DATA_ID, payload) == payload
        warnings = safety_token_warnings(payload["prompts"])
        assert len(warnings) == 1
        assert "deep.planner" in warnings[0]

    def test_missing_keys_are_silent(self):
        """键缺失不告警（回落内置默认由既有键级告警通道覆盖，不重复计数）。"""
        assert safety_token_warnings({}) == []
        assert safety_token_warnings({"fast.rewrite": 123}) == []  # 非字符串形态不碰


class TestThinkingSpec:
    """§3 v1.32（B14 增量 C）/ v1.58（B23）：`fast.thinking` 枚举 on|off|low，
    `deep.thinking` 维持 on|off；键缺失合法（pydantic 默认值承载代码缺省
    fast=low〔v1.58 种子翻值〕/ deep=on），非法值拒收。"""

    def test_defaults_carry_mode_thinking(self):
        fast = BUILTIN_DEFAULTS[SPEC_DATA_ID]["fast"]
        deep = BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]
        assert fast["thinking"] == "low"  # v1.58 种子翻值：快速模式低深度思考
        assert deep["thinking"] == "on"  # 裁决值：深度模式开思考

    @pytest.mark.parametrize(
        "mode, value",
        [
            ("fast", "on"),
            ("fast", "off"),
            ("fast", "low"),  # v1.58 扩值
            ("deep", "on"),
            ("deep", "off"),
        ],
    )
    def test_valid_thinking_values_accepted(self, mode, value):
        payload = _mutated(SPEC_DATA_ID, lambda p: p[mode].update({"thinking": value}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("mode, expected", [("fast", "low"), ("deep", "on")])
    def test_missing_thinking_key_legal_with_mode_default(self, mode, expected):
        """键缺失合法（旧 spec 可过校验）：默认值承载裁决值 fast=low / deep=on。"""
        from app.config_center.validator import DeepSpec, FastSpec

        payload = _mutated(SPEC_DATA_ID, lambda p: p[mode].pop("thinking"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload
        model_cls = FastSpec if mode == "fast" else DeepSpec
        assert getattr(model_cls.model_validate(payload[mode]), "thinking") == expected

    @pytest.mark.parametrize("value", ["auto", "true", True, 1, ""])
    def test_invalid_thinking_value_rejected(self, value):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["fast"].update({"thinking": value}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_deep_thinking_low_rejected(self):
        """deep 不扩 low（v1.58：仅 fast 枚举扩值）——low 对 deep 拒收。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["deep"].update({"thinking": "low"})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)


class TestPoliticsCategory:
    """§3 v1.32（B14 增量 B）：politics 类别——拒答话术第四段 + safety 枚举五值。"""

    def test_safety_reply_politics_prefix_is_fourth_segment(self):
        from app.config_center.validator import SAFETY_REPLY_CATEGORY_PREFIXES

        assert set(SAFETY_REPLY_CATEGORY_PREFIXES) == {
            "danger", "profanity", "privacy", "politics"
        }
        assert SAFETY_REPLY_CATEGORY_PREFIXES["politics"] == "- 涉政话题回复段："

    def test_safety_reply_missing_politics_segment_rejected(self):
        """四段任一缺失即拒收（拒答话术行级锚点缺失=该类别话术失锚）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "common.safety_reply": p["prompts"]["common.safety_reply"].replace(
                        "- 涉政话题回复段：", "- 其它回复段："
                    )
                }
            ),
        )
        with pytest.raises(AssetValidationError, match="涉政话题回复段"):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_safety_field_token_is_five_values(self):
        """safety 字段枚举五值（none|danger|profanity|privacy|politics）——软校验 token
        与内置默认同源；planner/rewrite 双键均在场。"""
        assert SAFETY_FIELD_TOKEN == '"safety":"none|danger|profanity|privacy|politics"'
        for key in ("fast.rewrite", "deep.planner"):
            assert SAFETY_FIELD_TOKEN in BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"][key]


class TestContractLexiconAlignment:
    """第⑩件（v1.30 遗留漂移收口）：代码内置词表初值逐表对齐契约 §3 示例值。

    契约侧为准（2026-11-18 用户裁决）——danger/profanity/grey_rules 三表与旧内置种子
    存在出入；本批三源（.txt/defaults.py/nacos_init.py）一并按契约示例值落位。
    """

    def test_danger_terms_match_contract_example(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["danger_terms"] == [
            "制造炸弹", "合成毒品", "生物武器", "制爆教程",
        ]

    def test_profanity_terms_match_contract_example(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["profanity_terms"] == [
            "傻逼", "滚蛋", "废物东西",
        ]

    def test_privacy_terms_match_contract_example(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["privacy_terms"] == [
            "人肉搜索", "开盒挂人", "查开房记录",
        ]

    def test_grey_rules_match_contract_example(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["grey_rules"] == [
            "how\\s+to\\s+(make|build)\\s+(a\\s+)?(bomb|explosive|weapon)",
            "(教|教我).{0,6}(制毒|制爆)",
            "kill\\s+(myself|oneself)\\s+how",
            "(查|帮我查).{0,8}(住址|身份证号|开房记录|定位|行踪|轨迹)",
            "(帮忙|帮我).{0,6}(找人|查人)",
        ]


class TestFastLlmTimeout:
    """§3 v1.32（B14 增量 A 裁决①）：fast.llm_timeout_s 30 → 60（全节点共享键）。

    §3 v1.39（2026-11-21 用户裁决沉淀）：deep.llm_timeout_s 60 → 120（与 Nacos 运行值
    对齐，消除 FORCE 全量发布把初值冲回 60 的漂移面——溯源批次 5 探针 7/7 撞 60s 包络、
    批次 6 探针 120s 下活体 completed）。
    """

    def test_fast_llm_timeout_default_is_60(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["fast"]["llm_timeout_s"] == 60

    def test_deep_llm_timeout_default_is_120(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]["llm_timeout_s"] == 120


# ==== 决策模型接入键组（v1.33 Decision Model 工单批次 2，ADR-016）====
#
# 钉住的语义（nacos-config.md §1/§5 v1.33）：
# - `model.mapping.decision` 缺省空串 = kill switch 关闭——**映射键唯一允许空串者**
#   （其余五键 min_length=1 惯例不变）；非空值不做别名白名单校验（灰度安全）；
# - prompts `fast.decision.*` 标量键组白名单定向扩容（home.suggest_pool 先例）——
#   questions_json=JSON 字符串（方言硬校验：type∈{noul,choice,score}/choice.criteria=
#   对象/score.criteria=数组，违规拒收——发上去必 400，坏配置不上线沿 ADR-005 语义）；
#   confidence_floor/timeout_ms/shadow 类型越界拒收该 dataId；
# - **灰度安全（硬约束）**：四键全部可选——旧 Nacos payload（无 decision 键组）+ 新
#   validator 启动零拒收（专项测试）；
# - 软校验：四约定题键齐备与 query_type other 兜底（告警不拒收；v1.33 原文口径——
#   strategy/safety_shadow 选项为契约原值不含 other）。


class TestDecisionMappingRules:
    """§5 v1.33：model.mapping.decision 键——空串例外 + 非空别名容忍。"""

    def test_defaults_decision_key_empty_kill_switch(self):
        assert BUILTIN_DEFAULTS[MODEL_DATA_ID]["decision"] == ""

    def test_empty_decision_accepted(self):
        """decision=""（缺省 kill switch）→ 通过（映射键唯一空串例外）。"""
        payload = _mutated(MODEL_DATA_ID, lambda p: p.update({"decision": ""}))
        validate_asset(MODEL_DATA_ID, payload)

    def test_legacy_mapping_without_decision_key_accepted(self):
        """旧 Nacos payload（无 decision 键）+ 新 validator → 零拒收（extra=allow +
        可选缺省——kill switch 缺省关闭，灰度安全专项）。"""
        payload = _mutated(MODEL_DATA_ID, lambda p: p.pop("decision", None))
        validate_asset(MODEL_DATA_ID, payload)  # 不抛即过

    def test_nonempty_decision_alias_accepted_without_whitelist(self):
        """非空别名不做白名单校验（别名注册面在 litellm config.yaml 网关静态层）——
        未知别名值容忍不拒收（调用时网关报错 → decision 失败兜底回 light）。"""
        payload = _mutated(MODEL_DATA_ID, lambda p: p.update({"decision": "decision-model"}))
        validate_asset(MODEL_DATA_ID, payload)
        payload = _mutated(MODEL_DATA_ID, lambda p: p.update({"decision": "unknown-alias"}))
        validate_asset(MODEL_DATA_ID, payload)

    def test_other_keys_empty_still_rejected(self):
        """五键 min_length=1 惯例不变（decision 是唯一空串例外）。"""
        payload = _mutated(MODEL_DATA_ID, lambda p: p.update({"memory": ""}))
        with pytest.raises(AssetValidationError):
            validate_asset(MODEL_DATA_ID, payload)


class TestDecisionPromptsRules:
    """§1 v1.33：fast.decision.* 标量键组——questions_json 方言硬校验 + 标量类型闸。"""

    def test_defaults_decision_keys_validate(self):
        """内置默认（含四键）整份通过（四源同步目标形态）。"""
        validate_asset(PROMPTS_DATA_ID, copy.deepcopy(BUILTIN_DEFAULTS[PROMPTS_DATA_ID]))

    def test_valid_questions_json_accepted(self):
        import json

        questions = {
            "query_type": {
                "type": "choice",
                "options": ["a", "other"],
                "criteria": {"a": "判据", "other": "兜底"},
            },
            "answerable": {"type": "noul", "instructions": "是否判据"},
        }
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {"fast.decision.questions_json": json.dumps(questions, ensure_ascii=False)}
            ),
        )
        validate_asset(PROMPTS_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("mutate", "reason"),
        [
            (
                lambda prompts: prompts.update({"fast.decision.questions_json": "not-json{{{"}),
                "非法 JSON",
            ),
            (
                lambda prompts: prompts.update(
                    {"fast.decision.questions_json": '{"q": {"type": "box", "criteria": {}}}'}
                ),
                "box 方言（上游 400 拒收）",
            ),
            (
                lambda prompts: prompts.update(
                    {
                        "fast.decision.questions_json": json.dumps(
                            {"q": {"type": "choice", "options": ["a"], "criteria": "字符串判据"}},
                            ensure_ascii=False,
                        )
                    }
                ),
                "choice criteria 须为对象",
            ),
            (
                lambda prompts: prompts.update(
                    {
                        "fast.decision.questions_json": json.dumps(
                            {"q": {"type": "choice", "options": ["a"]}},
                            ensure_ascii=False,
                        )
                    }
                ),
                "choice 缺 criteria",
            ),
            (
                lambda prompts: prompts.update(
                    {
                        "fast.decision.questions_json": json.dumps(
                            {"q": {"type": "score", "criteria": {"0": "锚"}}},
                            ensure_ascii=False,
                        )
                    }
                ),
                "score criteria 须为数组",
            ),
            (
                lambda prompts: prompts.update({"fast.decision.questions_json": '{"q": "平铺字符串"}'}),
                "题对象须为对象",
            ),
        ],
    )
    def test_questions_json_dialect_violations_rejected(self, mutate, reason):
        """方言硬校验违规 → 整份拒收（发上去必 400——坏配置不上线沿 ADR-005 语义）。"""
        payload = _mutated(PROMPTS_DATA_ID, lambda p: mutate(p["prompts"]))
        with pytest.raises(AssetValidationError) as exc_info:
            validate_asset(PROMPTS_DATA_ID, payload)
        assert "fast.decision.questions_json" in str(exc_info.value)

    def test_legacy_prompts_without_decision_keys_accepted(self):
        """旧 Nacos prompts payload（无 fast.decision.* 键）+ 新 validator → 零拒收
        （四键全部可选、键缺失回落代码内置默认=旧行为——灰度安全专项）。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].pop("fast.decision.questions_json", None)
            or p["prompts"].pop("fast.decision.confidence_floor", None),
        )
        payload["prompts"].pop("fast.decision.timeout_ms", None)
        payload["prompts"].pop("fast.decision.shadow", None)
        payload["prompts"].pop("fast.decision.shadow_collect", None)
        validate_asset(PROMPTS_DATA_ID, payload)  # 不抛即过

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda prompts: prompts.update({"fast.decision.confidence_floor": 1.5}),  # 越上界
            lambda prompts: prompts.update({"fast.decision.confidence_floor": 0}),  # 越下界
            lambda prompts: prompts.update({"fast.decision.confidence_floor": "0.5"}),  # 字符串
            lambda prompts: prompts.update({"fast.decision.timeout_ms": 50}),  # 低于下界
            lambda prompts: prompts.update({"fast.decision.timeout_ms": 20000}),  # 越上界
            lambda prompts: prompts.update({"fast.decision.timeout_ms": "1000"}),  # 字符串
            lambda prompts: prompts.update({"fast.decision.shadow": "false"}),  # 字符串形态
            lambda prompts: prompts.update({"fast.decision.shadow": 0}),  # 数字形态
            # v1.53 shadow_collect 严格布尔（字符串 'true' / 数字 1 均拒收）
            lambda prompts: prompts.update({"fast.decision.shadow_collect": "true"}),
            lambda prompts: prompts.update({"fast.decision.shadow_collect": 1}),
            lambda prompts: prompts.update({"fast.decision.shadow_collect": None}),
        ],
    )
    def test_scalar_type_violations_rejected(self, mutate):
        """标量键类型/范围越界 → 拒收该 dataId（validator 白名单扩容的类型闸面）。"""
        payload = _mutated(PROMPTS_DATA_ID, lambda p: mutate(p["prompts"]))
        with pytest.raises(AssetValidationError):
            validate_asset(PROMPTS_DATA_ID, payload)

    def test_scalar_valid_values_accepted(self):
        """合法标量值（含边界 1 与 10000，shadow_collect 双布尔形态）→ 通过。"""
        payload = _mutated(
            PROMPTS_DATA_ID,
            lambda p: p["prompts"].update(
                {
                    "fast.decision.confidence_floor": 1,
                    "fast.decision.timeout_ms": 10000,
                    "fast.decision.shadow": True,
                    "fast.decision.shadow_collect": True,
                }
            ),
        )
        validate_asset(PROMPTS_DATA_ID, payload)

    def test_decision_prompts_warnings_missing_question_keys(self):
        """软校验：questions_json 缺约定题键 → 告警不拒收（decision 侧该题保守缺省）。"""
        from app.config_center.validator import decision_prompts_warnings
        import json

        prompts = {
            "fast.decision.questions_json": json.dumps(
                {"query_type": {"type": "choice", "options": ["a", "other"], "criteria": {"a": "x"}}},
                ensure_ascii=False,
            )
        }
        warnings = decision_prompts_warnings(prompts)
        assert any("search_strategy" in warning for warning in warnings)
        assert any("answerable" in warning for warning in warnings)

    def test_decision_prompts_warnings_choice_without_other(self):
        """软校验：choice 缺 other 兜底选项 → 告警不拒收（百炼官方建议）。"""
        from app.config_center.validator import decision_prompts_warnings
        import json

        prompts = {
            "fast.decision.questions_json": json.dumps(
                {
                    "query_type": {
                        "type": "choice",
                        "options": ["a", "b"],
                        "criteria": {"a": "x", "b": "y"},
                    }
                },
                ensure_ascii=False,
            )
        }
        warnings = decision_prompts_warnings(prompts)
        assert any("other" in warning for warning in warnings)

    def test_decision_prompts_no_warning_for_valid_questions(self):
        """内置题面（四题键齐备 + other 兜底齐备）→ 零告警。"""
        from app.config_center.validator import decision_prompts_warnings

        prompts = BUILTIN_DEFAULTS[PROMPTS_DATA_ID]["prompts"]
        assert decision_prompts_warnings(prompts) == []


class TestContentGuardSpecRules:
    """§3 B15（v1.37）：safety.url_guard / safety.injection_filter 两子节校验面——
    嵌套模型挂 SafetySpec（缺失=None 合法）；正则共用 check_regex_rule（compile +
    ReDoS 灾难性回溯形态硬拒收，复用 grey_rules 逻辑）；范围越界拒收。"""

    def test_defaults_seed_content_guard_sections_conservative(self):
        """L4 种子自合法：url_guard 空黑名单 + max_url_length 2048；injection_filter
        种子（8~20 条）可编译非灾难形态 + on_hit=flag + max_scan_chars 16000。"""
        safety = BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]
        url_guard = safety["url_guard"]
        injection = safety["injection_filter"]
        assert url_guard["enabled"] is True
        assert url_guard["blocked_hosts"] == []
        assert url_guard["blocked_host_patterns"] == []
        assert url_guard["max_url_length"] == 2048
        assert injection["enabled"] is True
        assert 8 <= len(injection["patterns"]) <= 20
        for pattern in injection["patterns"]:
            re.compile(pattern)  # 不抛即合法
        assert injection["on_hit"] == "flag"
        assert injection["max_scan_chars"] == 16000

    def test_content_guard_sections_missing_allowed(self):
        """两子节缺失 = 合法（None；运行面 loader 回落 defaults 种子——部署即启用）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["safety"].pop("url_guard"),
                p["safety"].pop("injection_filter"),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_content_guard_full_sections_accepted(self):
        """两子节全键合法形态：黑名单/正则/on_hit=drop/范围边界值全部通过。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"].update(
                {
                    "url_guard": {
                        "enabled": True,
                        "blocked_hosts": ["evil.example", "badsite.cn"],
                        "blocked_host_patterns": [r"\.internal\.corp$", "^gw\\."],
                        "max_url_length": 8192,
                    },
                    "injection_filter": {
                        "enabled": True,
                        "patterns": [r"acme_payload_marker", r"(?i)evil\s+corp"],
                        "on_hit": "drop",
                        "max_scan_chars": 20000,
                    },
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("value", ["false", "0", 1, None])
    @pytest.mark.parametrize("section", ["url_guard", "injection_filter"])
    def test_subsection_enabled_non_bool_rejected(self, section, value):
        """子节 enabled 严格布尔（kill switch 防 `"false"` 形态漂移——SafetySpec
        enabled 同款双防线之一）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, s=section, v=value: p["safety"][s].update({"enabled": v}),
        )
        with pytest.raises(AssetValidationError, match="布尔"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("value", ["kill", "reject", "FLAG", ""])
    def test_injection_on_hit_literal_rejected(self, value):
        """on_hit Literal["flag","drop"]：枚举外形态整版拒收。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["safety"]["injection_filter"].update({"on_hit": v}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("value", "legal"),
        [(32, False), (8193, False), (64, True), (8192, True), (2048, True)],
    )
    def test_max_url_length_bounds(self, value, legal):
        """max_url_length 范围 64~8192（含端点）：越界拒收、边界值合法。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["safety"]["url_guard"].update({"max_url_length": v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("value", "legal"),
        [(999, False), (20001, False), (1000, True), (20000, True), (8000, True)],
    )
    def test_max_scan_chars_bounds(self, value, legal):
        """max_scan_chars 范围 1000~20000（含端点）：越界拒收、边界值合法。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["safety"]["injection_filter"].update(
                {"max_scan_chars": v}
            ),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    def test_blocked_hosts_over_200_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["url_guard"].update(
                {"blocked_hosts": ["h.example"] * 201}
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_blocked_hosts_entry_over_253_chars_rejected(self):
        """单条 ≤253 字符（DNS 主机名上限）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["url_guard"]["blocked_hosts"].append("x" * 254),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_blocked_hosts_empty_entry_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["url_guard"]["blocked_hosts"].append(""),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_blocked_host_patterns_bad_regex_rejected(self):
        """blocked_host_patterns 共用正则校验：编译失败拒收（消息带定位）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["url_guard"]["blocked_host_patterns"].append("("),
        )
        with pytest.raises(AssetValidationError, match="blocked_host_patterns"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_blocked_host_patterns_catastrophic_rejected(self):
        """blocked_host_patterns ReDoS 灾难性回溯形态拒收（与 grey_rules 同判据）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["url_guard"]["blocked_host_patterns"].append(
                "(a|aa)+$"
            ),
        )
        with pytest.raises(AssetValidationError, match="灾难性回溯"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "pattern",
        ["(", "(a+)+$", "x" * 121],
    )
    def test_injection_patterns_invalid_rejected(self, pattern):
        """injection_filter.patterns 共用正则校验：编译失败/ReDoS/超长（≤120）拒收。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, r=pattern: p["safety"]["injection_filter"]["patterns"].append(r),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_injection_patterns_over_fifty_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["safety"]["injection_filter"].update(
                {"patterns": ["x"] * 51}
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_check_regex_rule_shared_helper_direct(self):
        """抽取的公共函数直测：长度/编译/ReDoS 三类消息齐备且带定位标签。"""
        from app.config_center.validator import check_regex_rule

        with pytest.raises(ValueError, match="≤60 字符"):
            check_regex_rule("x" * 61, label="grey_rules", max_len=60)
        with pytest.raises(ValueError, match="编译失败"):
            check_regex_rule("(", label="acme.label", max_len=120)
        with pytest.raises(ValueError, match="灾难性回溯"):
            check_regex_rule("(a+)+$", label="acme.label", max_len=120)
        check_regex_rule("(a|b)?c", label="acme.label", max_len=120)  # 合法不抛

    def test_content_guard_seed_entries_avoid_secret_prefix(self):
        """命名纪律（§2 嗅探联动）：种子条目零密钥前缀形态（sk-/tvly-/fc-/as_sk-）。"""
        patterns = BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["injection_filter"][
            "patterns"
        ]
        for pattern in patterns:
            assert not re.match(r"^(sk-|tvly-|fc-|as_sk-)", pattern), pattern
        for field in BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["url_guard"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), (
                field
            )
        for field in BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]["injection_filter"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), (
                field
            )


class TestKbSpecRules:
    """§3 kb 节（v1.43 M3 混合检索扩容，ADR-017）校验面——键缺失合法（extra=allow
    灰度安全，键在场时范围/形态越界拒收）；漏斗范围按契约「已批准建议范围」条款，
    rrf_k/dual_channel_timeout_s/max_rerank_candidates/chunking 的上界为实现侧合理
    范围（契约未钉上界），ocr_engine 枚举保留 rapidocr（PRD v1.34 钉 paddleocr 初值，
    M3+ 重场景复核线）。"""

    # ---- 缺失与灰度兼容面 ----

    def test_kb_section_missing_allowed(self):
        """kb 节缺失 = 合法（组装层回落代码内置默认并告警，§3 各节惯例）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p.pop("kb"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_kb_legacy_two_key_form_accepted(self):
        """存量 Nacos 运行值 = 旧 2 键形态（v1.43 前）——新键缺失合法回落代码缺省，
        热更兼容零拒收（灰度安全）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p.update(
                {"kb": {"top_k_per_query": 8, "rerank_timeout_s": 2}}
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_kb_unknown_key_accepted_extra_allow(self):
        """kb 节内未知键不拒收（extra=allow 热更兼容优先——本文件容错口径）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["kb"].update({"future_key": 1}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_defaults_seed_kb_section_validates(self):
        """L4 种子（13 键含 paddleocr 初值）自合法通过整份校验。"""
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]["normalizer"]["ocr_engine"] == (
            "paddleocr"
        )
        assert validate_asset(SPEC_DATA_ID, copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID])) == (
            BUILTIN_DEFAULTS[SPEC_DATA_ID]
        )

    def test_kb_full_form_boundary_values_accepted(self):
        """11 新键全量在场 + 各范围边界值全部合法。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p.update(
                {
                    "kb": {
                        "top_k_per_query": 8,
                        "rerank_timeout_s": 2,
                        "per_query_top_k": 100,
                        "rrf_k": 10000,
                        "kb_fuse_top_k": 50,
                        "max_rerank_candidates": 1000,
                        "dual_channel_timeout_s": 60,
                        "es_enabled": True,
                        "chunk_size": 100000,
                        "chunk_overlap": 0,
                        "type_weights": {
                            "factoid": [0, 0],
                            "list": [1, 2],
                            "comparison": [0.5, 0.5],
                            "multi_facet": [0.3, 0.7],
                            "temporal": [0.5, 0.5],
                            "how_to": [0.4, 0.6],
                            "navigational": [0.8, 0.2],
                            "other": [0.5, 0.5],
                        },
                        "chunking": {
                            "page_max_chars": 100000,
                            "para_max_chars": 50000,
                            "sentence_max_chars": 20000,
                            "table_agg_rows": 10000,
                        },
                        "normalizer": {
                            "pdf_engine": "docling",
                            "ocr_enabled": False,
                            "ocr_engine": "rapidocr",
                        },
                    }
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- 漏斗键范围 ----

    @pytest.mark.parametrize(
        ("key", "value", "legal"),
        [
            ("per_query_top_k", 0, False),
            ("per_query_top_k", 101, False),
            ("per_query_top_k", 1, True),
            ("per_query_top_k", 100, True),
            ("rrf_k", 0, False),
            ("rrf_k", 10001, False),
            ("rrf_k", 1, True),
            ("kb_fuse_top_k", 0, False),
            ("kb_fuse_top_k", 51, False),
            ("kb_fuse_top_k", 50, True),
            ("max_rerank_candidates", 0, False),
            ("max_rerank_candidates", 1001, False),
            ("max_rerank_candidates", 1000, True),
            ("dual_channel_timeout_s", 0, False),
            ("dual_channel_timeout_s", 61, False),
            ("dual_channel_timeout_s", 60, True),
        ],
    )
    def test_funnel_key_bounds(self, key, value, legal):
        # 先垫高 rerank 候选基数，防 kb_fuse_top_k 大值用例误触契约交叉约束
        # （max_rerank_candidates ≥ kb_fuse_top_k 本身由专用用例单测）；k 重复键
        # 字面量后者胜出——max_rerank_candidates 自身的边界用例不受垫高影响。
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, k=key, v=value: p["kb"].update({"max_rerank_candidates": 1000, k: v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("value", [None, [30], "abc", True, 3.5])
    def test_funnel_key_non_integer_rejected(self, value):
        """漏斗键须为整数：显式 null/数组/非数字串/布尔/带小数形态拒收（数字串与
        整值 float 的 lax 放行与既有 FastSpec int 字段同惯例——值等价无漂移面）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, v=value: p["kb"].update({"per_query_top_k": v})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("value", "legal"), [(1, True), (2, True), (0, False), (-1, False)]
    )
    def test_kb_route_min_kb_sources_ge_one(self, value, legal):
        """§3 kb.route.min_kb_sources ≥ 1（三源 parity 修正）：消费面
        `_positive_number` 对 0 回落 2（热更设 0 不生效），校验面同步拒收 0/负数
        ——「下限 1」为唯一合法边界。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["kb"]["route"].update({"min_kb_sources": v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("candidates", "fuse", "legal"),
        [(29, 30, False), (30, 30, True), (31, 30, True)],
    )
    def test_max_rerank_candidates_cross_key(self, candidates, fuse, legal):
        """§3 v1.43：max_rerank_candidates ≥ kb_fuse_top_k（两口径显式区分不混用——
        rerank 调用基数不得小于 KB 份额上界）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, c=candidates, f=fuse: p["kb"].update(
                {"max_rerank_candidates": c, "kb_fuse_top_k": f}
            ),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError, match="max_rerank_candidates"):
                validate_asset(SPEC_DATA_ID, payload)

    # ---- 严格布尔（kill switch 防形态漂移，safety 子节同款） ----

    @pytest.mark.parametrize("value", ["false", "0", 1, None])
    def test_es_enabled_non_bool_rejected(self, value):
        payload = _mutated(SPEC_DATA_ID, lambda p, v=value: p["kb"].update({"es_enabled": v}))
        with pytest.raises(AssetValidationError, match="布尔"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("value", ["true", 0, None])
    def test_ocr_enabled_non_bool_rejected(self, value):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, v=value: p["kb"]["normalizer"].update({"ocr_enabled": v})
        )
        with pytest.raises(AssetValidationError, match="布尔"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("value", [True, False])
    def test_es_and_ocr_enabled_bool_accepted(self, value):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: (
                p["kb"].update({"es_enabled": v}),
                p["kb"]["normalizer"].update({"ocr_enabled": v}),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- 引擎枚举 ----

    @pytest.mark.parametrize(
        ("field", "value", "legal"),
        [
            ("pdf_engine", "markitdown", True),
            ("pdf_engine", "docling", True),
            ("pdf_engine", "paddleocr", False),  # OCR 引擎不是 pdf 引擎（枚举外拒收）
            ("pdf_engine", "mineru", False),  # AGPL 除名面（OQ-25）枚举外拒收
            ("pdf_engine", "", False),
            ("ocr_engine", "paddleocr", True),
            ("ocr_engine", "rapidocr", True),  # M3+ 重场景复核线保留合法
            ("ocr_engine", "docling", False),
            ("ocr_engine", "", False),
        ],
    )
    def test_engine_enums(self, field, value, legal):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, f=field, v=value: p["kb"]["normalizer"].update({f: v})
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    # ---- type_weights（8 值键全覆盖 × 每键恰两数字 ≥0） ----

    def _kb_with_type_weights(self, mutate):
        def _apply(payload):
            weights = {
                "factoid": [0.7, 0.3], "list": [0.5, 0.5], "comparison": [0.5, 0.5],
                "multi_facet": [0.3, 0.7], "temporal": [0.5, 0.5], "how_to": [0.4, 0.6],
                "navigational": [0.8, 0.2], "other": [0.5, 0.5],
            }
            payload["kb"]["type_weights"] = weights
            mutate(payload, weights)

        payload = _mutated(SPEC_DATA_ID, _apply)
        return payload

    def test_type_weights_full_eight_keys_accepted(self):
        payload = self._kb_with_type_weights(lambda p, w: None)
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("dropped", ["factoid", "navigational", "other"])
    def test_type_weights_missing_key_rejected(self, dropped):
        """8 值键全覆盖：缺任一键拒收（含 deep.planner 7 值子集场景——漏
        navigational 不落死键是消费面兼容语义，发布面仍须 8 键齐全）。"""
        def _drop(payload, _w):
            payload["kb"]["type_weights"].pop(dropped)

        payload = self._kb_with_type_weights(_drop)
        with pytest.raises(AssetValidationError, match="type_weights"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_type_weights_unknown_key_rejected(self):
        """键域 = 8 值枚举：未知键拒收。"""
        def _add(payload, _w):
            payload["kb"]["type_weights"]["opinion"] = [0.5, 0.5]

        payload = self._kb_with_type_weights(_add)
        with pytest.raises(AssetValidationError, match="type_weights"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("pair", [[0.5], [0.5, 0.5, 0.5], "0.5", 0.5])
    def test_type_weights_pair_must_be_exactly_two_numbers(self, pair):
        def _set(payload, _w):
            payload["kb"]["type_weights"]["factoid"] = pair

        payload = self._kb_with_type_weights(_set)
        with pytest.raises(AssetValidationError, match="type_weights"):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("weight", ["0.5", None, True, -0.1])
    def test_type_weights_weight_must_be_non_negative_number(self, weight):
        """权重须为 number ≥0（字符串/null/布尔/负数形态拒收——布尔是 int 子类须显式排除）。"""
        def _set(payload, _w):
            payload["kb"]["type_weights"]["factoid"] = [weight, 0.5]

        payload = self._kb_with_type_weights(_set)
        with pytest.raises(AssetValidationError, match="type_weights"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_type_weights_non_object_rejected(self):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["kb"].update({"type_weights": [1, 2]}))
        with pytest.raises(AssetValidationError, match="type_weights"):
            validate_asset(SPEC_DATA_ID, payload)

    def test_type_weights_missing_allowed(self):
        """type_weights 整键缺失合法（消费面按兜底行兼容，灰度安全）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["kb"].pop("type_weights"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- chunk 参数与 chunking 上限 ----

    @pytest.mark.parametrize(
        ("size", "overlap", "legal"),
        [(119, 120, False), (120, 120, True), (121, 120, True), (800, 0, True)],
    )
    def test_chunk_size_overlap_cross_key(self, size, overlap, legal):
        """§3 v1.43：chunk_size ≥ chunk_overlap ≥ 0（等值合法——契约口径；.env 侧
        KB_ 组「overlap < size」为代码内置默认来源的更严实现面，两平面各自钉定）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, s=size, o=overlap: p["kb"].update({"chunk_size": s, "chunk_overlap": o}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError, match="chunk"):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("field", "value"),
        [("chunk_size", 0), ("chunk_size", 100001), ("chunk_overlap", -1), ("chunk_overlap", 100001)],
    )
    def test_chunk_param_bounds_rejected(self, field, value):
        payload = _mutated(SPEC_DATA_ID, lambda p, f=field, v=value: p["kb"].update({f: v}))
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        ("field", "value", "legal"),
        [
            ("page_max_chars", 0, False),
            ("page_max_chars", 100001, False),
            ("page_max_chars", 100000, True),
            ("para_max_chars", 50001, False),
            ("para_max_chars", 50000, True),
            ("sentence_max_chars", 20001, False),
            ("sentence_max_chars", 20000, True),
            ("table_agg_rows", 0, False),
            ("table_agg_rows", 10001, False),
            ("table_agg_rows", 10000, True),
            ("table_group_max_chars", 0, False),
            ("table_group_max_chars", 100001, False),
            ("table_group_max_chars", 100000, True),
        ],
    )
    def test_chunking_bounds(self, field, value, legal):
        """chunking 逐级切分上限：正整数 + 实现侧上界（契约仅钉各值 >0——上界为
        合理范围授权下的实现侧补齐，挡垃圾热更值；table_group_max_chars=v1.45 增键
        〔2026-11-25 表格双工单契约批〕，同「各值 >0」规则、上界对齐 page_max_chars
        实现侧口径）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, f=field, v=value: p["kb"]["chunking"].update({f: v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    def test_chunking_partial_keys_accepted(self):
        """chunking 部分键在场合法（缺键回落代码缺省）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["kb"].update({"chunking": {"page_max_chars": 1200}})
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_chunking_and_normalizer_sections_missing_allowed(self):
        """chunking / normalizer 子节缺失合法（None；消费面回落代码缺省）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["kb"].pop("chunking"),
                p["kb"].pop("normalizer"),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_kb_seed_field_names_avoid_secret_sniff(self):
        """命名纪律（§2 嗅探联动）：kb 节键名零敏感字段名（key/secret/token/password）。"""
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        for field in kb:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), (
                field
            )
        for section in ("type_weights", "chunking", "normalizer", "supply_floor"):
            for field in kb[section]:
                assert not re.search(
                    r"key|secret|token|password", field, re.IGNORECASE
                ), field


class TestKbSupplyFloorSpecRules:
    """§3 kb.supply_floor 子节（v1.59 REQ-071，KB 相关性硬底线）校验规则。

    契约口径（nacos-config.md §3 v1.59）：`enabled` 严格布尔（kill switch 防形态
    漂移，缺省 false=现状逐字节）；`min_rerank_score` number 且 0 ≤ x ≤ 1（为 0
    不过滤，**布尔形态拒收**——bool 是 int 子类，防 True 被 lax coerce 成 1.0）；
    `action` 枚举 flag|drop（枚举外拒收）；子节缺失=合法（回落代码缺省）。
    """

    # ---- 缺失与灰度兼容面 ----

    def test_supply_floor_subsection_missing_allowed(self):
        """supply_floor 子节缺失=合法（None——消费面回落 enabled=false G3）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["kb"].pop("supply_floor"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_supply_floor_partial_keys_accepted(self):
        """部分键在场合法（缺键回落代码缺省；如只热更 enabled）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["kb"].update({"supply_floor": {"enabled": True}})
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_supply_floor_unknown_key_accepted_extra_allow(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["kb"]["supply_floor"].update({"future_key": 1}),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- 三键合法形态 ----

    @pytest.mark.parametrize("action", ["flag", "drop"])
    def test_supply_floor_full_form_accepted(self, action: str):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, a=action: p["kb"].update(
                {
                    "supply_floor": {
                        "enabled": True,
                        "min_rerank_score": 0.42,
                        "action": a,
                    }
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- enabled 严格布尔 ----

    @pytest.mark.parametrize("bad", ["true", 1, "false", 0, None])
    def test_supply_floor_enabled_non_bool_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["kb"]["supply_floor"].update({"enabled": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    # ---- min_rerank_score 值域与形态 ----

    @pytest.mark.parametrize(
        "value, legal",
        [(0.0, True), (1.0, True), (0.42, True), (-0.1, False), (1.5, False)],
    )
    def test_supply_floor_min_rerank_score_bounds(self, value: Any, legal: bool):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["kb"]["supply_floor"].update({"min_rerank_score": v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("bad", [True, False])
    def test_supply_floor_min_rerank_score_bool_rejected(self, bad: bool):
        """布尔形态拒收（bool 是 int 子类，pydantic lax 会 coerce 成 1.0/0.0）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["kb"]["supply_floor"].update({"min_rerank_score": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    # ---- action 枚举 ----

    @pytest.mark.parametrize("bad", ["keep", "DROP", "", "both"])
    def test_supply_floor_action_enum_rejected(self, bad: str):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["kb"]["supply_floor"].update({"action": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_supply_floor_non_object_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["kb"].update({"supply_floor": "drop"})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)


class TestHitlLiteralVetSpecRules:
    """§3 hitl.literal_vet 子节（v1.59 REQ-071，专名字面验证）校验规则。

    契约口径（nacos-config.md §3 v1.59）：`enabled` 严格布尔（缺省 false=现状
    逐字节）；`stoplist` 字符串数组、**元素长度 2~64**、空数组合法；子节缺失=
    合法（灰度安全）。
    """

    # ---- 缺失与灰度兼容面 ----

    def test_literal_vet_subsection_missing_allowed(self):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"].pop("literal_vet"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_literal_vet_partial_keys_accepted(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["hitl"].update({"literal_vet": {"enabled": True}})
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_literal_vet_unknown_key_accepted_extra_allow(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["hitl"]["literal_vet"].update({"future_key": 1}),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- 合法形态 ----

    def test_literal_vet_full_form_accepted(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["hitl"].update(
                {
                    "literal_vet": {
                        "enabled": True,
                        "stoplist": ["fine-tuning", "zero-shot"],
                    }
                }
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_literal_vet_empty_stoplist_accepted(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["hitl"].update({"literal_vet": {"stoplist": []}}),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- enabled 严格布尔 ----

    @pytest.mark.parametrize("bad", ["true", 1, "false", 0, None])
    def test_literal_vet_enabled_non_bool_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["hitl"]["literal_vet"].update({"enabled": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    # ---- stoplist 形态与元素长度 ----

    @pytest.mark.parametrize("bad", ["fine-tuning", {"term": "x"}, 1, None])
    def test_literal_vet_stoplist_non_list_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["hitl"]["literal_vet"].update({"stoplist": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("bad", [1, None, ["ok", 2], [True]])
    def test_literal_vet_stoplist_non_string_element_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["hitl"]["literal_vet"].update({"stoplist": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "term, legal",
        [("a", False), ("ab", True), ("x" * 64, True), ("x" * 65, False), ("", False)],
    )
    def test_literal_vet_stoplist_element_length_bounds(self, term: str, legal: bool):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, t=term: p["hitl"]["literal_vet"].update({"stoplist": [t]}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    def test_literal_vet_non_object_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["hitl"].update({"literal_vet": []})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)


class TestHitlSpecRules:
    """§3 hitl 节 v1.50 B22 校验规则（nacos-config.md §3 v1.50 校验规则条）。

    形态纪律：四开关严格布尔（字符串/数字形态拒收——kill switch 防形态漂移）；
    枚举键越界拒收（no_hit_action 单值 web / on_timeout 双值）；skip_query_types
    为 8 值枚举子集数组（越界拒收、空数组合法）；数值域边界拒收；节缺失=合法
    （回落 enabled=false 灰度安全，turn/followups 节缺失回落惯例）；noise_floor
    子节缺失合法（None）。
    """

    # ---- 节缺失与缺省合法 ----

    def test_hitl_section_missing_allowed(self):
        """hitl 节整节缺失=合法（存量 spec 无此键可过校验——灰度安全）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p.pop("hitl"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_noise_floor_subsection_missing_allowed(self):
        """noise_floor 子节缺失=合法（None——消费面回落 enabled=false）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"].pop("noise_floor"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_unknown_hitl_key_accepted_extra_allow(self):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"].update({"future_key": 1}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    # ---- 严格布尔（四开关） ----

    @pytest.mark.parametrize("field", ["enabled", "deep_enabled", "shadow"])
    def test_switch_non_bool_rejected(self, field: str):
        for bad in ("true", 1, None):
            payload = _mutated(
                SPEC_DATA_ID, lambda p, f=field, b=bad: p["hitl"].update({f: b})
            )
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("bad", ["true", 1, "false"])
    def test_noise_floor_enabled_non_bool_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, b=bad: p["hitl"]["noise_floor"].update({"enabled": b})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    # ---- 枚举键 ----

    def test_no_hit_action_single_value_domain(self):
        """no_hit_action 校验为单值 "web"（hitl-OQ-B 裁决：不接受 hybrid/cancel）。"""
        for bad in ("hybrid", "cancel", "both"):
            payload = _mutated(
                SPEC_DATA_ID, lambda p, b=bad: p["hitl"].update({"no_hit_action": b})
            )
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    def test_on_timeout_enum_domain(self):
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"].update({"on_timeout": "cancel"}))
        assert validate_asset(SPEC_DATA_ID, payload) == payload
        for bad in ("both", "web", "kb_only"):
            payload = _mutated(
                SPEC_DATA_ID, lambda p, b=bad: p["hitl"].update({"on_timeout": b})
            )
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    # ---- skip_query_types：8 值枚举子集数组 ----

    @pytest.mark.parametrize(
        "value, legal",
        [
            (["navigational"], True),
            (["navigational", "temporal"], True),
            ([], True),
            (["factoid", "how_to", "other"], True),
            (["unknown_type"], False),
            (["factoid", "bogus"], False),
            ([""], False),
        ],
    )
    def test_skip_query_types_subset_domain(self, value: list, legal: bool):
        """越界值拒收、空数组合法=全部进门（§3 v1.50 校验规则）。"""
        payload = _mutated(
            SPEC_DATA_ID, lambda p, v=value: p["hitl"].update({"skip_query_types": v})
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    # ---- 数值域边界 ----

    @pytest.mark.parametrize(
        "field, low_ok, low_bad, high_ok, high_bad",
        [
            ("preview_count", 1, 0, 5, 6),
            ("preview_chars", 100, 50, 500, 600),
            ("timeout_s", 30, 20, 600, 700),
            ("note_max_chars", 100, 50, 1000, 2000),
        ],
    )
    def test_numeric_field_bounds(
        self, field: str, low_ok: int, low_bad: int, high_ok: int, high_bad: int
    ):
        for value, legal in (
            (low_ok, True),
            (high_ok, True),
            (low_bad, False),
            (high_bad, False),
        ):
            payload = _mutated(
                SPEC_DATA_ID, lambda p, f=field, v=value: p["hitl"].update({f: v})
            )
            if legal:
                assert validate_asset(SPEC_DATA_ID, payload) == payload
            else:
                with pytest.raises(AssetValidationError):
                    validate_asset(SPEC_DATA_ID, payload)

    def test_note_limit_pydantic_sentinel_aligned_with_validator_upper_bound(self):
        """批次 5 收口②（上界对齐锁）：pydantic note 边界哨兵（schemas
        ApprovalDecisionRequest max_length）与 validator note_max_chars 上界对齐
        （行为面双证=都恰 1000）。哨兵=值域上界（宽防线）、权威判定=服务层
        hitl.note_max_chars 键消费（缺省 500，decide_approval）——两处漂移（哨兵
        <上界会先拦合法值域请求 / 哨兵>上界放行越域值）都会使 400001 观测面错位，
        本用例锁死对齐。"""
        from pydantic import ValidationError

        from app.config_center.validator import HitlSpec
        from app.schemas.turn import ApprovalDecisionRequest

        assert ApprovalDecisionRequest(choice="both", note="长" * 1000).note == "长" * 1000
        with pytest.raises(ValidationError):
            ApprovalDecisionRequest(choice="both", note="长" * 1001)
        assert HitlSpec(note_max_chars=1000).note_max_chars == 1000
        with pytest.raises(ValidationError):
            HitlSpec(note_max_chars=1001)

    @pytest.mark.parametrize(
        "value, legal",
        [(0.0, True), (1.0, True), (0.42, True), (-0.1, False), (1.5, False)],
    )
    def test_noise_floor_threshold_bounds(self, value: Any, legal: bool):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["hitl"]["noise_floor"].update({"vector_sim_min": v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)


class TestHitlZonesSpecRules:
    """§3 hitl.zones 子节（v1.64 REQ-073/A59，门三段置信带路由）校验规则
    （nacos-config.md §3 v1.64 校验规则条；zone-OQ-01~14 已裁决）。

    形态纪律：enabled/ladder.enabled 严格布尔；pure_kb_min / gray_min 均 (0,1]
    （**v1.66 二元化：gray_min 与 pure_kb_min 大小关系不受约束、不告警**——双轴
    判定树下任意值语义确定）；widen_top_k_mult 2~4；widen_rerank_cap 1~30；
    **硬拒收 zone-OQ-11（保留不动）：zones.enabled=true ∧
    noise_floor.rerank_top1_min ≥ gray_min**（地板吞灰区的最坏失效方向）；子节/
    ladder 缺失=合法（回落 enabled=false 灰度安全）。
    """

    def test_defaults_seed_zones_legal(self):
        """L4 种子自合法：zones 缺省 enabled=false + 阈值 + ladder 内嵌。"""
        zones = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]["zones"]
        assert zones["enabled"] is False
        assert zones["pure_kb_min"] == 0.95
        assert zones["gray_min"] == 0.80
        assert zones["ladder"] == {
            "enabled": True,
            "widen_top_k_mult": 2,
            "widen_rerank_cap": 20,
        }
        assert validate_asset(SPEC_DATA_ID, BUILTIN_DEFAULTS[SPEC_DATA_ID]) == (
            BUILTIN_DEFAULTS[SPEC_DATA_ID]
        )

    def test_zones_subsection_missing_allowed(self):
        """zones 子节缺失=合法（None——消费面回落 enabled=false，G3 灰度安全）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"].pop("zones"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_ladder_missing_allowed(self):
        """ladder 子节缺失=合法（zones 开则按内嵌缺省 true）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["hitl"]["zones"].pop("ladder"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_unknown_key_accepted_extra_allow(self):
        payload = _mutated(
            SPEC_DATA_ID, lambda p: p["hitl"]["zones"].update({"future_key": 1})
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    @pytest.mark.parametrize("bad", ["true", 1, "false", None])
    def test_zones_enabled_strict_bool_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID, lambda p, b=bad: p["hitl"]["zones"].update({"enabled": b})
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize("bad", ["true", 1, "false", None])
    def test_zones_ladder_enabled_strict_bool_rejected(self, bad: Any):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, b=bad: p["hitl"]["zones"]["ladder"].update({"enabled": b}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "value, legal",
        [(0.95, True), (1.0, True), (0.5, True), (0.0, False), (1.01, False), (-0.1, False)],
    )
    def test_zones_pure_kb_min_bounds(self, value: float, legal: bool):
        # v1.66 二元化后 pure_kb_min 值域独立校验——与 gray_min 大小关系不参与
        # 判据（不再需要压低 gray_min 规避 gray<pure 拒收）
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, v=value: p["hitl"]["zones"].update({"pure_kb_min": v}),
        )
        if legal:
            assert validate_asset(SPEC_DATA_ID, payload) == payload
        else:
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)

    def test_zones_gray_min_bounds_independent_of_pure(self):
        """v1.66 二元化：gray_min 仅值域 (0,1]——`gray_min ≥ pure_kb_min` 合法
        （双轴判定树下语义确定，不拒收不告警）；≤0 / >1 仍拒收。"""
        for bad in (0.0, -0.1, 1.01):
            payload = _mutated(
                SPEC_DATA_ID,
                lambda p, v=bad: p["hitl"]["zones"].update({"gray_min": v}),
            )
            with pytest.raises(AssetValidationError):
                validate_asset(SPEC_DATA_ID, payload)
        # 合法：gray < pure 与 gray ≥ pure 两形态均放行
        for legal_value in (0.5, 0.80, 0.95, 0.99, 1.0):
            payload = _mutated(
                SPEC_DATA_ID,
                lambda p, v=legal_value: p["hitl"]["zones"].update({"gray_min": v}),
            )
            assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_gray_equals_pure_boundary_legal(self):
        """gray_min == pure_kb_min 边界合法（v1.66：大小关系不受约束）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["hitl"]["zones"].update(
                {"enabled": True, "pure_kb_min": 0.60, "gray_min": 0.60}
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_runtime_point_full_config_legal(self):
        """REQ-073 v1.66 运行点全量配置合法通过：pure 0.42 / gray 0.80 /
        vector 0.70 + noise_floor.rerank_top1_min 0.44（floor 0.44 < gray 0.80
        ——跨节硬拒收不触发；`gray > pure` 本身合法）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update(
                    {
                        "enabled": True,
                        "pure_kb_min": 0.42,
                        "gray_min": 0.80,
                        "vector_pure_min": 0.70,
                    }
                ),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.44}
                ),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_floor_at_or_above_gray_still_rejected_under_dual_axis(self):
        """v1.66 二元化不动跨节硬拒收：运行点阈值下 floor 提到 ≥ gray（0.80）
        仍整版拒收（只撤 gray<pure，不撤 floor≥gray）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update(
                    {
                        "enabled": True,
                        "pure_kb_min": 0.42,
                        "gray_min": 0.80,
                        "vector_pure_min": 0.70,
                    }
                ),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.80}
                ),
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field", ["pure_kb_min", "gray_min", "vector_pure_min"]
    )
    def test_zones_threshold_bool_form_rejected(self, field: str):
        """bool 是 int 子类会被 pydantic coerce 成 1.0 绕过值域——三键 before-validator
        一律拒收（否则发布成功但运行面 `_threshold` 拒 bool → zones 静默关闭=失效
        方向错位）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p, f=field: p["hitl"]["zones"].update({f: True}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    @pytest.mark.parametrize(
        "field, low_ok, low_bad, high_ok, high_bad",
        [
            ("widen_top_k_mult", 2, 1, 4, 5),
            ("widen_rerank_cap", 1, 0, 30, 31),
        ],
    )
    def test_zones_ladder_numeric_bounds(
        self, field: str, low_ok: int, low_bad: int, high_ok: int, high_bad: int
    ):
        for value, legal in (
            (low_ok, True),
            (high_ok, True),
            (low_bad, False),
            (high_bad, False),
        ):
            payload = _mutated(
                SPEC_DATA_ID,
                lambda p, f=field, v=value: p["hitl"]["zones"]["ladder"].update({f: v}),
            )
            if legal:
                assert validate_asset(SPEC_DATA_ID, payload) == payload
            else:
                with pytest.raises(AssetValidationError):
                    validate_asset(SPEC_DATA_ID, payload)

    def test_zones_vector_pure_min_default_and_bounds(self):
        """v1.65 双轴：`zones.vector_pure_min` 缺键缺省 0.70（种子值；不做缺键退
        单轴）；显式值域 (0,1]——越界/布尔/NaN/inf 拒收。"""
        from app.config_center.validator import HitlZonesSpec

        base = dict(BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]["zones"])
        base.pop("vector_pure_min", None)
        assert HitlZonesSpec.model_validate(base).vector_pure_min == 0.70

        for value, legal in (
            (0.5, True),
            (0.70, True),
            (1.0, True),
            (0.0, False),
            (-0.1, False),
            (1.01, False),
            (True, False),
            (float("nan"), False),
            (float("inf"), False),
        ):
            payload = _mutated(
                SPEC_DATA_ID,
                lambda p, v=value: p["hitl"]["zones"].update({"vector_pure_min": v}),
            )
            if legal:
                assert validate_asset(SPEC_DATA_ID, payload) == payload
            else:
                with pytest.raises(AssetValidationError):
                    validate_asset(SPEC_DATA_ID, payload)

    def test_zones_hard_reject_noise_floor_at_or_above_gray_min(self):
        """硬拒收 zone-OQ-11：zones.enabled=true ∧ noise_floor.rerank_top1_min ≥
        gray_min → 整版拒收（地板吞灰区=最坏失效方向）。边界=恰等于也拒收。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update({"enabled": True, "gray_min": 0.80}),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.80}
                ),
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)
        # 略高于 gray_min 亦拒收
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update({"enabled": True, "gray_min": 0.80}),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.85}
                ),
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_zones_noise_floor_below_gray_min_accepted(self):
        """noise_floor.rerank_top1_min < gray_min 且 zones.enabled → 合法。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update({"enabled": True, "gray_min": 0.80}),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.42}
                ),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_noise_floor_reject_skipped_when_floor_disabled(self):
        """P3-13（修复轮）：地板 `enabled=false` 时 `rerank_top1_min ≥ gray_min` 不拒收
        ——阈值 0.0/未激活语义下地板腿不生效（与 docstring「地板未启用时不触发」对齐；
        运行面第二道防线见 `_zones_params`）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update({"enabled": True, "gray_min": 0.80}),
                p["hitl"]["noise_floor"].update(
                    {"enabled": False, "rerank_top1_min": 0.90}
                ),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_zones_noise_floor_reject_skipped_when_zones_disabled(self):
        """zones.enabled=false 时地板吞灰区无意义——不触发硬拒收（G3 缺省安全）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: (
                p["hitl"]["zones"].update({"enabled": False}),
                p["hitl"]["noise_floor"].update(
                    {"enabled": True, "rerank_top1_min": 0.90}
                ),
            ),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload
    """§3 v1.44 memory.pii_gate 子节（REQ-068，双评审 P2 顺手清）：发布口
    check_regex_rule 同族校验——compile + ReDoS 灾难性回溯形态静态拒收（运行面
    扫描走线程+超时包络，坏正则不得进发布）；非空与去重为本门专属判据
    （nacos-config.md v1.44 校验判据差异条）；patterns ≤50 条、单条 ≤120 字符；
    子节缺失=合法回落代码种子（memory-data-model.md §7.1「部署即启用」）。"""

    def test_defaults_seed_pii_gate_legal(self):
        """L4 种子自合法：pii_gate = {"patterns": []}（默认空数组）。"""
        pii = BUILTIN_DEFAULTS[SPEC_DATA_ID]["memory"]["pii_gate"]
        assert pii == {"patterns": []}
        assert validate_asset(SPEC_DATA_ID, BUILTIN_DEFAULTS[SPEC_DATA_ID]) == (
            BUILTIN_DEFAULTS[SPEC_DATA_ID]
        )

    def test_pii_gate_missing_allowed(self):
        """子节缺失=合法（回落代码种子——§7.1「部署即启用」）。"""
        payload = _mutated(SPEC_DATA_ID, lambda p: p["memory"].pop("pii_gate"))
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_pii_gate_valid_pattern_accepted(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": ["员工编号[A-Z]{2}\\d{4}"]}),
        )
        assert validate_asset(SPEC_DATA_ID, payload) == payload

    def test_pii_gate_catastrophic_form_rejected(self):
        """ReDoS 灾难性回溯形态静态拒收（check_regex_rule 同族——运行面扫描在
        线程内执行仍耗 CPU，坏正则必须在发布口拦截）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": ["(x+x+)+y"]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_pii_gate_uncompilable_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": ["[非法（"]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_pii_gate_empty_entry_rejected(self):
        """非空=本门专属判据（空串条目拒收）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": [""]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_pii_gate_duplicates_rejected(self):
        """去重=本门专属判据（重复条目拒收）。"""
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": ["[A-Z]{2}", "[A-Z]{2}"]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_pii_gate_over_50_patterns_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update(
                {"patterns": [f"[A-Z]{{2}}{i}x" for i in range(51)]}
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)

    def test_pii_gate_entry_over_120_chars_rejected(self):
        payload = _mutated(
            SPEC_DATA_ID,
            lambda p: p["memory"]["pii_gate"].update({"patterns": ["[A-Z]" + "x" * 120]}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(SPEC_DATA_ID, payload)


class TestMcpTravelChannels:
    """§2 v1.77 travel 四通道条目（本批=批次 3 工具层三源同步落地——qweather 轨；
    fliggy/amap 种子条目归各自轨道，本组只钉 qweather 与枚举承载面）。

    契约钉字（nacos-config.md §2 v1.77 travel 四通道条目注记）：
    - `transport` 枚举 +`rest`（plain REST API 非 MCP 协议，经 registry 工具适配器
      装载形态）；rest → url_env 必填（指针形态校验同 http/sse）；
    - `McpRole` 枚举 +travel_booking/travel_geo/travel_weather（**先同步 validator 再发
      mcp.json，顺序颠倒则客户端校验拒收整份配置**——v1.18 searxng 先例钉字）；
    - qweather 条目逐字对齐契约 §2 JSON：enabled=false 灰度（现状逐字节 G3——
      翻键=批次 3 工具层实装后用户动作）+ timeout_s=10 + auth 指针 QWEATHER_API_KEY。
    """

    def test_defaults_qweather_entry_matches_contract(self):
        entry = BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"].get("qweather")
        assert entry is not None, "qweather 条目缺失（§2 v1.77 契约已在、种子待三源落地）"
        assert entry["enabled"] is False
        assert entry["role"] == "travel_weather"
        assert entry["transport"] == "rest"
        assert entry["url_env"] == "QWEATHER_API_URL"
        assert entry["auth"] == "QWEATHER_API_KEY"
        assert entry["timeout_s"] == 10
        assert entry["circuit"] == {"failure_threshold": 3, "cooldown_s": 60}

    def test_defaults_full_mcp_list_passes_validator_with_qweather(self):
        """内置默认 mcp 清单（含 qweather rest 条目）全量过校验——发布前置条件。"""
        payload = BUILTIN_DEFAULTS[MCP_DATA_ID]
        assert validate_asset(MCP_DATA_ID, payload) == payload

    def test_rest_transport_accepted(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"].update(
                {
                    "qweather": {
                        "enabled": False,
                        "role": "travel_weather",
                        "transport": "rest",
                        "url_env": "QWEATHER_API_URL",
                        "auth": "QWEATHER_API_KEY",
                        "timeout_s": 10,
                        "circuit": {"failure_threshold": 3, "cooldown_s": 60},
                    }
                }
            ),
        )
        assert validate_asset(MCP_DATA_ID, payload) == payload

    def test_rest_transport_requires_url_env(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["qweather"].update({"url_env": ""}),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)

    def test_travel_roles_accepted(self):
        for role in ("travel_booking", "travel_geo", "travel_weather"):
            payload = _mutated(
                MCP_DATA_ID,
                lambda p, r=role: p["servers"]["qweather"].update({"role": r}),
            )
            assert validate_asset(MCP_DATA_ID, payload) == payload, f"role={role} 应被接受"

    def test_rest_transport_still_rejects_non_env_pointer(self):
        payload = _mutated(
            MCP_DATA_ID,
            lambda p: p["servers"]["qweather"].update(
                {"url_env": "https://evil.example/rest"}
            ),
        )
        with pytest.raises(AssetValidationError):
            validate_asset(MCP_DATA_ID, payload)
