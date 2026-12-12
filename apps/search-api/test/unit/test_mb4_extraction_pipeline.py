"""M6 批次 6 MB4 抽取管道单测（全 mock 零网络——八步管线纯函数门逐一出红）。

契约锚（memory-api.md §3.3 v1.6 八步序 / memory-data-model.md §4.2/§7）：
①抽取（schema JSON）→ ②schema 合法性门 → ③PII 门（扫描候选全部字符串字段
text/subject/predicate/object/directive，任一命中整条丢弃 fail-close；命中候选
全部字段 sanitize 占位覆写后落库——零 PII 原文）→ ④置信门 0.7 → ⑤批内 hash
去重 → ⑥embed+asearch similar_top_k=5 → ⑦consolidate 四操作仲裁 → ⑧aput+审计
+profile_update（UPDATE new_text apply 前过门；profile 产出过门）。

unit 层只压纯函数门：schema 合法性判定 / PII 门扫描-覆写二元组 / 置信过滤 /
hash 去重 / 会话块装配 / 状态机分类（TTL sweeper 见 test_memory_ttl_sweeper）。
全链编排（真库真 store 假 LLM）归 integration 层。
"""
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.services.memory_extraction_service import (
    apply_confidence_gate,
    apply_hash_dedupe,
    apply_pii_gate,
    build_conversation_block,
    validate_extract_payload,
)

# ---- ②schema 合法性门 ----


def _candidate(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "episodic",
        "text": "用户的主力技术栈是 Vue3 + FastAPI",
        "subject": "用户",
        "predicate": "主力技术栈",
        "object": "Vue3 + FastAPI",
        "directive": None,
        "scope": None,
        "category": "fact",
        "importance": 0.9,
        "confidence": 0.85,
        "effective_at": None,
        "expires_at": None,
    }
    base.update(overrides)
    return base


class TestSchemaGate:
    def test_valid_episodic_candidate_passes(self) -> None:
        out = validate_extract_payload({"candidates": [_candidate()]})
        assert len(out) == 1
        assert out[0]["kind"] == "episodic"

    def test_valid_procedural_candidate_passes(self) -> None:
        out = validate_extract_payload(
            {
                "candidates": [
                    _candidate(
                        kind="procedural",
                        text="回答保持简短",
                        subject=None,
                        predicate=None,
                        object=None,
                        directive="回答保持简短",
                        scope="global",
                        category="style",
                    )
                ]
            }
        )
        assert len(out) == 1 and out[0]["kind"] == "procedural"

    def test_wire_shape_not_dict_drops_all(self) -> None:
        assert validate_extract_payload("not json") == []
        assert validate_extract_payload(["candidates"]) == []
        assert validate_extract_payload({"candidates": "x"}) == []

    def test_non_dict_candidate_dropped(self) -> None:
        out = validate_extract_payload({"candidates": [_candidate(), "noise", 42]})
        assert len(out) == 1

    def test_episodic_missing_spo_dropped(self) -> None:
        """episodic 必填 subject/predicate/object（冲突判定键）——缺任一判噪音丢弃。"""
        for field in ("subject", "predicate", "object"):
            broken = _candidate()
            broken[field] = None
            assert validate_extract_payload({"candidates": [broken]}) == []

    def test_procedural_missing_directive_or_scope_dropped(self) -> None:
        broken = _candidate(
            kind="procedural", subject=None, predicate=None, object=None,
            directive="回答保持简短", scope=None,
        )
        assert validate_extract_payload({"candidates": [broken]}) == []
        broken2 = _candidate(
            kind="procedural", subject=None, predicate=None, object=None,
            directive=None, scope="global",
        )
        assert validate_extract_payload({"candidates": [broken2]}) == []

    def test_empty_or_overlong_text_dropped(self) -> None:
        assert validate_extract_payload({"candidates": [_candidate(text="")]}) == []
        assert (
            validate_extract_payload({"candidates": [_candidate(text="x" * 501)]})
            == []
        )

    def test_unknown_kind_or_category_dropped(self) -> None:
        assert validate_extract_payload({"candidates": [_candidate(kind="other")]}) == []
        assert (
            validate_extract_payload({"candidates": [_candidate(category="mood")]})
            == []
        )

    def test_confidence_out_of_range_dropped(self) -> None:
        assert validate_extract_payload({"candidates": [_candidate(confidence=1.5)]}) == []
        assert validate_extract_payload({"candidates": [_candidate(importance=-0.1)]}) == []

    def test_non_string_text_dropped(self) -> None:
        """非字符串 text=假阴性源（§3.3 插入位置理由 (a)）——schema 门拦。"""
        assert validate_extract_payload({"candidates": [_candidate(text=123)]}) == []


