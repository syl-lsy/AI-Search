"""ORM 表模型包（B1 按 data-model.md §1.1~§1.5 DDL 契约落地五表）。

统一 import 全部模型以确保进 Base.metadata（autogenerate 的 target_metadata，
见 migrations/env.py）；后续批次按 §1.7 起逐表追加（offload_chunk(M4)/
eval_*），并在此处同步 import。
（§1.16 turn_feedback 已随 0010 落地——M2 增量表；§1.6 snapshots、§1.9 artifacts
已随 0012/m2_deep 落地——M2 deep 底座；§1.7 kb_documents、§1.8 kb_chunks、
§1.17 kb_import_jobs 已随 0013/m3_kb 落地——M3 KB 底座；§1.20 turn_approvals
已随 0014/b22_hitl_gate 落地——B22 HITL 审批门；§1.21 decision_divergence_samples
已随 0016 落地——decision 分歧样本留存表；§1.10 eval_runs、§1.11 eval_items
已随 0017 落地——M4 评测底座镜像表；§1.22 turn_images 已随 0018 落地——M4 批次 3
附图登记表（REQ-025）；memory-data-model.md §4.1~4.4 记忆辅助四表已随 0019 落地
——M5 批次 1 MB1；store 记忆条目不建 ORM（ADR-M2，LangGraph 域）。§1.23 kb_images
已随 0023 落地——KB 图片管线批 2（REQ-072/A58，契约逻辑名 0022_kb_images 的实建号）。）
"""
from app.db.models.approval import TurnApproval
from app.db.models.artifact import Artifact
from app.db.models.decision_divergence import DecisionDivergenceSample
from app.db.models.eval import EvalItem, EvalRun
from app.db.models.kb import KbChunk, KbDocument, KbImportJob
from app.db.models.kb_image import KbImage
from app.db.models.memory import MemoryArchive, MemoryEvent, MemoryExtractionJob, UserMemorySettings
from app.db.models.intake import TurnIntake
from app.db.models.preference import UserPreference
from app.db.models.source import Source
from app.db.models.snapshot import Snapshot
from app.db.models.thread import Thread
from app.db.models.turn import Turn
from app.db.models.turn_event import TurnEvent
from app.db.models.turn_feedback import TurnFeedback
from app.db.models.turn_image import TurnImage
from app.db.models.user import User

__all__ = [
    "Artifact",
    "DecisionDivergenceSample",
    "EvalItem",
    "EvalRun",
    "KbChunk",
    "KbDocument",
    "KbImage",
    "KbImportJob",
    "MemoryArchive",
    "MemoryEvent",
    "MemoryExtractionJob",
    "Snapshot",
    "Source",
    "Thread",
    "Turn",
    "TurnApproval",
    "TurnEvent",
    "TurnFeedback",
    "TurnImage",
    "TurnIntake",
    "User",
    "UserMemorySettings",
    "UserPreference",
]
