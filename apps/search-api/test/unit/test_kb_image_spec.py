"""unit 层：KbImageSpec 校验与三源 parity（KB 图片管线工单批 1，REQ-072/A58）。

钉住的语义（冻结契约 docs/contract/nacos-config.md §3 v1.63 + §1 v1.63）：
- KbImageSpec 12 键正反例：三段灰度布尔缺省全 false（G3 逐字节现状）、八整型按契约
  值域（越界/布尔形态/显式 null 拒收）、四布尔严格（字符串/数字形态拒收——kill
  switch 防形态漂移，safety/vision 同款）；
- 依赖不成立组合为软校验 WARN 不拒收（text∧¬enabled、answer∧¬text）——热更窗口
  中间态合法；
- 节缺失/键级缺失合法回落代码缺省（灰度安全，G3）；
- **三源 parity**：defaults.py SPEC_CONFIG kb.image 种子 == scripts/nacos_init.py 初值；
  prompts `kb.image_caption` 双投影逐字一致；整份 SPEC_CONFIG / PROMPTS_CONFIG 过
  validate_asset（含密钥嗅探面——键名/值均无密钥形态）。
"""

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.config_center.defaults import (
    BUILTIN_DEFAULTS,
    PROMPTS_CONFIG,
    SPEC_CONFIG,
)
from app.config_center.validator import (
    KbImageSpec,
    KbSpec,
    SpecPayload,
    kb_image_warnings,
    validate_asset,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")

_KINDER = "ai_search.agent.spec.json"


def _load_nacos_init() -> Any:
    """scripts/nacos_init.py 模块装载（parity 锁面——test_config_center 同款机制）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec_ = importlib.util.spec_from_file_location("nacos_init_kb_image_parity", script_path)
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


# ---- KbImageSpec 正反例 ----


def test_seed_values_valid_and_g3_defaults() -> None:
    """种子过校验 + 三段灰度缺省 false（G3 逐字节现状）。"""
    spec = KbImageSpec.model_validate(SPEC_CONFIG["kb"]["image"])
    assert spec.enabled is False
    assert spec.text_enabled is False
    assert spec.answer_enabled is False
    assert spec.vlm_fallback_enabled is True
    assert spec.ocr_min_chars == 30
    assert spec.caption_max_chars == 500
    assert spec.ocr_text_max_chars == 1000
    assert spec.vlm_timeout_s == 30
    assert spec.vlm_max_tokens == 1024
    assert spec.max_image_mb == 10
    assert spec.max_images_per_doc == 200
    assert spec.sandbox_timeout_s == 120


def test_empty_section_defaults_match_seed() -> None:
    """键级缺失回落缺省（与种子同值——三方统一）。"""
    spec = KbImageSpec()
    assert spec.enabled is False and spec.text_enabled is False and spec.answer_enabled is False
    assert spec.vlm_fallback_enabled is True
    assert spec.caption_max_chars == 500 and spec.sandbox_timeout_s == 120


@pytest.mark.parametrize(
    "key", ["enabled", "text_enabled", "answer_enabled", "vlm_fallback_enabled"]
)
@pytest.mark.parametrize("bad", ["true", 1, 0])
def test_bool_keys_strict_reject(key: str, bad: Any) -> None:
    """四布尔严格拒收字符串/数字形态（kill switch 防形态漂移）。"""
    with pytest.raises(ValidationError):
        KbImageSpec.model_validate({key: bad})


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("ocr_min_chars", -1),
        ("ocr_min_chars", 501),
        ("caption_max_chars", 99),
        ("caption_max_chars", 2001),
        ("ocr_text_max_chars", -1),
        ("ocr_text_max_chars", 4001),
        ("vlm_timeout_s", 4),
        ("vlm_timeout_s", 121),
        ("vlm_max_tokens", 255),
        ("max_image_mb", 0),
        ("max_image_mb", 21),
        ("max_images_per_doc", 0),
        ("max_images_per_doc", 1001),
        ("sandbox_timeout_s", 29),
        ("sandbox_timeout_s", 601),
    ],
)
def test_int_keys_range_reject(key: str, bad: int) -> None:
    """八整型按契约值域，越界拒收。"""
    with pytest.raises(ValidationError):
        KbImageSpec.model_validate({key: bad})


def test_int_keys_reject_bool_and_null_forms() -> None:
    """布尔形态（lax 会 coerce 成 1）与显式 null 拒收——缺省请删键。"""
    with pytest.raises(ValidationError):
        KbImageSpec.model_validate({"max_images_per_doc": True})
    with pytest.raises(ValidationError):
        KbImageSpec.model_validate({"caption_max_chars": None})


def test_section_missing_is_legal_g3() -> None:
    """kb 节无 image 子节仍过 KbSpec 校验（节缺失=合法回落缺省，G3）。"""
    spec = KbSpec.model_validate({"top_k_per_query": 8, "rerank_timeout_s": 2})
    assert spec.image is None


def test_unknown_keys_tolerated_in_section() -> None:
    """extra=allow：未知键不拒收（热更兼容优先，契约「未知键不拒收」）。"""
    spec = KbImageSpec.model_validate({"enabled": True, "future_key": 1})
    assert spec.enabled is True


# ---- 软校验 WARN（不拒收） ----


def test_warnings_text_without_enabled() -> None:
    warnings = kb_image_warnings({"image": {"text_enabled": True, "enabled": False}})
    assert len(warnings) == 1 and "enabled=false" in warnings[0]


def test_warnings_answer_without_text() -> None:
    warnings = kb_image_warnings(
        {"image": {"answer_enabled": True, "text_enabled": False}}
    )
    assert len(warnings) == 1 and "text_enabled=false" in warnings[0]


def test_warnings_consistent_combination_empty() -> None:
    assert kb_image_warnings({"image": SPEC_CONFIG["kb"]["image"]}) == []
    assert kb_image_warnings({}) == []


def test_warn_combination_does_not_reject() -> None:
    """依赖不成立组合只告警不拒收（KbSpec 整节通过；G3 关态报告过）。"""
    spec = KbSpec.model_validate(
        {
            "top_k_per_query": 8,
            "rerank_timeout_s": 2,
            "image": {"enabled": False, "text_enabled": True, "answer_enabled": True},
        }
    )
    assert spec.image is not None and spec.image.text_enabled is True


# ---- 三源 parity ----


def test_three_source_parity_image_section() -> None:
    """defaults.py / scripts/nacos_init.py 两投影逐字一致（validator 值域同源）。"""
    module = _load_nacos_init()
    script_spec = dict(module.DATA_IDS)[_KINDER]
    assert script_spec["kb"]["image"] == SPEC_CONFIG["kb"]["image"]


def test_prompt_key_parity_and_placeholder_set() -> None:
    """prompts `kb.image_caption` 双投影逐字一致 + 建议占位符集锁死。"""
    module = _load_nacos_init()
    script_prompts = dict(module.DATA_IDS)["ai_search.agent.prompts.json"]["prompts"]
    value = PROMPTS_CONFIG["prompts"]["kb.image_caption"]
    assert script_prompts["kb.image_caption"] == value
    assert set(_PLACEHOLDER_RE.findall(value)) == {
        "image_classes",
        "query_lang",
        "caption_max_chars",
    }


def test_whole_payloads_pass_validate_asset() -> None:
    """整份 SPEC / PROMPTS 过 validate_asset（含密钥嗅探面——新键零密钥形态）。"""
    for data_id, payload in BUILTIN_DEFAULTS.items():
        validate_asset(data_id, payload)
    # 显式确认 new section 与 prompt 键在组装面可见
    assert "image" in SPEC_CONFIG["kb"]
    assert "kb.image_caption" in PROMPTS_CONFIG["prompts"]
    SpecPayload.model_validate(SPEC_CONFIG)
