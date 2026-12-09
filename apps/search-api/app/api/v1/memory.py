"""memory 域路由（memory-api.md §4 管理面；M5 批次 1 settings 双端点 + 批次 3
管理面 P0 只读三端点 + M6 批次 5 P1 写面九端点）。

路由层零业务逻辑：请求校验（pydantic DTO / Query 通道 / 枚举值域）与依赖注入在本
层，全部下沉 MemoryService（§4.1~4.11/§4.15~4.17）；403001 语义沿 ERROR_MAP
（MemoryDisabledException——写入面确定性拒绝，读端点与 settings 不触发：关闭后恰常
需要查看、改开关与清理，§4.2/§0a）；响应走 /api/ 统一成功信封
（core/middleware/response.py）；**export 为下载端点不走信封**（is_stream 逃逸，
artifacts 下载同款先例，§4.9）。

P0 面：settings GET/PUT（批次 1）+ items 列表（§4.3）/ items 单条（§4.4）/
profile 查看（§4.10）（批次 3）。

P1 写面九端点（M6 批次 5，§4.5~4.11/§4.15~4.17）：POST items（手工添加，PII 门
400001 直拒 §3.2）/ PATCH items（编辑）/ DELETE items（物理删除——用户显式操作
是系统侧物理删除唯一出口）/ POST clear / GET export / PUT profile / POST restore /
GET conflicts / POST resolve。

extraction jobs ×3（M6 批次 6 MB4，§4.12~4.14）：GET jobs（列表）/ GET jobs/{id}
（详情）/ POST jobs（手动触发 201——kb.py 短事务例外先例：入队前显式 commit 保证
worker 新 session 读到已提交行；404001/403001/409004 三错误码全下沉 service）。

user 隔离（REQ-011）：user_id 服务端隐式注入（get_current_user 默认用户）；条目/
profile 的归属隔离由 store namespace 第二元承载（service 层强制全带前缀——不存在
或跨用户一律 404001 同形，不泄漏存在性）。
"""
import json
import uuid
from typing import Annotated, get_args

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import Response
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db, get_store
from app.exception import BadRequestException
from app.schemas.memory import (
    MemoryCategory,
    MemoryClearRequest,
    MemoryClearResponse,
    MemoryConflictListResponse,
    MemoryConflictResolveRequest,
    MemoryDeleteResponse,
    MemoryItem,
    MemoryItemCreateRequest,
    MemoryItemListResponse,
    MemoryItemUpdateRequest,
    MemoryJobCreateRequest,
    MemoryJobCreateResponse,
    MemoryJobDetail,
    MemoryJobListResponse,
    MemoryOrigin,
    MemoryProfileResponse,
    MemoryProfileUpdateRequest,
    MemoryResolveResponse,
    MemorySettingsResponse,
    MemorySettingsUpdateRequest,
    MemoryValidity,
)
from app.services.memory_extraction_service import MemoryExtractionService, get_extraction_runtime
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

#: jobs 列表 status 过滤值域（§4.2 五态；越界 400001 零 payload——list_items 同款纪律）
_JOB_STATUS_VALUES = frozenset({"pending", "running", "completed", "failed", "skipped"})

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


# ---- P1 写面九端点（M6 批次 5；§4.5~4.11/§4.15~4.17——校验在路由/DTO 层，业务全下沉 service） ----


