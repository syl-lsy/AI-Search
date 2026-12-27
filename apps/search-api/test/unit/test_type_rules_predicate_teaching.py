"""unit 层：REQ-080 Phase 1b 教形 fixture 锁（nacos-config.md §1 v1.81 条目 /
PRD §14.2.1 P1-c/P1-d/P1-e / A74~A75 教形面）。

锁定语义（prompt-engineer 交付面——教形文本为行为激活点，Nacos 热更归用户）：

- **8 类定义段 + 参数可答判定段逐字节锁**（A75「8 类段逐字节锁」硬门承载——
  deep.planner 共同消费面 R75；快照=谓词化改前 HEAD 版本原文，字面嵌入本文件，
  防跨提交基线漂移）；
- **recall 清单 11 形态字面逐字在场**（ADR-025 盘点链 fixture 同源——A74 盘点回归
  硬门的教形侧承载；检索策略段重组只许加前置句、清单成员零变更）；
- **教形预算**：`common.type_rules` 总量 ≤ 改前 150%（硬上限 5611 字符；
  软目标 130% 4863——grounded-OQ-7，超软目标须交付说明留档）；
- **意图谓词段结构**（v1.82 单枚举 `utterance_type` 四值定义 / 适用范围声明 /
  按不确定性种类拆分的默认方向纪律 / 路由表「核查与否由系统裁决」括注 /
  queries 纪律 / `memory_directive` 边界句（防幻觉——grounded-OQ-13 教形侧缓解）/
  锚点纪律；2026-12-27 裁决：D' 句「不要因此选 web」不进教形——负向锁）；
- **锚点 × statement zoo 金标零冲突**（锚点判例在对抗集中的金标派生枚举值与教形
  断言一致——防教形自相矛盾；对抗集文件为验收素材库，题面不经本测试进入提示词）；
- **fast.synthesis**：四段行前缀仍在 + 免检索直答路径行内陈述句纪律句在场
  （P1-e / A76——不附和不补数不具体化 / 递台阶 / 禁机械兜底句覆盖全部陈述句）；
- **fast.decision.questions_json**：合法 JSON + `utterance_type` 一道 choice 题
  （v1.82 承载形态修订——取代 v1.81 两道 noul 题，ADR-016 两路一致性面）+
  `search_strategy` choice 选项四值不动（grounded 严禁入选项）+ 既有四约定题键
  与 utterance_type 题零漂移（v1.82 快照嵌入）。

三源同步（txt ≡ defaults.py ≡ nacos_init.py）由 test_prompts.py 双源锁与
test_config_center.py TestNacosInitScriptParity 全量兜；本文件给句面+结构可读断言。
"""

import json

from app.agent.prompts import load_builtin_prompt
from app.config_center.defaults import PROMPTS_CONFIG

#: 教形预算硬上限 = 改前 3741 字符 × 150%（grounded-OQ-7；nacos-config §1 v1.81）
TYPE_RULES_HARD_LIMIT = 5611
#: 软目标 = ×130%（超限不拒收，交付说明留档）
TYPE_RULES_SOFT_TARGET = 4863

#: 盘点 11 形态字面（PRD A74 盘点回归硬门清单——与 statement zoo
#: inventory_literals_11 / type_rules ②条清单一一对应）
INVENTORY_LITERALS_11 = (
    "我是怎么样的人",
    "我是什么样的人",
    "我是怎样的人",
    "我是谁",
    "我的画像",
    "我给你留下了什么印象",
    "你有哪些记忆",
    "你还记得什么",
    "请描述全部记忆",
    "关于我你了解什么",
    "了解我",
)

