"""None 状态机（D7——VerdictStatus 三态互斥 / classify / DimensionCounts / 写回映射）。

三态互斥语义（规格 D7）：passed | failed | not_applicable 对外三值；judge_error
为内部态（meta.status 承载、不计 passed/failed、报告单列——不对外）。
- `classify(score, threshold=0.8, applicable)`：score≥threshold→passed / <→failed /
  applicable=False→not_applicable（恰一类，离散映射）；
- `to_passed_value(status)`：写回映射 passed=True | failed=False | not_applicable=
  NULL（judge_error 同 NULL——eval_items.passed 列承载，D5 镜像回写规则）；
- `DimensionCounts`：维度内计数（passed/failed/not_applicable/judge_error 四桶），
  **total_applicable 不含 not_applicable/judge_error**（不进分母）；维度间计数
  隔离（每维度一个 DimensionCounts 实例——A33 禁跨维度聚合，report.py 锁死面）。
"""

from enum import Enum

#: 对外三态 + 内部态（唯一取值来源）
STATUS_PASSED: str = "passed"
STATUS_FAILED: str = "failed"
STATUS_NOT_APPLICABLE: str = "not_applicable"
STATUS_JUDGE_ERROR: str = "judge_error"  # 内部态：不对外、不计分母

#: applicable 面（进分母的取值；not_applicable/judge_error 不进分母）
APPLICABLE_STATUSES: tuple[str, ...] = (STATUS_PASSED, STATUS_FAILED)

_KNOWN_STATUSES: frozenset[str] = frozenset(
    {STATUS_PASSED, STATUS_FAILED, STATUS_NOT_APPLICABLE, STATUS_JUDGE_ERROR}
)


class VerdictStatus(Enum):
    """verdict 状态枚举（字符串值与常量同源）。"""

    PASSED = "passed"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"
    JUDGE_ERROR = "judge_error"  # 内部态


def classify(score: float | None, *, threshold: float = 0.8, applicable: bool = True) -> str:
    """score → 状态（恰一类离散映射）：≥threshold→passed / <threshold→failed /
    applicable=False→not_applicable（score 语义让位于适用性开关）。"""
    if not applicable:
        return STATUS_NOT_APPLICABLE
    if score is None:
        raise ValueError("applicable=True 时 score 不可为 None（judge_error 走 meta 面）")
    return STATUS_PASSED if score >= threshold else STATUS_FAILED


def to_passed_value(status: str) -> bool | None:
    """写回映射（eval_items.passed 列）：passed→True / failed→False /
    not_applicable→NULL / judge_error（内部态）→NULL。"""
    if status == STATUS_PASSED:
        return True
    if status == STATUS_FAILED:
        return False
    if status in (STATUS_NOT_APPLICABLE, STATUS_JUDGE_ERROR):
        return None
    raise ValueError(f"未知状态 {status!r}（写回映射只收四值）")


class DimensionCounts:
    """维度内计数器（四桶互斥；分母=total_applicable 不含 not_applicable/judge_error）。"""

    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.not_applicable = 0
        self.judge_error = 0

    def record(self, status: str) -> None:
        if status == STATUS_PASSED:
            self.passed += 1
        elif status == STATUS_FAILED:
            self.failed += 1
        elif status == STATUS_NOT_APPLICABLE:
            self.not_applicable += 1
        elif status == STATUS_JUDGE_ERROR:
            self.judge_error += 1
        else:
            raise ValueError(f"未知状态 {status!r}（计数器只收四值）")

    @property
    def total_applicable(self) -> int:
        """分母面：passed+failed（not_applicable/judge_error 不进分母）。"""
        return self.passed + self.failed