@router.post("/memory/items", response_model=MemoryItem, status_code=201)
async def create_memory_item(
    payload: MemoryItemCreateRequest,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryItem:
    """手工添加（memory-api.md §4.5，P1）：**新建与精确去重命中一律 201**（契约
    仅定义「响应 201：data 同 4.4」单一形态——BE-1 清偿：去重命中静默幂等返回
    既有条目，不引入未登记的 200/错误码漂移）；origin=user_manual、confidence=1.0；
    PII 门命中=400001「含敏感信息，未保存」直拒（§3.2）；memory_enabled=false=
    403001。"""
    return await service.create_manual_item(
        user_id=user_id, text=payload.text, category=payload.category
    )


@router.patch("/memory/items/{memory_id}", response_model=MemoryItem)
async def patch_memory_item(
    memory_id: str,
    payload: MemoryItemUpdateRequest,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryItem:
    """编辑（memory-api.md §4.6，P1）：origin 置 user_edit、重嵌入自动执行、审计
    actor=user；新 text 命中 PII 门=400001；不存在/跨用户=404001 同形。"""
    return await service.update_item(user_id=user_id, memory_id=memory_id, patch=payload)


@router.delete("/memory/items/{memory_id}", response_model=MemoryDeleteResponse)
async def delete_memory_item(
    memory_id: str,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryDeleteResponse:
    """删除（memory-api.md §4.7，P1）：物理删除（store.adelete——用户显式操作是
    系统侧物理删除唯一出口）+ 审计 before 快照留痕；不存在/跨用户=404001。"""
    deleted = await service.delete_item(user_id=user_id, memory_id=memory_id)
    return MemoryDeleteResponse(deleted=deleted)


@router.post("/memory/clear", response_model=MemoryClearResponse)
async def clear_memory_items(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
    payload: MemoryClearRequest | None = None,
) -> MemoryClearResponse:
    """清空（memory-api.md §4.8，P1）：scope=all（缺省）| auto（仅 origin=extracted，
    保留显式/手工）；**不受 memory_enabled 限制**（关闭后清空是合法高频操作）；
    scope=all 联动清空 profile 文档（v1.6）；逐条审计。"""
    scope = payload.scope if payload is not None else "all"
    deleted = await service.clear_memories(user_id=user_id, scope=scope)
    return MemoryClearResponse(deleted=deleted)


@router.get("/memory/export")
async def export_memory_items(
    request: Request,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> Response:
    """导出（memory-api.md §4.9，P1）：200 下载端点**不走成功信封**（is_stream
    逃逸，artifacts §5.3 下载同款）；memories_{YYYYMMDD}_{HHmm}.json 附件文件名；
    schema_version=1 + 全态 items + profile（导入不做，MQ-6 二期）。"""
    request.state.is_stream = True  # 下载逃逸信封（core/middleware/response.py 逃逸面）
    payload = await service.export_memories(user_id=user_id)
    exported_at = payload["exported_at"]
    filename = f"memories_{exported_at.strftime('%Y%m%d_%H%M')}.json"
    body = {**payload, "exported_at": exported_at.isoformat()}
    return Response(
        content=json.dumps(body, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put("/memory/profile", response_model=MemoryProfileResponse)
async def put_memory_profile(
    payload: MemoryProfileUpdateRequest,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryProfileResponse:
    """profile 卡编辑（memory-api.md §4.11，P1）：≤2000 字符；profile_enabled=false
    非空拒绝 403001「画像功能未开启」（空 markdown=清空不受双开关限制，v1.6）；
    PII 门命中=400001 直拒不落库；审计 actor=user。"""
    return await service.update_profile(user_id=user_id, markdown=payload.markdown)


@router.post("/memory/items/{memory_id}/restore", response_model=MemoryItem)
async def restore_memory_item(
    memory_id: str,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryItem:
    """恢复（memory-api.md §4.15，P1）：superseded/stale/expired → current；归档
    条目按原 key 回植+重嵌入；superseded_by 链上翻转（双向审计 actor=user）；
    current 条目无可恢复态=400001（版本幂等语义）；不存在/跨用户=404001。"""
    return await service.restore_item(user_id=user_id, memory_id=memory_id)


@router.get("/memory/conflicts", response_model=MemoryConflictListResponse)
async def list_memory_conflicts(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
    status: Annotated[str, Query()] = "pending",
) -> MemoryConflictListResponse:
    """待裁决冲突列表（memory-api.md §4.16，P1）：缺省/仅支持 status=pending
    （HITL 审批面数据源；越界 400001 零 payload——list_items 枚举校验同款纪律；
    policy=auto_time_first 时恒空——列表数据源天然为空，非本层分支）。"""
    if status != "pending":
        raise BadRequestException(
            "status 取值非法", detail=f"status 取值域外（len={len(status)}）"
        )
    return await service.list_conflicts(user_id=user_id)


@router.post("/memory/conflicts/{memory_id}/resolve", response_model=MemoryResolveResponse)
async def resolve_memory_conflict(
    memory_id: str,
    payload: MemoryConflictResolveRequest,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryService, Depends(get_memory_service)],
) -> MemoryResolveResponse:
    """冲突裁决（memory-api.md §4.17，P1）：verdict=new|old|both|dismiss（DTO
    Literal 收窄，越界=400001）；全部写 memory_events（op=review actor=user，
    reason 附 verdict+note）；已裁决条目再 resolve=400001（幂等/版本语义）；
    memory_enabled=false=403001；不存在/跨用户=404001。"""
    resolved = await service.resolve_conflict(
        user_id=user_id, memory_id=memory_id, verdict=payload.verdict, note=payload.note
    )
    return MemoryResolveResponse(resolved=resolved)


# ---- extraction jobs 三端点（M6 批次 6 MB4；§4.12~4.14——校验在路由/DTO 层，
# 业务全下沉 MemoryExtractionService；api 层零业务逻辑） ----


def get_memory_extraction_service(
    db: Annotated[AsyncSession, Depends(get_db)],
    store: Annotated[AsyncPostgresStore, Depends(get_store)],
) -> MemoryExtractionService:
    """抽取任务服务依赖缝（单测经 dependency_overrides 替换；worker 面不入 HTTP
    上下文——run_job/spawn_idle_job 走 ExtractionRuntime 自管短事务）。"""
    return MemoryExtractionService(db, store)


@router.get("/memory/extraction/jobs", response_model=MemoryJobListResponse)
async def list_extraction_jobs(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryExtractionService, Depends(get_memory_extraction_service)],
    limit: Annotated[int, Query(ge=1, le=_LIST_LIMIT_MAX)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: str = "",
    thread_id: str = "",
) -> MemoryJobListResponse:
    """抽取任务列表（memory-api.md §4.12，P1）：limit/offset 分页（家族约定上限
    200）；status/thread_id 精确过滤（空串=不过滤；越界 400001 零 payload）；
    input_turn_count 只计非无痕轮（无痕轮物理不进 input_turn_ids——§4.12 注）。"""
    if status and status not in _JOB_STATUS_VALUES:
        raise BadRequestException(
            "status 取值非法", detail=f"status 取值域外（len={len(status)}）"
        )
    if thread_id:
        try:
            uuid.UUID(thread_id)
        except ValueError as exc:
            raise BadRequestException(
                "thread_id 取值非法", detail="thread_id 非 UUID 形态（len 检通过）"
            ) from exc
    return await service.list_jobs(
        user_id=user_id,
        limit=limit,
        offset=offset,
        status=status or None,
        thread_id=thread_id or None,
    )


@router.get("/memory/extraction/jobs/{job_id}", response_model=MemoryJobDetail)
async def get_extraction_job(
    job_id: str,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryExtractionService, Depends(get_memory_extraction_service)],
) -> MemoryJobDetail:
    """抽取任务详情（memory-api.md §4.13，P1）：列表项字段 + applied + input_turn_ids
    （candidates 原始输出不进 API——评测/排障读库面）；不存在/跨用户一律 404001
    （归属即隔离，不泄漏存在性）。"""
    return await service.get_job(user_id=user_id, job_id=job_id)


@router.post(
    "/memory/extraction/jobs",
    response_model=MemoryJobCreateResponse,
    status_code=201,
)
async def create_extraction_job(
    payload: MemoryJobCreateRequest,
    background_tasks: BackgroundTasks,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[MemoryExtractionService, Depends(get_memory_extraction_service)],
) -> MemoryJobCreateResponse:
    """手动触发抽取（memory-api.md §4.14，P1）：201 {job_id, status}；404001 线程
    不存在/跨用户；403001 memory_enabled=false；409004 已有 pending/running（预查 +
    uq_mem_jobs_thread_active DB 兜底）；**不受 implicit_learning_enabled 限制**。

    入队时序沿 kb.py 短事务例外先例：BackgroundTasks 先于 get_db teardown commit
    执行——入队前对任务行显式 commit，保证 worker 新 session 读到已提交行；skipped
    任务（增量全为无痕/rollback，无新内容）不入队。"""
    job_id, status = await service.create_manual_job(
        user_id=user_id, thread_id=str(payload.thread_id)
    )
    if status == "pending":
        await service.db.commit()
        background_tasks.add_task(get_extraction_runtime().enqueue, job_id)
    return MemoryJobCreateResponse(job_id=job_id, status=status)
