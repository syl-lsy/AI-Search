"""unit 层：VisionSpec 校验与三源 parity（M4 批次 3，REQ-025——规格 §4.9 验收面）。

钉住的语义：
- VisionSpec 五键正反例（非法 thinking / 布尔字符串 / 超域 / 负值——validator 拒收
  面与 loader 回落面分层）；enabled 严格布尔（F18：种子/validator/代码缺省三方统一
  False——G3 灰度键缺省关惯例，hitl/deep_enabled 先例）；
- **F19 parity 锁用例（必含）**：缺 vision 节的存量 spec 通过校验、回落缺省
  （缺节合法=G3）；
- **三源 parity（§4.9）**：defaults.py SPEC_CONFIG vision 种子 == scripts/
  nacos_init.py SPEC_CONFIG vision 种子（组装面），PROMPTS_CONFIG
  common.vision_extract == BUILTIN 文件逐字节；model.mapping.vision 三源同名同值
  （chat-multimodal-glm——批次 0 探针实证别名）；
- 键名密钥嗅探面：vision 种子值全非字符串形态（max_tokens 整数不触「敏感字段名
  携带非 env 名**字符串**值」规则），整份 SPEC_CONFIG/模型映射过 validate_asset。
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.prompts import builtin_prompt_files, load_builtin_prompt
from app.config_center.defaults import (
    MODEL_MAPPING_CONFIG,
    PROMPTS_CONFIG,
    SPEC_CONFIG,
    BUILTIN_DEFAULTS,
)
from app.config_center.validator import SpecPayload, validate_asset, VisionSpec

_REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_nacos_init() -> Any:
    """scripts/nacos_init.py 模块装载（parity 锁面——test_config_center 同款机制）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec_ = importlib.util.spec_from_file_location("nacos_init_vision_parity", script_path)
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


# ---- VisionSpec 正反例 ----


def test_vision_spec_seed_values_valid() -> None:
    spec = VisionSpec.model_validate(SPEC_CONFIG["vision"])
    assert spec.enabled is False  # F18：种子缺省 False
    assert spec.timeout_s == 30 and spec.max_tokens == 2048
    assert spec.note_max_chars == 6000 and spec.thinking == "on"


def test_vision_spec_defaults_match_seed_when_empty() -> None:
    """缺键回落缺省（与种子同值——F18 三方统一）。"""
    spec = VisionSpec()
    assert spec.enabled is False and spec.timeout_s == 30
    assert spec.max_tokens == 2048 and spec.note_max_chars == 6000
    assert spec.thinking == "on"


def test_vision_spec_rejects_non_bool_enabled() -> None:
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"enabled": "true"})


def test_vision_spec_rejects_illegal_thinking() -> None:
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"thinking": "high"})


def test_vision_spec_rejects_out_of_range() -> None:
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"timeout_s": 0})  # ge=1（T18）
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"max_tokens": 100})  # ge=256
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"note_max_chars": 100})  # ge=200
    with pytest.raises(ValidationError):
        VisionSpec.model_validate({"note_max_chars": 9000})  # le=8000


# ---- F19：缺 vision 节的存量 spec 通过校验（parity 锁用例——必含）----


def test_legacy_spec_without_vision_section_passes_validation() -> None:
    """缺 vision 节的存量 spec 通过 SpecPayload 校验（缺节合法=G3 灰度安全）；
    消费面 loader 回落缺省 enabled=False（行为与现状逐字节）。"""
    legacy = {k: v for k, v in SPEC_CONFIG.items() if k != "vision"}
    legacy["schema_version"] = SPEC_CONFIG["schema_version"]
    legacy["updated_at"] = SPEC_CONFIG["updated_at"]
    payload = SpecPayload.model_validate(legacy)
    assert payload.vision is None
    # 运行面回落：load_vision_config 缺节 → 种子缺省 enabled=False
    from app.services.vision_service import load_vision_config

    assert load_vision_config({}).enabled is False


def test_spec_payload_with_vision_section_binds_typed() -> None:
    payload = SpecPayload.model_validate(SPEC_CONFIG)
    assert isinstance(payload.vision, VisionSpec)
    assert payload.vision.enabled is False


# ---- 三源 parity（defaults == nacos_init == BUILTIN 文件）----


def test_vision_seed_parity_defaults_vs_nacos_init() -> None:
    nacos_init = _load_nacos_init()
    assert SPEC_CONFIG["vision"] == nacos_init.SPEC_CONFIG["vision"]


def test_vision_mapping_parity_three_sources() -> None:
    """model.mapping.vision 改名面：defaults == nacos_init == chat-multimodal-glm
    （T13 路径钉正——glm-4.5v 占位退役，批次 0 探针实证别名在位）。"""
    nacos_init = _load_nacos_init()
    alias = "chat-multimodal-glm"
    assert MODEL_MAPPING_CONFIG["vision"] == alias
    assert nacos_init.MODEL_MAPPING_CONFIG["vision"] == alias


def test_vision_extract_prompt_parity_defaults_vs_builtin_file() -> None:
    """三源 parity 之 prompts 面：defaults 种子 == BUILTIN 文件逐字节（注册表注册）。"""
    files = builtin_prompt_files()
    assert files["common.vision_extract"] == "common/vision_extract.txt"
    assert (
        PROMPTS_CONFIG["prompts"]["common.vision_extract"]
        == load_builtin_prompt("common.vision_extract")
    )


def test_vision_extract_prompt_parity_vs_nacos_init() -> None:
    nacos_init = _load_nacos_init()
    assert (
        PROMPTS_CONFIG["prompts"]["common.vision_extract"]
        == nacos_init.PROMPTS_CONFIG["prompts"]["common.vision_extract"]
    )


def test_vision_extract_placeholder_set_is_query_lang_only() -> None:
    """占位符集={query_lang} 唯一（§4.9 种子口径——render 变量恒传面）。"""
    import re

    placeholders = set(
        re.findall(r"\{\{\s*(\w+)\s*\}\}", load_builtin_prompt("common.vision_extract"))
    )
    assert placeholders == {"query_lang"}


# ---- 密钥嗅探面 + validate_asset 整份通过 ----


def test_vision_seed_passes_secret_sniff_and_validate_asset() -> None:
    """vision 种子整份过 validate_asset（嗅探面：max_tokens 整数值不触敏感字段名
    字符串值规则——HitlNoiseFloorSpec :1277 纪律同判）。"""
    spec_payload = dict(SPEC_CONFIG)
    assert validate_asset("ai_search.agent.spec.json", spec_payload) == spec_payload
    mapping_payload = dict(MODEL_MAPPING_CONFIG)
    assert validate_asset("ai_search.model.mapping.json", mapping_payload) == mapping_payload
    prompts_payload = dict(PROMPTS_CONFIG)
    assert validate_asset("ai_search.agent.prompts.json", prompts_payload) == prompts_payload


def test_builtin_defaults_contain_vision_everywhere() -> None:
    """BUILTIN_DEFAULTS 组装面（nacos_init 自动同步的事实源）含全部三处增量。"""
    assert "vision" in BUILTIN_DEFAULTS["ai_search.agent.spec.json"]
    assert BUILTIN_DEFAULTS["ai_search.model.mapping.json"]["vision"] == "chat-multimodal-glm"
    assert "common.vision_extract" in BUILTIN_DEFAULTS["ai_search.agent.prompts.json"]["prompts"]
