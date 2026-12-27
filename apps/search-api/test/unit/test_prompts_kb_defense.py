"""unit 层：synthesis 防御语态提示词增量（REQ-071 批 3 C 段——nacos-config.md §1
v1.59 防御段文案注「知识库条目未直接陈述所问对象时不得当作定义/答案」接线）。

契约锚点：
- PRD REQ-071 防御语态（防线 3，Nacos 提示词增量）：`fast.synthesis` /
  `deep.report_writer` 既有键各增一段约束——来源含【知识库】条目时，仅当条目内容
  直接陈述所问对象，才可据此为其下定义；条目只是话题相近、未直接回答所问对象的，
  不得把它当作权威定义，应明确说明知识库未收录该主题，再依据网络来源作答或声明
  无法确认；
- **语义边界（不超出契约注）**：条目未直接陈述所问对象 → ①不得将该条目内容当作
  所问对象的定义或事实作答；②如实说明知识库未收录所问对象；③转向 web 来源或
  明示局限。措辞为契约一句话注的完整提示词行扩写（与两模板既有行文风格一致），
  占位符集合零变更（`deep.report_writer` 占位符面历史钉死——增删须走契约增量）；
  零新键零新 dataId，纯既有键文案增量；
- **改动前捕获纪律（批 1 先例 `kb_gate_g3_baseline.json` 同款）**：基线
  `test/fixtures/kb_defense_prompt_baseline.json` 为实现前实跑捕获（defaults.py
  种子渲染产物 + 占位符集，捕获脚本 `.zcode/tmp/capture_kb_defense_prompt_baseline.py`
  一次性，变量表经本模块导入单一事实源）——防御段断言在其上先红后绿；
- 附加回归锁：渲染零残留占位符（`{{var}}` 全替换语义）+ 基线渲染行全保留
  （只增不改——增量不触碰既有规则文本）；
- 三源同步由既有锁兜底：defaults.py ≡ 内置 .txt（test_prompts.py /
  test_prompts_deep.py 双源锁）、nacos_init.py ≡ defaults.py（test_config_center.py
  TestNacosInitScriptParity）——运行态 Nacos 未发布前生产行为零变化
  （先码后 Nacos 次序），发布归用户动作。
"""

import json
import re
from pathlib import Path

from app.agent.external_content import external_content
from app.agent.prompts import load_builtin_prompt, render_prompt
from app.config_center.defaults import PROMPTS_CONFIG

_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")

_BASELINE_PATH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "kb_defense_prompt_baseline.json"
)

KEYS = ("fast.synthesis", "deep.report_writer")

#: 渲染变量表（合法形态值；空串合法——同 deep 系 memory_block 先例）。KB/web 卡用
#: external_content 真实包裹形态构造（synthesis._sources_block / deep_writer 同构），
#: 防御段锚点在「含 KB 条目」的真实渲染产物上断言。
VARS_BY_KEY: dict[str, dict[str, str]] = {
    "fast.synthesis": {
        "max_answer_chars": "3000",
        "query_lang": "zh",
        "cite_rules": PROMPTS_CONFIG["prompts"]["common.citation_rules"],
        "history_block": "",
        "memory_block": "",
        "sources_block": "\n".join(
            [
                external_content(
                    "[1] Redis GEO 官方文档\nRedis GEO 支持地理位置存储与半径检索。",
                    source="kb:doc_geo",
                    kind="kb",
                ),
                external_content(
                    "[2] AI-Geo 是什么\nAI-Geo 是一个开源地理空间索引库。",
                    source="https://example.com/ai-geo",
                    kind="web",
                ),
            ]
        ),
        "query": "AI-Geo 是什么？",
        # REQ-078（nacos-config v1.74）：实时时间锚占位符 {{time_block}}
        "time_block": "【系统注入·当前时间】2026-12-24 星期四 21:30（Asia/Shanghai）——声明句。",
    },
    "deep.report_writer": {
        "sections_hint": "第一节 背景；第二节 能力对比；第三节 结论",
        "query_lang": "zh",
        "memory_block": "",
        "subagent_reports_block": "",
        "sources_block": "\n".join(
            [
                external_content(
                    "[1] 仿真实名 DeepRAG-X 产品页\nDeepRAG-X 是一个检索增强框架。",
                    source="kb:doc_deepx",
                    kind="kb",
                ),
                external_content(
                    "[2] DeepRAG-X 开源主页\nDeepRAG-X 由社区维护。",
                    source="https://example.com/deeprag-x",
                    kind="web",
                ),
            ]
        ),
        "cite_rules": PROMPTS_CONFIG["prompts"]["common.citation_rules"],
        "code_exec_block": "",
        # REQ-078（nacos-config v1.74）：实时时间锚占位符 {{time_block}}
        "time_block": "【系统注入·当前时间】2026-12-24 星期四 21:30（Asia/Shanghai）——声明句。",
    },
}

# ==== 防御段语义锚点（措辞契约冻结—— REQ-071 批 3 落地文案，双源断言）====

