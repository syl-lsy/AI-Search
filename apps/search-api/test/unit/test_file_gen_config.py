"""unit：file_gen 配置三源+校验域（M7 批次 2 单元⑦——REQ-075；nacos-config.md v1.73
file_gen 节 JSON 块逐键 + §3 校验规则条款 + §1 四提示词键）。

钉住的语义：
- SPEC_CONFIG file_gen 节种子逐键=契约 JSON 块（fast_enabled=false/deep_enabled=
  false/shadow=true/allowed_types=[pdf,docx,xlsx]/max_files=3/max_file_mb=8/
  sandbox_timeout_s=60/script_llm_timeout_s=90/auto_retry=1/turn_extra_timeout_s=90）
  ——defaults.py ≡ scripts/nacos_init.py 双投影（TestNacosInitScriptParity 整份
  equality 另锁，本文件按节显式断言定位）；
- FileGenSpec 校验域（§3 v1.72 软校验条款）：布尔键严格布尔（strict raise——
  vision.enabled 先例）；allowed_types 元素小写归一/正则 [a-z0-9]{1,16} 非法剔除
  告警/去重/全非法回落 seed/未知类型（不在 FILE_GEN_TYPE_REGISTRY）保留并软告警
  （三源相交运行时收口，校验层不剔除）；max_file_mb 超上限回落 8 并告警（契约
  钉字——抬硬顶须改代码常量）、下越界回落 1、非法回落缺省；max_files 域 1~3
  〔终审 #5 后端半：PRD OQ-56 用户裁决「每轮 ≤3」——4~5 出域回落 3 并告警；
  nacos-config.md §3 file_gen 软校验行「整数 1~5」钉字待契约批钉正——实现先
  行，契约语义不改〕
  出域回落缺省 3 并告警；sandbox_timeout_s 域 10~300、script_llm_timeout_s 域
  5~120、auto_retry ∈ {0,1}、turn_extra_timeout_s 域 0~300（**0 合法**=不延长）
  ——出域/非法一律回落内置缺省并告警（§3 既有软校验惯例）；
- SpecPayload.file_gen 节缺失=合法回落 None（功能关闭，沿 vision/hitl 节注先例）；
- 四提示词键注册 BUILTIN_PROMPT_FILES 且三源逐字节一致（test_prompts.py:74
  parity 自动覆盖新键——本文件补注册面与占位符集显式断言）。
"""

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.prompts import builtin_prompt_files, load_builtin_prompt
from app.agent.tools.file_gen_collect import FILE_GEN_TYPE_REGISTRY
from app.config_center.defaults import PROMPTS_CONFIG, SPEC_CONFIG
from app.config_center.validator import FileGenSpec, SpecPayload

_REPO_ROOT = Path(__file__).resolve().parents[4]


# ---- SPEC_CONFIG 种子逐键（契约 JSON 块）----


def test_spec_config_file_gen_seed_matches_contract() -> None:
    section = SPEC_CONFIG["file_gen"]
    assert section == {
        "fast_enabled": False,
        "deep_enabled": False,
        "shadow": True,
        "allowed_types": ["pdf", "docx", "xlsx"],
        "max_files": 3,
        "max_file_mb": 8,
        "sandbox_timeout_s": 60,
        "script_llm_timeout_s": 90,
        "auto_retry": 1,
        "turn_extra_timeout_s": 90,
    }