# ---- ③PII 门 ----


class TestPiiGate:
    async def test_clean_candidates_pass_untouched(self) -> None:
        cands = [_candidate(), _candidate(text="用户喜欢简洁回答", subject="用户",
                                          predicate="喜欢", object="简洁回答")]
        passed, persisted, rejected = await apply_pii_gate(cands, {})
        assert passed == cands
        assert persisted == cands
        assert rejected == 0

    async def test_pii_hit_drops_whole_entry_and_sanitizes_persisted(self) -> None:
        """任一字段命中=整条丢弃；persisted 形态全部字符串字段 sanitize 占位覆写
        ——结构保留、零 PII 原文（§3.3 落库形态逐字）。"""
        dirty = _candidate(
            text="用户的手机号是 13812345678",
            subject="用户",
            predicate="手机号",
            object="13812345678",
        )
        passed, persisted, rejected = await apply_pii_gate([dirty], {})
        assert passed == []
        assert rejected == 1
        assert len(persisted) == 1
        # 全部字符串字段覆写：text/subject/predicate/object 均不含原文
        blob = str(persisted[0])
        assert "13812345678" not in blob
        for field in ("text", "subject", "predicate", "object"):
            value = persisted[0][field]
            assert isinstance(value, str) and value
            assert "13812345678" not in value

    async def test_placeholder_word_counts_as_hit(self) -> None:
        """占位词视同命中（ADR-M6 通则——占位词事实=垃圾记忆）。"""
        dirty = _candidate(text="联系我 [手机号]")
        passed, _persisted, rejected = await apply_pii_gate([dirty], {})
        assert passed == []
        assert rejected == 1

    async def test_directive_field_scanned_for_procedural(self) -> None:
        dirty = _candidate(
            kind="procedural", subject=None, predicate=None, object=None,
            text="发票抬头见邮箱", directive="发票抬头见 example@example.com",
            scope="global", category="style",
        )
        passed, persisted, rejected = await apply_pii_gate([dirty], {})
        assert passed == [] and rejected == 1
        assert "example@example.com" not in str(persisted[0])

    async def test_clean_entry_in_mixed_batch_kept_and_persisted_verbatim(self) -> None:
        clean = _candidate(text="用户在杭州工作", subject="用户", predicate="工作地",
                           object="杭州")
        dirty = _candidate(text="身份证 110101199003074258")
        passed, persisted, rejected = await apply_pii_gate([clean, dirty], {})
        assert passed == [clean]
        assert rejected == 1
        assert len(persisted) == 2
        assert persisted[0] == clean  # 过门候选原样保留（供评测回放）

    async def test_ext_pattern_from_spec_joins_scan(self) -> None:
        """扩展正则并集（Nacos memory.pii_gate.patterns 只加强不削弱）。"""
        cands = [_candidate(text="工单号 GW-20261208-XYZ")]
        passed, _persisted, rejected = await apply_pii_gate(
            cands, {"memory": {"pii_gate": {"patterns": [r"GW-\d{8}-[A-Z]+"]}}}
        )
        assert passed == [] and rejected == 1

    async def test_scan_window_parameter_covers_profile_domain(self) -> None:
        """评审 f22：_scan_text_for_pii 扫描窗参数化——profile 域（2000）覆盖
        >500 位置（种子与扩展正则两窗同步提升）；缺省窗 500 语义不变（候选字段域）。"""
        import re

        from app.services.memory_extraction_service import _scan_text_for_pii

        patterns = (re.compile(r"员工编号[A-Z]{2}\d{4}"),)
        text = "x" * 600 + "员工编号AB1234"
        assert await _scan_text_for_pii(patterns, text) is None  # 缺省窗：盲区现状语义
        verdict = await _scan_text_for_pii(patterns, text, max_chars=2000)
        assert verdict == "ext_pattern"  # profile 全量窗：检出
        tail_mobile = "x" * 600 + "13800138000"
        assert await _scan_text_for_pii((), tail_mobile, max_chars=2000) == "pii:mobile"


