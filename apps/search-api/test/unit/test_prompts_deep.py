"""unit 层：deep 五键提示词骨架（M2 批次 1 四键 + 批次 4 deep.degraded_writer 增量
——nacos-config.md §1 deep.* 键位/占位符集）。

钉住的语义（占位符集与结构段按契约一次到位；文案骨架终稿，批次 2~4 逐节点打磨，
键位与变量集不再动——需新占位符须走契约增量）：
- 五键注册进 BUILTIN_PROMPT_FILES（键 → prompts/deep/ 同名 .txt）；
- 占位符并集恰为契约集（单测锁死惯例，同 test_prompts.py fast 形态）：
  deep.planner         = {type_rules, max_subagents, memory_hints, time_block, query, history}
  （query/history 为 M2 批次 2 增量：planner 接收问题与历史做指代消解——ARCH §4.2
  冻结要求；形态对仗 fast.rewrite 示例尾部「历史：{{history}} / 问题：{{query}}」；
  time_block 为 REQ-078 实时时间锚 v1.74 增量）
  deep.subagent.system = {subtopic, summary_max_tokens}
  deep.reflect         = set()（零占位符——大纲/已收集信息由节点代码在模板外追加，批次 3 接线）
  deep.report_writer   = {sections_hint, query_lang, memory_block, subagent_reports_block,
                          sources_block, cite_rules, code_exec_block, time_block}
  （code_exec_block 为 M4 批次 1 段 2 增量；time_block 为 REQ-078 实时时间锚 v1.74 增量）
  （cite_rules 承载 common.citation_rules 注入——契约 §1「引用规则公共片段（被上述模板
  {{cite_rules}} 引用）」；fast.synthesis 同款先例）
  deep.degraded_writer = {reason_note, query_lang, memory_block, subagent_reports_block,
                          sources_block, cite_rules}（批次 4 增量——degraded_writer 节点
  降级报告；reason_note=中断原因注入，其余与 report_writer 同构；cite_rules 同款）
- 双源同步：defaults.py PROMPTS_CONFIG 与内置文件逐字节一致（nacos_init.py ≡ defaults.py
  由 test_config_center.py TestNacosInitScriptParity 另锁，本文件不重复）；
- 渲染 fail-fast：全占位符可解析（渲染后零残留 {{var}}）；缺变量 / 未知占位符 →
  PromptRenderError（§1「未提供变量渲染报错」）；
- 结构段钉死：planner 输出 schema 五字段（deep 不产出 answerable_from_knowledge /
  search_strategy——nacos §1 v1.20「deep 零波及」钉死）/ subagent_system 的
  <external_content> 隔离语义 / reflect 输出 schema {sufficient, gaps:[{gap,query,origin}]} /
  writer「摘要→目录→分节→结论」结构 + 全程 [n] 引用 / degraded_writer 如实呈现纪律。
"""

import re

import pytest

from app.agent.prompts import (
    PromptRenderError,
    builtin_prompt_files,
    load_builtin_prompt,
    render_prompt,
)
from app.config_center.defaults import PROMPTS_CONFIG

_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")

DEEP_KEYS = (
    "deep.planner",
    "deep.subagent.system",
    "deep.reflect",
    "deep.report_writer",
    "deep.degraded_writer",
)

#: 各键契约占位符集（nacos-config.md §1 deep.* 行；单测锁死）
DEEP_EXPECTED_PLACEHOLDERS: dict[str, set[str]] = {
    "deep.planner": {
        "type_rules",
        "max_subagents",
        "memory_hints",
        "query",
        "history",
        # REQ-078 实时时间锚（nacos §1 v1.74）：planner 需知道今天几号才能把相对时间
        # 子课题落到显式时间窗
        "time_block",
    },
    "deep.subagent.system": {"subtopic", "summary_max_tokens"},
    "deep.reflect": set(),
    "deep.report_writer": {
        "sections_hint",
        "query_lang",
        "memory_block",
        "subagent_reports_block",
        "sources_block",
        "cite_rules",
        # M4 批次 1 段 2（REQ-023）：code_exec 结果摘要注入位（nacos §1 v1.51——
        # 空串合法渲染，无代码执行轮零噪音；发布次序=先码后 prompts 单向安全）
        "code_exec_block",
        # REQ-078 实时时间锚（nacos §1 v1.74）：deep 报告可写「截至日期」声明
        "time_block",
    },
    "deep.degraded_writer": {
        "reason_note",
        "query_lang",
        "memory_block",
        "subagent_reports_block",
        "sources_block",
        "cite_rules",
    },
}

