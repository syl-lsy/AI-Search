"""unit 层：谓词仲裁开关 `fast.predicate_routing_enabled` 键种子与校验面
（REQ-080 Phase 1b——nacos-config.md v1.81 N5/N7 钉字；三源 = defaults.py /
scripts/nacos_init.py / validator.py）。

钉住的语义：
- 种子缺省 `false`（仲裁旁路 = shadow 观测态 G3；回退语义=仲裁级单键）；
- `FastSpec.predicate_routing_enabled` 严格布尔：true/false 合法；"true"/"false"/
  1/0/1.0/None 形态全拒收（kill switch 防形态漂移——vision.enabled 同款）；
- 键缺失=合法（旧 spec 无键可过校验，pydantic 默认值承载 → False）；
- 三源 parity：defaults ≡ nacos_init（既有整份 parity 自动覆盖 + 本节显式定位）；
- 消费接线：Phase 1a `_predicate_routing_enabled` 对真键（Mapping 快照与 FastSpec
  属性对象双形态）读到 True；
- 软校验：`DECISION_CONTRACT_QUESTION_KEYS` +`utterance_type`（v1.82 承载形态修订
  ——questions_json 缺该题 → 告警不拒收；四约定题键既有行为不变）；`utterance_type`
  choice 题 options 缺四值任一 → 同款防漂移软告警（不拒收）。
"""

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from app.agent.decision_client import UtteranceType
from app.agent.nodes.fast_rewrite import _predicate_routing_enabled
from app.config_center.defaults import BUILTIN_DEFAULTS, SPEC_CONFIG
from app.config_center.validator import (
    DECISION_CONTRACT_QUESTION_KEYS,
    DECISION_UTTERANCE_TYPE_OPTIONS,
    FastSpec,
    SpecPayload,
    decision_prompts_warnings,
    validate_asset,
)

_SPEC_DATA_ID = "ai_search.agent.spec.json"
_REPO_ROOT = Path(__file__).resolve().parents[4]
_KEY = "predicate_routing_enabled"


