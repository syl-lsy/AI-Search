"""污染防护过滤（D8——过滤点=assemble_judging_input，产品链路零改动）。

- 块名单 benchmark_blocklist.json 入 git（HF 数据集页 + 各基准官方仓库的
  host/路径前缀）；文件缺位 → 空名单=不过滤；
- `filter_retrieval_context(context, blocklist)`：前缀匹配剔除（url 面命中），
  返回 (kept, hits)——命中记录由 capture.assemble_judging_input 写入
  JudgingInput.contamination_hits（eval_items.meta.contamination 载体形状）；
- 量化门（make eval-contam 20 题）归 s4；题面禁入静态测试见
  test_eval_contamination.py（D8 防线 1）。
"""

import json
from pathlib import Path
from typing import Any

#: 块名单文件（与 judge_models.json 同目录入 git）
BLOCKLIST_FILENAME = "benchmark_blocklist.json"


def load_blocklist(path: Path | None = None) -> list[str]:
    """读块名单（host/路径前缀列表；文件缺位 → 空名单=不过滤）。"""
    target = path or Path(__file__).resolve().parent / BLOCKLIST_FILENAME
    if not target.exists():
        return []
    data = json.loads(target.read_text(encoding="utf-8"))
    return [str(entry) for entry in data.get("blocked_prefixes", [])]


def filter_retrieval_context(
    context: list[Any], blocklist: list[str]
) -> tuple[list[Any], list[str]]:
    """装配层过滤：retrieval_context 条目 url 命中块名单前缀 → 剔除。

    无 url 的文本条目不过滤（文本语义面由 s3 judge 残余精判兜）。返回
    (kept_entries, hit_urls)——hit_urls 按命中顺序去重。
    """
    kept: list[Any] = []
    hits: list[str] = []
    for entry in context:
        url = entry.get("url") if isinstance(entry, dict) else None
        if url and any(url.startswith(prefix) for prefix in blocklist):
            if url not in hits:
                hits.append(url)
            continue
        kept.append(entry)
    return kept, hits