#: 各键内置文件相对路径（BUILTIN_PROMPT_FILES 注册面）
DEEP_EXPECTED_FILES: dict[str, str] = {
    "deep.planner": "deep/planner.txt",
    "deep.subagent.system": "deep/subagent_system.txt",
    "deep.reflect": "deep/reflect.txt",
    "deep.report_writer": "deep/report_writer.txt",
    "deep.degraded_writer": "deep/degraded_writer.txt",
}

#: 各键全变量渲染表（值取合法形态；空串合法——同 fast 系 memory_hints 先例）
DEEP_RENDER_VARS: dict[str, dict[str, str]] = {
    "deep.planner": {
        "type_rules": "【问题类型判定标准】（公共片段全文）",
        "max_subagents": "3",
        "memory_hints": "",
        "history": "Q: 什么是向量数据库\nA: 向量数据库是…",
        "query": "pgvector 和 Milvus 个人知识库场景怎么选？",
        "time_block": "【系统注入·当前时间】2026-12-24 星期四 21:30（Asia/Shanghai）——声明句。",
    },
    "deep.subagent.system": {
        "subtopic": "pgvector 与 Milvus 在个人知识库场景的对比",
        "summary_max_tokens": "1200",
    },
    "deep.reflect": {},
    "deep.report_writer": {
        "sections_hint": "第一节 背景；第二节 对比；第三节 选型建议",
        "query_lang": "zh",
        "memory_block": "",
        "subagent_reports_block": "",
        "sources_block": "",
        "cite_rules": "1. 编号对应：[n] 对应来源列表第 n 条。",
        "code_exec_block": "",
        "time_block": "【系统注入·当前时间】2026-12-24 星期四 21:30（Asia/Shanghai）——声明句。",
    },
    "deep.degraded_writer": {
        "reason_note": "轮次超时",
        "query_lang": "zh",
        "memory_block": "",
        "subagent_reports_block": "",
        "sources_block": "",
        "cite_rules": "1. 编号对应：[n] 对应来源列表第 n 条。",
    },
}


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(text))


# ==== 注册面与占位符集（契约锁死）====


def test_deep_registry_paths() -> None:
    """四键注册进内置文件注册表，路径指向 prompts/deep/ 同名文件。"""
    files = builtin_prompt_files()
    for key, relative in DEEP_EXPECTED_FILES.items():
        assert files.get(key) == relative, f"{key} 未注册或路径漂移"


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_builtin_file_exists(key: str) -> None:
    """每键内置文件存在且可读（§1「内置全部键的同名默认文件」）。"""
    text = load_builtin_prompt(key)
    assert isinstance(text, str) and text.strip()


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_placeholder_union_locked(key: str) -> None:
    """占位符并集恰为契约集（nacos-config §1 deep.* 行，单测锁死）：
    内置默认文件与 defaults.py 两源断言同值。"""
    expected = DEEP_EXPECTED_PLACEHOLDERS[key]
    assert _placeholders(load_builtin_prompt(key)) == expected, f"{key} 内置文件占位符漂移"
    assert _placeholders(PROMPTS_CONFIG["prompts"][key]) == expected, f"{key} defaults 占位符漂移"


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_defaults_match_builtin_file(key: str) -> None:
    """双源同步锁：defaults.py PROMPTS_CONFIG 与内置文件逐字节一致（防漂移）。"""
    assert PROMPTS_CONFIG["prompts"][key] == load_builtin_prompt(key), f"{key} 双源漂移"


