"""unit 层：KB 检索质量优化键组七键（REQ-074，nacos-config §3 v1.68）。

钉住的语义（冻结契约 docs/contract/nacos-config.md §3 v1.68「检索质量优化键组」）：
- **七键缺省全=现状逐字节 G3、键控灰度**（翻键归批次 2 shadow 重标定分位表落档后
  用户动作；本批三源+消费随实现批落地，沿 v1.44 pii_gate / v1.59 supply_floor /
  v1.63 kb.image 先例，零新 dataId）；
  - `rerank_input`（枚举 `title|title_content`，缺省 `title`=现状 rerank documents
    「title or url」逐字节）；
  - `rerank_content_max_chars`（整数 100~4000 缺省 400，仅 title_content 态消费）；
  - `merge_group_keep`（整数 1~5 缺省 1=同章节归并每组仅留最高分 1 张现状）；
  - `merge_image_exempt`（严格布尔缺省 false=caption chunk 参与互斥现状）；
  - `sibling_attach_max`（整数 0~10 缺省 0=不挂接现状）；
  - `literal_boost.enabled`（严格布尔缺省 false）/ `literal_boost.action`
    （枚举 `demote|drop` 缺省 demote）；
- 校验规则：枚举外拒收 / 值域越界拒收 / 严格布尔（字符串/数字形态拒收——
  `es_enabled` 同款 kill switch）/ 整数键 null 与布尔形态拒收 /
  `literal_boost` 子节整节缺失=合法（灰度安全）；
- **三源 parity**：defaults.py SPEC_CONFIG / scripts/nacos_init.py 初值逐字一致
  （TestNacosInitScriptParity 同面）；种子过 validate_asset（含密钥嗅探面）。
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.config_center.defaults import BUILTIN_DEFAULTS, SPEC_CONFIG
from app.config_center.validator import KbSpec, validate_asset

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SPEC_DATA_ID = "ai_search.agent.spec.json"

#: 七键缺省（契约 §3 v1.68 逐字——G3 键控灰度，任一漂移即本文件红）
_SEVEN_KEYS_DEFAULTS: dict[str, Any] = {
    "rerank_input": "title",
    "rerank_content_max_chars": 400,
    "merge_group_keep": 1,
    "merge_image_exempt": False,
    "sibling_attach_max": 0,
    "literal_boost": {"enabled": False, "action": "demote"},
}


def _load_nacos_init() -> Any:
    """scripts/nacos_init.py 模块装载（parity 锁面——test_config_center 同款机制）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec_ = importlib.util.spec_from_file_location("nacos_init_rq074_parity", script_path)
    module = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(module)
    return module


# ---- 种子缺省：七键 G3 逐字 ----


def test_seed_seven_keys_g3_defaults() -> None:
    """种子 kb 节携带七键且缺省=契约逐字（G3 键控灰度——任一键缺失/漂移即红）。"""
    kb = SPEC_CONFIG["kb"]
    for key, expected in _SEVEN_KEYS_DEFAULTS.items():
        assert kb.get(key) == expected, f"kb.{key} 缺省漂移（契约 §3 v1.68）：{kb.get(key)!r} ≠ {expected!r}"


def test_seed_seven_keys_validated_by_spec_model() -> None:
    """种子七键过 KbSpec 校验（值域内）；无七键的旧形态继续通过（向后兼容）。"""
    spec = KbSpec.model_validate(SPEC_CONFIG["kb"])
    assert spec.rerank_input == "title"
    assert spec.rerank_content_max_chars == 400
    assert spec.merge_group_keep == 1
    assert spec.merge_image_exempt is False
    assert spec.sibling_attach_max == 0
    assert spec.literal_boost is not None
    assert spec.literal_boost.enabled is False
    assert spec.literal_boost.action == "demote"
    # 向后兼容：旧 spec（无七键）继续通过——extra=allow 灰度安全
    old_spec = KbSpec.model_validate(
        {k: v for k, v in SPEC_CONFIG["kb"].items() if k not in _SEVEN_KEYS_DEFAULTS}
    )
    assert old_spec.rerank_input is None and old_spec.merge_group_keep is None


def test_seed_whole_spec_payload_passes_validate_asset() -> None:
    """整份 spec 种子过 validate_asset（密钥嗅探面含新键——键名无 key/secret/token/password）。"""
    validated = validate_asset(_SPEC_DATA_ID, SPEC_CONFIG)
    assert validated is not None


# ---- 三源 parity ----


def test_nacos_init_kb_section_parity_with_defaults() -> None:
    """scripts/nacos_init.py kb 节初值 ≡ defaults.py（七键单侧漂移即红）。"""
    module = _load_nacos_init()
    script_kb = dict(module.DATA_IDS)[_SPEC_DATA_ID]["kb"]
    assert script_kb == BUILTIN_DEFAULTS[_SPEC_DATA_ID]["kb"]
    for key, expected in _SEVEN_KEYS_DEFAULTS.items():
        assert script_kb.get(key) == expected, f"nacos_init kb.{key} 漂移"


