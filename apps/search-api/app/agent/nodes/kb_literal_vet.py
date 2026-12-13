"""专名探测纯函数（REQ-071 A 段：门判定器专名字面验证腿的探测面）。

契约锚点：
- plan-kb-retrieval-relevance-20261204 §3.1(a) 四规则（R1 内部连字符 / R2 内部驼峰 /
  R3 字母数字混合专名 / R4 中英文引号/书名号包裹 token）；**零 LLM 零 IO 纯函数**；
- nacos-config.md §3 `hitl.literal_vet`（v1.59）：`enabled` 严格布尔缺省 false、
  `stoplist` 字符串数组（元素 2~64）与代码常量停用词表**并集**、Nacos 削不掉代码
  种子；判定语义=该子问题探测出的**全部**专名 term 在语料中字面全缺席才判空；
- data-model.md §1.20（v1.32）：`literal_vet` ∈ present|absent|unknown、
  `term_count` int（**不落 term 原文**）；unknown=零 term/通道失败/超时，**不判空**
  （安全侧——「检索失败不是零命中」，plan §4.0 原则 3）。

实现取舍（随批记录，与计划原文的差异均取保守方向）：
1. **R1 连字符链**：计划正则 `\\b[A-Za-z0-9]{2,}-[A-Za-z0-9]{2,}\\b` 对多元复合词
   （`state-of-the-art`）会切成重叠二元组，停用词无法按整词抑制。本实现先按极大
   连字符链切分，链整体命中停用词表时**整链压制**；未命中时输出相邻二元组（与
   计划正则的正例逐字一致：`AI-Geo` → `ai-geo`；`DeepSeek-R1-Distill` →
   `deepseek-r1` / `r1-distill`，任一子对命中即 present 面）。
2. **R2/R3 不穿透连字符链**：链本身产出二元组时（「专名链」），链内的驼峰/字母
   数字片段不再单独成 term——避免 `DeepSeek-R1` 的片段 `R1` 在语料里独立出现时
   造成假 present（逃过字面腿）。
3. **不依赖 `\\b`**：Unicode 词边界把中文字符视为 word char，`使用Qwen3模型` 会
   被 `\\b` 阻断；改用 ASCII 字母数字显式前后视。
4. **匹配形三向派生（修复轮 4.5 补空格形）**：原形（连字符保留）+ 空格形 + 压扁形
   （连字符/空格删除）。空格形覆盖「题面连字符/驼峰写、语料空格写」——`deep-learning`
   → `deep learning`、`DeepLearning` → `deep learning`（多级链未被停用词压制时
   `state-of-the-art` → `state of the art`）。**只修这一向**：题面空格形（`AI Geo`）
   仍走零 term → unknown 的保守 fail-safe，不做空格形探测（R1~R4 探测面不动）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "LITERAL_VET_TIMEOUT_S",
    "LiteralVetOutcome",
    "STEP1_ASCII_MIN_LEN",
    "STEP1_ASCII_RE",
    "ascii_form_pattern",
    "entry_haystack",
    "extract_proper_terms",
    "is_ascii_term",
    "literal_entry_hits",
    "literal_match_forms",
    "literal_vet_outcome",
]

#: 字面条通道短超时（plan §3.1(b)：独立短超时 1s——超时即 unknown 不判空；
#: R49 已知代价，26k chunk 量级 ILIKE 为数十 ms 级）
LITERAL_VET_TIMEOUT_S: float = 1.0

#: 代码常量停用词表（plan §3.1(a) 误伤面评估第一道缓解；起步 ~30 条）。
#: 只压「语料大概率以中文表述」的拉丁连字符复合词——命中即整链不产 term。
#: 与 Nacos `hitl.literal_vet.stoplist` **并集**：运营可扩充，削不掉本种子。
_LITERAL_VET_STOPWORDS: frozenset[str] = frozenset(
    {
        # 训练/样本范式（语料常写中文：微调 / 零样本 / 少样本）
        "fine-tuning",
        "fine-tune",
        "pre-training",
        "pre-trained",
        "zero-shot",
        "few-shot",
        "one-shot",
        "prompt-engineering",
        "chain-of-thought",
        "in-context",
        "in-context-learning",
        # 通用技术复合词
        "state-of-the-art",
        "end-to-end",
        "real-time",
        "open-source",
        "large-scale",
        "high-quality",
        "low-latency",
        "user-friendly",
        "cost-effective",
        "well-known",
        "up-to-date",
        "long-term",
        "short-term",
        # 架构/条件复合词（「X-based / 多轮 / 多智能体」中文表述在语料中占优）
        "rag-based",
        "llm-based",
        "gpu-based",
        "cpu-based",
        "model-based",
        "vector-based",
        "keyword-based",
        "retrieval-augmented",
        "retrieval-augmented-generation",
        "self-attention",
        "cross-attention",
        "multi-turn",
        "single-turn",
        "multi-agent",
        "tool-calling",
        "function-calling",
        # 商业/媒体渠道类
        "e-commerce",
        "text-to-speech",
        "speech-to-text",
        "text-to-image",
        "on-premise",
        "on-premises",
    }
)

#: R1 极大连字符链（两侧为 ASCII 字母数字，链内 ≥1 连字符，每段非空）
_CHAIN_RE = re.compile(r"(?<![A-Za-z0-9-])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+(?![A-Za-z0-9-])")

#: R2 内部驼峰（`DeepSeek` / `PaddleOCR`；全小写/全大写不触发）
_CAMEL_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z][a-z]+[A-Z][A-Za-z0-9]+(?![A-Za-z0-9])")

#: R3 字母数字混合专名（`A200` / `GPT-4` / `Qwen3`；纯数字/版本号不触发）
_ALNUM_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]{1,10}-?\d{1,5}[A-Za-z]{0,4}(?![A-Za-z0-9])"
)

#: 匹配形空格形派生用的驼峰边界（`DeepLearning` → `Deep Learning` /
#: 匹配形空格形派生用的驼峰边界（`DeepLearning` → `Deep Learning` /
#: `PaddleOCR` → `Paddle OCR`；**P2-1 修复轮：入参需保留原大小写**——提取侧 term
#: 现携带原形，纯归一形入参也能用，但驼峰边界不可恢复）。第三条 = 字母↔数字交界
#: （P2-2：`Qwen3` → `Qwen 3` / `GPT4` → `GPT 4` / `Python3` → `Python 3`；要求
#: 交界前**至少两个字母**——`r1`/`A200` 这类单字母+数字片段不产空格形，避免
#: `deepseek-r 1` 之类噪声形）。
_CAMEL_SPACE_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z]{2})(?=\d)"
)

#: R4 引号/书名号包裹 token（引号间无空白，长度 2~64——不吞英文缩写）
_QUOTED_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"「([^「」\s]{2,64})」"),
    re.compile(r"『([^『』\s]{2,64})』"),
    re.compile(r"《([^《》\s]{2,64})》"),
    re.compile(r"“([^“”\s]{2,64})”"),
    re.compile(r"‘([^‘’\s]{2,64})’"),
    re.compile(r'"([^"\s]{2,64})"'),
    re.compile(r"'([^'\s]{2,64})'"),
)

#: 停用词元素长度窗（nacos-config.md §3 v1.59 校验规则：2~64；运行面第二道防线）
_STOPWORD_MIN_LEN = 2
_STOPWORD_MAX_LEN = 64


@dataclass(frozen=True)
class LiteralVetOutcome:
    """单子问题字面验证结果（hits_summary[].literal_vet? / term_count? 投影源）。

    state ∈ `present | absent | unknown`；term_count=该子问题探测到的专名 term 数
    （**不落 term 原文**）。absent 才参与「该子问题视同空」判定（与 noise_floor 为
    OR 关系）；unknown 永不判空（plan §3.1(c)）。
    """

    state: str
    term_count: int


def _normalize(value: str) -> str:
    """NFKC 后 casefold（契约归一化口径）；首尾空白剥离。"""
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _normalize_stopwords(stoplist: Sequence[str]) -> frozenset[str]:
    """停用词并集（代码种子 ∪ Nacos 扩充）；畸形元素运行面忽略（validator 之外
    的第二道防线——非 str/长度越界一律丢弃，不炸探测）。"""
    extra = {
        _normalize(item)
        for item in stoplist
        if isinstance(item, str)
        and _STOPWORD_MIN_LEN <= len(item) <= _STOPWORD_MAX_LEN
    }
    extra.discard("")
    return _LITERAL_VET_STOPWORDS | extra


class _Term(str):
    """归一化专名 term（值=NFKC+casefold 形）+ 保留原大小写形态（`original`）。

    str 子类 = 既有调用面零改动（相等/len/序列化/去重皆按归一形）；仅
    `literal_match_forms` 读 `original` 派生驼峰/字母数字空格形——**P2-1 根因**：
    `extract_proper_terms` 原先返回前已 casefold，`PaddleOCR` 的驼峰边界在
    `literal_match_forms` 里不可恢复，空格形永不命中。
    """

    original: str

    def __new__(cls, normalized: str, original: str) -> "_Term":
        instance = super().__new__(cls, normalized)
        instance.original = original
        return instance


def literal_match_forms(term: str) -> tuple[str, ...]:
    """term → 匹配形（原形 + 空格形派生组合 + 压扁形，NFKC+casefold 后去重保序）。

    - 原形：term 自身归一形；
    - 空格形：连字符转空格（`deep-learning` → `deep learning`）+ 驼峰边界插空格
      （`DeepLearning` → `deep learning`）+ 字母↔数字交界插空格（`Qwen3` →
      `qwen 3`；P2-2）——库内常以空格拼写专名（`Redis GEO` / `Deep Learning`），
      **两向都保留**（`DeepSeek-R1` 同时探 `deepseek r1` 与 `deep seek r1`）；
    - 压扁形：连字符/空格删除（`deep-learning` → `deeplearning`）；
    - 提取侧 term 携带原大小写（`_Term.original`）时按原形派生，纯归一形入参
      也能用（驼峰边界已不可恢复——保守方向，不多产形）；
    - 返回形一律 NFKC+casefold（SQL ILIKE 大小写不敏感，语义等价）。
    """
    raw_original = getattr(term, "original", None)
    original = (
        raw_original
        if isinstance(raw_original, str) and raw_original
        else str(term)
    )
    camel_spaced = _CAMEL_SPACE_RE.sub(" ", original)
    candidates = (
        original,
        original.replace("-", " "),  # 仅连字符→空格（驼峰保留）
        camel_spaced,  # 仅驼峰/字母数字交界→空格（连字符保留）
        camel_spaced.replace("-", " "),  # 两向都展开
        re.sub(r"[-\s]+", "", original),  # 压扁
    )
    forms: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = _normalize(candidate)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        forms.append(normalized)
    return tuple(forms)


def _chain_candidates(
    text: str, stopwords: frozenset[str]
) -> tuple[list[tuple[int, str, str]], list[tuple[int, int]]]:
    """R1：极大连字符链 → 相邻二元组 term + 「专名链」保护区间（R2/R3 不穿透）。

    候选元组 = (offset, 归一形, 原大小写形态)——原形供 `literal_match_forms` 派生
    空格形（P2-1：`DeepSeek-R1` 的驼峰边界在 casefold 后不可恢复）。
    """
    terms: list[tuple[int, str, str]] = []
    protected: list[tuple[int, int]] = []
    for match in _CHAIN_RE.finditer(text):
        chain = match.group(0)
        if _normalize(chain) in stopwords:
            # 整链被停用：不产 term，也不设保护区（链内无专名语义可救）
            continue
        segments = chain.split("-")
        pairs = [
            (segments[i], segments[i + 1])
            for i in range(len(segments) - 1)
            if len(segments[i]) >= 2 and len(segments[i + 1]) >= 2
        ]
        if not pairs:
            continue  # 如 GPT-4（单字母段）——交给 R3 整段识别
        protected.append((match.start(), match.end()))
        for left, right in pairs:
            surface = f"{left}-{right}"
            offset = text.find(surface, match.start(), match.end())
            terms.append(
                (offset if offset >= 0 else match.start(), _normalize(surface), surface)
            )
    return terms, protected


def _inside(span: tuple[int, int], protected: Sequence[tuple[int, int]]) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in protected)


def extract_proper_terms(text: str, *, stoplist: Sequence[str] = ()) -> tuple[str, ...]:
    """从文本探测专名 term（四规则 + 停用词并集；零 LLM 零 IO 纯函数）。

    - 只看传入文本（**调用方按子问题逐条传入**——原问题 term 不并入子问题，OQ-2）；
    - 归一化 NFKC + casefold、去重保首次出现序；长度 <2 的 token 丢弃；
    - 返回元素是 str 子类 `_Term`：**值=归一形**（契约面不变），另带原大小写形态
      `original` 供匹配形派生（P2-1——驼峰/字母数字空格形需要原形）；
    - 中文无引号专名不做通用探测（已知盲区，R4 仅覆盖显式引号包裹）。
    """
    normalized_text = unicodedata.normalize("NFKC", text)
    stopwords = _normalize_stopwords(stoplist)

    candidates: list[tuple[int, str, str]] = []
    chain_terms, protected = _chain_candidates(normalized_text, stopwords)
    candidates.extend(chain_terms)

    # R2 内部驼峰 / R3 字母数字混合——不穿透「专名链」保护区
    for regex in (_CAMEL_RE, _ALNUM_RE):
        for match in regex.finditer(normalized_text):
            if _inside((match.start(), match.end()), protected):
                continue
            candidates.append(
                (match.start(), _normalize(match.group(0)), match.group(0))
            )

    # R4 引号/书名号包裹
    for regex in _QUOTED_RES:
        for match in regex.finditer(normalized_text):
            candidates.append(
                (match.start(1), _normalize(match.group(1)), match.group(1))
            )

    candidates.sort(key=lambda item: item[0])
    terms: list[_Term] = []
    seen: set[str] = set()
    for _, term, original in candidates:
        if len(term) < _STOPWORD_MIN_LEN or term in stopwords or term in seen:
            continue
        seen.add(term)
        terms.append(_Term(term, original))
    return tuple(terms)


def literal_vet_outcome(*, term_count: int, present: bool | None) -> LiteralVetOutcome:
    """三态判定（纯函数）：零 term / 通道失败（present=None）→ unknown（**永不判空**）；
    任一命中 → present；≥1 term 且全未命中 → absent。"""
    if term_count <= 0 or present is None:
        return LiteralVetOutcome("unknown", max(term_count, 0))
    return LiteralVetOutcome("present" if present else "absent", term_count)


# ---------------------------------------------------------------------------
# 片段级字面命中共享积木（REQ-074 W3 从 kb_gate.py 迁入——kb_gate 与 merge_dedupe
# 两消费面共用单一事实源；本模块为叶子模块，反向 import 会成环）
# 原位与语义零变更（评审 P1-1 硬化口径原样搬移，见下方各 docstring）。
# ---------------------------------------------------------------------------

#: step1 片段级字面命中的 ASCII term 最短长度（≤3 字符 ASCII term 不参与——
#: 评审 P1-1：「AI」类短缩写对 said/main 等无关文本的假阳性面过大）
STEP1_ASCII_MIN_LEN = 4
#: 纯 ASCII 字母数字 term 判据（含常见复合分隔符；命中走整词边界）
STEP1_ASCII_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\- ]*\Z")


def entry_haystack(entry: Any) -> str:
    """条目匹配文本（content + title + heading_path 联结）——供 step1 字面命中与
    W3 literal_boost 融合段逐条目判定（单一事实源）。"""
    parts = [str(entry.get("content") or ""), str(entry.get("title") or "")]
    heading = entry.get("heading_path")
    if isinstance(heading, (list, tuple)):
        parts.append(" > ".join(str(seg) for seg in heading))
    return " ".join(parts)


def is_ascii_term(term: str) -> bool:
    """纯 ASCII 字母数字形态 term（走整词边界 + 最短长度门槛）。"""
    return bool(STEP1_ASCII_RE.match(term))


def ascii_form_pattern(form: str) -> "re.Pattern[str]":
    """ASCII 匹配形的整词边界正则（边界=ASCII 字母数字；`said`/`main` 内 `ai`
    不命中）。"""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(form)}(?![A-Za-z0-9])")


def literal_entry_hits(
    terms: Sequence[str], entries: Sequence[Any]
) -> list[bool]:
    """逐条目片段级字面命中（REQ-074 W3 重构——原「拼接后单 bool」改逐条目 bool；
    命中面口径不变：词边界 + 最短 4 字符 ASCII 门槛 + NFKC+casefold + 匹配形派生）。

    返回与 `entries` 等长的 bool 列表（第 i 项=第 i 条目的命中态）；消费侧按
    任一条目命中接线（gate zones step1 = any()；W3 融合段 = 逐条目消费做
    demote/drop）。零 term / 零条目 → 全 False（miss 语义与单 bool 形一致）。
    纯函数零 LLM 零 IO（REQ-071「判定零 LLM」纪律同族）。
    """
    hits = [False] * len(entries)
    if not terms or not entries:
        return hits
    # P3-3（修复轮）：匹配形与整词边界正则**每 term 每形只编译/派生一次**复用——
    # 原实现把 ascii_form_pattern(form) 放在「逐条目×逐形」双层循环内重复 compile。
    prepared_patterns: list[tuple["re.Pattern[str]", ...]] = []
    prepared_substrings: list[tuple[str, ...]] = []
    for term in terms:
        stripped = str(term).strip()
        if not stripped:
            continue
        ascii_term = is_ascii_term(stripped)
        if ascii_term and len(stripped) < STEP1_ASCII_MIN_LEN:
            continue  # 短 ASCII term 不参与（假阳性面过大）
        forms = tuple(form for form in literal_match_forms(stripped) if form)
        if not forms:
            continue
        if ascii_term:
            prepared_patterns.append(tuple(ascii_form_pattern(form) for form in forms))
        else:
            prepared_substrings.append(forms)
    if not prepared_patterns and not prepared_substrings:
        return hits
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            continue
        haystack = unicodedata.normalize("NFKC", entry_haystack(entry)).casefold()
        if not haystack.strip():
            continue
        # 命中=任一 term 的任一匹配形命中（词边界 ASCII / 子串中文）——或运算形态，
        # 与逐 term×逐形循环的短路语义等价（行为零变化）
        hit = any(
            pattern.search(haystack)
            for patterns in prepared_patterns
            for pattern in patterns
        )
        if not hit:
            hit = any(
                form in haystack for forms in prepared_substrings for form in forms
            )
        hits[index] = hit
    return hits
