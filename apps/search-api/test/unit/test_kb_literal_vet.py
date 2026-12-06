"""unit 层：专名探测纯函数（`app/agent/nodes/kb_literal_vet.py`，REQ-071 批 1 A 段）。

契约锚点（plan-kb-retrieval-relevance-20261204 §3.1 + nacos-config.md §3
`hitl.literal_vet` v1.59 + data-model.md §1.20 v1.32）：
- R1 内部连字符（`AI-Geo` / `DeepSeek-R1`；两侧各 ≥2 字母数字，`x-ray` 单字母段
  不触发=接受漏放）、R2 内部驼峰（`DeepSeek` / `PaddleOCR`）、R3 字母数字混合专名
  （`A200` / `GPT-4` / `Qwen3`）、R4 中英文引号/书名号包裹 token（`「鸡心倒吊」`）；
- 归一化 NFKC + casefold；每 term 派生匹配形（原形 + 空格形 + 压扁形，去重保序；
  任一命中=字面存在）——修复轮 4.5 补空格形，覆盖「题面连字符/驼峰写、语料空格写」；
- **只看各子问题自身文本**（原问题 term 不并入子问题——OQ-2）；
- 停用词 = 代码常量 `_LITERAL_VET_STOPWORDS` ∪ Nacos `stoplist`（Nacos 削不掉
  代码种子）；连字符链整体命中停用词时整链压制（`state-of-the-art` 类多元复合词）；
- 三态：present（任一命中）/ absent（≥1 term 且全未命中）/ unknown（零 term /
  通道失败 / 超时）——**unknown 永不判空**（原则 3「检索失败不是零命中」）；
- 中文无引号专名不做通用探测（已知盲区，契约如实写明）。
"""

import pytest

from app.agent.nodes.kb_literal_vet import (
    LITERAL_VET_TIMEOUT_S,
    LiteralVetOutcome,
    _LITERAL_VET_STOPWORDS,
    extract_proper_terms,
    literal_match_forms,
    literal_vet_outcome,
)

# ---- 规则表驱动：R1~R4 正例与不触发形态 ----


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # R1 内部连字符（两侧各 ≥2 字母数字）
        ("AI-Geo 是什么", ("ai-geo",)),
        ("DeepSeek-R1 和 LangGraph-JS 有什么区别", ("deepseek-r1", "langgraph-js")),
        # 多连字符链取相邻二元组（计划正则语义）：完整名任一子对命中即 present 面
        ("DeepSeek-R1-Distill 的量化方案", ("deepseek-r1", "r1-distill")),
        # 单字母段不触发（x-ray：方向保守，接受漏放）
        ("x-ray 检查怎么做", ()),
        # R2 内部驼峰
        ("PaddleOCR 怎么部署", ("paddleocr",)),
        ("LangGraph 的检查点机制", ("langgraph",)),
        # R3 字母数字混合专名
        ("A200 是什么芯片", ("a200",)),
        ("GPT-4 和 Qwen3 的对比", ("gpt-4", "qwen3")),
        # 纯数字 / 版本号样式不触发
        ("1.2.3 版本更新了什么", ()),
        ("2026 年的进展", ()),
        # R4 引号/书名号包裹（中文专名唯一入口）
        ("「鸡心倒吊」是什么", ("鸡心倒吊",)),
        ("什么是“向量数据库”", ("向量数据库",)),
        ("《知识库设计》这本书讲什么", ("知识库设计",)),
        ("'RAG' 的召回率怎么调", ("rag",)),
        # 含空格不触发（AI Agent 不受影响）
        ("AI Agent 怎么做工具编排", ()),
        # 无专名的普通中文问句
        ("如何设计一个检索系统", ()),
    ],
)
def test_extract_proper_terms_rule_table(text: str, expected: tuple[str, ...]) -> None:
    """四规则正例/反例表（plan §3.1(a) 规则表逐行；停用词命中形态单列下方用例）。"""
    assert extract_proper_terms(text) == expected


