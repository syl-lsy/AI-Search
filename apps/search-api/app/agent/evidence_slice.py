"""证据切片单一事实源（忠实度提分批 P0-A；方案 plan-faithfulness-alignment-20261223 §2）。

背景：fast 轮 prompt 侧 `_sources_block` 不截 snippet、metadata 侧 `sources_compact`
`[:200]`——两侧切片不同源导致 faithfulness 假阴性（judge 看不到模型实际读到的证据）。
本模块把「切片」（条目集 / 顺序 / 每条字符范围）收敛为一次决策，两侧同吃其产出：

- **同切片、不同编码**：切片由 `clip_evidence` 一次决定；prompt 渲染侧在渲染时对
  原始文本做 `html.escape(quote=True)`（隔离边界硬要求），metadata 侧保留原文
  （judge 无需转义实体，实体化会让字面匹配失真）；
- **先截断后转义**：`snippet_max` / `title_max` / 总闸都在原始字符上计算（与
  `synthesis._build_digest` 先例注释一致），转义实体不计入上限预算；
- **只放宽 metadata 侧，不收紧 prompt 侧**：fast 缺省不新增逐条上限
  （`EVIDENCE_SNIPPET_MAX_CHARS = None`，透传上游 `fuse_rerank` 500 截断面），
  prompt 文本逐字节不变（G3）；metadata 侧改吃同一未截断切片；
- **全轮总闸防御**：`EVIDENCE_TOTAL_MAX_CHARS = 24000`（OQ-03）——绕过上游截断面的
  路径（REQ-017 父轮扩展卡 `turn_service` 行投影）或异常长条目仍受总闸约束；触发时
  按条目序分配预算、缩短尾部条目 snippet，**绝不丢弃条目**（`[n]` 编号不能变），
  被裁条置 `snippet_truncated: true`（metadata 增量键；prompt 渲染不消费该标记）；
- **KB 附件投影（OQ-02）**：`include_attachments=True` 时把条目 `sibling_attachments`
  归一为 `attachments: [{title, content}]`（原文未转义；双空附件不入表）。fast
  `sources_compact` 透出该键，prompt 块形态不变（仍在同一 `<external_content>` 块）。

**依赖方向红线**：本模块纯函数、零业务依赖——不 import 任何节点 / observability /
config_center 模块（只依赖标准库 `collections.abc` / `typing`）。消费方向单向：
`synthesis.py → evidence_slice`、`observability.py → evidence_slice`。本批 deep 节点
不接线（深度轮 prompt/metadata 本就同源，G3 零行为变更锁点）。

**返回记录**（已截断、未转义；渲染与投影各取所需）：
`{ref_no, url, title, snippet, origin, kb_doc_id}`
+ 可选 `attachments: [{title, content}]` + 可选 `snippet_truncated: True`。
`origin` / `kb_doc_id` 供 prompt 渲染器构造 KB/web 包裹属性（`_sources_block`），
metadata 投影（`observability.sources_compact`）不输出这两个键。
"""

from collections.abc import Mapping
from typing import Any

__all__ = [
    "EVIDENCE_SNIPPET_MAX_CHARS",
    "EVIDENCE_TOTAL_MAX_CHARS",
    "clip_evidence",
]

#: fast 逐条 snippet 上限：**不新增**（透传上游 `fuse_rerank.SNIPPET_MAX_CHARS=500`
#: 截断面——新增任何更小上限都会改 prompt 文本，违反 G3 prompt 不变式）
EVIDENCE_SNIPPET_MAX_CHARS: int | None = None

#: 全轮证据文本总闸（OQ-03 用户裁决：24000，prompt 与 metadata 两侧同值）。
#: 纯防御值：按上游界（≤500/条 × 条目数 + 附件 ≤8000）正常轮不触发；触发时按条目
#: 序缩短尾部条目 snippet（不丢条目；[n] 编号不变），被裁条置 `snippet_truncated`。
EVIDENCE_TOTAL_MAX_CHARS: int = 24000


def _text(value: Any) -> str:
    """原字段文本归一（沿既有 `str(item.get(...) or "")` 口径——缺省/假值回落空串）。"""
    return str(value) if value else ""


def _clip(text: str, limit: int | None) -> str:
    """按原始字符截断（先截断后转义——上限语义不计转义实体膨胀）。"""
    if limit is None:
        return text
    return text[: max(0, int(limit))]