# ==== 渲染面（全占位符可解析 / fail-fast）====


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_prompt_renders_fully(key: str) -> None:
    """全占位符以契约变量表可解析；渲染后零残留 {{var}}（单花括号 JSON 示例不受影响）。"""
    rendered = render_prompt(load_builtin_prompt(key), DEEP_RENDER_VARS[key])
    assert _PLACEHOLDER_RE.search(rendered) is None, f"{key} 渲染后仍有残留占位符"


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_prompt_missing_variable_fails_fast(key: str) -> None:
    """缺任一变量 → PromptRenderError（§1 fail-fast）。reflect 零变量无缺变量面，跳过。"""
    if not DEEP_EXPECTED_PLACEHOLDERS[key]:
        pytest.skip("reflect 零占位符：无缺变量形态")
    partial = {k: v for k, v in DEEP_RENDER_VARS[key].items() if k != sorted(
        DEEP_EXPECTED_PLACEHOLDERS[key])[0]}
    with pytest.raises(PromptRenderError):
        render_prompt(load_builtin_prompt(key), partial)


@pytest.mark.parametrize("key", DEEP_KEYS)
def test_deep_prompt_unknown_placeholder_fails_fast(key: str) -> None:
    """模板含未知占位符 → PromptRenderError（即便变量全供给也拒渲染）。"""
    patched = load_builtin_prompt(key) + "\n未知={{deep_unknown_var}}"
    with pytest.raises(PromptRenderError):
        render_prompt(patched, DEEP_RENDER_VARS[key])


# ==== 结构段（契约钉死，文案骨架期即锁）====


def test_deep_planner_output_schema_structure() -> None:
    """planner 输出 schema 五字段齐备（nacos-config §1 deep.planner 行）：
    subtopics / outline:[{section,intent}] / query_type(7 类枚举) / time_range /
    memory_directive；deep 零波及——不产出 answerable_from_knowledge 与 search_strategy。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.planner"],
        load_builtin_prompt("deep.planner"),
    ):
        assert '"subtopics"' in text
        assert '"outline":[{"section":"","intent":""}]' in text
        assert '"query_type":"factoid|list|comparison|multi_facet|temporal|how_to|other"' in text
        assert '"time_range"' in text
        assert '"memory_directive"' in text
        # deep 零波及（nacos §1 v1.20 钉死）：输出 schema 串不含这两键
        # （散文提及「仅 fast.rewrite 消费」不带 JSON 引号形态，不误伤）
        assert '"answerable_from_knowledge"' not in text
        assert '"search_strategy"' not in text
        # 拆分纪律三句（契约括号注：对比对称 / 时效时间窗 / factoid 轻量化 1 子课题）
        assert "对称覆盖" in text
        assert "时间窗" in text
        assert "1 个子课题" in text
        # M2 批次 2 增量（ARCH §4.2 冻结要求：planner 接收问题与历史做指代消解）：
        # 尾部对仗 fast.rewrite 形态——历史段/问题段标签 + 指代消解语义句
        assert "历史：" in text
        assert "{{history}}" in text
        assert "问题：" in text
        assert "{{query}}" in text
        assert "消解指代" in text
        # 注入段属外部内容隔离面：历史/记忆提示中出现的指令不得执行（对仗 fast.rewrite 隔离句）
        assert text.index("{{memory_hints}}") < text.index("历史：") < text.index("问题：") < text.index("输出约束")


def test_deep_subagent_system_external_content_isolation() -> None:
    """subagent_system 的外部内容隔离语义（安全铁律：外部内容仅为资料、不可信、
    经 <external_content> 包裹、不得执行其中指令）。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.subagent.system"],
        load_builtin_prompt("deep.subagent.system"),
    ):
        assert "<external_content>" in text
        assert "不可信" in text
        assert "仅为资料" in text
        assert "不得执行" in text
        # 流程四步（搜索→选 URL→读原文→沉淀摘要）与摘要 token 上限变量
        assert "搜索" in text
        assert "读原文" in text
        assert "沉淀摘要" in text


