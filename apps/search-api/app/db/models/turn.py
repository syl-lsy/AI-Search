"""turns 表 ORM（data-model.md §1.3，0001 范围 + 0008/0009/0015/0019/0022 增补）。

0019 的增列 incognito（REQ-036 无痕轮标志，memory-data-model.md §5 v1.2 并入
0019_m5_memory 落地）；0022 的增列 memory_hits（REQ-040，M6 批次 6 MB4——契约
§5 逻辑名 0006 按防误撞钉注取实施号 0022）；cancel_reason 已随 0008（REQ-042）、
followups 已随 0009（REQ-046）、query_type 已随 0015（B22 落痕，v1.24）落地。
status/枚举列一律 varchar 无 CHECK（§4 规则：避开 PG enum 变更痛苦；取值校验在
schema 层与 service 层）。
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Turn(Base):
    """轮次（一次提问→回答的完整生命周期；时间线/错误均为 jsonb 列）。"""

    __tablename__ = "turns"
    __table_args__ = (
        Index("idx_turns_thread_created", "thread_id", "created_at"),
        # 部分索引（0008 形态，REQ-042）：进行中/排队轮裁决（409001 检查/孤儿轮
        # 清理，queued 随 running 同口径）；0001→0008 的 drop+recreate 见迁移文件
        Index(
            "idx_turns_running",
            "thread_id",
            postgresql_where=text("status IN ('pending','running','queued')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("threads.id"))
    user_id: Mapped[uuid.UUID] = mapped_column()  # 裸 uuid（无 FK，随 DDL 契约）
    mode: Mapped[str] = mapped_column(String(8))  # fast|deep
    # 0014_b22_hitl_gate 扩宽 varchar(12)→varchar(24)（§1.3 v1.23 列宽扩容注：
    # 第 8 值 awaiting_approval=18 字符超旧列宽；取值校验在 schema/service 层）
    status: Mapped[str] = mapped_column(String(24), server_default="pending")
    query: Mapped[str] = mapped_column(Text)  # 原始问题（≤2000 字符，api 层校验）
    query_lang: Mapped[str | None] = mapped_column(String(4))  # zh|en（TurnRunner 注入）
    # 轮次题型（0015_b22_turn_query_type / §1.3 v1.24，B22 落痕）：nullable varchar(16)
    # 无索引无 CHECK、不回填——planner/rewrite 产出的题型经 TurnRunner 持久化（评测/
    # 审计面；0015 迁移与模型两侧同型，alembic check 零漂移承载面）
    query_type: Mapped[str | None] = mapped_column(String(16))
    rewritten_queries: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    answer_md: Mapped[str | None] = mapped_column(Text)  # 流式增量 UPDATE，终态全量写一次
    # 附图转写文字（0018_m4_turn_images / §1.3 v1.29，M4 批次 3 REQ-025）：TurnRunner
    # 图外前置步骤经视觉模型全量保真转写的 vision_note **成品块**（注入链——注入过滤/
    # 转义/<external_content> 包裹——在前置步骤完成，落库即包裹后成品）；仅附图且
    # 转写成功非空落值、不回填旧轮、无索引。F4 零重复调用守卫判据=本列已落库即跳过
    # （resume/regenerate/队列晋升重入一律读回不重转写）。
    vision_note: Mapped[str | None] = mapped_column(Text)
    chat_model_key: Mapped[str] = mapped_column(String(16))  # qwen|glm|deepseek（M4 视觉轮 vision）
    model_name: Mapped[str] = mapped_column(String(64))  # Nacos 映射解析结果（trace 可证 A10）
    parent_turn_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("turns.id")
    )  # REQ-017：深度报告后的快速追问
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {code,message,stage_key}
    timing: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    langfuse_trace_id: Mapped[str | None] = mapped_column(String(64))  # session=thread_id
    degraded_reason: Mapped[str | None] = mapped_column(String(16))  # M2 起写入
    # user|superseded|rolled_back（0008（REQ-042））；仅 status=canceled 时非空——
    # 取消不是 error，不复用 error 列语义（§1.3 104 行）
    cancel_reason: Mapped[str | None] = mapped_column(String(16))
    # 后续提问建议 string[]（0009（REQ-046）/§1.3）：TurnRunner 图外钩子在 done 后异步
    # 回填（ADR-011）；nullable 无默认无索引——未生成/失败/超时放弃轮恒 null
    followups: Mapped[list[Any] | None] = mapped_column(JSONB)
    # 无痕轮标志（0019_m5_memory / memory-data-model.md §5 v1.2，REQ-036）：轮次创建
    # 时随请求持久化——记忆注入/显式写入全停、抽取输入排除的唯一门控依据（ADR-M4，
    # 门控矩阵 memory-api.md §0a）。消费面：TurnRunner 门控（MB2）、抽取输入过滤（MB4）。
    incognito: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # 记忆命中投影（0022_m6_memory_p1 / memory-data-model.md §5 v1.1，REQ-040）：
    # 内容 {"profile_used": bool, "items": [{memory_id, text_head(≤80 chars), category,
    # channel, score}][, "truncated": true]}——TurnRunner 注入完成即写一次（不再变化），
    # 终态 GET /turns/{id} memory_hits 字段返回（api.md §2.5）；无痕轮恒
    # {"profile_used": false, "items": []}；存量轮保持 '{}' 缺省（投影侧归一空形态）。
    memory_hits: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'")
    )
    # travel 域卡独立列（0026_travel_domain_cards / 钉定书 §一 travel-OQ-16 定案）：
    # 内容=按域键对象 map {"transport": {…}, "hotel": {…}, "attraction": {…},
    # "dining": {…}}（与 state 键 travel_domain_cards 的 list 形态有意不同——map 承接
    # 按域单键更新语义，批次 5 读侧注入时 map→list 转换）；nullable、无 default、
    # 零回填、零索引（未跑 travel 轮恒 null）；写侧=tools/travel/persist.py
    # persist_domain_card（TravelExpertGate 落盘即持久化消费面）。
    travel_domain_cards: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)  # 提交→done
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
