"""沙箱专用中继端点（REQ-072/A58，KB 图片管线批 2——`/internal/` 前缀）。

非用户面 API：**不入 OpenAPI 公开文档、不入 api.md §6 端点总表**（契约 §4.10
内部端点登记块）。32 字节票据是唯一鉴权因子、**无用户会话**、单次使用、状态机绑定
用途；失效一律 404 不区分原因；日志零票据零 token（请求日志中间件对
`/internal/kb-image/` 前缀做路径脱敏）。

中继端点：
- `GET  /internal/kb-image/{ticket}/lease`   —— pending 单次认领，后端以自有 tenant
  token 换 24h 单文件临时 URL 交沙箱（A3；沙箱直连飞书流域名取字节）；
- `PUT  /internal/kb-image/{ticket}/original` —— 原图字节落桶（审计保留，img-OQ-09；
  仍 `fetched` 态、不推进状态、不消费票据——双上传通道先 original 后 content）；
- `PUT  /internal/kb-image/{ticket}/content` —— fetched 单次认领，后端边收边
  `put_object` 落 MinIO（B2；零落盘零解码，字节数/sha256 自计）。

公网前阻断项（ARCH §10 R51）：反代层禁止公网暴露 `/internal/` 前缀。
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db
from app.services.kb_image_service import (
    RELAY_EXTRA_BYTES,
    KbImageService,
    read_image_limits,
)

router = APIRouter(prefix="/internal/kb-image", include_in_schema=False)

_MEGABYTE = 1024 * 1024
#: 单次读超时（秒）——慢速滴流不无限持锁（评审 P3：request.stream() 读超时）
_READ_TIMEOUT_S = 30.0


def get_kb_image_service(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> KbImageService:
    """中继面服务依赖缝（限值取 Agent Spec `kb.image` 快照；单测经 override 替换）。"""
    max_mb, timeout = read_image_limits()
    return KbImageService(db, max_image_mb=max_mb, sandbox_timeout_s=timeout)


def _not_found() -> JSONResponse:
    """失效/越权/用途错序统一响应（404001，不区分原因）。"""
    return JSONResponse(
        status_code=404,
        content={"code": "404001", "message": "资源不存在"},
        headers={"Cache-Control": "no-store"},
    )


class _RelayTooLarge(Exception):
    """中继边转发超 `max_image_mb + 1MB` 裕量（中断连接）。"""


class _RelayStalled(Exception):
    """中继边读超时（慢速滴流不无限持锁——评审 P3 读超时）。"""


async def _counted_stream(request: Request, limit: int) -> AsyncIterator[bytes]:
    import asyncio

    total = 0
    iterator = request.stream().__aiter__()
    while True:
        try:
            async with asyncio.timeout(_READ_TIMEOUT_S):
                chunk = await iterator.__anext__()
        except StopAsyncIteration:
            break
        except TimeoutError as exc:  # noqa: BLE001 —— 慢速滴流中断（不置 failed 于路由层）
            raise _RelayStalled from exc
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            raise _RelayTooLarge
        yield chunk


@router.get("/{ticket}/lease")
async def lease_image_url(
    ticket: str,
    service: Annotated[KbImageService, Depends(get_kb_image_service)],
) -> JSONResponse:
    """换取飞书临时下载 URL（pending → fetched；失败/重放 404 不区分原因）。"""
    url = await service.lease(ticket)
    if url is None:
        return _not_found()
    return JSONResponse(
        content={"url": url},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.put("/{ticket}/content")
async def upload_image_content(
    ticket: str,
    request: Request,
    service: Annotated[KbImageService, Depends(get_kb_image_service)],
) -> JSONResponse:
    """净化件流式落 MinIO（fetched → stored；长度对账/魔数/存储失败 404 同码）。"""
    raw_length = request.headers.get("content-length")
    try:
        content_length = int(raw_length or 0)
    except (TypeError, ValueError):
        content_length = 0
    if content_length <= 0:
        return JSONResponse(status_code=400, content={"code": "400001", "message": "请求参数错误"})
    max_mb, _timeout = read_image_limits()
    limit = max_mb * _MEGABYTE + RELAY_EXTRA_BYTES
    if content_length > limit:
        return JSONResponse(status_code=413, content={"code": "413002", "message": "请求体过大"})
    try:
        stored = await service.store_content(
            ticket,
            _counted_stream(request, limit),
            content_length=content_length,
        )
    except (_RelayTooLarge, _RelayStalled):
        return JSONResponse(status_code=413, content={"code": "413002", "message": "请求体过大"})
    if not stored:
        return _not_found()
    return JSONResponse(content={"stored": True})


@router.put("/{ticket}/original")
async def upload_image_original(
    ticket: str,
    request: Request,
    service: Annotated[KbImageService, Depends(get_kb_image_service)],
) -> JSONResponse:
    """原图字节流式落 MinIO（审计保留，img-OQ-09；仍 fetched 态、不推进状态）。

    与 `content` 共用同一票据（双上传通道：先 original 后 content）；原图非图片魔数/
    超限/存储失败 → 404 同码（**不置 failed**，不阻断后续 content/stored）。
    """
    raw_length = request.headers.get("content-length")
    try:
        content_length = int(raw_length or 0)
    except (TypeError, ValueError):
        content_length = 0
    if content_length <= 0:
        return JSONResponse(status_code=400, content={"code": "400001", "message": "请求参数错误"})
    max_mb, _timeout = read_image_limits()
    limit = max_mb * _MEGABYTE + RELAY_EXTRA_BYTES
    if content_length > limit:
        return JSONResponse(status_code=413, content={"code": "413002", "message": "请求体过大"})
    try:
        stored = await service.store_original(
            ticket,
            _counted_stream(request, limit),
            content_length=content_length,
        )
    except (_RelayTooLarge, _RelayStalled):
        return JSONResponse(status_code=413, content={"code": "413002", "message": "请求体过大"})
    if not stored:
        return _not_found()
    return JSONResponse(content={"stored": True})
