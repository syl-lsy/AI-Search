"""state errors[] → 安全诊断聚合投影（D4：done 载荷可选键 diagnostics 与 REST
§2.5 errors 可选数组的两侧共享实现）。

归一规则（规格 D4 定案）：
- 轮内诊断条目两种形态映射——`{stage, reason}` → `code=reason`；
  `{code, detail}` → `code` + `detail.stage`；
- 白名单只透传 `code` / `stage` 两键：detail/url/source/kind/dropped 一律不出
  （deep_supplement.py 条目带完整 URL——防泄漏的关键面）；
- code 正则守卫 `^[a-z0-9_]{1,64}$`，不合置 `unknown`；
- 同 `(code, stage)` 聚合计数；上限 ≤50 项（超出截断，首现序）；无诊断 → 空列表
  （发射侧不带键、REST 侧 errors 键省略——键可省口径，不置空数组）。
"""

import re
from collections.abc import Mapping
from typing import Any

_DIAGNOSTIC_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")

#: 单轮诊断聚合条目上限（超出截断——防病态轮撑爆 done 载荷/REST 响应；D4 ≤50）
MAX_DIAGNOSTIC_ENTRIES = 50


def _guard_code(raw: Any) -> str:
    """code 白名单正则守卫（不合置 unknown——不封闭枚举，仅形态约束）。"""
    if isinstance(raw, str) and _DIAGNOSTIC_CODE_RE.match(raw):
        return raw
    return "unknown"


def _entry_code_stage(entry: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """单条目 → (code, stage) 归一（形态一优先 reason，形态二走 code+detail.stage）。"""
    reason = entry.get("reason")
    if isinstance(reason, str):
        stage = entry.get("stage")
        return _guard_code(reason), stage if isinstance(stage, str) else None
    code = entry.get("code")
    if isinstance(code, str):
        detail = entry.get("detail")
        stage = detail.get("stage") if isinstance(detail, Mapping) else None
        return _guard_code(code), stage if isinstance(stage, str) else None
    return None


def aggregate_diagnostics(entries: Any) -> list[dict[str, Any]]:
    """轮内 errors[] 条目 → 安全诊断聚合（发射侧 done.diagnostics 载荷形态）。

    非 list 输入与非 dict 条目防御跳过；缺 code/reason 的条目不静默丢——code 守卫
    置 unknown、stage 仍可透传；首现序聚合计数，≤50 截断。
    """
    if not isinstance(entries, list):
        return []
    counts: dict[tuple[str, str | None], int] = {}
    order: list[tuple[str, str | None]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        pair = _entry_code_stage(entry)
        if pair is None:
            stage = entry.get("stage")
            pair = ("unknown", stage if isinstance(stage, str) else None)
        if pair not in counts:
            order.append(pair)
        counts[pair] = counts.get(pair, 0) + 1
    result = [
        {"code": code, "stage": stage, "count": counts[(code, stage)]}
        for code, stage in order
    ]
    return result[:MAX_DIAGNOSTIC_ENTRIES]


def rebuild_errors(diagnostics: Any) -> list[dict[str, Any]]:
    """done 载荷 diagnostics（安全聚合形态）→ REST errors[]（防御性重建，§2.5）。

    历史/畸形载荷防御：逐条重守卫（code 正则置 unknown / 白名单两键 / count
    须 int≥1 否则剔除条目），上限同 50；None/非 list → 空（errors 键省略）。
    """
    if not isinstance(diagnostics, list):
        return []
    result: list[dict[str, Any]] = []
    for entry in diagnostics:
        if not isinstance(entry, Mapping):
            continue
        count = entry.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            continue
        stage = entry.get("stage")
        result.append(
            {
                "code": _guard_code(entry.get("code")),
                "stage": stage if isinstance(stage, str) else None,
                "count": count,
            }
        )
        if len(result) >= MAX_DIAGNOSTIC_ENTRIES:
            break
    return result