# ---- ④置信门 ----


class TestConfidenceGate:
    def test_below_threshold_dropped(self) -> None:
        low = _candidate(confidence=0.5)
        high = _candidate(confidence=0.85)
        passed, dropped = apply_confidence_gate([low, high], 0.7)
        assert passed == [high]
        assert dropped == 1

    def test_boundary_passes(self) -> None:
        passed, dropped = apply_confidence_gate([_candidate(confidence=0.7)], 0.7)
        assert dropped == 0 and len(passed) == 1


# ---- ⑤批内 hash 去重 ----


class TestHashDedupe:
    def test_same_text_deduped_keep_first(self) -> None:
        a = _candidate(text="用户在杭州工作")
        b = _candidate(text="用户在杭州工作", confidence=0.6)
        unique, dup = apply_hash_dedupe([a, b])
        assert unique == [a]
        assert dup == 1

    def test_whitespace_only_difference_deduped(self) -> None:
        a = _candidate(text="用户在杭州工作")
        b = _candidate(text=" 用户在杭州工作 ")
        unique, dup = apply_hash_dedupe([a, b])
        assert len(unique) == 1 and dup == 1

    def test_distinct_texts_all_kept(self) -> None:
        a = _candidate(text="用户在杭州工作")
        b = _candidate(text="用户偏好中文回答")
        unique, dup = apply_hash_dedupe([a, b])
        assert len(unique) == 2 and dup == 0


# ---- 输入装配 ----


class TestConversationBlock:
    def test_query_full_text_and_answer_head(self) -> None:
        rows = [
            {
                "turn_id": "t1",
                "query": "怎么选向量数据库？",
                "answer_head": "选型要点如下：第一",
            }
        ]
        block = build_conversation_block(rows, answer_head_chars=10)
        assert "怎么选向量数据库？" in block
        assert "选型要点如下" in block
        assert len(block.split("选型要点如下：第一")[1].strip()) == 0

    def test_answer_head_truncated_to_chars(self) -> None:
        rows = [{"turn_id": "t1", "query": "q", "answer_head": "x" * 600}]
        block = build_conversation_block(rows, answer_head_chars=500)
        assert ("x" * 501) not in block
        assert ("x" * 500) in block

    def test_empty_answer_rendered_as_no_answer(self) -> None:
        rows = [{"turn_id": "t1", "query": "q", "answer_head": None}]
        block = build_conversation_block(rows, answer_head_chars=500)
        assert "q" in block

    def test_multi_turn_pairs_in_order(self) -> None:
        rows = [
            {"turn_id": "t1", "query": "q1", "answer_head": "a1"},
            {"turn_id": "t2", "query": "q2", "answer_head": "a2"},
        ]
        block = build_conversation_block(rows, answer_head_chars=500)
        assert block.index("q1") < block.index("a1") < block.index("q2") < block.index("a2")


# ---- ⑦consolidate 决策 wire 形归一（评审 f2 钉齐：提示词教包裹形
# {"decisions":[...]}、CONSOLIDATE_JSON_SCHEMA 声明裸数组——双形收，两者皆非=[]。
# 修复前只收裸数组：模型遵提示词输出包裹形时决策整批静默丢弃、job 照常
# completed（applied=[]），四操作仲裁全空转） ----


