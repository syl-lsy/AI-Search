"""mode 判定 helper 单点（travel 批次 2 第一段——「mode∈{fast,deep} 二值世界」假设收敛）。

背景（travel 批次 2 简报雷区）：全仓 mode 字面比较散布三种写法
（`!= "deep"` / `== "deep"` / `!= "fast"`）——travel 第三值加入后 `!= "deep"` 形态会把
travel 误吞进 fast 分支（resume 路径误入 fast 的 search/kb_only 逻辑等）。本模块把
mode 判定收敛为单点 helper：fast/deep 行为逐字节不变，travel 显式化。

值域（api.md §2.1 v1.66）：`fast | deep | travel` 三值。灰度总闸
`spec.travel.enabled` 缺省 false——关闸期 mode=travel 在 API 边界即 400001（api.md
§2.1；ThreadService 建轮入口消费 `travel_enabled_from_spec`），不达图内。

纯函数零 IO（`travel_enabled_from_spec` 只读入参 Mapping）；快照捕获归调用方
（OQ-11 同源——建轮入口读捕获时点的资产中心快照）。
"""

from collections.abc import Mapping
from typing import Any

MODE_FAST = "fast"
MODE_DEEP = "deep"
MODE_TRAVEL = "travel"
MODE_MIXED = "mixed"

#: 图前首 stage 分叉表（turn_service 图前同步发布 + safety_check pre_route 拒答帧同源：
#: 「首stage_key 按 mode 对齐 TurnRunner 图前发布的 running」）——fast=rewrite / deep=plan
#: / travel=intake（api.md §7.4 travel 序列首段 stage(intake,running)）；mode 未知回落
#: rewrite（与既有 `!= "deep"` 形态对未知值的行为逐字节一致）。
_FIRST_STAGE_KEY_BY_MODE: dict[str, str] = {
    MODE_FAST: "rewrite",
    MODE_DEEP: "plan",
    MODE_TRAVEL: "intake",
}


def normalize_mode(mode: Any) -> str:
    """mode 值归一（None/空串/非字符串 → 空串；其余 str() 原样）。"""
    return str(mode) if mode is not None else ""


def is_fast_mode(mode: Any) -> bool:
    """mode 恰为 fast（替代 `!= "deep"` 误吞形态——travel/未知值均 False）。"""
    return normalize_mode(mode) == MODE_FAST


def is_deep_mode(mode: Any) -> bool:
    """mode 恰为 deep（替代 `== "deep"` 字面比较）。"""
    return normalize_mode(mode) == MODE_DEEP


def is_travel_mode(mode: Any) -> bool:
    """mode 恰为 travel（api.md §2.1 v1.66 第三值，REQ-079/M8/ADR-026）。"""
    return normalize_mode(mode) == MODE_TRAVEL


def first_stage_key_for_mode(mode: Any) -> str:
    """图前首 stage_key：fast=rewrite / deep=plan / travel=intake；未知回落 rewrite。"""
    return _FIRST_STAGE_KEY_BY_MODE.get(normalize_mode(mode), "rewrite")


def travel_enabled_from_spec(spec_payload: Mapping[str, Any] | None) -> bool:
    """灰度总闸纯判定：`spec.travel.enabled` 严格 True 才开。

    - 节缺失/非 Mapping/键缺失/值非 True → False（缺省 false 契约——nacos-config.md
      §3 v1.77「节缺失=合法回落代码内置缺省 enabled=false」）；
    - 字符串形态 "true" 不放行（validator StrictBool 拒收之外的运行期第二道防线，
      safety/vision 严格布尔 kill switch 同口径）。
    """
    if not isinstance(spec_payload, Mapping):
        return False
    section = spec_payload.get(MODE_TRAVEL)
    if not isinstance(section, Mapping):
        return False
    return section.get("enabled") is True