def test_extract_proper_terms_nfkc_and_casefold_normalization() -> None:
    """归一化：NFKC（全角字母数字）后 casefold——全角 `Ａ２００` 与半角 `a200` 同 term；
    大小写不同的同一专名去重。"""
    assert extract_proper_terms("Ａ２００ 是什么") == ("a200",)
    assert extract_proper_terms("AI-Geo ai-geo AI-GEO") == ("ai-geo",)


def test_extract_proper_terms_chinese_adjacent_no_word_boundary() -> None:
    """中文紧邻不阻断探测（不依赖 `\\b`——Unicode 词边界会把中文字符当 word char，
    `使用Qwen3模型` 必须仍能取出 qwen3）。"""
    assert extract_proper_terms("使用Qwen3模型做推理") == ("qwen3",)
    assert extract_proper_terms("的PaddleOCR识别") == ("paddleocr",)


def test_extract_proper_terms_ascii_quote_does_not_eat_contractions() -> None:
    """ASCII 单引号规则不吞缩写：`don't 'RAG' it` 只取 rag（引号间无空白 token），
    不得把 `t know, it` 类片段当 term。"""
    assert extract_proper_terms("don't 'RAG' it") == ("rag",)


# ---- 停用词表（代码种子 ∪ Nacos 扩充；连字符链整链压制）----


def test_stopword_code_seed_suppresses_hyphen_compounds() -> None:
    """代码常量停用词起步 ~30 条，压掉 fine-tuning/zero-shot 类连字符复合词误伤
    （plan §3.1(a) 误伤面评估三道缓解之第一道）。"""
    assert len(_LITERAL_VET_STOPWORDS) >= 30
    for text in (
        "fine-tuning 大模型怎么做",
        "zero-shot 和 few-shot 的区别",
        "state-of-the-art 模型",
        "e-commerce 搜索推荐",
        "prompt-engineering 实践",
        "RAG-based 方案",
    ):
        assert extract_proper_terms(text) == ()


def test_stopword_spec_merge_and_code_seed_not_removable() -> None:
    """Nacos stoplist 与代码种子**并集**：Nacos 可扩充（本例压自定义复合词），但
    削不掉代码种子（zero-shot 仍被压）。"""
    result = extract_proper_terms(
        "zero-shot 与 my-custom-term 与 A200", stoplist=("My-Custom-Term",)
    )
    assert result == ("a200",)


def test_stopword_chain_suppression_not_overreach() -> None:
    """连字符链压制只作用于被停用的整链：`AI-Geo`（专名，不在表内）仍产出 term，
    而 `RAG-based`（在表内）整链压制——停用词不误伤邻近正常专名。"""
    assert extract_proper_terms("RAG-based AI-Geo 检索") == ("ai-geo",)


def test_stoplist_invalid_entries_ignored_runtime_guard() -> None:
    """运行面第二道防线（validator 拒收之外的畸形 Nacos 值）：非字符串/超界元素
    忽略，不炸探测。"""
    assert extract_proper_terms("A200 和 B300", stoplist=("", "x", 123)) == ("a200", "b300")  # type: ignore[arg-type]


# ---- 匹配形（原形 + 空格形 + 压扁形，去重保序）----


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        # 连字符 → 三形（修复轮 4.5：库内空格拼写 `Redis GEO`/`Deep Learning` 可命中）
        ("ai-geo", ("ai-geo", "ai geo", "aigeo")),
        ("deepseek-r1", ("deepseek-r1", "deepseek r1", "deepseekr1")),
        ("redis-geo", ("redis-geo", "redis geo", "redisgeo")),
        # 多级链（未被停用词压制时）：空格形 = 全部连字符转空格
        ("state-of-the-art", ("state-of-the-art", "state of the art", "stateoftheart")),
        # 驼峰：空格形按驼峰边界派生；原形与压扁形归一后同串 → 去重后两形
        # （`DeepLearning` → `deep learning`，修复「题面驼峰写 / 语料空格写」漏放向）
        ("DeepLearning", ("deeplearning", "deep learning")),
        ("PaddleOCR", ("paddleocr", "paddle ocr")),
        # 混合大小写连字符：归一后三形
        ("Deep-Learning", ("deep-learning", "deep learning", "deeplearning")),
        # 字母↔数字交界（P2-2 修复轮）：`Qwen3`/`GPT4`/`Python3` 补空格形
        ("Qwen3", ("qwen3", "qwen 3")),
        ("GPT4", ("gpt4", "gpt 4")),
        ("Python3", ("python3", "python 3")),
        # 无分隔符/无驼峰/单字母+数字片段 → 单形（原形与压扁形同串，去重）
        ("a200", ("a200",)),
        ("鸡心倒吊", ("鸡心倒吊",)),
    ],
)
def test_literal_match_forms(term: str, expected: tuple[str, ...]) -> None:
    """每 term 派生原形 + 空格形（连字符转空格 / 驼峰边界插入空格）+ 压扁形、
    去重保序；返回形统一 NFKC+casefold（ILIKE 大小写不敏感，语义等价）。"""
    assert literal_match_forms(term) == expected


