"""记忆域领域异常（memory-api.md §5.3 错误码增量；M5 批次 1 MB1 注册 403001）。

403001「记忆功能已关闭」：memory_enabled=false 时调用 POST items / PATCH items /
POST extraction jobs / PUT profile；v1.6 起并覆盖「画像功能未开启」（profile_enabled=false，api.md
v1.32）——两场景同码同域（契约评审对齐定案）。settings GET/PUT 双端点本身不触发
本码（关闭后恰常需要查看与改开关，memory-api.md §4.2 语义）。

409004（该线程已有进行中的记忆抽取任务）随 MB4 抽取管道批次注册（本批无触发面）。
"""
from app.exception.base import BusinessException


class MemoryDisabledException(BusinessException):
    """记忆功能已关闭（403001）：memory_enabled=false 的写入面确定性拒绝。

    同码覆盖画像未开启（profile_enabled=false，v1.6）——message 由异常方按场景
    携带（「记忆功能已关闭」/「画像功能未开启」），响应体 message 用异常自身 message。
    """


class MemoryJobConflictException(BusinessException):
    """该线程已有进行中的记忆抽取任务（409004，M6 批次 6 MB4 注册）：手动触发
    抽取遇到 pending/running job——预查 + uq_mem_jobs_thread_active 部分唯一索引
    双防线（memory-data-model.md §4.2 DB 级保证）。"""