def _raw_attachments(item: Mapping[str, Any]) -> list[Any]:
    """条目附件原料：`sibling_attachments`（检索管线）或 `attachments`（切片记录再入）。"""
    raw = item.get("sibling_attachments")
    if raw is None:
        raw = item.get("attachments")
    return raw if isinstance(raw, list) else []


def _clip_attachments(item: Mapping[str, Any]) -> list[dict[str, str]]:
    """附件归一：仅保留 title/content 至少一项非空的 Mapping 附件（双空不占位）。"""
    attachments: list[dict[str, str]] = []
    for raw in _raw_attachments(item):
        if not isinstance(raw, Mapping):
            continue
        title = _text(raw.get("title"))
        content = _text(raw.get("content"))
        if title or content:
            attachments.append({"title": title, "content": content})
    return attachments


def _enforce_total_budget(
    records: list[dict[str, Any]], total_max: int | None
) -> None:
    """总闸预算分配（原地改写记录列表字段；不增删条目）。

    预算口径按条目序先到先得（与 prompt `_sources_block` 序一致）：每条 snippet 从
    剩余预算扣减，不足则截断并置 `snippet_truncated: true`；后续条目预算归零时
    snippet 截为空但条目与 ref_no 保留（[n] 编号不变——不得丢条目）。附件文本不计入
    本预算（上游 merge_dedupe 已有全轮 8000 / 单附件 400 独立闸）。
    """
    if total_max is None:
        return
    total = sum(len(record["snippet"]) for record in records)
    limit = max(0, int(total_max))
    if total <= limit:
        return
    remaining = limit
    for record in records:
        snippet = record["snippet"]
        if len(snippet) <= remaining:
            remaining -= len(snippet)
        else:
            record["snippet"] = snippet[:remaining]
            record["snippet_truncated"] = True
            remaining = 0


def clip_evidence(
    items: Any,
    *,
    ref_no_key: str | None = None,
    snippet_max: int | None = EVIDENCE_SNIPPET_MAX_CHARS,
    title_max: int | None = None,
    include_attachments: bool = False,
    total_max: int | None = EVIDENCE_TOTAL_MAX_CHARS,
) -> list[dict[str, Any]]:
    """证据切片纯函数：条目集/顺序/每条原始字符范围一次决定（未转义）。

    参数：
    - `items`：来源条目序列（非 list/tuple 回落空表；非 Mapping 条目保留占位避免
      位置编号漂移）；
    - `ref_no_key=None`：ref_no 按位置 1..N 生成（fast 口径，与 [n] 引用编号对齐）；
      `ref_no_key="ref_no"`：取条目字段（数值合法才用，否则回落位置编号）；
    - `snippet_max` / `title_max`：逐条上限（原始字符计；`None` 不截断——fast 缺省）；
    - `include_attachments`：是否输出 `attachments: [{title, content}]`（KB 附件，
      仅非空附件入表）；
    - `total_max`：全轮 snippet 总闸（缺省 `EVIDENCE_TOTAL_MAX_CHARS=24000`；
      `None` 关闭）。触发时缩短尾部条目 snippet、不丢条目、被裁条置
      `snippet_truncated: true`；幂等（已裁结果再入不再变化）。

    不修改入参条目；返回全新 dict 记录（切片记录再入亦幂等——供 metadata 投影
    以 `snippet_max=None` 复入）。
    """
    if not isinstance(items, (list, tuple)):
        return []
    records: list[dict[str, Any]] = []
    for index, raw_item in enumerate(items, start=1):
        item: Mapping[str, Any] = raw_item if isinstance(raw_item, Mapping) else {}
        ref_no: Any = index
        if ref_no_key is not None:
            raw_ref = item.get(ref_no_key)
            if isinstance(raw_ref, (int, float)):
                ref_no = int(raw_ref)
        record: dict[str, Any] = {
            "ref_no": ref_no,
            "url": _text(item.get("url")),
            "title": _clip(_text(item.get("title")), title_max),
            "snippet": _clip(_text(item.get("snippet")), snippet_max),
            "origin": item.get("origin"),
            "kb_doc_id": item.get("kb_doc_id"),
        }
        if item.get("snippet_truncated"):
            # 切片记录再入（投影路径）：保留已裁标记（幂等），不因复算丢失
            record["snippet_truncated"] = True
        if include_attachments:
            attachments = _clip_attachments(item)
            if attachments:
                record["attachments"] = attachments
        records.append(record)
    _enforce_total_budget(records, total_max)
    return records