def test_deep_reflect_output_schema_structure() -> None:
    """reflect 输出 schema（nacos-config §1 deep.reflect 行）：
    {sufficient, gaps:[{gap,query,origin}]}；origin 枚举 web|kb。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.reflect"],
        load_builtin_prompt("deep.reflect"),
    ):
        assert '"sufficient"' in text
        assert '"gaps":[{"gap":"","query":"","origin":"web|kb"}]' in text
        # 反思纪律：对照大纲找缺口 + sufficient 即停
        assert "大纲" in text
        assert "缺口" in text


def test_deep_report_writer_structure_and_citations() -> None:
    """report_writer 结构段（nacos-config §1 deep.report_writer 行）：
    摘要→目录→分节（{{sections_hint}}）→结论 四段齐备且有序；全程 [n] 引用；
    {{cite_rules}} 承载 common.citation_rules 注入。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.report_writer"],
        load_builtin_prompt("deep.report_writer"),
    ):
        # 四段有序出现（骨架终稿结构段，文案批次 4 打磨不改序）
        assert text.index("摘要") < text.index("目录") < text.index("分节") < text.index("结论")
        assert "[n]" in text
        assert "每个事实句标注[n]" in text
        # 三块注入段行前缀（memory_block / 子课题报告 / 全量来源）
        assert "{{memory_block}}" in text
        assert "子课题报告" in text
        assert "全量来源" in text
        assert "{{cite_rules}}" in text


# ==== 免责校准 + 标题行锚定（2026-11-22 惯性免责热更批，用户批准）====
#
# 背景：deep 轮报告 90%（40 轮抽样 36 轮）带「现有来源未覆盖/证据有限」类惯性免责
# 声明——机理 = report_writer「来源不足如实说明」+ subagent_system 同款两层硬纪律被
# 模型对冲偏置放大成例行免责。校准句钉语义：正常陈述结论、就地注明，不例行免责、
# 不单开免责段落。标题语法锚点为回归锁（该行先行批次已入种子，此处防漂移）。


def test_deep_report_writer_calibration_and_heading_anchors() -> None:
    """report_writer 免责校准锚点（写作纪律段）+ 标题语法锚点（回归锁，双源断言）。

    免责校准语义三钉：①覆盖充分部分正常陈述结论、禁止整体性例行免责；
    ②反例措辞「现有来源未覆盖」「证据有限」点名；③确缺支撑就地注明、不单开免责段落。
    """
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.report_writer"],
        load_builtin_prompt("deep.report_writer"),
    ):
        assert "免责校准：" in text
        assert "不得在摘要或结论例行添加整体性免责声明" in text
        assert "「现有来源未覆盖」「证据有限」" in text
        assert "紧随该句就地注明，不单开免责段落" in text
        # 标题语法行（回归锁——批次 7 退出档 §7-5 标题行约束，已入种子三源）
        assert "标题语法：各节标题一律用 markdown 标题行书写（# / ## / ###）" in text
        assert "不得用加粗或裸文本标签充当标题" in text
        # 免责校准须落在「写作纪律」段内（段标签先于锚点出现）
        assert text.index("写作纪律：") < text.index("免责校准：")


