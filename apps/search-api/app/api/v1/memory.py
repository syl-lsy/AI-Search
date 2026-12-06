"""memory 域路由（memory-api.md §4 P0 管理面；M5 批次 1 settings 双端点 + 批次 3
管理面 P0 只读三端点）。

路由层零业务逻辑：请求校验（pydantic DTO / Query 通道 / 枚举值域）与依赖注入在本
层，全部下沉 MemoryService（§4.1~4.4/§4.10）；403001 语义沿 ERROR_MAP
（MemoryDisabledException——写入面确定性拒绝，读端点与 settings 不触发：关闭后恰常
需要查看、改开关与清理，§4.2/§0a）；响应走 /api/ 统一成功信封
（core/middleware/response.py）。

P0 面（本路由文件全部内容）：settings GET/PUT（批次 1）+ items 列表（§4.3）/ items
单条（§4.4）/ profile 查看（§4.10）（批次 3）。**P1 十端点零触碰**（POST/PATCH/
DELETE items、clear/export、PUT profile、extraction jobs ×3、restore、conflicts ×2
——§4 总表，随批次 5；路由表断言见 test_memory_admin_api）。

user 隔离（REQ-011）：user_id 服务端隐式注入（get_current_user 默认用户）；条目/
profile 的归属隔离由 store namespace 第二元承载（service 层强制全带前缀——不存在
或跨用户一律 404001 同形，不泄漏存在性）。
"""
from typing import Annotated, get_args

from fastapi import APIRouter, Depends, Query
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db, get_store
from app.exception import BadRequestException
from app.schemas.memory import (
    MemoryCategory,
    MemoryItem,
    MemoryItemListResponse,
    MemoryOrigin,
    MemoryProfileResponse,
    MemorySettingsResponse,
    MemorySettingsUpdateRequest,
    MemoryValidity,
)
from app.services.memory_service import MemoryService

router = APIRouter(prefix="/api/v1", tags=["memory"])

# ---- 查询参数值域（§4.3 参数面；枚举单源=schemas Literal——get_args 防漂移） ----

#: category 七值（§3.2）
_CATEGORY_VALUES = frozenset(get_args(MemoryCategory))
#: origin 四值（§3.2）
_ORIGIN_VALUES = frozenset(get_args(MemoryOrigin))
#: validity 查询值域 = 条目五态（§3.2 四态 + pending_review）+ archived（v1.5 虚拟
#: 态，§4.4 归档表联表）+ all（取全部 store 状态）
_VALIDITY_VALUES = frozenset(get_args(MemoryValidity)) | {"archived", "all"}

#: limit 上限（memory-api.md:10「方法集约定沿用 api.md §0」→ api.md:16「分页统一
#: limit（默认 50，上限 200）」——家族约定单源；kb 导入任务列表 Query(ge=1, le=200)
#: 同款先例；越界走 RequestValidationError → 400001；store 侧 §3.4 内存分页
#: _LIST_FETCH_LIMIT=10000 承载 200 无压力）
_LIST_LIMIT_MAX = 200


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


@router.get("/memory/items", response_model=MemoryItemListResponse)
async def list_memory_items(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
    limit: Annotated[int, Query(ge=1, le=_LIST_LIMIT_MAX)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    q: Annotated[str, Query(max_length=500)] = "",
    category: str = "",
    origin: str = "",
    validity: str = "current",
) -> MemoryItemListResponse:
    """记忆列表（memory-api.md §4.3，P0 只读）：分页内存排序（§3.4）；q 存在=语义
    检索 score desc、缺省=updated_at desc；category/origin/validity 精确过滤
    （空串=不过滤；validity 空串归一缺省 current；archived=归档表虚拟态联表）。
    枚举越界 400001（§5.3 沿 400001 通用校验码；本端点无独立错误码）。"""
    if category and category not in _CATEGORY_VALUES:
        # detail 零 payload（B15 纪律）：query 原值不回显进日志（无控制字符消毒，
        # 可注入多行伪造日志行），只记长度区分度。
        raise BadRequestException(
            "category 取值非法", detail=f"category 取值域外（len={len(category)}）"
        )
    if origin and origin not in _ORIGIN_VALUES:
        raise BadRequestException(
            "origin 取值非法", detail=f"origin 取值域外（len={len(origin)}）"
        )
    validity = validity or "current"  # 空串归一契约缺省（§4.3「缺省 current」）
    if validity not in _VALIDITY_VALUES:
        raise BadRequestException(
            "validity 取值非法",
            detail=f"validity 取值域外（len={len(validity)}）",
        )
    items, total = await service.list_items(
        user_id=user_id,
        q=q or None,
        category=category or None,
        origin=origin or None,
        validity=validity,
        limit=limit,
        offset=offset,
    )
    return MemoryItemListResponse(total=total, items=items)


@router.get("/memory/items/{memory_id}", response_model=MemoryItem)
async def get_memory_item(
    memory_id: str,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryItem:
    """记忆单条（memory-api.md §4.4，P0 只读）：不存在或不属于当前用户一律 404001
    （namespace 归属即隔离，不泄漏存在性）。"""
    return await service.get_item(user_id=user_id, memory_id=memory_id)


@router.get("/memory/profile", response_model=MemoryProfileResponse)
async def get_memory_profile(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryProfileResponse:
    """profile 卡查看（memory-api.md §4.10，P0）：未生成过=空文档占位
    （markdown=""+updated_at=null）；profile_enabled=false 照常返回既有文档
    （关闭不删除，v1.6——读端点零开关门控，REQ-068 L2 opt-in 语义只锁写入与注入）。"""
    return await service.get_profile(user_id)