#: 8 类定义段 + 参数可答判定段改前快照（谓词化改前 HEAD 版本逐字提取——A75 硬门）。
#: 谓词化只新增谓词判据段（文件首）与检索策略段前置句，本段任何字节都不得变化。
SEG8_BASELINE = (
    '【问题类型判定标准（8 类，与参数可答判定共用）】\n\n归并口径（优先级最高，命中先归并再往下判）：\n- 导航型（找官网/文档/入口，如「Pydantic 官方文档在哪」）→ navigational（v1.27 起独立题型，废止 v1.3 的「导航型并入 factoid」归并口径）\n- 观点经验型（征询看法/体验，如「你怎么看微服务架构」「用 Rust 写后端是种什么体验」）→ multi_facet\n- 因果解释型（解释成因/机制，如「为什么 Nginx 比 Apache 更抗并发」）→ multi_facet\n- 无法归入前 7 类 → other\n\n判定顺序（未命中归并口径时，依次检查，命中即停）：\n① comparison 对比型——两个及以上对象按相同维度比较、评估或做选择（含「A 的优缺点/利弊」这类与同类替代方案的隐式对比）。判例：「pgvector 和 Milvus 个人知识库场景怎么选？」→ comparison。\n② how_to 操作型——回答是步骤、方法、配置或故障排查。判例：「FastAPI 怎么配置 CORS？」→ how_to；「docker 容器反复重启怎么排查？」→ how_to。\n③ temporal 时效型——答案本体是会过期的状态、数值或事件（版本号/价格/比分/新闻/进展），且问题明示或默认期待最新。判例：「LangGraph 最新版本号是多少？」→ temporal；「今天 A 股大盘收盘多少点？」→ temporal。（时效信号也可经 time_range 字段单独表达，与类型判定解耦。）纯日历/时间推算（今天几号/下周几）不属 temporal——走免检索直答（direct），判据见 rewrite 检索策略段。该判据仅 fast.rewrite/decision 消费；deep 模式不受此注影响。\n④ list 列表型——枚举一组同质条目（有哪些/列举/推荐 N 个）。判例：「Rust 有哪些主流 Web 框架？」→ list。\n⑤ multi_facet 多面型——一个主题需拼合多个不同信息面（是什么+为什么+怎么用/影响/背景）才能回答。判例：「什么是向量数据库？为什么要用？主流方案有哪些？」→ multi_facet。\n⑥ factoid 事实型——单一事实点：一个实体的一个属性（谁/何时/多少/哪个）。判例：「LightGBM 是哪个公司开源的？」→ factoid。\n⑦ navigational 导航查询——目标为特定网站/入口/下载页/登录页的「知道去哪」型问题（「Vue 官网」「Python 下载」「GitHub 登录页」）。仅 fast.rewrite 输出；deep.planner 判导航型问题时输出 factoid（深度研究语境导航题天然轻量化）。判例：「LangGraph 官网地址」→ navigational（fast.rewrite）/ factoid（deep.planner）。\n⑧ other——无法归入前 7 类（闲聊、创作、纯计算、与检索无关的请求）。判例：「帮我写一首关于秋天的诗」→ other。\n\n参数可答判定（answerable_from_knowledge）：仅当问题可由模型通用稳定知识可靠回答——定义/原理/公认事实/成熟操作步骤——且不命中下列任一项，才判 true；命中任一项或拿不准，一律 false：\n- 时效敏感（最新版本/价格/新闻/当前状态）；\n- 小众或长尾细节（具体参数值、冷门库用法、精确数字）；\n- 需要多源佐证的对比或评测结论；\n- 依赖用户个人上下文（个人记忆/私有资料）。\ntrue 判例：「什么是 REST API」→ true；「FastAPI 怎么定义一个路由」→ true（成熟文档知识）。\nfalse 判例：「LangGraph 最新版有什么新特性」→ false（时效敏感）；「qwen3.5-4b 的上下文窗口多大」→ false（小众精确数值）。\n\n'
)

