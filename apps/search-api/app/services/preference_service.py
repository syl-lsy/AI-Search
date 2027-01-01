"""用户偏好服务（travel intake「提问后继续」开关——api.md §9.1/§9.2；OQ-14）。

T5-A 双门链路工单件（钉定书 travel-b5-interface-sheet-20270101.md §四.4 签名逐字；
T5-B preferences 端点按此调用不实现——api→services 正向依赖）：

- ``get_travel_intake_ask_continue``：无行返回 False（缺省关闭**不建行**——
  api.md §9.1 读不写）；**fail-open**：查询异常→False（与 G3 同向——「关闭=一直
  挂起=现状语义」，两单交付时序任意缺省态两序皆安全）；
- ``upsert_travel_intake_ask_continue``：写 pref_key=`travel.intake.ask_continue`、
  pref_value=`{"enabled": <bool>}`（存储键形态——REST 键名 ask_continue_enabled ↔
  存储键 enabled 的固定转换在端点侧，service 收发 bool）；返回写入后现值。

运行态消费面=turn_intakes.expires_at 写入判据（T5-A 挂起路径经 ask_continue_
provider 装配缝供料——ThreadScheduler 构造参数，缺省 None→False 关闭态；集成装配
随 B3 端点批接线）。

service 层范式（BaseService）：构造注入 AsyncSession；**只 flush 不 commit**——
事务边界统一在请求级 get_db（upsert 在请求事务内完成，teardown 统一提交）。
SQL 形态=ORM 单元工作（select with_for_update 行锁→单键合并→单事务；全参数绑定
零拼接——Mimosa 门禁与项目铁律同向）。
"""
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import AgentLog
from app.db.models.preference import (
    PREF_KEY_ASK_CONTINUE,
    PREF_VALUE_ENABLED_KEY,
    UserPreference,
)
from app.services.base import BaseService

__all__ = ["PreferenceService"]


class PreferenceService(BaseService):
    """用户偏好键值服务（首键 travel.intake.ask_continue——「提问后继续」开关）。"""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(db)

    async def get_travel_intake_ask_continue(self, user_id: str) -> bool:
        """「提问后继续」开关读取（§9.1）：无行 False 不建行；fail-open 异常→False。"""
        try:
            row = (
                await self.db.scalars(
                    select(UserPreference).where(
                        UserPreference.user_id == user_id,
                        UserPreference.pref_key == PREF_KEY_ASK_CONTINUE,
                    )
                )
            ).first()
        except Exception as exc:  # noqa: BLE001 —— fail-open（关闭态同向，不阻塞读面）
            AgentLog(
                message=(
                    f"偏好查询异常（fail-open 回落 False）：{type(exc).__name__}"
                ),
                graph="preference_service",
            ).warning()
            return False
        if row is None:
            return False
        value = row.pref_value
        enabled = value.get(PREF_VALUE_ENABLED_KEY) if isinstance(value, dict) else None
        return bool(enabled)

    async def upsert_travel_intake_ask_continue(self, user_id: str, enabled: bool) -> bool:
        """upsert（§9.2）：pref_value=`{"enabled": <bool>}`；返回写入后现值。

        ORM 单元工作形态：唯一键 select with_for_update 行锁 → 无行 INSERT/有行
        单键合并 → 单事务 flush（请求级 get_db 统一提交）——并发 upsert 由行锁
        串行化（后写覆盖前写=upsert 语义）。
        """
        value: dict[str, Any] = {PREF_VALUE_ENABLED_KEY: bool(enabled)}
        row = (
            await self.db.scalars(
                select(UserPreference)
                .where(
                    UserPreference.user_id == user_id,
                    UserPreference.pref_key == PREF_KEY_ASK_CONTINUE,
                )
                .with_for_update()
            )
        ).first()
        if row is None:
            self.db.add(
                UserPreference(
                    user_id=user_id,
                    pref_key=PREF_KEY_ASK_CONTINUE,
                    pref_value=value,
                    updated_at=datetime.now(UTC),
                )
            )
        else:
            row.pref_value = value
            row.updated_at = datetime.now(UTC)
        await self.db.flush()
        return bool(enabled)