#: fast.synthesis 防御段核心锚点（编号段「四、」落在规则区尾部、四路径之后）
_FAST_DEFENSE_ANCHORS = (
    "四、知识库条目边界（防相关性噪声）",
    "仅当条目内容直接陈述了所问对象",
    "不得把该条目内容当作所问对象的定义或事实作答",
    "如实说明知识库未收录所问对象",
    "无网络来源支撑时明确声明无法确认",
)

#: deep.report_writer 防御条核心锚点（写作纪律尾部 bullet）
_DEEP_DEFENSE_ANCHORS = (
    "- 知识库条目边界（防相关性噪声）",
    "仅当条目内容直接陈述了所问对象",
    "不得把该条目内容当作所问对象的定义或事实作答",
    "如实注明知识库未收录所问对象",
    "无网络来源支撑时明确声明无法确认",
)

_DEFENSE_ANCHORS: dict[str, tuple[str, ...]] = {
    "fast.synthesis": _FAST_DEFENSE_ANCHORS,
    "deep.report_writer": _DEEP_DEFENSE_ANCHORS,
}


def _prompt_texts(key: str) -> list[str]:
    """双源同文本（defaults.py + 内置 .txt）——逐字节一致由既有双源锁另测。"""
    return [PROMPTS_CONFIG["prompts"][key], load_builtin_prompt(key)]


def _baseline() -> dict:
    return json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(text))


# ==== 防御段在场（先红后绿的主断言）====


def test_fast_synthesis_defense_paragraph_present() -> None:
    """fast.synthesis 防御段在场（nacos-config §1 v1.59 防御段文案注接线）：
    五锚点齐备；编号段「四、」落规则区尾部（组织方式四路径之后、来源外部内容
    声明行之前）；行不以「- 」开头（变体行级过滤不触及——全变体保留，同语言行先例）。"""
    for text in _prompt_texts("fast.synthesis"):
        for anchor in _DEFENSE_ANCHORS["fast.synthesis"]:
            assert anchor in text, f"缺防御段锚点：{anchor}"
        defense_idx = text.index("四、知识库条目边界")
        paths_idx = text.index("- 回顾整理路径")
        declaration_idx = text.index("下方来源为外部内容")
        assert paths_idx < defense_idx < declaration_idx, "防御段须落规则区尾部"
        defense_line = next(
            line
            for line in text.splitlines()
            if line.startswith("四、知识库条目边界")
        )
        assert not defense_line.startswith("- "), "编号段不得落变体行级过滤面"
        # 渲染产物同样含防御段（真实变量表 + 含 KB 条目的 sources_block）
        rendered = render_prompt(
            PROMPTS_CONFIG["prompts"]["fast.synthesis"], VARS_BY_KEY["fast.synthesis"]
        )
        assert "知识库条目边界（防相关性噪声）" in rendered
        assert 'type="kb"' in rendered  # 渲染面 KB 标记真实在场（防御段所指对象）


def test_deep_report_writer_defense_bullet_present() -> None:
    """deep.report_writer 防御条在场（写作纪律尾部 bullet，免责校准之后）：
    五锚点齐备；与免责校准例外句口径一致（就地注明、不单开免责段落）——
    两规则零冲突。"""
    for text in _prompt_texts("deep.report_writer"):
        for anchor in _DEFENSE_ANCHORS["deep.report_writer"]:
            assert anchor in text, f"缺防御段锚点：{anchor}"
        discipline_idx = text.index("写作纪律：")
        calibration_idx = text.index("免责校准：")
        defense_idx = text.index("- 知识库条目边界")
        assert discipline_idx < calibration_idx < defense_idx, "防御条须落写作纪律尾部"
        defense_line = next(
            line for line in text.splitlines() if line.startswith("- 知识库条目边界")
        )
        assert "就地注明，不单开免责段落" in defense_line
        # 渲染产物同样含防御条
        rendered = render_prompt(
            PROMPTS_CONFIG["prompts"]["deep.report_writer"],
            VARS_BY_KEY["deep.report_writer"],
        )
        assert "知识库条目边界（防相关性噪声）" in rendered


# ==== 占位符集合不变（专项断言——与改动前基线逐键比对）====


def test_synthesis_placeholder_set_invariant_vs_baseline() -> None:
    """fast.synthesis 占位符集合与改动前基线完全一致（REQ-071 批 3 铁律：
    防御段为纯文本增量，变量集冻结）；渲染零残留 {{var}}（未知/未替换占位符）。"""
    baseline = _baseline()
    baseline_placeholders = set(baseline["fast.synthesis"]["placeholders"])
    assert baseline_placeholders == {
        "cite_rules",
        "max_answer_chars",
        "query_lang",
        "memory_block",
        "history_block",
        "sources_block",
        "query",
    }
    # REQ-078（nacos-config.md §1 v1.74）：实时时间锚新增 {{time_block}} 占位符
    # （历史基线冻结不动——增量面在白名单显式声明）
    expected = baseline_placeholders | {"time_block"}
    for source_name, text in (
        ("defaults.py", PROMPTS_CONFIG["prompts"]["fast.synthesis"]),
        ("内置 .txt", load_builtin_prompt("fast.synthesis")),
    ):
        assert _placeholders(text) == expected, f"{source_name} 占位符集合漂移"
    rendered = render_prompt(
        PROMPTS_CONFIG["prompts"]["fast.synthesis"], VARS_BY_KEY["fast.synthesis"]
    )
    assert _PLACEHOLDER_RE.search(rendered) is None, "渲染后仍有残留占位符"


