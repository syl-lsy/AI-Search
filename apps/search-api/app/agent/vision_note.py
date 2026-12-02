"""vision_note 成品块构造器（M4 批次 3，REQ-025——F8：注入链不在图内、不在节点）。

TurnRunner 前置步骤（图外）消费 `vision_service.VisionOutcome` 后调用本模块：
**顺序锁=过滤先于包裹**（B15 铁律——先扫原始文本、命中整体丢弃；后转义全量实体化、
防伪造闭标记再开新包裹的绕过面；最后 `<external_content>` 包裹），产出**成品块**
落库（turns.vision_note）并注入 state——四消费点（fast rewrite/deep planner 占位符
通道、synthesis/_user_content、deep writer/_user_section 消息层尾附）只做纯字符串
拼接，零二次处理。

过滤配置经 ctx.spec 快照同款 load_*_config 通道解析（与 turn_service
_sanitize_history_rows 同源——轮内一致、热更不串轮，F10）；机制关（None）直通。
命中即返回空串（整体丢弃，errors[] 留痕 code=`vision_note_blocked` 在 runner 层
统一落——T12 契约三码之一）。

转义（F9）：`html.escape(note, quote=False)` 对 note 全量实体化——非
`</external_content` 闭标记子串替换（&、<、> 全实体化使伪造闭标记
`</external_content>` 再开新包裹的绕过面不可构造：`<` → `&lt;` 后闭标记字面不存在
于块内文本）。
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from typing import Any

from app.agent.external_content import external_content
from app.agent.safety.config import load_content_guard_config
from app.agent.safety.content_guard import scan_text_async

__all__ = ["build_vision_note_block"]

#: 包裹属性（契约面：source/kind 固定值——外部内容隔离标记的观测锚点）
_VISION_NOTE_SOURCE = "vision_note"
_VISION_NOTE_KIND = "image_transcript"


async def build_vision_note_block(note: str, *, spec: Mapping[str, Any] | None) -> str:
    """原始转写文字 → 包裹后成品块（空串入空串出，G3）。

    判定序（顺序锁，T4 变异守卫面——把 scan 挪到 escape/包裹之后该顺序必被击穿）：
    ① 空串入空串出；② 注入过滤（scan_text_async 原始文本，命中→整体丢弃空串）；
    ③ 转义（html.escape quote=False 全量实体化）；④ `<external_content>` 包裹。
    """
    if not note:
        return ""
    guards = load_content_guard_config(spec)
    injection = guards.injection_filter if guards is not None else None
    if injection is not None:
        scan = await scan_text_async(note, injection)
        if scan.hits:
            # 命中即整体丢弃（errors[] vision_note_blocked 在 runner 层统一落；
            # 本模块零日志零 payload 回显——B15 告警纪律）
            return ""
    escaped = html.escape(note, quote=False)
    return external_content(
        escaped, source=_VISION_NOTE_SOURCE, kind=_VISION_NOTE_KIND
    )