def test_literal_match_forms_dedup_preserves_order() -> None:
    """去重保序：原形/空格形/压扁形同串时只保留首次出现，不重排。"""
    # 纯中文无分隔符：原形与压扁形同串 → 单形
    assert literal_match_forms("鸡心倒吊") == ("鸡心倒吊",)
    # 单字母+数字片段不产交界空格形（P2-2 要求交界前 ≥2 字母——防 `r1` 噪声形）
    assert literal_match_forms("a200") == ("a200",)
    # 已含空格的 term：原形与空格形同串 → 2 形（空格 + 压扁），原形位在前
    assert literal_match_forms("redis geo") == ("redis geo", "redisgeo")


def test_extracted_terms_carry_original_case_for_spaced_forms() -> None:
    """P2-1 修复轮：提取侧保留原大小写形态（term 值仍为归一形，契约面不变）。

    回归根因：`extract_proper_terms` 返回前已 casefold，`literal_match_forms`
    的驼峰边界正则永不命中——`PaddleOCR` 只探 `paddleocr`/`paddleocr`（去重），
    语料写 `paddle ocr` 时假 absent。修复后 term 归一形不变、空格形可派生。
    """
    camel = extract_proper_terms("PaddleOCR 怎么部署")
    assert camel == ("paddleocr",)  # 归一形值不变（probe extracted_terms/契约面零变化）
    assert literal_match_forms(camel[0]) == ("paddleocr", "paddle ocr")

    # 连字符链内的驼峰同样保留原形 → 驼峰空间形可派生
    chain = extract_proper_terms("DeepSeek-R1 的推理链是怎么训练的？")
    assert chain == ("deepseek-r1",)
    forms = literal_match_forms(chain[0])
    assert "deepseek r1" in forms  # 连字符→空格（驼峰保留）
    assert "deep seek r1" in forms  # 驼峰边界也展开

    # 字母数字交界（P2-2 与 P2-1 合成面）
    alnum = extract_proper_terms("Qwen3 的上下文长度是多少？")
    assert alnum == ("qwen3",)
    assert literal_match_forms(alnum[0]) == ("qwen3", "qwen 3")

    # 引号包裹 token 的原形保留（R4 面）
    quoted = extract_proper_terms("「PaddleOCR」支持哪些语言？")
    assert quoted == ("paddleocr",)
    assert literal_match_forms(quoted[0]) == ("paddleocr", "paddle ocr")


# ---- 三态判定（present / absent / unknown）----


def test_literal_vet_outcome_three_states() -> None:
    """三态语义：任一命中 present；≥1 term 且全未命中 absent；零 term / 通道失败
    （present=None）= unknown——**unknown 永不判空**。"""
    assert literal_vet_outcome(term_count=2, present=True) == LiteralVetOutcome("present", 2)
    assert literal_vet_outcome(term_count=2, present=False) == LiteralVetOutcome("absent", 2)
    assert literal_vet_outcome(term_count=0, present=False) == LiteralVetOutcome("unknown", 0)
    assert literal_vet_outcome(term_count=1, present=None) == LiteralVetOutcome("unknown", 1)


def test_literal_vet_timeout_constant() -> None:
    """通道短超时 1s（plan §3.1(b) 独立短超时；R49 已知代价）。"""
    assert LITERAL_VET_TIMEOUT_S == pytest.approx(1.0)
