"""检索集合运算（D7——deterministic_prefilter 三集合零 LLM 先筛；judge 只精判残余）。

**比对键 canonical 实现注（D7 钉字面）**：引用与期望两侧的比对键一律取
`kb:<kb_doc_id>`（KB 来源，文档身份主键）或 `url:<host>/<path>`（web 来源，
scheme 剥离、query/fragment 剥离、host 小写、path 原样保留大小写）——**title 永
不作键**（「title 相同不同文档不得命中」反例由 test_sets.py 锁死）。键归一是
字符串级精确比较（零模糊匹配）——模糊语义残余（同文档多路径/转写差异）交 s3
judge_contextual_relevancy 精判（集合打底 + judge 残余，D6 次数表）。

三集合语义：hits=cited∩expected（命中文档）；missed=expected−cited（漏检——
检索信噪比扣分面）；extra=cited−expected（多余来源——信噪污染面）。三集合互斥、
并集覆盖并集全集。
"""

from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

#: KB 来源键前缀（kb_doc_id 文档身份主键）
_KB_PREFIX = "kb:"
#: web 来源键前缀（host/path 归一）
_URL_PREFIX = "url:"


def _url_key(url: str) -> str:
    """web 键归一：scheme 剥离 + host 小写 + path 原样 + query/fragment 剥离。"""
    parts = urlsplit(url.strip())
    host = (parts.netloc or "").lower()
    path = parts.path or "/"
    return f"{_URL_PREFIX}{host}{path}"


def build_citation_keys(entries: Iterable[Mapping]) -> set[str]:
    """来源条目 → 比对键集合（kb_doc_id 优先；url 归一兜底；title 永不作键）。"""
    keys: set[str] = set()
    for entry in entries:
        doc_id = entry.get("kb_doc_id")
        if isinstance(doc_id, str) and doc_id.strip():
            keys.add(f"{_KB_PREFIX}{doc_id.strip()}")
            continue
        url = entry.get("url")
        if isinstance(url, str) and url.strip():
            keys.add(_url_key(url))
        # 两者皆缺（畸形条目）：不产键——残余交 judge 面，不硬凑
    return keys


def deterministic_prefilter(
    cited_keys: set[str], expected_keys: set[str]
) -> tuple[set[str], set[str], set[str]]:
    """三集合零 LLM 先筛：返回 (hits, missed, extra)——互斥、覆盖并集全集。"""
    hits = cited_keys & expected_keys
    missed = expected_keys - cited_keys
    extra = cited_keys - expected_keys
    return hits, missed, extra