# ---- validator 正反例（契约校验规则逐条）----


def _kb_payload(**overrides: Any) -> dict[str, Any]:
    """KbSpec 最小合法载荷（top_k_per_query/rerank_timeout_s 必填）+ 覆盖键。"""
    payload: dict[str, Any] = {"top_k_per_query": 8, "rerank_timeout_s": 2}
    payload.update(overrides)
    return payload


def test_rerank_input_enum_rejects_outside() -> None:
    """`rerank_input` 枚举外拒收（合法域 title|title_content）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(rerank_input="content"))
    assert (
        KbSpec.model_validate(_kb_payload(rerank_input="title_content")).rerank_input
        == "title_content"
    )


@pytest.mark.parametrize("bad", [99, 4001, True, None])
def test_rerank_content_max_chars_range_and_form_rejects(bad: Any) -> None:
    """`rerank_content_max_chars` 整数 100~4000 越界/null/布尔形态拒收（null+bool
    形态闸沿 _reject_non_int_forms 仓库纪律；数字串 lax coerce=既有口径不单加严）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(rerank_content_max_chars=bad))
    assert (
        KbSpec.model_validate(_kb_payload(rerank_content_max_chars=100)).rerank_content_max_chars
        == 100
    )
    assert (
        KbSpec.model_validate(_kb_payload(rerank_content_max_chars=4000)).rerank_content_max_chars
        == 4000
    )


@pytest.mark.parametrize("bad", [0, 6, True, None])
def test_merge_group_keep_range_and_form_rejects(bad: Any) -> None:
    """`merge_group_keep` 整数 1~5 越界/null/布尔形态拒收（null+bool 形态闸）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(merge_group_keep=bad))
    assert KbSpec.model_validate(_kb_payload(merge_group_keep=5)).merge_group_keep == 5


@pytest.mark.parametrize("bad", ["true", 1, None])
def test_merge_image_exempt_strict_bool_rejects(bad: Any) -> None:
    """`merge_image_exempt` 严格布尔——字符串/数字/null 形态拒收（kill switch）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(merge_image_exempt=bad))
    assert (
        KbSpec.model_validate(_kb_payload(merge_image_exempt=True)).merge_image_exempt is True
    )


@pytest.mark.parametrize("bad", [-1, 11, True, None])
def test_sibling_attach_max_range_and_form_rejects(bad: Any) -> None:
    """`sibling_attach_max` 整数 0~10 越界/null/布尔形态拒收（null+bool 形态闸）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(sibling_attach_max=bad))
    assert KbSpec.model_validate(_kb_payload(sibling_attach_max=10)).sibling_attach_max == 10
    assert KbSpec.model_validate(_kb_payload(sibling_attach_max=0)).sibling_attach_max == 0


@pytest.mark.parametrize("bad", ["false", 0, None])
def test_literal_boost_enabled_strict_bool_rejects(bad: Any) -> None:
    """`literal_boost.enabled` 严格布尔——字符串/数字/null 形态拒收（kill switch）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(literal_boost={"enabled": bad}))
    assert (
        KbSpec.model_validate(_kb_payload(literal_boost={"enabled": True})).literal_boost.enabled
        is True
    )


def test_literal_boost_action_enum_rejects_outside() -> None:
    """`literal_boost.action` 枚举外拒收（合法域 demote|drop）。"""
    with pytest.raises(ValidationError):
        KbSpec.model_validate(_kb_payload(literal_boost={"action": "flag"}))
    spec = KbSpec.model_validate(
        _kb_payload(literal_boost={"enabled": True, "action": "drop"})
    )
    assert spec.literal_boost.action == "drop"


def test_literal_boost_section_missing_is_legal() -> None:
    """`literal_boost` 子节整节缺失=合法（回落代码内置缺省——灰度安全，不拒收）。"""
    spec = KbSpec.model_validate({"top_k_per_query": 8, "rerank_timeout_s": 2, "rrf_k": 60})
    assert spec.literal_boost is None


# ---- P3-9 修复轮：literal_boost 未知键告警（extra="allow" 兼容保留）----


def test_literal_boost_unknown_key_warns_but_passes() -> None:
    """拼错键（enalbed）→ 校验通过（extra="allow" 兼容保留）且软告警产出；
    告警含字段名与值类型、不回显值。合法键零告警。"""
    from app.config_center.validator import literal_boost_unknown_key_warnings

    spec = KbSpec.model_validate(
        _kb_payload(literal_boost={"enabled": True, "enalbed": True})
    )
    assert spec.literal_boost is not None and spec.literal_boost.enabled is True
    warnings = literal_boost_unknown_key_warnings(
        {"enabled": True, "enalbed": True}
    )
    assert warnings, "未知键必须产出告警"
    assert "enalbed" in warnings[0]
    assert "bool" in warnings[0]  # 含值类型（不回显值）
    assert literal_boost_unknown_key_warnings(
        {"enabled": True, "action": "demote"}
    ) == []
    assert literal_boost_unknown_key_warnings({}) == []
