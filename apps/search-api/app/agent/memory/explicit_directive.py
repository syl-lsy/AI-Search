"""显式「记住…」指令超长的确定性作废判定（PRD A15③ / memory-api.md §3.1）。

**为什么需要 query 侧判定**（2026-12-06 A15③ 根因定界，M5 退出门批后工单）：
「>500 字符指令作废」此前全权依赖 light 模型把要记住的内容照录进
`memory_directive.text`，再由 `memory_service.save_explicit` 长度门拦截。本地 4B 模型
对超长指令无法数清字符数，三种失稳形态均真链实证：

1. **整段照录**——输出 token ~6×（620 vs ~100），单调用 30~60s；线程历史在场时撞
   `fast.llm_timeout_s=60` → 传输/机制兜底（rewritten_queries 退化为原文复制），
   rewrite +50s，整轮 500301 超时 failed（A15③「不改轮」不成立）；
2. **截短照录**——717 字符散文体指令被截成 210 字符句界前缀，**小于 500 被误写入**
   store（A15③「作废」不成立，基线潜伏缺陷）；
3. **概括改写**——提示词引导「超长填 null」后模型改写为 21~161 字符摘要，同样被误写入。

即：模型输出不能作为作废与否的来源。本模块提供零 LLM 的 query 侧判定，供 rewrite /
planner 两处：①提示词追加固定系统注（告知指令已作废、`memory_directive` 填 null——
消除照录的输出膨胀；模型不遵从也无碍）；②节点丢弃模型仍产出的 `memory_directive`
（不写 state → TurnRunner 零 `save_explicit` 调用）。

**判定规则**（上界规则，只作废不放行）：取 query 中**最后一个**「记住」触发词，其后
文本长度 > 500 即判超长。要记住的内容紧跟触发词，故「其后文本」是内容长度的上界——
内容 >500 必然命中（无误放行）。已知边界（规则取舍，非缺陷）：触发词之后的**真实
问题本身**很长（使尾部合计 >500）而要记住的内容很短时，该指令会被一并作废——方向为
「少写一条记忆」而非「写入垃圾记忆」，且无任何反馈面（与契约作废语义同形）。query
原文逐字节进提示词，本模块不做任何剥离/截断——改写主语义不受影响。

纯函数边界：零 IO / 零 LLM / 零全局态。
"""

import re

from app.agent.state import EXPLICIT_DIRECTIVE_MAX_CHARS

__all__ = [
    "DIRECTIVE_OVERFLOW_NOTE",
    "directive_tail_overflow",
    "has_directive_overflow",
]

#: 触发词：祈使「记住」（可带礼貌/强调前缀与「一下」、尾随一个分隔符）。非祈使用法
#: （「怎么记住单词」「记住了吗」）不触发作废的放行风险——本规则只在模型产出了
#: memory_directive 时才生效（无指令轮零影响）。
_TRIGGER_RE = re.compile(r"(?:请|帮我|麻烦|务必|一定要)?记住(?:一下)?[：:，,]?")

#: 超长轮提示词尾部追加的固定系统注（代码常量，零用户文本回显；非超长轮零追加）。
DIRECTIVE_OVERFLOW_NOTE = (
    "\n\n【系统注入，非用户输入】本问中的显式记忆指令超长，已由系统作废："
    "memory_directive 必须填 null，不要照录、截取或概括要记住的内容；"
    "其余字段照常针对用户的实际问题输出。"
)


def directive_tail_overflow(query: str) -> int | None:
    """最后一个「记住」触发词之后的文本长度；≤500（或无触发词）返回 None。"""
    last: re.Match[str] | None = None
    for match in _TRIGGER_RE.finditer(query):
        last = match
    if last is None:
        return None
    tail = len(query) - last.end()
    return tail if tail > EXPLICIT_DIRECTIVE_MAX_CHARS else None


def has_directive_overflow(query: str) -> bool:
    """query 是否含超长显式记忆指令（`directive_tail_overflow` 的布尔形态）。"""
    return directive_tail_overflow(query) is not None