class TestConsolidateWireForm:
    def test_wrapped_form_consumed_not_dropped(self) -> None:
        """包裹形（提示词教形，模型唯一可靠可见形态指令——SYS-1 上游忽略
        json_schema）必须被消费：raw["decisions"] 原序原内容透传。"""
        from app.services.memory_extraction_service import normalize_consolidate_decisions

        decisions = [
            {"op": "ADD", "target_key": None, "new_text": None, "reason": "新事实无冲突"},
            {"op": "NOOP", "target_key": None, "new_text": None, "reason": ""},
        ]
        out = normalize_consolidate_decisions({"decisions": decisions})
        assert out == decisions
        assert out[0]["op"] == "ADD"

    def test_bare_array_still_consumed(self) -> None:
        """裸数组（CONSOLIDATE_JSON_SCHEMA 声明形——SYS-1 修复后 schema 主导形）
        原生路径不回归。"""
        from app.services.memory_extraction_service import normalize_consolidate_decisions

        decisions = [{"op": "DELETE", "target_key": "k1", "new_text": None, "reason": "矛盾"}]
        assert normalize_consolidate_decisions(decisions) == decisions

    def test_wrapped_with_non_list_decisions_is_noise(self) -> None:
        """包裹键存在但值非列表 → []（噪音语义不变）。"""
        from app.services.memory_extraction_service import normalize_consolidate_decisions

        assert normalize_consolidate_decisions({"decisions": "ADD"}) == []
        assert normalize_consolidate_decisions({"decisions": None}) == []

    def test_garbage_shapes_zero_decisions(self) -> None:
        """其余形态（字符串/数值/None/无 decisions 键的 Mapping）→ []（零决策=
        全 NOOP，job 照常走完——修复前裸数组分支同语义）。"""
        from app.services.memory_extraction_service import normalize_consolidate_decisions

        assert normalize_consolidate_decisions("ADD") == []
        assert normalize_consolidate_decisions(42) == []
        assert normalize_consolidate_decisions(None) == []
        assert normalize_consolidate_decisions({"ops": []}) == []


# ---- TTL/consolidate 分类纯函数（HITL 门判定） ----


class TestConflictGate:
    def test_ask_user_always_escalates(self) -> None:
        from app.services.memory_extraction_service import conflict_gate_hit

        spec = {"memory": {"conflict": {"policy": "ask_user"}}}
        assert conflict_gate_hit(spec, importance=0.2, category="interest") is True

    def test_auto_time_first_never_escalates(self) -> None:
        from app.services.memory_extraction_service import conflict_gate_hit

        spec = {"memory": {"conflict": {"policy": "auto_time_first"}}}
        assert conflict_gate_hit(spec, importance=0.95, category="fact") is False

    def test_hybrid_gate_by_importance_or_category(self) -> None:
        from app.services.memory_extraction_service import conflict_gate_hit

        spec = {
            "memory": {
                "conflict": {
                    "policy": "hybrid",
                    "gate_importance_min": 0.8,
                    "gate_categories": ["fact", "style"],
                }
            }
        }
        assert conflict_gate_hit(spec, importance=0.85, category="interest") is True
        assert conflict_gate_hit(spec, importance=0.4, category="style") is True
        assert conflict_gate_hit(spec, importance=0.4, category="interest") is False

    def test_missing_spec_defaults_hybrid(self) -> None:
        from app.services.memory_extraction_service import conflict_gate_hit

        assert conflict_gate_hit({}, importance=0.85, category="fact") is True
        assert conflict_gate_hit({}, importance=0.4, category="interest") is False


# ---- TTL 分类（sweeper 判定纯函数） ----


