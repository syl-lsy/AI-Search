"""unit 层：MemoryItemValue value schema 契约（memory-data-model.md §3.2 冻结面）。

覆盖点（§3.2 逐字段 + 跨字段规则）：
- text 1~500 字符 / category 七值 / origin 四值 / validity 四态+pending_review；
- explicit/user_manual/user_edit 的 confidence 恒 1.0 夹取；explicit 的 importance
  恒 1.0 夹取；两位小数归一；
- thread_id/turn_id：explicit/extracted 必填、user_manual/user_edit 恒 null；
- review 与 pending_review 同存同灭；
- usage_count ≥0 默认 0；extra=forbid；model_dump(mode="json", exclude_none) 对称
  可回读（store value JSONB 形态）。
"""
import uuid

import pytest
from pydantic import ValidationError

from app.schemas.memory import MemoryItemValue, MemoryReviewState

_TID = uuid.uuid4()
_RID = uuid.uuid4()


def _base_kwargs(**overrides):
    kwargs: dict = {
        "text": "用户主力技术栈是 Vue3 + FastAPI",
        "category": "fact",
        "origin": "explicit",
        "confidence": 0.9,
        "importance": 0.8,
        "thread_id": _TID,
        "turn_id": _RID,
    }
    kwargs.update(overrides)
    # v1.8（OQ-49）证据链：extracted 必填 source_turn_ids——假体按 origin 二分补列
    if kwargs.get("origin") == "extracted" and "source_turn_ids" not in kwargs:
        kwargs["source_turn_ids"] = [_RID]
    return kwargs


def test_valid_explicit_value_defaults() -> None:
    value = MemoryItemValue(**_base_kwargs())
    assert value.validity == "current"  # 默认 current（§3.2）
    assert value.usage_count == 0  # 默认 0（§3.2）
    assert value.superseded_by is None
    assert value.subject is None and value.directive is None and value.review is None


def test_confidence_clamped_for_explicit_and_manual_origins() -> None:
    # explicit/user_manual/user_edit 恒 1.0（§3.2「恒 1.0」——写入侧覆盖传入值）
    assert MemoryItemValue(**_base_kwargs(confidence=0.4)).confidence == 1.0
    assert MemoryItemValue(
        **_base_kwargs(origin="user_manual", thread_id=None, turn_id=None, confidence=0.4)
    ).confidence == 1.0
    # extracted 为抽取器判定值（不夹取）
    assert MemoryItemValue(**_base_kwargs(origin="extracted", confidence=0.77)).confidence == 0.77


def test_importance_clamped_for_explicit_only() -> None:
    # 显式 1.0（§3.2「显式 1.0」）；extracted 保留抽取器自评（衰减基数非门槛）
    assert MemoryItemValue(**_base_kwargs(importance=0.3)).importance == 1.0
    assert MemoryItemValue(**_base_kwargs(origin="extracted", importance=0.3)).importance == 0.3


def test_two_decimal_rounding() -> None:
    value = MemoryItemValue(**_base_kwargs(origin="extracted", confidence=0.123456, importance=0.99999))
    assert value.confidence == 0.12
    assert value.importance == 1.0


def test_text_length_bounds() -> None:
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(text=""))
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(text="超" * 501))
    ok = MemoryItemValue(**_base_kwargs(text="x" * 500))
    assert len(ok.text) == 500


def test_category_enum_strict() -> None:
    for category in ("style", "source", "language", "region", "interest", "fact", "other"):
        MemoryItemValue(**_base_kwargs(category=category))
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(category="hobby"))


def test_source_columns_required_for_explicit_extracted() -> None:
    # explicit/extracted 必填（§3.2「来源线程；explicit/extracted 必填」）
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(thread_id=None, turn_id=None))
    with pytest.raises(ValidationError):
        MemoryItemValue(
            **_base_kwargs(origin="extracted", thread_id=None, turn_id=_RID)
        )


def test_source_columns_null_for_manual_and_edit() -> None:
    # user_manual/user_edit 恒 null（§3.2 逐字）——手动 origin 带来源列必须拒绝
    with pytest.raises(ValidationError):
        MemoryItemValue(
            **{
                **_base_kwargs(origin="user_manual", thread_id=None, turn_id=None),
                "thread_id": _TID,
            }
        )
    with pytest.raises(ValidationError):
        MemoryItemValue(
            **{
                **_base_kwargs(origin="user_edit", thread_id=None, turn_id=None),
                "turn_id": _RID,
            }
        )


def test_manual_edit_origins_without_source_ok() -> None:
    value = MemoryItemValue(
        **_base_kwargs(origin="user_manual", thread_id=None, turn_id=None)
    )
    assert value.thread_id is None and value.turn_id is None


def test_review_pairing_with_pending_review() -> None:
    # pending_review 必带 review；非 pending_review 禁带 review（§3.2「仅 pending_review 时存在」）
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(validity="pending_review"))
    with pytest.raises(ValidationError):
        MemoryItemValue(
            **_base_kwargs(
                review=MemoryReviewState(
                    against=_TID,
                    created_at="2026-12-04T00:00:00Z",
                    deadline="2026-12-11T00:00:00Z",
                )
            )
        )


def test_pending_review_with_review_ok() -> None:
    value = MemoryItemValue(
        **_base_kwargs(
            validity="pending_review",
            review=MemoryReviewState(
                against=_TID,
                created_at="2026-12-04T00:00:00Z",
                deadline="2026-12-11T00:00:00Z",
            ),
        )
    )
    assert value.review is not None
    assert value.review.against == _TID


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(unexpected_key=1))


def test_json_roundtrip_exclude_none() -> None:
    value = MemoryItemValue(**_base_kwargs(origin="extracted", confidence=0.9))
    dumped = value.model_dump(mode="json", exclude_none=True)
    assert dumped["thread_id"] == str(_TID)  # UUID → str（JSONB 可序列化）
    assert "superseded_by" not in dumped  # 可选键缺则省略
    assert "review" not in dumped
    restored = MemoryItemValue.model_validate(dumped)
    assert restored == value


def test_usage_count_non_negative() -> None:
    with pytest.raises(ValidationError):
        MemoryItemValue(**_base_kwargs(usage_count=-1))
