"""memory 域路由（memory-api.md §4.1/§4.2 settings 双端点，P0；M5 批次 1 MB1）。

路由层零业务逻辑：请求校验（pydantic DTO）与依赖注入在本层，开关读写全下沉
MemoryService（§4.1/§4.2）；403001 语义沿 ERROR_MAP（MemoryDisabledException——
写入面确定性拒绝，settings 端点本身不触发：关闭后恰常需要查看与改开关，§4.2）。
响应走 /api/ 统一成功信封（core/middleware/response.py）。

本批 REST 面仅 settings 双端点（P0 其余只读面随 MB3 批次 3、P1 写操作随批次 5
——memory-api.md §4 总表；G3：本路由不触碰 TurnRunner/图节点）。
"""
from typing import Annotated

from fastapi import APIRouter, Depends
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db, get_store
from app.schemas.memory import MemorySettingsResponse, MemorySettingsUpdateRequest
from app.services.memory_service import MemoryService

router = APIRouter(prefix="/api/v1", tags=["memory"])


def get_memory_service(
    db: Annotated[AsyncSession, Depends(get_db)],
    store: Annotated[AsyncPostgresStore, Depends(get_store)],
) -> MemoryService:
    """记忆服务依赖缝（单测经 dependency_overrides 替换；store 单例由 lifespan 钩子
    供给——settings 双端点读 db 辅助表不触 store，但 MemoryService 构造统一注入）。
    """
    return MemoryService(db, store)


@router.get("/memory/settings", response_model=MemorySettingsResponse)
async def get_memory_settings(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemorySettingsResponse:
    """记忆开关查询（memory-api.md §4.1，P0）：读端点不受 memory_enabled 门控
    （关闭后恰常需要查看与改开关）。"""
    return await service.get_settings(user_id)


@router.put("/memory/settings", response_model=MemorySettingsResponse)
async def put_memory_settings(
    payload: MemorySettingsUpdateRequest,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemorySettingsResponse:
    """记忆开关更新（memory-api.md §4.2，P0）：至少一个有效字段否则 400001；
    生效边界=下一轮（OQ-11，进行中轮沿用发起时状态）。"""
    return await service.update_settings(user_id, payload)