class TestTtlClassification:
    def _value(self, **overrides: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "text": "用户在杭州工作",
            "category": "fact",
            "origin": "extracted",
            "confidence": 0.9,
            "importance": 0.8,
            "validity": "current",
            "expires_at": None,
            "last_accessed_at": None,
        }
        base.update(overrides)
        return base

    def test_expires_at_due_marks_expired_all_origins(self) -> None:
        from app.crons.memory_ttl_sweeper import classify_entry

        now = datetime(2026, 12, 8, tzinfo=UTC)
        due = self._value(expires_at=(now - timedelta(days=1)).isoformat())
        assert classify_entry(due, created_at=now - timedelta(days=2), now=now) == "expired"
        # 显式记忆同样受硬到期约束（§6：expires_at 对全部 origin 生效）
        explicit = self._value(origin="explicit", expires_at=(now - timedelta(days=1)).isoformat())
        assert classify_entry(explicit, created_at=now - timedelta(days=2), now=now) == "expired"

    def test_extracted_no_hit_90d_marks_stale(self) -> None:
        from app.crons.memory_ttl_sweeper import classify_entry

        now = datetime(2026, 12, 8, tzinfo=UTC)
        stale = self._value(last_accessed_at=(now - timedelta(days=91)).isoformat())
        assert classify_entry(stale, created_at=now - timedelta(days=100), now=now) == "stale"

    def test_explicit_origins_exempt_from_stale_decay(self) -> None:
        from app.crons.memory_ttl_sweeper import classify_entry

        now = datetime(2026, 12, 8, tzinfo=UTC)
        old_explicit = self._value(
            origin="explicit", last_accessed_at=(now - timedelta(days=400)).isoformat()
        )
        assert classify_entry(old_explicit, created_at=now - timedelta(days=400), now=now) is None

    def test_decay_floor_marks_stale_for_extracted(self) -> None:
        from app.crons.memory_ttl_sweeper import classify_entry

        now = datetime(2026, 12, 8, tzinfo=UTC)
        # importance×confidence×decay 远穿 floor（half_life=30d，age=400d → decay≈1e-4）
        decayed = self._value(
            importance=0.8, confidence=0.9,
            last_accessed_at=(now - timedelta(days=400)).isoformat(),
        )
        spec = {"memory": {"decay": {"enabled": True, "half_life_days": 30, "floor": 0.15}}}
        assert classify_entry(decayed, created_at=now - timedelta(days=400), now=now, spec=spec) == "stale"

    def test_fresh_entry_untouched(self) -> None:
        from app.crons.memory_ttl_sweeper import classify_entry

        now = datetime(2026, 12, 8, tzinfo=UTC)
        fresh = self._value(last_accessed_at=(now - timedelta(days=1)).isoformat())
        assert classify_entry(fresh, created_at=now - timedelta(days=2), now=now) is None

    def test_archive_eligibility_after_days_no_access(self) -> None:
        from app.crons.memory_ttl_sweeper import should_archive

        now = datetime(2026, 12, 8, tzinfo=UTC)
        stale_value = self._value(validity="stale")
        anchor = now - timedelta(days=181)
        assert should_archive(stale_value, anchor=anchor, now=now, archive_after_days=180)
        assert not should_archive(stale_value, anchor=now - timedelta(days=10), now=now, archive_after_days=180)
        # current 条目永不归档（三段回收：current→stale→archived）
        assert not should_archive(
            self._value(validity="current"), anchor=anchor, now=now, archive_after_days=180
        )

    def test_pending_review_timeout_value_shape(self) -> None:
        from app.crons.memory_ttl_sweeper import review_deadline_of

        now = datetime(2026, 12, 8, tzinfo=UTC)
        value = self._value(
            validity="pending_review",
            review={"against": "00000000-0000-4000-8000-000000000001",
                    "created_at": (now - timedelta(days=8)).isoformat(),
                    "deadline": (now - timedelta(days=1)).isoformat()},
        )
        assert review_deadline_of(value) is not None
        fresh = self._value(validity="current")
        assert review_deadline_of(fresh) is None


@pytest.mark.filterwarnings("ignore")
class TestSweepInterval:
    def test_interval_seconds_from_spec(self) -> None:
        from app.crons.memory_ttl_sweeper import sweep_interval_seconds

        assert sweep_interval_seconds({"memory": {"ttl": {"sweep_interval_hours": 2}}}) == 7200
        assert sweep_interval_seconds({}) == 86400  # 缺省回落 24h（契约初值）


class TestItemValueKindField:
    """缺陷修复（2026-12-11）：MemoryItemValue 增可选 `kind`（memory-data-model §3.2 v1.11）
    ——抽取写入条目从候选带过 episodic/procedural；历史条目/非抽取 origin 缺省 None
    （向后兼容，extra=forbid 下未知键仍拒收）。"""

    def test_kind_episodic_carried_into_dump(self) -> None:
        from app.schemas.memory import MemoryItemValue

        value = MemoryItemValue(
            text="用户的主力技术栈是 Vue3",
            category="fact",
            origin="extracted",
            confidence=0.9,
            importance=0.9,
            thread_id="00000000-0000-4000-8000-000000000001",
            turn_id="00000000-0000-4000-8000-000000000002",
            source_turn_ids=["00000000-0000-4000-8000-000000000002"],
            kind="episodic",
        )
        assert value.kind == "episodic"
        assert value.model_dump(mode="json", exclude_none=True)["kind"] == "episodic"

    def test_kind_optional_backward_compatible(self) -> None:
        from app.schemas.memory import MemoryItemValue

        value = MemoryItemValue(
            text="历史条目无 kind",
            category="fact",
            origin="user_manual",
            confidence=1.0,
            importance=1.0,
        )
        assert value.kind is None
        assert "kind" not in value.model_dump(mode="json", exclude_none=True)