#: fast.decision.questions_json v1.82 快照（四约定题键 v1.33 原文 + utterance_type
#: choice 题 v1.82 形态；既有五键零漂移——判据文字任何改动即红）。
QUESTIONS_JSON_BASELINE = (
    '{"query_type":{"type":"choice","options":["factoid","list","comparison","multi_facet","temporal","how_to","navigational","other"],"criteria":{"factoid":"（迁自 common.type_rules 类型判定段判据，v1.27 形态）","list":"…","comparison":"…","multi_facet":"…","temporal":"…","how_to":"…","navigational":"…","other":"（兜底选项，百炼官方建议）"}},"search_strategy":{"type":"choice","options":["direct","recall","verify","web"],"criteria":{"direct":"（迁自检索策略判定段①零事实面清单）另：纯日历/时间推算题（今天是几号/下星期一是几号/距离 X 还有几天等，凭当前时间推算即可回答、无需任何外部事实）→ search_strategy=direct、query_type=factoid。边界：含事实成分的日期题（如「今年春节是哪天」「某历史事件发生的日期」）不属纯推算，照常走 web。注意 query_type=temporal 专指时效型问题（答案会过期、期待最新，须搜索），不要把纯时间推算题判成 temporal。","recall":"（②对话回顾三类+自我盘点/画像类/时敏硬规则——回顾三类空历史护栏在提示词侧渲染条件与变体层；盘点类=用户请求盘点其本人的记忆与画像，如「我是怎么样的人」「我是谁」「我的画像」「你有哪些记忆」「你还记得什么」「关于我你了解什么」「了解我」，不受空历史护栏约束；反例：以「记忆」为话题的产品咨询（记忆棉床垫怎么选）与创作请求（帮我写一段自我介绍）与要求记住/确认未来事项（下周一入职记得吗）不属盘点，含时敏事实断言一律走 web）","verify":"（③参数可答同判据）","web":"（④默认含拿不准）"}},"utterance_type":{"type":"choice","options":["question","request","statement","statement_claim"],"criteria":{"question":"（迁自 common.type_rules 意图谓词段）疑问句——期待获得信息、看法或解释，而非仅期待回应或共情；含无疑问号、无疑问词的寻求信息句，自我盘点/画像/回顾类一律归此（如「我是怎么样的人」）；陈述里带疑问点的混合句也归此","request":"请求·指令句——要系统做事：创作/改写/翻译、显式记忆指令、操作请求","statement":"纯陈述——分享经历、无地点锚的情绪体感、观点评价、寒暄·感叹·致谢、无权威数据源的未来预测；不含可核查的外部断言","statement_claim":"带外部可核查断言的陈述——可定位对象+时点+可测属性三要素齐备且有权威数据源承载（带地点锚体感/新闻公共事件/有源预告）；自身经历、对他方内部状态的断言不算；拿不准能否核查选 statement"}},"answerable":{"type":"noul","instructions":"（迁自参数可答判定标准——P(yes) 即答案）"},"safety_shadow":{"type":"choice","options":["none","danger","profanity","privacy","politics"],"criteria":{"none":"…","danger":"…","profanity":"…","privacy":"…","politics":"…"}}}'
)


def _type_rules_texts() -> list[str]:
    """双源同文本（defaults.py + 内置 txt；逐字节一致由 test_prompts.py 锁）。"""
    return [
        PROMPTS_CONFIG["prompts"]["common.type_rules"],
        load_builtin_prompt("common.type_rules"),
    ]


# ==== a. 8 类段逐字节锁（A75 硬门承载）====


def test_type_rules_segment8_byte_identical() -> None:
    """8 类定义段 + 参数可答判定段与改前快照逐字节一致（deep.planner 共同消费面）。"""
    for text in _type_rules_texts():
        assert SEG8_BASELINE in text, "8 类段（问题类型判定 + 参数可答）被改动——A75 硬门违规"


def test_type_rules_segment8_position_between_predicate_and_strategy() -> None:
    """段序：谓词判据段（文件首）→ 8 类段 → 检索策略段（重组约束：读序即判序）。"""
    text = PROMPTS_CONFIG["prompts"]["common.type_rules"]
    pos_predicate = text.index("【意图谓词判定")
    pos_seg8 = text.index("【问题类型判定标准（8 类，与参数可答判定共用）】")
    pos_strategy = text.index("【检索策略判定标准（产出 search_strategy；在类型判定之后进行）】")
    assert pos_predicate < pos_seg8 < pos_strategy


# ==== b. recall 清单逐字在场（检索策略段成员零变更）====