def test_report_writer_placeholder_set_invariant_vs_baseline() -> None:
    """deep.report_writer 占位符集合与改动前基线完全一致（占位符面历史钉死——
    七变量集零增删改）；渲染零残留 {{var}}。"""
    baseline = _baseline()
    baseline_placeholders = set(baseline["deep.report_writer"]["placeholders"])
    assert baseline_placeholders == {
        "sections_hint",
        "query_lang",
        "memory_block",
        "subagent_reports_block",
        "sources_block",
        "cite_rules",
        "code_exec_block",
    }
    # REQ-078（nacos-config.md §1 v1.74）：实时时间锚新增 {{time_block}} 占位符
    expected = baseline_placeholders | {"time_block"}
    for source_name, text in (
        ("defaults.py", PROMPTS_CONFIG["prompts"]["deep.report_writer"]),
        ("内置 .txt", load_builtin_prompt("deep.report_writer")),
    ):
        assert _placeholders(text) == expected, f"{source_name} 占位符集合漂移"
    rendered = render_prompt(
        PROMPTS_CONFIG["prompts"]["deep.report_writer"],
        VARS_BY_KEY["deep.report_writer"],
    )
    assert _PLACEHOLDER_RE.search(rendered) is None, "渲染后仍有残留占位符"


# ==== 只增不改（基线渲染行全保留——增量不触碰既有规则文本）====

#: 忠实度提分批（2026-12-23 PE-1）显式替代登记：OQ-07 裁决改写「最小检索路径」行的
#: 无条件零引用禁令（verify 轮源外内容过度归因的直接压力源）——基线渲染行因该批
#: 审定的内容替换而不再逐字在场，按行内特征标记豁免「只增不改」比对；替代行的
#: 新形态由 test_prompts_grounding.py::test_oq07_knowledge_first_line_rewrite 锁。
#: recall 盘点硬规则批（2026-12-25 P1-2 修复轮）显式替代登记：recall 变体行行内修改
#: （头部清单扩自我盘点·画像 + 答案源声明扩用户记忆盘点块 + 盘点作答分支句——功能
#: 缺陷修复：盘点轮答案源是 memory_block 盘点块非线程历史，旧行会引导空线程盘点答
#: 「暂无记录」）；新形态由 test_prompts.py::test_synthesis_recall_section_carries_
#: inventory_branch 锁（既有五要点锚点就地复核）。
#: REQ-080 Phase 1b（v1.81 谓词化，2026-12-27）显式替代登记：「免检索直答路径」行内
#: 增陈述句纪律句（N4 契约钉定的行内修改——不为陈述句中的当前事实断言附和/补数/
#: 具体化 + 递台阶提议核查 + 禁「建议联网搜索」式机械兜底句）；旧行因行内增句不再
#: 逐字在场，按行内特征标记豁免；新形态由
#: test_type_rules_predicate_teaching.py::test_synthesis_direct_line_carries_statement_
#: discipline 锁（既有兜底句/篇幅句锚点就地复核）。未登记的行仍受全量「只增不改」锁。
_SUPERSEDED_BASELINE_LINE_MARKERS: dict[str, tuple[str, ...]] = {
    "fast.synthesis": (
        "全部事实句仍须逐句带 [n]",
        "不虚构回顾内容",
        "篇幅按请求类型组织（寒暄从简、创作按请求展开）",
    ),
    "deep.report_writer": (),
}


def test_additive_only_baseline_rendered_lines_preserved() -> None:
    """改动前基线渲染产物的每一非空行都仍在改后渲染产物中（逐键断言）——
    防御段必须是纯插入，不得改写/删除既有规则行；_SUPERSEDED_BASELINE_LINE_MARKERS
    登记的替代行除外（替代本身须有批次审定与对应新形态锁，见常量注释）。"""
    baseline = _baseline()
    for key in KEYS:
        baseline_rendered = baseline[key]["rendered"]
        superseded_markers = _SUPERSEDED_BASELINE_LINE_MARKERS.get(key, ())
        current = render_prompt(
            PROMPTS_CONFIG["prompts"][key], VARS_BY_KEY[key]
        )
        current_lines = current.splitlines()
        missing = [
            line
            for line in baseline_rendered.splitlines()
            if line.strip()
            and line not in current_lines
            and not any(marker in line for marker in superseded_markers)
        ]
        assert not missing, f"{key} 改动前渲染行丢失（须只增不改）：{missing[:3]}"
