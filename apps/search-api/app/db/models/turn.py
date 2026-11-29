"""turns 表 ORM（data-model.md §1.3，0001 范围 + 0008/0009/0015 增补）。

0005/0006 的增列（incognito/memory_hits）随对应迁移落地，本文件不得提前包含（护栏
见 test_db_models.py）；cancel_reason 已随 0008（REQ-042）、followups 已随 0009
（REQ-046）、query_type 已随 0015（B22 落痕，v1.24）落地。status/枚举列一律 varchar
无 CHECK（§4 规则：避开 PG enum 变更痛苦；取值校验在 schema 层与 service 层）。
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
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
    # 0015_b22_turn_query_type 增列（§1.3 v1.24，B22 落痕）：轮次题型 8 值枚举（与
    # app.agent.state.QueryType 同源）；TurnRunner 终态落库时自 final_state 写入，
    # rewrite 前失败轮为 null；nullable 无索引无 CHECK（§4 enum-varchar 规则）
    query_type: Mapped[str | None] = mapped_column(String(16))
    rewritten_queries: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    answer_md: Mapped[str | None] = mapped_column(Text)  # 流式增量 UPDATE，终态全量写一次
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)  # 提交→done
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