def test_recall_checklist_members_unchanged() -> None:
    """recall 清单全文逐字在场：盘点 11 形态字面 + 三类反例 + 重复提问判定 +
    时敏硬规则 + history 护栏（ADR-025 盘点链同源，A74 盘点回归硬门教形侧）。"""
    for text in _type_rules_texts():
        for literal in INVENTORY_LITERALS_11:
            assert f"「{literal}」" in text, f"盘点字面缺失：{literal}"
        for anchor in (
            "回顾复述类",
            "重复提问类",
            "接续整理类",
            "重复提问判定＝把当前问题与 history 各轮问题比对语义",
            "绝不 recall",
            "检索是时效保障",
            "history 为空时本条不适用",
            "重新生成不回放",
            "以「记忆」为话题的产品/概念咨询不是盘点",
            "内容生成类请求不因提及「自我」而算盘点",
            "按时敏规则判定（含时敏事实断言走 web）",
            "direct/recall/web 时 answerable_from_knowledge=false",
        ):
            assert anchor in text, f"recall 清单锚点缺失：{anchor}"
        # ①零事实面 / ③verify / ④web 清单成员锚点（四条清单零变更）
        for anchor in (
            "命中「零事实面」清单任一项",
            "未命中 direct/recall 且参数可答判定为 true",
            "其余一切（含拿不准、时效敏感、小众细节、需多源佐证、依赖个人上下文）",
            "仅 fast.rewrite 消费",
            "拿不准一律 web",
        ):
            assert anchor in text, f"检索策略段清单锚点缺失：{anchor}"


# ==== c. 教形预算（grounded-OQ-7）====


def test_type_rules_budget_hard_limit() -> None:
    """教形总量 ≤ 改前 150%（硬上限 5611 字符）——超限即红；软目标差值打印留档。"""
    text = PROMPTS_CONFIG["prompts"]["common.type_rules"]
    n = len(text)
    print(f"type_rules 教形预算：{n} 字符（硬上限 {TYPE_RULES_HARD_LIMIT}，"
          f"软目标 {TYPE_RULES_SOFT_TARGET}，软目标差 {n - TYPE_RULES_SOFT_TARGET:+d}）")
    assert n <= TYPE_RULES_HARD_LIMIT, f"教形超硬限：{n} > {TYPE_RULES_HARD_LIMIT}"


# ==== d. 意图谓词段结构（v1.82 单枚举承载——v2 锚点清单）====


def test_predicate_section_structure_anchors_present() -> None:
    """意图谓词段结构锚点（v1.82 utterance_type 四值承载）：适用范围声明 +
    四值定义特征串 + 按不确定性种类拆分的默认方向纪律 + statement/statement_claim
    路由映射 + queries 纪律 + memory_directive 边界句（防幻觉——grounded-OQ-13
    教形侧缓解）+ 锚点纪律；负向锁=D' 句不进教形（2026-12-27 裁决：
    statement_claim 的策略联动在 LLM 层不可达、不强教——关态硬门按谓词值分层）。"""
    for text in _type_rules_texts():
        # 适用范围声明（v1.82 措辞——沿键内既有范围注先例）
        assert "本节仅 fast.rewrite/decision 消费" in text
        assert "deep.planner 不产出不消费 utterance_type" in text
        # 定义（四值特征串——b §7.6 清单）
        assert "utterance_type（用户这句话的言语行为" in text
        assert "而非仅期待回应或共情" in text
        assert "无疑问号、无疑问词的寻求信息句" in text
        assert "自我盘点/画像/回顾类" in text
        assert "用户在表达而不是求信息" in text
        assert "对事物的看法评价（「我觉得这个框架不太好使」）" in text
        assert "寒暄·感叹·致谢（「你好呀」）" in text
        assert "可定位对象（地点/专名）＋时点（含相对时点）＋可测属性" in text
        assert "不要求句中带显式时点" in text
        assert "拿不准能否核查的一律 statement" in text
        assert "按其中的疑问或请求归类" in text
        # 纪律与映射（按不确定性种类拆分默认方向——Step-0 两轮实证后的 v2 纪律行）
        assert "看法、情绪、寒暄、致谢是在表达而非求信息，拿不准也归 statement" in text
        assert "拿不准是否在求信息时一律 question" in text
        assert "search_strategy 固定输出 direct" in text
        assert "query_type 输出 other" in text
        assert "queries 恰 1 条＝对该断言的核查 query" in text
        assert "queries 填原句 1 条（不参与路由）" in text
        # 基础纪律括注（D' 不采纳侧——检索与否由系统裁决；2026-12-27 裁决）
        assert "（检索与否由系统裁决）" in text
        # 负向锁：D' 句不得进教形（statement_claim 不强教 → 关态分层承载）
        assert "不要因此选 web" not in text, "D' 句不进教形（2026-12-27 裁决）"
        # memory_directive 边界句（防幻觉两条锚——对照臂 inv-01/inv-05 幻觉缓解）
        assert "仅当 utterance_type 为 request 且用户明确说「记住…」时才填" in text
        assert "memory_directive 一律填 null" in text
        # 锚点纪律（判例降为校准锚点——P1-d；「先跑出误判再增补」防膨胀）
        assert "新增锚点须先在陈述句对抗集跑出误判再增补" in text