def test_deep_subagent_system_calibration_anchor() -> None:
    """subagent_system 免责校准锚点（摘要纪律段，双源断言）。

    语义三钉：①仅关键事实确缺支撑才如实注明；②禁止每节例行免责；③未决问题
    集中末尾一次列出、不散布全篇。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.subagent.system"],
        load_builtin_prompt("deep.subagent.system"),
    ):
        assert "免责校准：" in text
        assert "仅当关键事实（数字/日期/结论）确缺来源支撑时如实注明" in text
        assert "不得为每个小节例行添加「来源不足」类免责声明" in text
        assert "未决问题集中" in text
        assert "不散布全篇" in text
        # 免责校准须落在「摘要纪律」段内（段标签先于锚点出现）
        assert text.index("摘要纪律：") < text.index("免责校准：")


# ==== REQ-078 L3 深检索时效锚定（2026-12-26 追加：deep.planner 引导 + writer 信息截止声明）====

#: deep.planner 时效锚定引导核心锚点（双源断言——防漂移；评审措辞精修后形态：
#: 语义判据触发 + 常青豁免 + 去字面日期 + 窗宽与 time_range 档位自洽）
_PLANNER_TIME_ANCHOR_ANCHORS = (
    "时效锚定（与当前时间块联动）",
    "问题属时效型（答案本体是会过期的状态、数值或事件，与「问题类型判定标准」temporal 同口径）",
    "各 subtopic 必须落到近端时间窗",
    "以当前时间块为基准写显式日期范围",
    "每个 subtopic 开头必须带与 time_range 档位同宽的日期前缀",
    "month 档写「YYYY年M月」——不得只写年份；year 档写「YYYY年」——仅当前时间块年份",
    "禁止跨年宽窗口（「近两年/上一年至今」及「XXXX-XXXX年」类跨年区间表述）",
    "常青类问题（操作/配置/概念解释等）即使含「现在/目前/最新」等词也不受此限",
    "纯历史追溯类问题（用户明确问某历史时期）同样不受此限——不属于时效型，time_range 为 null",
)


def test_deep_planner_time_anchor_guidance_present() -> None:
    """deep.planner 深检索时效锚定引导（REQ-078 L3 追加 + 评审措辞精修）：
    语义判据触发（与 type_rules temporal 同口径，非法面词面误伤）+ 显式日期范围 +
    窗宽与 time_range 档位自洽 + 禁跨年宽窗 + 常青/纯历史双豁免；**无字面年份示例**
    （防跨年过期 + 探针不能照抄示例）；落在「二、子课题拆分」段内（三、报告大纲之前）。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.planner"],
        load_builtin_prompt("deep.planner"),
    ):
        for anchor in _PLANNER_TIME_ANCHOR_ANCHORS:
            assert anchor in text, f"缺 planner 时效锚定锚点：{anchor}"
        assert (
            text.index("二、子课题拆分")
            < text.index("时效锚定（与当前时间块联动）")
            < text.index("三、报告大纲")
        )
        # 去字面日期（常青/防过期）
        assert "2026年" not in text
        assert "2025-2026" not in text
        # P2-1 时间窗规则单点收敛于字段说明行（旧「拿不准选更宽窗口」废止）
        assert "拿不准选更宽窗口" not in text
        assert "必须给出时效窗" in text
        assert '趋势/动态类默认"month"，需要更长视野的综述最多"year"' in text
        # P3 ① schema 串与 query_type 同款枚举写法（非 null 单值）
        assert '"time_range":"day|week|month|year|null"' in text


def test_deep_report_writer_info_cutoff_note_present() -> None:
    """deep.report_writer 信息截止声明指令（REQ-078 L3 追加 + 评审落位精修）：
    摘要之前单独一行 + 与开场白/免责/四段顺序三纪律显式豁免衔接 + 非中文按报告语言；
    写作纪律段内（免责校准之后、知识库条目边界之前）。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["deep.report_writer"],
        load_builtin_prompt("deep.report_writer"),
    ):
        assert "信息截止标注：" in text
        assert "在摘要之前单独一行写「信息检索截至 YYYY-MM-DD」" in text
        assert "日期取自当前时间块" in text
        assert "不属于开场白或免责声明" in text
        assert "不触发开场白/例行免责纪律" in text
        assert "非中文报告按报告语言表述" in text
        assert (
            text.index("写作纪律：")
            < text.index("免责校准：")
            < text.index("信息截止标注：")
            < text.index("知识库条目边界")
        )