def test_nacos_init_spec_seed_matches_defaults() -> None:
    """nacos_init.py SPEC_CONFIG file_gen 节 ≡ defaults.py（TestNacosInitScriptParity
    整份 equality 之外的按节定位断言）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec = importlib.util.spec_from_file_location("nacos_init_fg", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # __main__ 守卫，导入不触发发布
    script_spec = dict(module.DATA_IDS)["ai_search.agent.spec.json"]
    assert script_spec["file_gen"] == SPEC_CONFIG["file_gen"]


def test_seed_section_passes_validation_with_defaults() -> None:
    """种子节过 FileGenSpec 校验 → 全默认值（缺省=validator 全默认过校验）。"""
    parsed = FileGenSpec.model_validate(SPEC_CONFIG["file_gen"])
    assert parsed.fast_enabled is False
    assert parsed.deep_enabled is False
    assert parsed.shadow is True
    assert parsed.allowed_types == ["pdf", "docx", "xlsx"]
    assert parsed.max_files == 3
    assert parsed.max_file_mb == 8
    assert parsed.sandbox_timeout_s == 60
    assert parsed.script_llm_timeout_s == 90
    assert parsed.auto_retry == 1
    assert parsed.turn_extra_timeout_s == 90


# ---- FileGenSpec 校验域（软校验回落+告警）----


def test_max_file_mb_over_limit_falls_back_to_8_with_warning(
    log_records: list[dict],
) -> None:
    parsed = FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], "max_file_mb": 16})
    assert parsed.max_file_mb == 8  # 超上限回落 8（契约钉字——非热更面）
    warnings = [r for r in log_records if r["level"].name == "WARNING" and "max_file_mb" in r["message"]]
    assert warnings, "超上限回落必须落告警"


def test_max_file_mb_below_floor_falls_back_to_1_with_warning(
    log_records: list[dict],
) -> None:
    parsed = FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], "max_file_mb": 0.5})
    assert parsed.max_file_mb == 1
    assert [r for r in log_records if r["level"].name == "WARNING" and "max_file_mb" in r["message"]]


def test_max_file_mb_illegal_falls_back_to_default(log_records: list[dict]) -> None:
    parsed = FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], "max_file_mb": "abc"})
    assert parsed.max_file_mb == 8
    assert [r for r in log_records if r["level"].name == "WARNING" and "max_file_mb" in r["message"]]


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("max_files", 9, 3),  # 域 1~3 出域回落缺省
        ("max_files", 4, 3),  # 终审 #5：PRD OQ-56「每轮 ≤3」——4 出域回落 3
        ("max_files", 5, 3),  # 终审 #5：5 出域回落 3（修前域 1~5 为合法值）
        ("max_files", 0, 3),
        ("max_files", "many", 3),
        ("sandbox_timeout_s", 5, 60),  # 域 10~300
        ("sandbox_timeout_s", 400, 60),
        ("script_llm_timeout_s", 3, 90),  # 域 5~120（v1.73 缺省 30→90）
        ("script_llm_timeout_s", 200, 90),
        ("auto_retry", 2, 1),  # {0,1}
        ("turn_extra_timeout_s", 400, 90),  # 域 0~300
    ],
)
def test_int_keys_out_of_domain_fall_back_with_warning(
    key: str, raw: Any, expected: int, log_records: list[dict]
) -> None:
    parsed = FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], key: raw})
    assert getattr(parsed, key) == expected
    assert [r for r in log_records if r["level"].name == "WARNING" and key in r["message"]], (
        f"{key} 出域回落必须落告警"
    )


@pytest.mark.parametrize(
    ("key", "raw"),
    [("auto_retry", 0), ("turn_extra_timeout_s", 0)],
)
def test_legal_boundary_values_pass_without_warning(
    key: str, raw: int, log_records: list[dict]
) -> None:
    """合法边界（auto_retry=0；turn_extra=0=不延长）零回落零告警。"""
    parsed = FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], key: raw})
    assert getattr(parsed, key) == raw
    assert not [
        r for r in log_records if r["level"].name == "WARNING" and key in r["message"]
    ]


def test_bool_keys_strict_bool_reject() -> None:
    """布尔键严格布尔（vision.enabled 先例 _strict_bool_or_raise——非布尔拒收）。"""
    for key in ("fast_enabled", "deep_enabled", "shadow"):
        with pytest.raises(ValidationError):
            FileGenSpec.model_validate({**SPEC_CONFIG["file_gen"], key: "yes"})


def test_allowed_types_normalizes_dedupes_and_drops_illegal(
    log_records: list[dict],
) -> None:
    parsed = FileGenSpec.model_validate(
        {
            **SPEC_CONFIG["file_gen"],
            "allowed_types": ["PDF", "pdf", "doc x", "xlsx", ""],
        }
    )
    assert parsed.allowed_types == ["pdf", "xlsx"]  # 小写归一+去重+非法剔除
    assert [r for r in log_records if r["level"].name == "WARNING" and "allowed_types" in r["message"]]


def test_allowed_types_unknown_kind_kept_with_soft_warning(
    log_records: list[dict],
) -> None:
    """注册表未知类型（如 md）：保留+软告警（三源相交运行时收口，校验层不剔除）。"""
    parsed = FileGenSpec.model_validate(
        {**SPEC_CONFIG["file_gen"], "allowed_types": ["pdf", "md"]}
    )
    assert parsed.allowed_types == ["pdf", "md"]  # 保留（软告警不剔除）
    unknown_warnings = [
        r
        for r in log_records
        if r["level"].name == "WARNING" and "md" in r["message"] and "allowed_types" in r["message"]
    ]
    assert unknown_warnings


def test_allowed_types_all_illegal_falls_back_to_seed(
    log_records: list[dict],
) -> None:
    parsed = FileGenSpec.model_validate(
        {**SPEC_CONFIG["file_gen"], "allowed_types": ["A B", "!!"]}
    )
    assert parsed.allowed_types == ["pdf", "docx", "xlsx"]  # 全非法回落 seed
    assert [r for r in log_records if r["level"].name == "WARNING" and "allowed_types" in r["message"]]


def test_allowed_types_unknown_against_registry_consistent() -> None:
    """registry-unknown 判定的对照面：seed 三类型全部在 FILE_GEN_TYPE_REGISTRY。"""
    assert set(SPEC_CONFIG["file_gen"]["allowed_types"]) <= set(FILE_GEN_TYPE_REGISTRY)


# ---- SpecPayload.file_gen 节缺失=合法 ----


def test_spec_payload_file_gen_field_defaults_none() -> None:
    """节缺失=合法回落 None（功能关闭合法回落——沿 vision/hitl 节注先例）。"""
    field = SpecPayload.model_fields["file_gen"]
    assert field.default is None


# ---- 四提示词键接线（注册面+占位符集）----


def test_four_prompt_keys_registered() -> None:
    files = builtin_prompt_files()
    assert files["file_gen.script_writer"] == "file_gen/script_writer.txt"
    assert files["file_gen.guide_pdf"] == "file_gen/guide_pdf.txt"
    assert files["file_gen.guide_docx"] == "file_gen/guide_docx.txt"
    assert files["file_gen.guide_xlsx"] == "file_gen/guide_xlsx.txt"


def test_script_writer_placeholder_union_locked() -> None:
    """script_writer 占位符并集恰为四变量（answer_md/file_kind/guide_block/out_dir
    恒传——单元④节点渲染面变量集逐字）。"""
    import re

    placeholder_re = re.compile(r"\{\{\s*(\w+)\s*\}\}")
    expected = {"answer_md", "file_kind", "guide_block", "out_dir"}
    text = load_builtin_prompt("file_gen.script_writer")
    assert set(placeholder_re.findall(text)) == expected
    assert set(placeholder_re.findall(PROMPTS_CONFIG["prompts"]["file_gen.script_writer"])) == expected


@pytest.mark.parametrize("key", ["file_gen.guide_pdf", "file_gen.guide_docx", "file_gen.guide_xlsx"])
def test_guide_keys_zero_placeholders(key: str) -> None:
    """guide_{kind} 纯指引文本零占位符（节点原样注入 {{guide_block}}）。"""
    import re

    placeholder_re = re.compile(r"\{\{\s*(\w+)\s*\}\}")
    assert placeholder_re.search(load_builtin_prompt(key)) is None
    assert placeholder_re.search(PROMPTS_CONFIG["prompts"][key]) is None


def test_nacos_init_prompts_seed_has_four_keys() -> None:
    """nacos_init.py PROMPTS 种子含四键且逐字节等于内置文件（TestNacosInitScriptParity
    整份 equality 之外的键面显式断言）。"""
    script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
    spec = importlib.util.spec_from_file_location("nacos_init_fg_prompts", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    script_prompts = dict(module.DATA_IDS)["ai_search.agent.prompts.json"]["prompts"]
    for key, relative in (
        ("file_gen.script_writer", "file_gen/script_writer.txt"),
        ("file_gen.guide_pdf", "file_gen/guide_pdf.txt"),
        ("file_gen.guide_docx", "file_gen/guide_docx.txt"),
        ("file_gen.guide_xlsx", "file_gen/guide_xlsx.txt"),
    ):
        assert script_prompts[key] == (Path(_REPO_ROOT) / "apps/search-api/app/agent/prompts" / relative).read_text(encoding="utf-8")