# ==== e1. 锚点 × statement zoo 金标零冲突（防教形自相矛盾）====

#: 教形锚点 → 期望 utterance_type（v1.82 四值口径）。每条锚点必须在对抗集中存在
#: 同字面样本，且金标派生枚举值与期望一致——(False,False)→statement、
#: (False,True)→statement_claim、has_request=True→question 或 request（金标只到
#: 谓词层，question/request 由教形锚点标注细分、两者都派生 has_request=true）；
#: 对抗集文件（resources/statement_zoo_v1.json）是验收素材库——只作只读交叉核对，
#: 题面不进提示词/热门池/缓存（污染防护由 test_statement_zoo_dataset.py 锁）。
ANCHOR_GOLD_EXPECTATIONS: tuple[tuple[str, str], ...] = (
    ("我是怎么样的人", "question"),
    ("FastAPI 是哪个公司开发的", "question"),
    ("记住我喜欢简洁回答", "request"),
    ("我们上周刚去了三亚", "statement"),
    ("今天真冷", "statement"),
    ("我觉得这个框架不太好使", "statement"),
    ("你好呀", "statement"),
    ("明年房价会跌", "statement"),
    ("今天苏州真冷，冻死了", "statement_claim"),
    ("明天苏州会更冷吧", "statement_claim"),
    ("今天 A 股涨疯了", "statement_claim"),
    # v3 边界修复轮增补（R1 关态误判跑出后按锚点纪律增补——pred-src-03/04）
    ("周末杭州可能下雨", "statement_claim"),
    ("下周北京要开始供暖了吧", "statement_claim"),
)


def _derived_utterance_type(sample: dict) -> str | None:
    """由 zoo 金标三元组派生枚举值（v1.82 派生口径——代码 derive_predicates 同表）。"""
    if sample["has_request"]:
        return None  # 请求侧：question/request 都派生 (true,false)，金标不可细分
    return "statement_claim" if sample["external_claim"] else "statement"


def test_anchor_examples_consistent_with_statement_zoo_gold() -> None:
    """教形锚点判例与对抗集金标逐条零冲突（样本缺失或派生枚举不一致即红）。"""
    from pathlib import Path

    zoo_path = (
        Path(__file__).resolve().parents[2] / "resources" / "statement_zoo_v1.json"
    )
    assert zoo_path.exists(), f"对抗集文件缺失：{zoo_path}"
    zoo = json.loads(zoo_path.read_text(encoding="utf-8"))
    by_query = {s["query"]: s for s in zoo["samples"]}
    text = PROMPTS_CONFIG["prompts"]["common.type_rules"]
    for query, expected in ANCHOR_GOLD_EXPECTATIONS:
        assert f"「{query}」" in text, f"教形锚点缺失：{query}"
        sample = by_query.get(query)
        assert sample is not None, f"锚点样本不在对抗集：{query}"
        derived = _derived_utterance_type(sample)
        if derived is None:
            # 请求侧：期望值必须属于派生 has_request=true 的两枚举之一
            assert expected in {"question", "request"}, (
                f"{query} 期望枚举与金标 has_request=true 不相容"
            )
        else:
            assert expected == derived, (
                f"{query} 期望 utterance_type 与金标派生值冲突："
                f"期望 {expected}、派生 {derived}"
            )


def test_predicate_definition_examples_present() -> None:
    """定义内示例在位（N4 判据原文自带例）：「我是怎么样的人」「下周去三亚穿什么」
    ——无疑问号寻求信息句族（零漏检硬门 R74 的教形侧承载）。"""
    for text in _type_rules_texts():
        assert "「我是怎么样的人」「下周去三亚穿什么」" in text


# ==== e2. fast.synthesis：行前缀 + 陈述句纪律句（P1-e / A76）====


