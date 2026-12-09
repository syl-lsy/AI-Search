"""KB 图片代理端点（api.md §4.10 v1.57，REQ-072/A58——KB 图片管线批 2）。

路由层零业务：归属校验（越权/不存在/非 stored 三态同码 404001）、对象键读取、
MinIO 流式回读均在 `services/kb_image_service.py`。

响应纪律（§4.10）：
- `200` 原始图片字节流（`Content-Type` 取自 `kb_images.content_type` 六值白名单、
  **不取 MinIO 对象元数据**）；`ETag: "<sha256>"` 强校验器 + `Cache-Control:
  private, max-age=86400, immutable` + `X-Content-Type-Options: nosniff`；
- **流式逃逸信封**：路由层自设 `request.state.is_stream = True`（`artifacts.py`
  下载同款），否则 `/api/` 成功信封中间件会把二进制体拼成 JSON 必炸；
- 条件请求：`If-None-Match` 命中 `ETag` → 304（协议禁止响应体，中间件已跳过）。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db
from app.services.kb_image_service import KbImageService, read_image_limits

router = APIRouter(prefix="/api/v1", tags=["kb"])


def get_kb_image_service(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> KbImageService:
    """图片代理域服务依赖缝（与内部中继面同一 service；单测经 override 替换）。"""
    max_mb, timeout = read_image_limits()
    return KbImageService(db, max_image_mb=max_mb, sandbox_timeout_s=timeout)


def _etag_matches(header: str | None, etag: str) -> bool:
    """`If-None-Match` 宽松匹配（支持 `*` 与逗号分隔多值；`W/` 前缀容错）。"""
    if not header:
        return False
    if header.strip() == "*":
        return True
    candidates = {value.strip() for value in header.split(",")}
    return f'"{etag}"' in candidates or f"W/\"{etag}\"" in candidates or etag in candidates


@router.get("/kb/images/{image_id}")
async def get_kb_image(
    image_id: str,
    request: Request,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[KbImageService, Depends(get_kb_image_service)],
) -> Response:
    """KB 图片取回（`images` 事件 `origin:"kb"` 条目与 §4.6 `image.url` 的落地端点）。"""
    request.state.is_stream = True  # 二进制流逃逸成功信封
    image = await service.open_image(image_id, user_id=user_id)
    etag = f'"{image.etag}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "private, max-age=86400, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if _etag_matches(request.headers.get("if-none-match"), image.etag):
        image.close()
        return Response(status_code=304, headers=headers)
    return StreamingResponse(
        image.stream(),
        media_type=image.content_type,
        headers=headers,
    )