def _load_nacos_init() -> Any:
    """scripts/nacos_init.py 模块装载（与 test_config_center parity 同款机制）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec_ = importlib.util.spec_from_file_location("nacos_init_predicate_parity", script_path)
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


def _spec_with_key(value: Any = None, *, present: bool = True) -> dict[str, Any]:
    """SPEC_CONFIG 深拷贝：present=False 删键（旧 spec 快照形态）；present=True 设值。"""
    spec = copy.deepcopy(SPEC_CONFIG)
    if present:
        spec["fast"][_KEY] = value
    else:
        spec["fast"].pop(_KEY, None)
    return spec


def _fast_dict(value: Any = None, *, present: bool = True) -> dict[str, Any]:
    fast = copy.deepcopy(SPEC_CONFIG["fast"])
    if present:
        fast[_KEY] = value
    else:
        fast.pop(_KEY, None)
    return fast


# ---- 种子与三源 parity ----


class TestPredicateRoutingSpecSeed:
    def test_defaults_seed_is_false_strict_bool(self) -> None:
        value = BUILTIN_DEFAULTS[_SPEC_DATA_ID]["fast"][_KEY]
        assert value is False
        assert isinstance(value, bool)

    def test_nacos_init_spec_parity_includes_new_key(self) -> None:
        """三源 parity：defaults ≡ nacos_init（整份 equality 由 TestNacosInitScriptParity
        全量兜，此处给可读定位）。"""
        nacos_init = _load_nacos_init()
        assert nacos_init.SPEC_CONFIG["fast"][_KEY] is False
        assert nacos_init.SPEC_CONFIG["fast"][_KEY] == SPEC_CONFIG["fast"][_KEY]

    def test_fast_spec_model_carries_seed_false(self) -> None:
        spec = FastSpec.model_validate(SPEC_CONFIG["fast"])
        assert spec.predicate_routing_enabled is False


# ---- 严格布尔校验（N5/N7 钉字） ----


class TestPredicateRoutingStrictBool:
    @pytest.mark.parametrize("value", [True, False])
    def test_bool_values_accepted(self, value: bool) -> None:
        spec = FastSpec.model_validate(_fast_dict(value))
        assert spec.predicate_routing_enabled is value

    @pytest.mark.parametrize("value", ["true", "false", 1, 0, 1.0, 0.0, None])
    def test_non_bool_forms_rejected(self, value: Any) -> None:
        """字符串/数字/None 形态全拒收（kill switch 防形态漂移）。"""
        with pytest.raises(ValidationError):
            FastSpec.model_validate(_fast_dict(value))

    @pytest.mark.parametrize("value", ["true", "false", 1, 0, 1.0, None])
    def test_validate_asset_rejects_non_bool_forms(self, value: Any) -> None:
        from app.config_center.validator import AssetValidationError

        with pytest.raises(AssetValidationError):
            validate_asset(_SPEC_DATA_ID, _spec_with_key(value))

    def test_validate_asset_accepts_bool_values(self) -> None:
        for value in (True, False):
            payload = _spec_with_key(value)
            assert validate_asset(_SPEC_DATA_ID, payload) == payload


# ---- 键缺失合法（旧 spec 快照过校验回落 False） ----


class TestPredicateRoutingKeyMissing:
    def test_legacy_spec_without_key_passes_validation(self) -> None:
        legacy = _spec_with_key(present=False)
        assert _KEY not in legacy["fast"]
        assert validate_asset(_SPEC_DATA_ID, legacy) == legacy
        payload = SpecPayload.model_validate(legacy)
        assert payload.fast.predicate_routing_enabled is False

    def test_fast_spec_default_when_key_absent(self) -> None:
        spec = FastSpec.model_validate(_fast_dict(present=False))
        assert spec.predicate_routing_enabled is False


# ---- 消费接线（Phase 1a `_predicate_routing_enabled` 读真键） ----


class TestPredicateRoutingConsumption:
    def test_mapping_spec_true_reads_true(self) -> None:
        assert _predicate_routing_enabled(_spec_with_key(True)) is True

    def test_mapping_spec_false_reads_false(self) -> None:
        assert _predicate_routing_enabled(_spec_with_key(False)) is False

    def test_mapping_spec_missing_key_reads_false(self) -> None:
        assert _predicate_routing_enabled(_spec_with_key(present=False)) is False

    def test_fastspec_attribute_object_reads_true(self) -> None:
        """SpecPayload 强类型载体（FastSpec 属性对象）直读真键。"""
        payload = SpecPayload.model_validate(_spec_with_key(True))
        assert payload.fast.predicate_routing_enabled is True
        assert _predicate_routing_enabled(payload) is True

    def test_fastspec_attribute_object_reads_false(self) -> None:
        payload = SpecPayload.model_validate(_spec_with_key(False))
        assert _predicate_routing_enabled(payload) is False

    def test_fastspec_attribute_object_missing_key_reads_false(self) -> None:
        payload = SpecPayload.model_validate(_spec_with_key(present=False))
        assert _predicate_routing_enabled(payload) is False


# ---- 软校验集 +1（告警不拒收） ----


def _questions(
    *, include_new: bool, include_four: bool = True, utterance_options: Any = None
) -> dict[str, Any]:
    questions: dict[str, Any] = {}
    if include_four:
        questions.update(
            {
                "query_type": {
                    "type": "choice",
                    "options": ["factoid", "other"],
                    "criteria": {"factoid": "x", "other": "y"},
                },
                "search_strategy": {
                    "type": "choice",
                    "options": ["direct", "recall", "verify", "web"],
                    "criteria": {
                        "direct": "a",
                        "recall": "b",
                        "verify": "c",
                        "web": "d",
                    },
                },
                "answerable": {"type": "noul", "instructions": "x"},
                "safety_shadow": {
                    "type": "choice",
                    "options": ["none", "danger"],
                    "criteria": {"none": "a", "danger": "b"},
                },
            }
        )
    if include_new:
        options = (
            utterance_options
            if utterance_options is not None
            else ["question", "request", "statement", "statement_claim"]
        )
        questions["utterance_type"] = {
            "type": "choice",
            "options": options,
            "criteria": {str(option): "x" for option in options},
        }
    return questions


def _prompts_payload(questions: dict[str, Any]) -> dict[str, Any]:
    encoded = json.dumps(questions, ensure_ascii=False)
    return {
        **copy.deepcopy(BUILTIN_DEFAULTS["ai_search.agent.prompts.json"]),
        "prompts": {
            **copy.deepcopy(
                BUILTIN_DEFAULTS["ai_search.agent.prompts.json"]["prompts"]
            ),
            "fast.decision.questions_json": encoded,
        },
    }


class TestDecisionQuestionKeysSoftCheck:
    def test_contract_question_keys_include_utterance_type(self) -> None:
        assert "utterance_type" in DECISION_CONTRACT_QUESTION_KEYS
        # 旧两布尔谓词键退役（v1.82 单枚举承载）
        assert "has_request" not in DECISION_CONTRACT_QUESTION_KEYS
        assert "external_claim" not in DECISION_CONTRACT_QUESTION_KEYS
        # 四约定题键既有行为不变（原序保留）
        for key in ("query_type", "search_strategy", "answerable", "safety_shadow"):
            assert key in DECISION_CONTRACT_QUESTION_KEYS

    def test_missing_utterance_type_warns_not_rejects(self) -> None:
        prompts = {
            "fast.decision.questions_json": json.dumps(
                _questions(include_new=False), ensure_ascii=False
            )
        }
        warnings = decision_prompts_warnings(prompts)
        assert any("utterance_type" in w for w in warnings)
        # 软校验：不抛、不拒收
        validate_asset(
            "ai_search.agent.prompts.json",
            _prompts_payload(_questions(include_new=False)),
        )

    def test_all_five_questions_no_missing_key_warning(self) -> None:
        prompts = {
            "fast.decision.questions_json": json.dumps(
                _questions(include_new=True), ensure_ascii=False
            )
        }
        warnings = decision_prompts_warnings(prompts)
        assert not any("缺约定题键" in w for w in warnings)
        assert not any("utterance_type" in w for w in warnings)

    def test_four_legacy_questions_still_warn_only_for_new_key(self) -> None:
        """四约定题键齐备而 utterance_type 题缺失 → 仅报该题缺失（既有四键行为不变）。"""
        prompts = {
            "fast.decision.questions_json": json.dumps(
                _questions(include_new=False), ensure_ascii=False
            )
        }
        warnings = [w for w in decision_prompts_warnings(prompts) if "缺约定题键" in w]
        assert len(warnings) == 1
        assert "utterance_type" in warnings[0]

    @pytest.mark.parametrize(
        "missing_value",
        ["question", "request", "statement", "statement_claim"],
    )
    def test_utterance_options_missing_value_warns_not_rejects(
        self, missing_value: str
    ) -> None:
        """utterance_type choice options 缺四值任一 → 防漂移软告警但**不拒收**
        （缺值类目永不产出——沿 search_strategy options 防漂移检查同款；四值各自
        缺失参数化，防其余三值打错字不红）。"""
        options = [
            value
            for value in ("question", "request", "statement", "statement_claim")
            if value != missing_value
        ]
        questions = _questions(include_new=True, utterance_options=options)
        warnings = decision_prompts_warnings(
            {"fast.decision.questions_json": json.dumps(questions, ensure_ascii=False)}
        )
        assert any(
            "utterance_type" in w and missing_value in w for w in warnings
        )
        # 软校验：不抛、不拒收
        validate_asset("ai_search.agent.prompts.json", _prompts_payload(questions))


class TestUtteranceTypeOptionsParity:
    def test_validator_options_parity_with_agent_literal(self) -> None:
        """validator 软校验四值元组 ≡ agent 层 UtteranceType Literal（双向 import
        仅限测试；validator 本体保持不反向 import agent 层）。"""
        assert set(get_args(UtteranceType)) == set(DECISION_UTTERANCE_TYPE_OPTIONS)
        assert len(DECISION_UTTERANCE_TYPE_OPTIONS) == 4