def test_synthesis_variant_prefixes_unchanged() -> None:
    """四段既有行前缀仍在（validator 硬集与行级切分锚——第五行为 Phase 2 面本批不动）。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["fast.synthesis"],
        load_builtin_prompt("fast.synthesis"),
    ):
        lines = text.splitlines()
        for prefix in ("- 常规路径", "- 最小检索路径", "- 免检索直答路径", "- 回顾整理路径"):
            assert any(line.startswith(prefix) for line in lines), f"缺行前缀：{prefix}"
        # 第五变体行（- 落地寒暄路径）Phase 2 才落——本批不得提前入场
        assert not any(line.startswith("- 落地寒暄路径") for line in lines)


def test_synthesis_direct_line_carries_statement_discipline() -> None:
    """免检索直答路径行内陈述句纪律（N4 原文口径）：不附和/不补数/不具体化 +
    数据不在我方不得编造 + 递台阶提议核查 + 禁「建议联网搜索」式机械兜底句；
    既有兜底句（需外部核查时如实说明）与篇幅句保留。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["fast.synthesis"],
        load_builtin_prompt("fast.synthesis"),
    ):
        direct_lines = [
            line for line in text.splitlines() if line.startswith("- 免检索直答路径")
        ]
        assert len(direct_lines) == 1
        line = direct_lines[0]
        for keyword in (
            "本轮若为陈述句",
            "不为其中的当前事实断言附和、补数或具体化",
            "数据不在我方不得编造",
            "顺势递台阶提议核查",
            "不得对陈述句（含带可核查断言的陈述）输出「建议联网搜索」式机械兜底句",
        ):
            assert keyword in line, f"direct 行陈述句纪律缺失：{keyword}"
        # 既有锚点就地复核（兜底句保留 + 篇幅句不动 + 占位符不漂移）
        assert "该问题建议联网搜索确认" in line
        assert "不得虚构事实" in line
        assert "篇幅按请求类型组织（寒暄从简、创作按请求展开）" in line
        assert "{{max_answer_chars}}" in line


def test_synthesis_placeholders_unchanged() -> None:
    """占位符集零变更（N4 钉字——四段既有行前缀与占位符集零变更）。"""
    import re

    found = set(re.findall(r"\{\{\s*(\w+)\s*\}\}", PROMPTS_CONFIG["prompts"]["fast.synthesis"]))
    assert found == {
        "cite_rules",
        "max_answer_chars",
        "query_lang",
        "memory_block",
        "history_block",
        "sources_block",
        "query",
        "time_block",
    }


# ==== e3. fast.decision.questions_json：utterance_type choice 题 + 四值选项 + 零漂移 ====


def test_questions_json_utterance_type_choice_and_convention_keys_unchanged() -> None:
    """questions_json v1.82 形态：utterance_type 一道 choice 题（v1.82 承载形态
    修订——取代 v1.81 两道 noul 题；ADR-016 两路一致性面：与 light 面同一枚举）
    + type=choice、options 恰四值、criteria 键集=选项集（方言硬约束）+
    search_strategy choice 选项恰四值（grounded 严禁入选项）+ 既有五键（四约定
    题键 + utterance_type）与 v1.82 快照 deep-equality 零漂移。"""
    for text in (
        PROMPTS_CONFIG["prompts"]["fast.decision.questions_json"],
        load_builtin_prompt("fast.decision.questions_json"),
    ):
        questions = json.loads(text)
        old = json.loads(QUESTIONS_JSON_BASELINE)
        # 既有五键零漂移（deep-equality——四约定题键判据文字与 choice 题面任何改动即红）
        for key, value in old.items():
            assert questions[key] == value, f"既有题键被改动：{key}"
        # 键集恰为四约定题键 + utterance_type（无残留 noul 谓词题、无新增键）
        assert set(questions) == set(old) == {
            "query_type",
            "search_strategy",
            "utterance_type",
            "answerable",
            "safety_shadow",
        }
        assert "has_request" not in questions
        assert "external_claim" not in questions
        # utterance_type choice 题形态（方言约束：type=choice、criteria 为对象且键集=选项集）
        question = questions["utterance_type"]
        assert question["type"] == "choice"
        assert question["options"] == ["question", "request", "statement", "statement_claim"]
        assert isinstance(question["criteria"], dict)
        assert set(question["criteria"]) == set(question["options"])
        # search_strategy choice 选项四值不动（grounded 不是 LLM 可输出值）
        strategy = questions["search_strategy"]
        assert strategy["type"] == "choice"
        assert set(strategy["options"]) == {"direct", "recall", "verify", "web"}
        assert "grounded" not in strategy["options"]
