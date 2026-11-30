"""artifacts 域路由（api.md §5.2 列表 + §5.3 下载——REQ-024/REQ-016）。

路由层零业务逻辑：归属校验（404001）/ 列表投影 / 路径段一致性 / 锚定校验 / 文件
读取均在 ArtifactService。**列表为 JSON 信封**（§5.2——非流式不设 is_stream，走
成功信封包装）；**下载为 FileResponse（契约「302 预签名或 200 FileResponse 择一」
落 200——产物为本机沙箱目录文件非 MinIO 对象）**：必须自设
`request.state.is_stream = True` 跳过成功信封包装（core/middleware/response.py:8-10
非 JSON 响应逃逸面——否则 FileResponse 经 json.loads 必炸 500001，SSE 端点同款
逃逸先例）。
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db
from app.schemas.artifact import ArtifactListData
from app.services.artifact_service import ArtifactService

router = APIRouter(prefix="/api/v1")


def get_artifact_service(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ArtifactService:
    """快照与产物域服务依赖缝（与 turns.py 同名 helper 同构——get_db 请求级事务，
    service 只 flush 不 commit；单测经 dependency_overrides 替换）。"""
    return ArtifactService(db)


@router.get("/threads/{thread_id}/artifacts")
async def list_thread_artifacts(
    thread_id: str,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[ArtifactService, Depends(get_artifact_service)],
) -> ArtifactListData:
    """产物列表（api.md §5.2，REQ-024——M4 批次 1 段 3 实装）：thread 归属校验
    404001（不泄漏存在性）、report+code_output 全量、created_at DESC 新在前、
    §5.2 冻结 schema 逐键投影 + total；空 items 合法返回（前端不渲染区块）。"""
    return await service.list_thread_artifacts(thread_id, user_id=user_id)


@router.get("/threads/{thread_id}/artifacts/{artifact_id}/download")
async def download_artifact(
    thread_id: str,
    artifact_id: str,
    request: Request,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[ArtifactService, Depends(get_artifact_service)],
) -> FileResponse:
    """产物下载（api.md §5.3，REQ-016）：前端只用列表/导出响应的 download_path 原样
    请求；404001 = 产物不存在/越权/路径段不符/文件缺失（不泄漏存在性）。
    """
    request.state.is_stream = True  # FileResponse 逃逸信封（response.py:8-10 逃逸面）
    return await service.open_download(thread_id, artifact_id, user_id=user_id)
