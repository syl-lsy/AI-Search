"""快照与产物域 DTO（api.md §2.8 / §5.1 / §5.2 / §5.3——REQ-015/REQ-016/REQ-024）。

TurnExportResult 对齐 §2.8 data 八键（artifact_id/thread_id/artifact_type/filename/
size_bytes/content_type/created_at/download_path）；SnapshotDetail 对齐 §5.1 data 七键
（snapshot_id/url/content_type/size_bytes/fetched_at/download_url 预签名/excerpt 摘录）；
ArtifactListItem/ArtifactListData 对齐 §5.2（M4 批次 1 段 3 实装——条目八键 + total）。
"""
from datetime import datetime

from pydantic import BaseModel


class TurnExportResult(BaseModel):
    """POST /turns/{turn_id}/export 响应（§2.8）：导出报告登记面。"""

    artifact_id: str
    thread_id: str
    artifact_type: str  # report | code_output
    filename: str  # report_{YYYYMMDD_HHmm}.md（§2.8 契约格式，代码侧生成）
    size_bytes: int
    content_type: str  # text/markdown
    created_at: datetime
    download_path: str  # /api/v1/threads/{thread_id}/artifacts/{artifact_id}/download


class ArtifactListItem(BaseModel):
    """GET /threads/{thread_id}/artifacts 列表条目（§5.2 冻结 schema 逐键）。

    filename 登记形态沿 §5.2 冻结例前缀（report=report_*.md / code_output=artifacts/*——
    形态示意非逐字节断言，契约钉注归文档段）；turn_id 可空（data-model §1.9 nullable）。
    """

    artifact_id: str
    artifact_type: str  # report | code_output
    filename: str
    size_bytes: int
    content_type: str
    turn_id: str | None
    created_at: datetime
    download_path: str  # 原样请求/跳转（§5.3 用法惯例）


class ArtifactListData(BaseModel):
    """§5.2 响应 data：total + items（空 items 合法——前端不渲染区块，A11 第二 GWT）。"""

    total: int
    items: list[ArtifactListItem]


class SnapshotDetail(BaseModel):
    """GET /sources/{source_id}/snapshot 响应（§5.1）：快照元数据 + 10 分钟预签名 +
    前 2000 字符摘录（弹窗预览；读取期口径——save_snapshot.py:15-18 钉注）。"""

    snapshot_id: str
    url: str
    content_type: str
    size_bytes: int
    fetched_at: datetime
    download_url: str  # MinIO 预签名 GET（10 分钟有效期）
    excerpt: str  # 对象正文开头 2000 字符
