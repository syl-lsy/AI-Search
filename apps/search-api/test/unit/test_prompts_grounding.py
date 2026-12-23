"""unit 层：fast.synthesis grounding 约束段（忠实度提分批 PE-1——plan §3/§6 G2/G4）。

钉住的语义（nacos-config.md §1 fast.synthesis grounding 段 + §3 锚点校验的测试面）：
- 种子文本含「引用忠实」段锚点（defaults.py 与内置 .txt 双源断言；两源逐字节一致由
  test_prompts.py::test_defaults_prompts_match_builtin_files 既有锁兜底）；
- grounding 行不以「- 」开头、不落四变体行前缀——`_apply_answerable_variant` 行级
  过滤在 direct/verify/web/recall 全策略下保留（不被变体切分误删）；
- nacos_init.py 初值 ≡ defaults.py 种子（fast.synthesis 键级显式 parity——五 dataId
  整份 equality 已由 test_config_center.py::TestNacosInitScriptParity 兜底，此处键级
  断言给可读失败定位）；
- OQ-07（用户交 prompt-engineer 判定，判定理由见交付说明）：「最小检索路径」行改写
  ——无条件零引用禁令移除、引用义务条件化、源外出口指回「引用忠实」段。
"""

from app.agent.nodes.synthesis import _apply_answerable_variant
from app.agent.prompts import load_builtin_prompt
from app.config_center.defaults import PROMPTS_CONFIG
from app.config_center.validator import SYNTHESIS_GROUNDING_LINE_PREFIX

_SEED_SOURCES = (
    ("defaults.py", PROMPTS_CONFIG["prompts"]["fast.synthesis"]),
    ("内置 .txt", load_builtin_prompt("fast.synthesis")),
)

#: grounding 段行锚点（直接 import validator 常量——校验面与测试面同一事实源，
#: 杜绝两处字面量漂移）
_GROUNDING_LINE_PREFIX = SYNTHESIS_GROUNDING_LINE_PREFIX

#: grounding 段语义锚点（措辞契约冻结——双向句式 + 两个合法出口 + 免责纪律）
_GROUNDING_ANCHORS = (
    "引用忠实（",
    "[n] 只能挂在真实支撑该句内容的来源上",
    "有来源支撑的事实句必须逐句带 [n]",  # 正向义务（防过度抑制——只写禁止会跌 completeness）
    "不得借用任何来源编号为其背书",  # 源外内容禁止挂 [n]
    "明示语态",  # 出口①
    "「基于通用工程经验」",  # 出口①示例（诊断实例同款语态）
    "无引用陈述",  # 出口②
    "不必因此删减内容",  # 防 completeness 跌（不许「不写」）
    "「现有来源未覆盖」类空转句",  # 禁止空转句凑合规
    "就地注明，不单开免责段落",  # 沿 deep.report_writer 免责校准先例
)

# ==== grounding 段在场与位置（先红后绿主断言）====


def test_seed_carries_grounding_section() -> None:
    """种子含「引用忠实」段（defaults + 内置 .txt 双源）：语义锚点齐备；插入位置 =
    「三、引用」段内 {{cite_rules}} 之后、「组织方式」四变体行之前；行不以「- 」
    开头（变体行级过滤不触及）；行内零占位符（占位符集零变更）。"""
    for source_name, text in _SEED_SOURCES:
        for anchor in _GROUNDING_ANCHORS:
            assert anchor in text, f"[{source_name}] 缺 grounding 锚点：{anchor}"
        cite_idx = text.index("{{cite_rules}}")
        grounding_idx = text.index(_GROUNDING_LINE_PREFIX)
        paths_idx = text.index("组织方式（按问题性质选择其一）")
        assert cite_idx < grounding_idx < paths_idx, (
            f"[{source_name}] grounding 段须落在 {{cite_rules}} 之后、四变体行之前"
        )
        grounding_line = next(
            line
            for line in text.splitlines()
            if line.startswith(_GROUNDING_LINE_PREFIX)
        )
        assert not grounding_line.startswith("- "), "grounding 行不得落变体行级过滤面"
        assert "{{" not in grounding_line, "grounding 行不得引入新占位符"


# ==== 四变体切分保留（不被行级过滤误删）====


def test_grounding_line_survives_all_variant_splits() -> None:
    """`_apply_answerable_variant` 行级切分后 grounding 行在五种策略组合下全保留
    （direct/recall 零来源轮 grounding 的正向义务为条件式「有来源支撑的」不触发、
    禁止式句反而强化「不得编造 [n]」——保留无害）；各组合的正确变体行同步在场
    （sanity：切分本身未被破坏）。"""
    seed = PROMPTS_CONFIG["prompts"]["fast.synthesis"]
    combos = (
        ("direct", False, "- 免检索直答路径"),
        ("recall", False, "- 回顾整理路径"),
        ("verify", True, "- 最小检索路径"),
        ("web", True, "- 最小检索路径"),
        ("web", False, "- 常规路径"),
    )
    grounding_line = next(
        line for line in seed.splitlines() if line.startswith(_GROUNDING_LINE_PREFIX)
    )
    for strategy, answerable, expected_variant_prefix in combos:
        out = _apply_answerable_variant(seed, answerable=answerable, strategy=strategy)
        out_lines = out.splitlines()
        assert grounding_line in out_lines, (
            f"strategy={strategy} answerable={answerable}：grounding 行被变体切分误删"
        )
        assert any(
            line.startswith(expected_variant_prefix) for line in out_lines
        ), f"strategy={strategy}：预期变体行缺失（切分 sanity）"
        kept_variants = [
            line
            for line in out_lines
            if line.startswith(
                ("- 常规路径", "- 最小检索路径", "- 免检索直答路径", "- 回顾整理路径")
            )
        ]
        assert len(kept_variants) == 1, (
            f"strategy={strategy}：变体行应恰好保留一条，实际 {len(kept_variants)} 条"
        )


# ==== OQ-07：「最小检索路径」行改写（判定=加限定句，义务条件化 + 出口指回）====


def test_oq07_knowledge_first_line_rewrite() -> None:
    """「最小检索路径」行改写锚点（OQ-07）：
    - 前缀与「先知识后取证」组织句保留（行级切分锚点 + test_synthesis.py 既有锁）；
    - 无条件零引用禁令（「全部事实句仍须逐句带 [n]」「不得出现零引用事实句」）移除
      ——它是 verify 轮源外内容过度归因的直接压力源（诊断实证）；
    - 义务条件化（「有来源佐证的事实句仍须逐句带 [n]」）+ 源外出口指回 grounding 段
      （「按上方『引用忠实』段处理」——两个合法出口单一事实源，不重复表述防漂移）。"""
    for source_name, text in _SEED_SOURCES:
        lines = [line for line in text.splitlines() if line.startswith("- 最小检索路径")]
        assert len(lines) == 1, f"[{source_name}] 变体行应恰有一条"
        line = lines[0]
        assert line.startswith("- 最小检索路径（参数可答题"), "行前缀锚点不得变更"
        assert "「先知识后取证」组织" in line, "先知识后取证组织句保留"
        assert "全部事实句仍须逐句带 [n]" not in line, "无条件零引用义务句移除"
        assert "不得出现零引用事实句" not in line, "零引用禁令移除（过度归因压力源）"
        assert "有来源佐证的事实句仍须逐句带 [n]" in line, "引用义务条件化"
        assert "按上方「引用忠实」段处理" in line, "源外出口指回 grounding 段"
        assert "不挂取证来源的编号" in line, "禁止借取证源编号背书（显式）"


# ==== parity 锁（nacos_init 初值 ≡ defaults 种子，键级显式断言）====


def test_nacos_init_parity_fast_synthesis() -> None:
    """scripts/nacos_init.py prompts 初值的 fast.synthesis ≡ defaults.py 种子
    （逐字投影；整份五 dataId equality 由 TestNacosInitScriptParity 兜底，
    此处键级断言供单键漂移时可读失败定位）。"""
    import importlib.util
    from pathlib import Path

    script_path = (
        Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
    )
    spec = importlib.util.spec_from_file_location("nacos_init_grounding", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
    script_payload = dict(module.DATA_IDS)["ai_search.agent.prompts.json"]
    assert (
        script_payload["prompts"]["fast.synthesis"]
        == PROMPTS_CONFIG["prompts"]["fast.synthesis"]
    ), "fast.synthesis：nacos_init.py 初值与 defaults.py 种子漂移（逐字投影纪律）"
    # grounding 段锚点在初值侧同样在场（防止 parity 锁被「两侧同步删段」绕过）
    assert _GROUNDING_LINE_PREFIX in script_payload["prompts"]["fast.synthesis"]
