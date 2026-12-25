"""后台记忆抽取管道（memory-api.md §3.3 v1.6 八步序 / §4.12~4.14 jobs 三端点；
memory-data-model.md §4.2/§6/§7；M6 批次 6 MB4/REQ-040）。

八步管线（v1.6 顺序，REQ-068 已裁决）：
①抽取（memory.extract 提示词 + chat-speed〔MQ-3〕+ thinking=off + 形态 B
json_schema——M5 b0 探针先例 ``.bind(temperature=0, response_format=json_schema)``
strict=False）→ ②schema 合法性门（去噪第一道门；丢弃候选不落库，计数走日志）→
③PII 门（扫描候选全部字符串字段 text/subject/predicate/object/directive，任一命中
整条丢弃 fail-close；**落库形态**=命中候选全部字段「[已脱敏]」占位覆写——结构保留
供评测回放、零 PII 原文落库；计数独立归因不混入置信门噪音统计）→ ④置信门
0.7（extraction.candidate_min_confidence）→ ⑤批内 hash 去重（text.strip() sha256）
→ ⑥embed+asearch similar_top_k=5（同 namespace validity=current）→ ⑦consolidate
四操作仲裁（ADD / UPDATE=旧条 superseded+superseded_by 新 key / DELETE=软失效
stale 零物理删除 / NOOP；冲突命中 HITL 门=memory.conflict.policy → 新条
pending_review；**UPDATE new_text apply 前过 PII 门，命中该 op 不执行**）→
⑧aput+审计 memory_events（actor=pipeline 挂 job_id）+profile_update（仅
profile_enabled=true；产出过 PII 门命中=整版不写入保留旧版）。

无痕防线（§7 前置门）：输入构造（spawn_idle_job/create_manual_job）与执行时点
（run_job）双重物理过滤 incognito=true 与 cancel_reason='rolled_back' 轮——无痕轮
物理不进抽取输入。

触发面：trigger A=轮 done 后线程 idle ``memory.extraction.trigger_idle_minutes``(5)
无新轮 → 进程内入队（ExtractionRuntime.note_activity/_idle_fire；无痕轮 done 同样
参与 idle 计时——由 TurnRunner 活动钩子承载）；startup_recover=启动钩子恢复
pending/running（running 复位 pending 重跑整链——**重启恢复不得以已落库 candidates
作为 apply 输入**，§4.2 钉注）；手动触发=POST jobs（不受 implicit_learning_enabled
限制）。trigger B 默认关（MDQ-7，不实现）。

Langfuse per-job trace：trace_id=hex(job_id)、session=thread_id，observation 三
run_name（memory.extract/memory.consolidate/memory.profile_update），成本按 job 可查
（REQ-027 口径）；usage 回写 {prompt_tokens, completion_tokens, total_tokens,
cost_usd=None}——cost 沿 M2 先例（USD 换算通道不可得）。

红线：SQL 全参数绑定（ORM 表达式）；namespace 用户隔离（第二元=uid）；日志/审计/
candidates 零 PII 原文；api 层零业务逻辑（本文件全量承接）。
"""
import asyncio
import hashlib
import json
import uuid as uuid_module
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, AsyncIterator, Callable, Mapping

from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config_center.defaults import MODEL_MAPPING_CONFIG
from app.core.logger import AgentLog
from app.db.models import MemoryEvent, MemoryExtractionJob, Thread, Turn, UserMemorySettings
from app.exception import (
    MemoryDisabledException,
    MemoryJobConflictException,
    NotFoundException,
)
from app.schemas.memory import (
    PROFILE_MARKDOWN_MAX_CHARS,
    MemoryAppliedEntry,
    MemoryItemValue,
    MemoryJobBrief,
    MemoryJobDetail,
    MemoryJobListResponse,
    MemoryJobUsage,
    MemoryReviewState,
)
from app.services.base import BaseService
from app.services.memory_service import (
    _PII_EXT_PATTERN_TIMEOUT_S,
    _PII_SCAN_MAX_CHARS,
    _PROFILE_MAX_TOKENS_DEFAULT,
    _compile_ext_patterns,
    _memory_spec,
    load_spec_payload,
    scan_pii_final,
)

__all__ = [
    "ExtractionRuntime",
    "MemoryExtractionService",
    "apply_confidence_gate",
    "apply_hash_dedupe",
    "apply_pii_gate",
    "build_conversation_block",
    "conflict_gate_hit",
    "get_extraction_runtime",
    "normalize_consolidate_decisions",
    "validate_extract_payload",
]

_MAPPING_DATA_ID = "ai_search.model.mapping.json"

#: 手动触发增量扫描上限（防御帽——单线程积压极端面的扫描界；全量增量常规 ≤百级）
_INCREMENT_SCAN_LIMIT = 500

#: consolidate new_text 防御截断（§3.2 text 1~500——模型超产截断防 ValueError 失败）
_NEW_TEXT_MAX_CHARS = 500

#: PII 命中候选的占位覆写值（「[已脱敏]」——结构保留、零原文，§3.3 落库形态）
_SANITIZED_PLACEHOLDER = "[已脱敏]"

#: 候选可扫描字符串字段（§3.3 扫描面逐字；scope 为枚举不扫）
_PII_SCAN_FIELDS: tuple[str, ...] = ("text", "subject", "predicate", "object", "directive")

#: 候选清理后的键面（未知键丢弃——MemoryItemValue extra=forbid 前置防线）
_CANDIDATE_KEYS: tuple[str, ...] = (
    "kind", "text", "subject", "predicate", "object", "directive", "scope",
    "category", "importance", "confidence", "effective_at", "expires_at",
)

#: kind 二值（§1 memory.extract v1.34 schema）
_CANDIDATE_KINDS: frozenset[str] = frozenset({"episodic", "procedural"})

#: consolidate op 四值（§3.3）
_CONSOLIDATE_OPS: frozenset[str] = frozenset({"ADD", "UPDATE", "DELETE", "NOOP"})

#: 冲突升级门缺省（memory.conflict 子节缺键回落=契约初值，nacos-config.md §3）
_CONFLICT_POLICY_DEFAULT = "hybrid"
_CONFLICT_GATE_IMPORTANCE_DEFAULT = 0.8
_CONFLICT_GATE_CATEGORIES_DEFAULT: tuple[str, ...] = ("fact", "style")
_CONFLICT_TIMEOUT_DAYS_DEFAULT = 7

#: 置信门/相似检索缺省（memory.extraction 子节缺键回落=契约初值）
_CANDIDATE_MIN_CONFIDENCE_DEFAULT = 0.7
#: AUDN UPDATE 第二道置信门缺省（memory-data-model.md §11 MDQ-4 破坏性不对称/
#: :345 逐字「AUDN UPDATE 需 update_min_confidence(0.85)」；nacos-config §3 同锁）
_UPDATE_MIN_CONFIDENCE_DEFAULT = 0.85
_SIMILAR_TOP_K_DEFAULT = 5
_ANSWER_HEAD_CHARS_DEFAULT = 500
_TRIGGER_IDLE_MINUTES_DEFAULT = 5

# ---- 形态 B json_schema（M5 b0 探针钉形：strict=False——候选 schema 含条件可选
# 字段，strict=True 强制全 required 与条件必填矛盾；探针 §1.1 取舍逐字） ----

_EXTRACT_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["episodic", "procedural"]},
        "text": {"type": "string"},
        "subject": {"type": ["string", "null"]},
        "predicate": {"type": ["string", "null"]},
        "object": {"type": ["string", "null"]},
        "directive": {"type": ["string", "null"]},
        "scope": {"type": ["string", "null"], "enum": ["global", "thread", None]},
        "category": {
            "type": "string",
            "enum": ["style", "source", "language", "region", "interest", "fact", "other"],
        },
        "importance": {"type": "number"},
        "confidence": {"type": "number"},
        "effective_at": {"type": ["string", "null"]},
        "expires_at": {"type": ["string", "null"]},
    },
    "required": [
        "kind", "text", "category", "importance", "confidence",
    ],
}

EXTRACT_JSON_SCHEMA: dict[str, Any] = {
    "name": "memory_extract",
    "strict": False,
    "schema": {
        "type": "object",
        "properties": {"candidates": {"type": "array", "items": _EXTRACT_CANDIDATE_SCHEMA}},
        "required": ["candidates"],
    },
}

CONSOLIDATE_JSON_SCHEMA: dict[str, Any] = {
    "name": "memory_consolidate",
    "strict": False,
    "schema": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["ADD", "UPDATE", "DELETE", "NOOP"]},
                "target_key": {"type": ["string", "null"]},
                "new_text": {"type": ["string", "null"]},
                "reason": {"type": ["string", "null"]},
            },
            "required": ["op"],
        },
    },
}


# ---- ②schema 合法性门（纯函数） ----


def _valid_iso_or_none(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_score(value: Any) -> float | None:
    """候选分值校验（0~1 数值；bool 排除——None=非法）。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    value_f = float(value)
    return value_f if 0.0 <= value_f <= 1.0 else None


def validate_extract_payload(raw: Any) -> list[dict[str, Any]]:
    """②schema 合法性门：不合结构判噪音整条丢弃（计数走日志，§3.3/v1.5 裁决 #1）。

    - wire 形必须是 ``{"candidates": [...]}`` 且 candidates 为列表——否则零候选；
    - 每条候选 dict：kind∈{episodic,procedural}；text 非空字符串 ≤500；category 七值；
      importance/confidence 数值 0~1；episodic 必填 subject/predicate/object 非空
      （冲突判定键）；procedural 必填 directive 非空 + scope∈{global,thread}；
      effective_at/expires_at 缺省 null 或 ISO 可解析；
    - 返回清理后的候选列表（未知键丢弃——MemoryItemValue extra=forbid 前置防线）。
    """
    dropped = 0
    out: list[dict[str, Any]] = []
    candidates = raw.get("candidates") if isinstance(raw, Mapping) else None
    if not isinstance(candidates, list):
        return []
    for item in candidates:
        cleaned = _clean_candidate(item)
        if cleaned is None:
            dropped += 1
            continue
        out.append(cleaned)
    if dropped:
        AgentLog(
            message=f"memory 抽取 schema 门丢弃 {dropped} 条噪音候选（计数走日志不落审计）",
            graph="memory",
        ).warning()
    return out


def _clean_candidate(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        return None
    kind = item.get("kind")
    text = item.get("text")
    category = item.get("category")
    importance = item.get("importance")
    confidence = item.get("confidence")
    if kind not in _CANDIDATE_KINDS:
        return None
    if not isinstance(text, str) or not (1 <= len(text.strip()) <= 500):
        return None
    if category not in ("style", "source", "language", "region", "interest", "fact", "other"):
        return None
    importance_f = _valid_score(importance)
    confidence_f = _valid_score(confidence)
    if importance_f is None or confidence_f is None:
        return None
    subject = item.get("subject")
    predicate = item.get("predicate")
    obj = item.get("object")
    directive = item.get("directive")
    scope = item.get("scope")
    if kind == "episodic":
        if not (_nonempty_str(subject) and _nonempty_str(predicate) and _nonempty_str(obj)):
            return None
        if directive:
            return None  # episodic 不带 directive（形态二分，§3.2 v1.34）
    else:  # procedural
        if not _nonempty_str(directive) or scope not in ("global", "thread"):
            return None
        if subject or predicate or obj:
            return None
    if not _valid_iso_or_none(item.get("effective_at")):
        return None
    if not _valid_iso_or_none(item.get("expires_at")):
        return None
    cleaned: dict[str, Any] = {}
    for key in _CANDIDATE_KEYS:
        cleaned[key] = item.get(key)
    cleaned["text"] = text.strip()
    cleaned["importance"] = importance_f
    cleaned["confidence"] = confidence_f
    return cleaned


# ---- ③PII 门（纯函数编排——扫描原语/扩展并集装载复用 memory_service 内核） ----


async def _scan_text_for_pii(
    ext_patterns: tuple, text: str, *, max_chars: int = _PII_SCAN_MAX_CHARS
) -> str | None:
    """单字段扫描：种子+占位词（同步原语）→ 扩展正则（线程+超时包络，§7.1）。

    max_chars=扫描窗（缺省 500=候选字段长度域；profile 产出通道传
    PROFILE_MARKDOWN_MAX_CHARS=2000 全量域——评审 f22：扫描窗必须 ≥ 写面长度域）。
    返回 None=通过；返回命中类目描述=命中（与 MemoryService._pii_final_check 同形）。
    """
    try:
        verdict = scan_pii_final(text, max_chars=max_chars)
        if isinstance(verdict, list):
            if verdict:
                return "pii:" + ",".join(sorted({f.kind for f in verdict}))
        else:
            return "placeholder"
        for pattern in ext_patterns:
            try:
                hit = await asyncio.wait_for(
                    asyncio.to_thread(pattern.search, text[:max_chars]),
                    timeout=_PII_EXT_PATTERN_TIMEOUT_S,
                )
            except (TimeoutError, asyncio.TimeoutError):
                AgentLog(
                    message="memory.pii_gate 扩展 pattern 匹配超时——该条停用（fail-close 不扩散）",
                    graph="memory",
                ).warning()
                continue
            if hit is not None:
                return "ext_pattern"
        return None
    except Exception as exc:  # noqa: BLE001 —— 门自身异常=fail-close（ADR-M6 ⑤）
        AgentLog(
            message=f"memory 抽取 PII 门异常——按命中处置（fail-close）：{type(exc).__name__}",
            graph="memory",
        ).warning()
        return "fail_close"


async def apply_pii_gate(
    candidates: list[dict[str, Any]], spec_payload: Mapping[str, Any] | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """③PII 门：任一扫描字段命中=整条候选丢弃（不做局部保留——2026-11-24 裁决①）。

    返回 ``(passed, persisted, rejected_count)``：
    - passed=过门候选（进后续管线）；
    - persisted=落库形态（schema 门存活候选全集——命中候选全部字符串字段逐一
      「[已脱敏]」占位覆写，结构保留供评测回放，任何字段不落 PII 原文）；
    - rejected_count=命中条数（独立归因，`memory.pii_rejected` 不混入置信门噪音）。
    """
    ext_patterns = _compile_ext_patterns(
        dict(spec_payload) if isinstance(spec_payload, Mapping) else {}
    )
    passed: list[dict[str, Any]] = []
    persisted: list[dict[str, Any]] = []
    rejected = 0
    for candidate in candidates:
        hit_reason: str | None = None
        for field in _PII_SCAN_FIELDS:
            value = candidate.get(field)
            if not (isinstance(value, str) and value):
                continue
            verdict = await _scan_text_for_pii(ext_patterns, value)
            if verdict is not None:
                hit_reason = verdict
                break
        if hit_reason is None:
            passed.append(candidate)
            persisted.append(candidate)
        else:
            rejected += 1
            sanitized = dict(candidate)
            for field in _PII_SCAN_FIELDS:
                if isinstance(sanitized.get(field), str) and sanitized[field]:
                    sanitized[field] = _SANITIZED_PLACEHOLDER
            persisted.append(sanitized)
    if rejected:
        AgentLog(
            message=f"memory 抽取 PII 门拦截 {rejected} 条候选（计数独立归因，零 payload）",
            graph="memory",
        ).warning()
    return passed, persisted, rejected


# ---- ④置信门 / ⑤批内 hash 去重（纯函数） ----


def apply_confidence_gate(
    candidates: list[dict[str, Any]], min_confidence: float
) -> tuple[list[dict[str, Any]], int]:
    """④置信门：confidence < min_confidence 丢弃（importance 不作门槛——衰减基数）。"""
    passed = [c for c in candidates if float(c.get("confidence") or 0.0) >= min_confidence]
    return passed, len(candidates) - len(passed)


def apply_hash_dedupe(
    candidates: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """⑤批内 hash 去重：text.strip() sha256 同 hash 保留首条（近重复不用 SimHash——
    溯源报告 §3.1 FAQ 判据）。"""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    dup = 0
    for candidate in candidates:
        digest = hashlib.sha256(str(candidate.get("text", "")).strip().encode("utf-8")).hexdigest()
        if digest in seen:
            dup += 1
            continue
        seen.add(digest)
        unique.append(candidate)
    return unique, dup


# ---- 输入装配 / HITL 冲突门（纯函数） ----


def build_conversation_block(rows: list[dict[str, Any]], *, answer_head_chars: int) -> str:
    """抽取输入装配：逐轮「用户：query 全文 / 助手：answer_head ≤N chars」对。

    输入面白名单（§7）：只读 turns.query 与 answer_md 头部——搜索结果元数据/网页
    原文/KB 内容物理不在管道中（调用方只喂本函数两列）。
    """
    sections: list[str] = []
    for row in rows:
        head = str(row.get("answer_head") or "")[: max(int(answer_head_chars), 0)]
        answer = head if head.strip() else "（无回答）"
        sections.append(
            f"[轮 {row.get('turn_id', '')}]\n用户：{row.get('query', '')}\n助手：{answer}"
        )
    return "\n\n".join(sections)


def conflict_gate_hit(
    spec_payload: Mapping[str, Any] | None, *, importance: float, category: str
) -> bool:
    """冲突 HITL 门判定（memory.conflict.policy，§6/ADR-M5）。

    - ask_user：恒升级；auto_time_first：恒不升级（时间新者优先直裁）；
    - hybrid（缺省）：importance ≥ gate_importance_min(0.8) 或 category ∈
      gate_categories(["fact","style"]) 升级；缺子节/缺键回落契约初值。
    """
    node = _memory_spec(dict(spec_payload) if isinstance(spec_payload, Mapping) else {}).get("conflict")
    node = node if isinstance(node, Mapping) else {}
    policy = node.get("policy", _CONFLICT_POLICY_DEFAULT)
    if policy == "ask_user":
        return True
    if policy == "auto_time_first":
        return False
    gate_min = float(node.get("gate_importance_min", _CONFLICT_GATE_IMPORTANCE_DEFAULT))
    gate_categories = node.get("gate_categories", list(_CONFLICT_GATE_CATEGORIES_DEFAULT))
    if not isinstance(gate_categories, list):
        gate_categories = list(_CONFLICT_GATE_CATEGORIES_DEFAULT)
    return importance >= gate_min or category in gate_categories


def _parse_llm_json(content: str) -> Any:
    """LLM JSON 解析（形态 B 返回 JSON 文本；代码围栏/前后杂讯防御剥离）。"""
    text = (content or "").strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1:]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for opener, closer in (("{", "}"), ("[", "]")):
            start = text.find(opener)
            end = text.rfind(closer)
            if start != -1 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except json.JSONDecodeError:
                    continue
        raise ValueError("memory LLM 输出不可解析为 JSON")


def normalize_consolidate_decisions(raw: Any) -> list[Any]:
    """consolidate 决策 wire 形归一（评审 f2 钉齐；纯函数）：**双形收**——

    - 包裹形 ``{"decisions": [...]}``：memory.consolidate 提示词教形（提示词是
      模型唯一可靠可见的形态指令——SYS-1 json_schema 被上游忽略；extract 侧
      validate_extract_payload 同款「代码适配提示词包裹形」先例）；
    - 裸数组 ``[...]``：CONSOLIDATE_JSON_SCHEMA 声明形（SYS-1 修复后 schema
      主导时模型回落此形，原生路径不回归）；
    - 两者皆非 → ``[]``（原噪音语义不变——零决策=全 NOOP，job 照常走完）。

    修复前只有裸数组分支：模型遵提示词输出包裹形时决策整批静默丢弃、
    job 照常 completed（applied=[]），四操作仲裁全空转。
    """
    if isinstance(raw, Mapping) and isinstance(raw.get("decisions"), list):
        return list(raw["decisions"])
    if isinstance(raw, list):
        return raw
    return []


def _utcnow() -> datetime:
    return datetime.now(UTC)


# ---- 业务服务 ----


class MemoryExtractionService(BaseService):
    """抽取任务业务服务（jobs CRUD 请求面 + run_job worker 面双形态）。

    - 请求面（api 依赖注入 db）：create_manual_job / list_jobs / get_job——只 flush
      不 commit（事务边界在 get_db；POST 入队前显式 commit 由路由层承担——kb.py
      短事务例外先例，保证 worker 新 session 读到已提交行）；
    - worker 面（ExtractionRuntime 构造，db=None）：run_job / spawn_idle_job 全程
      走 ``_tx`` 自管短事务（LLM 耗时段零连接占用——TurnRunner/KB worker 例外同款）。
    """

    def __init__(
        self,
        db: AsyncSession | None,
        store: AsyncPostgresStore,
        *,
        session_factory: Callable[[], Any] | None = None,
        spec_payload_provider: Any = load_spec_payload,
        model_factory: Callable[[], Any] | None = None,
        enqueue: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(db)  # type: ignore[arg-type] —— worker 形态 db=None（run_job 走 _tx）
        self._store = store
        self._session_factory = session_factory
        self._spec_payload_provider = spec_payload_provider
        self._model_factory = model_factory
        self._enqueue = enqueue

    # ---- 短事务与配置 ----

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncSession]:
        if self._session_factory is None:
            raise RuntimeError("worker 形态必须注入 session_factory")
        async with self._session_factory() as session:
            yield session
            await session.commit()

    def _spec(self) -> dict[str, Any]:
        payload = self._spec_payload_provider()
        return dict(payload) if isinstance(payload, Mapping) else {}

    def _extraction_params(self) -> dict[str, float]:
        raw = _memory_spec(self._spec()).get("extraction")
        node: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        try:
            min_conf = float(node.get("candidate_min_confidence", _CANDIDATE_MIN_CONFIDENCE_DEFAULT))
        except (TypeError, ValueError):
            min_conf = _CANDIDATE_MIN_CONFIDENCE_DEFAULT
        try:
            top_k = int(float(node.get("similar_top_k", _SIMILAR_TOP_K_DEFAULT)))
        except (TypeError, ValueError):
            top_k = _SIMILAR_TOP_K_DEFAULT
        try:
            head = int(float(node.get("answer_head_chars", _ANSWER_HEAD_CHARS_DEFAULT)))
        except (TypeError, ValueError):
            head = _ANSWER_HEAD_CHARS_DEFAULT
        try:
            upd_conf = float(node.get("update_min_confidence", _UPDATE_MIN_CONFIDENCE_DEFAULT))
        except (TypeError, ValueError):
            upd_conf = _UPDATE_MIN_CONFIDENCE_DEFAULT
        return {
            "candidate_min_confidence": min_conf,
            "update_min_confidence": upd_conf,
            "similar_top_k": float(top_k),
            "answer_head_chars": float(head),
        }

    def _conflict_timeout_days(self) -> int:
        raw = _memory_spec(self._spec()).get("conflict")
        node: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        try:
            return int(float(node.get("ask_user_timeout_days", _CONFLICT_TIMEOUT_DAYS_DEFAULT)))
        except (TypeError, ValueError):
            return int(_CONFLICT_TIMEOUT_DAYS_DEFAULT)

    @staticmethod
    def _memories_namespace(user_id: str) -> tuple[str, str, str]:
        return ("users", user_id, "memories")

    async def _settings_row(
        self, session: AsyncSession, user_id: str
    ) -> UserMemorySettings | None:
        row = await session.get(UserMemorySettings, uuid_module.UUID(user_id))
        if row is None:
            from app.core.config import common_settings  # noqa: PLC0415

            if user_id == common_settings.default_user_id:
                row = UserMemorySettings(user_id=uuid_module.UUID(user_id))
                session.add(row)
                await session.flush()
        return row

    def _build_model(self) -> Any:
        if self._model_factory is not None:
            return self._model_factory()
        # 生产装配：model.mapping.memory（缺省 chat-speed，MQ-3）+ thinking=off（§3.3）
        import app.utils.reasoning_chat_model  # noqa: F401 —— 注册副作用（幂等）
        from app.agent.llm import build_chat_model

        alias = MODEL_MAPPING_CONFIG["memory"]
        try:
            from app.config_center import get_asset_center

            snapshot = get_asset_center().snapshot(_MAPPING_DATA_ID)
            if snapshot is not None:
                value = snapshot.payload.get("memory")
                if isinstance(value, str) and value.strip():
                    alias = value
        except Exception:  # noqa: BLE001 —— 快照不可用回落内置默认（resolve_prompt 同款）
            pass
        return build_chat_model(alias, thinking="off")

    # ---- jobs 三端点请求面（§4.12~4.14；api 层零业务逻辑——全部下沉本层） ----

    async def create_manual_job(self, *, user_id: str, thread_id: str) -> tuple[str, str]:
        """手动触发/补偿（§4.14）：404001 线程不存在/跨用户同形；403001
        memory_enabled=false；409004 已有 pending/running（预查 + DB 部分唯一索引
        兜底双防线）；**不受 implicit_learning_enabled 限制**。

        返回 (job_id, status)；pending 任务由路由层 commit 后入队（enqueue 缝）。
        """
        thread = await self.db.get(Thread, uuid_module.UUID(thread_id))
        if thread is None or str(thread.user_id) != user_id:
            raise NotFoundException("线程不存在")
        settings = await self._settings_row(self.db, user_id)
        if settings is not None and not settings.memory_enabled:
            raise MemoryDisabledException("记忆功能已关闭")
        active = await self._active_job_exists(self.db, thread_id)
        if active:
            raise MemoryJobConflictException("该线程已有进行中的记忆抽取任务")
        input_ids, increment_nonempty = await self._build_input_turn_ids(
            self.db, thread_id
        )
        row = MemoryExtractionJob(
            user_id=uuid_module.UUID(user_id),
            thread_id=uuid_module.UUID(thread_id),
            trigger_type="manual",
            status="pending" if input_ids else "skipped",
            input_turn_ids=input_ids,
            finished_at=_utcnow() if not input_ids else None,
        )
        self.db.add(row)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            # DB 兜底：并发窗撞 uq_mem_jobs_thread_active（部分唯一索引）→ 409004
            await self.db.rollback()
            AgentLog(
                message=f"手动触发抽取撞活动任务唯一索引（DB 兜底 409004）：thread_id={thread_id}",
                graph="memory",
            ).warning()
            raise MemoryJobConflictException("该线程已有进行中的记忆抽取任务") from exc
        if increment_nonempty and not input_ids:
            AgentLog(
                message=f"手动触发抽取增量全为无痕/rollback 轮——job skipped：thread_id={thread_id}",
                graph="memory",
            ).info()
        return str(row.id), row.status

    async def list_jobs(
        self,
        *,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        thread_id: str | None = None,
    ) -> MemoryJobListResponse:
        """任务列表（§4.12）：user 归属过滤 + status/thread_id 精确过滤 +
        created_at desc（idx_mem_jobs_user_created 同序）。"""
        conditions = [MemoryExtractionJob.user_id == user_id]
        if status:
            conditions.append(MemoryExtractionJob.status == status)
        if thread_id:
            conditions.append(MemoryExtractionJob.thread_id == thread_id)
        total = int(await self.db.scalar(select(func.count()).select_from(MemoryExtractionJob).where(*conditions)) or 0)
        rows = (
            await self.db.scalars(
                select(MemoryExtractionJob)
                .where(*conditions)
                .order_by(MemoryExtractionJob.created_at.desc())
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return MemoryJobListResponse(
            total=total, items=[self._job_brief(row) for row in rows]
        )

    async def get_job(self, *, user_id: str, job_id: str) -> MemoryJobDetail:
        """任务详情（§4.13）：不存在或不属于当前用户一律 404001（归属即隔离）。"""
        row = await self.db.get(MemoryExtractionJob, job_id)
        if row is None or str(row.user_id) != user_id:
            raise NotFoundException("抽取任务不存在")
        return self._job_detail(row)

    @staticmethod
    def _job_brief(row: MemoryExtractionJob) -> MemoryJobBrief:
        usage = row.usage if isinstance(row.usage, dict) else {}
        error = row.error if isinstance(row.error, dict) else {}
        return MemoryJobBrief(
            job_id=str(row.id),
            thread_id=str(row.thread_id),
            trigger_type=row.trigger_type,
            status=row.status,
            input_turn_count=len(row.input_turn_ids or []),
            applied_count=len(row.applied or []),
            fail_reason=error.get("message"),
            usage=MemoryJobUsage(
                total_tokens=usage.get("total_tokens"),
                cost_usd=usage.get("cost_usd"),
            ),
            started_at=row.started_at,
            finished_at=row.finished_at,
            created_at=row.created_at,
        )

    def _job_detail(self, row: MemoryExtractionJob) -> MemoryJobDetail:
        brief = self._job_brief(row)
        return MemoryJobDetail(
            **brief.model_dump(),
            applied=[
                MemoryAppliedEntry(
                    op=str(entry.get("op", "")),
                    key=entry.get("key"),
                    reason=entry.get("reason"),
                )
                for entry in (row.applied or [])
                if isinstance(entry, Mapping)
            ],
            input_turn_ids=[str(t) for t in (row.input_turn_ids or [])],
        )

    # ---- trigger A：增量输入构造 + idle 入队 ----

    @staticmethod
    async def _active_job_exists(session: AsyncSession, thread_id: str) -> bool:
        stmt = (
            select(MemoryExtractionJob.id)
            .where(
                MemoryExtractionJob.thread_id == thread_id,
                MemoryExtractionJob.status.in_(("pending", "running")),
            )
            .limit(1)
        )
        return (await session.scalar(stmt)) is not None

    @staticmethod
    async def _active_turn_exists(session: AsyncSession, thread_id: str) -> bool:
        stmt = (
            select(Turn.id)
            .where(
                Turn.thread_id == thread_id,
                Turn.status.in_(("pending", "running", "queued")),
            )
            .limit(1)
        )
        return (await session.scalar(stmt)) is not None

    @staticmethod
    async def _build_input_turn_ids(
        session: AsyncSession, thread_id: str
    ) -> tuple[list[str], bool]:
        """增量输入构造：未消费轮集合 −（无痕 ∪ rolled_back）。

        消费判定 = 该 thread 全部既有 job 的 input_turn_ids 并集（skipped 任务
        input 恒空、不产生消费）；返回 (input_ids, 增量是否非空)。
        """
        rows = (
            await session.scalars(
                select(MemoryExtractionJob.input_turn_ids).where(
                    MemoryExtractionJob.thread_id == thread_id
                )
            )
        ).all()
        consumed: set[str] = set()
        for ids in rows:
            if isinstance(ids, list):
                consumed.update(str(t) for t in ids)
        turns = (
            await session.scalars(
                select(Turn)
                .where(Turn.thread_id == thread_id)
                .order_by(Turn.created_at.asc())
                .limit(_INCREMENT_SCAN_LIMIT)
            )
        ).all()
        increment = [t for t in turns if str(t.id) not in consumed]
        if not increment:
            return [], False
        input_rows = [
            t for t in increment
            if not bool(getattr(t, "incognito", False))
            and getattr(t, "cancel_reason", None) != "rolled_back"
        ]
        return [str(t.id) for t in input_rows], True

    async def spawn_idle_job(self, thread_id: str) -> str | None:
        """trigger A idle 触发（进程内队列，§3.3）：活动任务/进行中轮互斥 →
        增量空=不入队；增量全为无痕/rollback=建 skipped 任务（无新内容语义，不入队）；
        否则建 pending 任务返回 job_id（调用方入队）。"""
        async with self._tx() as session:
            if await self._active_job_exists(session, thread_id):
                return None
            if await self._active_turn_exists(session, thread_id):
                return None
            thread = await session.get(Thread, thread_id)
            if thread is None:
                return None
            user_id = str(thread.user_id)
            input_ids, increment_nonempty = await self._build_input_turn_ids(
                session, thread_id
            )
            if not increment_nonempty:
                return None
            row = MemoryExtractionJob(
                user_id=uuid_module.UUID(user_id),
                thread_id=uuid_module.UUID(thread_id),
                trigger_type="thread_idle",
                status="pending" if input_ids else "skipped",
                input_turn_ids=input_ids,
                finished_at=_utcnow() if not input_ids else None,
            )
            session.add(row)
            await session.flush()
            job_id = str(row.id)
        if not input_ids:
            AgentLog(
                message=f"idle 触发增量全为无痕/rollback 轮——job skipped（无新内容）：thread_id={thread_id}",
                graph="memory",
            ).info()
            return None
        return job_id

    # ---- worker：八步管线（§3.3 v1.6 序） ----

    async def run_job(self, job_id: str) -> None:
        """执行单个任务（幂等防御：行缺失/非 pending 直接返回）。"""
        job = await self._load_job(job_id)
        if job is None or job.status != "pending":
            return
        user_id = str(job.user_id)
        # 执行时点开关复核（memory_enabled=false 停调度；auto 触发并看
        # implicit_learning_enabled——§4.2 生效边界）
        async with self._tx() as session:
            fresh = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            settings = await self._settings_row(session, user_id)
        if fresh is None or fresh.status != "pending":
            return
        if settings is not None and not settings.memory_enabled:
            await self._finish_skipped(job_id, reason="memory_disabled")
            return
        if (
            job.trigger_type in ("thread_idle", "startup_recover")
            and settings is not None
            and not settings.implicit_learning_enabled
        ):
            await self._finish_skipped(job_id, reason="implicit_learning_disabled")
            return
        # 无痕防线（执行时点二次物理过滤——§7 前置门，行被篡改也拦）
        input_rows = await self._load_input_turns(fresh)
        if not input_rows:
            await self._finish_skipped(job_id, reason="no_extractable_input")
            return
        await self._mark_running(job_id)
        callbacks = self._job_callbacks(job_id=job_id, user_id=user_id)
        try:
            candidates, applied, usage = await self._execute_pipeline(
                fresh, input_rows, callbacks
            )
        except Exception as exc:  # noqa: BLE001 —— 管道失败=job failed（管理面可见，§0）
            await self._finish_failed(job_id, exc)
            return
        await self._finish_completed(job_id, candidates=candidates, applied=applied, usage=usage)

    async def _load_job(self, job_id: str) -> MemoryExtractionJob | None:
        async with self._tx() as session:
            return await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))

    async def _load_input_turns(self, job: MemoryExtractionJob) -> list[Turn]:
        ids = [str(t) for t in (job.input_turn_ids or [])]
        if not ids:
            return []
        async with self._tx() as session:
            rows = (
                await session.scalars(
                    select(Turn).where(
                        Turn.id.in_([uuid_module.UUID(t) for t in ids]),
                        Turn.thread_id == job.thread_id,
                    )
                )
            ).all()
        return [
            row
            for row in rows
            if not bool(getattr(row, "incognito", False))
            and getattr(row, "cancel_reason", None) != "rolled_back"
        ]

    def _job_callbacks(self, *, job_id: str, user_id: str) -> list[Any]:
        """Langfuse per-job callbacks（trace_id=hex(job_id)——成本按 job 可查）。"""
        try:
            from app.core.observability import build_job_callbacks

            return build_job_callbacks(job_id=job_id, user_id=user_id)
        except Exception:  # noqa: BLE001 —— 观测构建失败不阻塞管道
            return []

    def _langfuse_metadata(self, job: MemoryExtractionJob) -> dict[str, Any]:
        return {
            "langfuse_session_id": str(job.thread_id),
            "langfuse_user_id": str(job.user_id),
            "langfuse_tags": ["memory_extraction"],
            "job_id": str(job.id),
        }

    async def _call_llm(
        self,
        *,
        run_name: str,
        prompt_text: str,
        schema: dict[str, Any] | None,
        callbacks: list[Any],
        metadata: dict[str, Any],
    ) -> tuple[str, dict[str, int]]:
        """单次 LLM 调用（形态 B json_schema 绑定——M5 b0 探针先例）+ usage 累计。

        返回 (content, usage_delta)；usage 缺失/畸形按零计（usage 回写 best-effort）。
        """
        model = self._build_model()
        if schema is not None:
            model = model.bind(temperature=0, response_format={"type": "json_schema", "json_schema": schema})
        config: dict[str, Any] = {
            "run_name": run_name,
            "metadata": dict(metadata),
        }
        if callbacks:
            config["callbacks"] = list(callbacks)
        message = await model.ainvoke(prompt_text, config=config)
        content = message.content if isinstance(message.content, str) else str(message.content)
        raw_usage = getattr(message, "usage_metadata", None)
        delta = {
            "prompt_tokens": int(raw_usage.get("input_tokens") or 0) if isinstance(raw_usage, Mapping) else 0,
            "completion_tokens": int(raw_usage.get("output_tokens") or 0) if isinstance(raw_usage, Mapping) else 0,
        }
        delta["total_tokens"] = delta["prompt_tokens"] + delta["completion_tokens"]
        return content, delta

    async def _execute_pipeline(
        self,
        job: MemoryExtractionJob,
        input_rows: list[Turn],
        callbacks: list[Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """八步管线主体。返回 (candidates 落库形态, applied 摘要, usage)。"""
        user_id = str(job.user_id)
        ns = self._memories_namespace(user_id)
        params = self._extraction_params()
        metadata = self._langfuse_metadata(job)
        usage_acc = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def _absorb(delta: dict[str, int]) -> None:
            for key in usage_acc:
                usage_acc[key] += int(delta.get(key) or 0)

        conversation = build_conversation_block(
            [
                {
                    "turn_id": str(row.id),
                    "query": str(row.query),
                    "answer_head": str(row.answer_md or ""),
                }
                for row in input_rows
            ],
            answer_head_chars=int(params["answer_head_chars"]),
        )
        # ①抽取（提示词 resolve_prompt：Nacos 快照 → 内置默认回落）
        from app.agent.prompts import render_prompt, resolve_prompt

        extract_prompt = render_prompt(
            resolve_prompt("memory.extract"), {"conversation_block": conversation}
        )
        content, delta = await self._call_llm(
            run_name="memory.extract",
            prompt_text=extract_prompt,
            schema=EXTRACT_JSON_SCHEMA,
            callbacks=callbacks,
            metadata=metadata,
        )
        _absorb(delta)
        # ②schema 合法性门
        candidates = validate_extract_payload(_parse_llm_json(content))
        # ③PII 门（命中整条丢弃 + 占位覆写落库形态）
        passed, persisted, _rejected = await apply_pii_gate(candidates, self._spec())
        # ④置信门
        passed, _conf_dropped = apply_confidence_gate(
            passed, params["candidate_min_confidence"]
        )
        # ⑤批内 hash 去重
        passed, _dup = apply_hash_dedupe(passed)
        if not passed:
            return persisted, [], dict(usage_acc)

        # ⑥embed+asearch similar_top_k=5（同 namespace validity=current；store index
        # fields=["text"] 承载 query embed——与注入/管理面同通道）
        similar_block: list[dict[str, Any]] = []
        for candidate in passed:
            try:
                similar = await self._store.asearch(
                    ns,
                    query=str(candidate.get("text", "")),
                    filter={"validity": "current"},
                    limit=int(params["similar_top_k"]),
                )
            except Exception as exc:  # noqa: BLE001 —— 检索失败=该候选无相似面（增强层降级）
                AgentLog(
                    message=f"抽取相似检索失败——该候选按无既有记忆处理：{type(exc).__name__}",
                    graph="memory",
                ).warning()
                similar = []
            entries = []
            for item in similar:
                value = item.value if isinstance(item.value, dict) else {}
                entries.append(
                    {"key": str(item.key), "text": str(value.get("text", "")),
                     "category": str(value.get("category", ""))}
                )
            similar_block.append({"candidate": candidate["text"], "similar": entries})

        # ⑦consolidate 四操作仲裁（wire 形=包裹形/裸数组双收——normalize_consolidate_decisions）
        consolidate_prompt = render_prompt(
            resolve_prompt("memory.consolidate"),
            {
                "candidates_block": json.dumps(
                    [entry["candidate"] for entry in similar_block], ensure_ascii=False
                ),
                "similar_block": json.dumps(
                    [{"candidate": e["candidate"], "similar": e["similar"]} for e in similar_block],
                    ensure_ascii=False,
                ),
            },
        )
        content, delta = await self._call_llm(
            run_name="memory.consolidate",
            prompt_text=consolidate_prompt,
            schema=CONSOLIDATE_JSON_SCHEMA,
            callbacks=callbacks,
            metadata=metadata,
        )
        _absorb(delta)
        # wire 形归一（f2 钉齐）：包裹形（提示词教形）∪ 裸数组（schema 声明形）双收
        decisions = normalize_consolidate_decisions(_parse_llm_json(content))

        # 仲裁应用（⑧aput+审计；UPDATE 需 update_min_confidence + new_text apply 前过 PII 门）
        applied = await self._apply_decisions(
            job, passed, decisions, float(params["update_min_confidence"])
        )
        await self._run_profile_update(job, applied, callbacks, metadata, usage_acc)
        return persisted, applied, dict(usage_acc)

    async def _apply_decisions(
        self,
        job: MemoryExtractionJob,
        candidates: list[dict[str, Any]],
        decisions: list[Any],
        update_min_conf: float,
    ) -> list[dict[str, Any]]:
        """⑦/⑧仲裁应用：store 写 + memory_events 审计（actor=pipeline 挂 job_id）。

        decisions 与 candidates 按下标对位（consolidate 输入同序；缺位/越界=NOOP）。
        """
        user_id = str(job.user_id)
        ns = self._memories_namespace(user_id)
        applied: list[dict[str, Any]] = []
        for index, candidate in enumerate(candidates):
            decision = decisions[index] if index < len(decisions) else None
            if not isinstance(decision, Mapping):
                continue  # 缺位=无决策（NOOP 语义——零动作零审计）
            op = decision.get("op")
            if op not in _CONSOLIDATE_OPS or op == "NOOP":
                continue
            reason = str(decision.get("reason") or "")
            if op == "ADD":
                new_key = await self._aput_extracted(
                    ns, user_id, job, candidate, candidate["text"], "current", None
                )
                applied.append({"op": "ADD", "key": new_key, "reason": reason,
                                "text": str(candidate["text"])[:_NEW_TEXT_MAX_CHARS]})
                continue
            # UPDATE / DELETE：冲突操作——target 必须可解析
            target_key = decision.get("target_key")
            target_item = (
                await self._store.aget(ns, str(target_key)) if isinstance(target_key, str) and target_key else None
            )
            if target_item is None:
                AgentLog(
                    message=f"consolidate {op} target 不可解析——按 NOOP 处理（零动作）",
                    graph="memory",
                ).warning()
                continue
            new_text = decision.get("new_text")
            if op == "UPDATE":
                # 冻结契约辅助防线（memory-data-model §11 MDQ-4 破坏性不对称/:345 逐字
                # 「AUDN UPDATE 需 update_min_confidence(0.85)」——置信 0.7~0.85 区间
                # 候选不得执行 UPDATE（无 supersede/无 pending，旧条原状自愈零风险；
                # 决策留痕 applied 供审计可见）；两分支（直裁 supersede / HITL 升级）
                # 同受此门——低置信冲突不进审批队列
                if float(candidate["confidence"]) < update_min_conf:
                    applied.append(
                        {"op": "UPDATE", "key": str(target_key),
                         "reason": f"update_min_confidence_not_met（该 op 不执行）: {reason}"}
                    )
                    continue
                new_text = str(new_text or candidate["text"]).strip()[:_NEW_TEXT_MAX_CHARS]
                # v1.6 第⑧步前置门：UPDATE new_text apply 前过 PII 门——命中该 op 不执行
                verdict = await self._scan_candidate_text(new_text)
                if verdict is not None:
                    applied.append(
                        {"op": "UPDATE", "key": str(target_key),
                         "reason": f"pii_rejected_new_text（该 op 不执行）: {reason}"}
                    )
                    continue
                if conflict_gate_hit(self._spec(), importance=float(candidate["importance"]),
                                     category=str(candidate["category"])):
                    await self._escalate_pending_review(
                        ns, user_id, job, candidate, new_text, str(target_key)
                    )
                    applied.append(
                        {"op": "UPDATE", "key": None,
                         "reason": f"conflict_hitl_pending_review: {reason}"}
                    )
                    continue
                new_key = await self._supersede_and_write(
                    ns, user_id, job, candidate, new_text, str(target_key)
                )
                applied.append({"op": "UPDATE", "key": new_key, "reason": reason,
                                "text": new_text})
            else:  # DELETE：软失效（系统侧零物理删除，v1.5 裁决 #3）
                if conflict_gate_hit(self._spec(), importance=float(candidate["importance"]),
                                     category=str(candidate["category"])):
                    await self._escalate_pending_review(
                        ns, user_id, job, candidate, str(candidate["text"]), str(target_key)
                    )
                    applied.append(
                        {"op": "DELETE", "key": None,
                         "reason": f"conflict_hitl_pending_review: {reason}"}
                    )
                    continue
                await self._soft_invalidate(ns, user_id, job, str(target_key), reason)
                applied.append({"op": "DELETE", "key": str(target_key), "reason": reason})
        return applied

    async def _scan_candidate_text(
        self, text: str, *, max_chars: int = _PII_SCAN_MAX_CHARS
    ) -> str | None:
        """单文本 PII 扫描（consolidate new_text/profile 产出复用——含扩展正则包络）。"""
        ext_patterns = _compile_ext_patterns(self._spec())
        return await _scan_text_for_pii(ext_patterns, text, max_chars=max_chars)

    async def _aput_extracted(
        self,
        ns: tuple[str, str, str],
        user_id: str,
        job: MemoryExtractionJob,
        candidate: dict[str, Any],
        text: str,
        validity: str,
        review: MemoryReviewState | None,
    ) -> str:
        """抽取条目写入（origin=extracted；source_turn_ids=job 输入轮全集——v1.8
        证据链批次粒度 provenance）。返回新 store key。"""
        value: dict[str, Any] = {
            "text": str(text)[:500],
            "category": candidate["category"],
            "origin": "extracted",
            "confidence": float(candidate["confidence"]),
            "importance": float(candidate["importance"]),
            "validity": validity,
            "thread_id": str(job.thread_id),
            "turn_id": str(job.input_turn_ids[0]) if job.input_turn_ids else None,
            "source_turn_ids": [str(t) for t in (job.input_turn_ids or [])],
        }
        if candidate.get("subject"):
            value["subject"] = candidate["subject"]
        if candidate.get("predicate"):
            value["predicate"] = candidate["predicate"]
        if candidate.get("object"):
            value["object"] = candidate["object"]
        if candidate.get("directive"):
            value["directive"] = candidate["directive"]
        if candidate.get("scope"):
            value["scope"] = candidate["scope"]
        if candidate.get("kind"):
            # kind 从候选带过（§3.2 v1.11 增）：episodic/procedural 形态证据落库——
            # 修复前写入 value 缺 kind，mdq3 评测器 written schema 判「kind 非法: None」
            value["kind"] = candidate["kind"]
        if candidate.get("effective_at"):
            value["effective_at"] = candidate["effective_at"]
        if candidate.get("expires_at"):
            value["expires_at"] = candidate["expires_at"]
        if review is not None:
            value["review"] = review.model_dump(mode="json")
        validated = MemoryItemValue.model_validate(value)
        new_key = str(uuid_module.uuid4())
        await self._store.aput(ns, new_key, validated.model_dump(mode="json", exclude_none=True))
        await self._record_event(
            user_id=user_id,
            memory_key=new_key,
            op="review" if review is not None else "add",
            before=None,
            after=validated.model_dump(mode="json", exclude_none=True),
            reason=candidate.get("text", ""),
            job=job,
        )
        return new_key

    async def _supersede_and_write(
        self,
        ns: tuple[str, str, str],
        user_id: str,
        job: MemoryExtractionJob,
        candidate: dict[str, Any],
        new_text: str,
        target_key: str,
    ) -> str:
        """UPDATE 直裁：旧条 superseded+superseded_by（审计链保留）+ 新条 current。"""
        old_item = await self._store.aget(ns, target_key)
        old_value = dict(old_item.value) if old_item is not None else {}
        new_key = await self._aput_extracted(ns, user_id, job, candidate, new_text, "current", None)
        if old_item is not None:
            flipped = MemoryItemValue.model_validate(old_value).model_copy(
                update={"validity": "superseded", "superseded_by": uuid_module.UUID(new_key)}
            )
            flipped = MemoryItemValue.model_validate(
                flipped.model_dump(mode="json", exclude_none=True)
            )
            flipped_dict = flipped.model_dump(mode="json", exclude_none=True)
            await self._store.aput(ns, target_key, flipped_dict)
            await self._record_event(
                user_id=user_id,
                memory_key=target_key,
                op="update",
                before=old_value,
                after=flipped_dict,
                reason=f"consolidate UPDATE superseded_by={new_key}",
                job=job,
            )
        return new_key

    async def _escalate_pending_review(
        self,
        ns: tuple[str, str, str],
        user_id: str,
        job: MemoryExtractionJob,
        candidate: dict[str, Any],
        text: str,
        target_key: str,
    ) -> None:
        """冲突 HITL 升级：新条 pending_review（review.against=旧条、deadline=
        ask_user_timeout_days）；旧条裁决前持续生效（ADR-M5 无空窗）。"""
        now = _utcnow()
        review = MemoryReviewState(
            against=uuid_module.UUID(target_key),
            created_at=now,
            deadline=now + timedelta(days=self._conflict_timeout_days()),
        )
        await self._aput_extracted(ns, user_id, job, candidate, text, "pending_review", review)

    async def _soft_invalidate(
        self,
        ns: tuple[str, str, str],
        user_id: str,
        job: MemoryExtractionJob,
        target_key: str,
        reason: str,
    ) -> None:
        """DELETE 软失效：旧条 validity=stale（原位保留可 restore，零物理删除）。"""
        item = await self._store.aget(ns, target_key)
        if item is None:
            return
        before = dict(item.value)
        flipped = MemoryItemValue.model_validate(before).model_copy(
            update={"validity": "stale"}
        )
        flipped = MemoryItemValue.model_validate(
            flipped.model_dump(mode="json", exclude_none=True)
        )
        flipped_dict = flipped.model_dump(mode="json", exclude_none=True)
        await self._store.aput(ns, target_key, flipped_dict)
        await self._record_event(
            user_id=user_id,
            memory_key=target_key,
            op="invalidate",
            before=before,
            after=flipped_dict,
            reason=f"consolidate DELETE 软失效: {reason}",
            job=job,
        )

    async def _record_event(
        self,
        *,
        user_id: str,
        memory_key: str,
        op: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        reason: str,
        job: MemoryExtractionJob,
    ) -> None:
        """memory_events 审计（best-effort：失败仅告警不回滚——ADR-M1 规则 3）。

        零 PII 原文纪律：before/after 快照全部取自过 PII 门后的终值；reason 为 LLM
        合并理由/门判定说明（候选文本已过门）。"""
        try:
            async with self._tx() as session:
                session.add(
                    MemoryEvent(
                        user_id=uuid_module.UUID(user_id),
                        memory_key=uuid_module.UUID(memory_key),
                        op=op,
                        actor="pipeline",
                        before=before,
                        after=after,
                        reason=(reason or None),
                        job_id=uuid_module.UUID(str(job.id)),
                        thread_id=uuid_module.UUID(str(job.thread_id)),
                        turn_id=(
                            uuid_module.UUID(str(job.input_turn_ids[0]))
                            if job.input_turn_ids
                            else None
                        ),
                    )
                )
        except Exception as exc:  # noqa: BLE001 —— 审计失败仅告警（补偿语义）
            AgentLog(
                message=f"memory_events 审计写入失败（pipeline）——记忆写入保留：{type(exc).__name__}",
                graph="memory",
            ).warning(exc)

    # ---- ⑧profile_update ----

    async def _run_profile_update(
        self,
        job: MemoryExtractionJob,
        applied: list[dict[str, Any]],
        callbacks: list[Any],
        metadata: dict[str, Any],
        usage_acc: dict[str, int],
    ) -> None:
        """profile 自动生成（仅 profile_enabled=true；产出过 PII 门命中=整版不写入）。"""
        user_id = str(job.user_id)
        # 事实面=本轮实际落库的 ADD/UPDATE 终文本（pending_review 待裁决不算确认事实）
        applied_texts = [
            str(entry.get("text", "")) for entry in applied if entry.get("text")
        ]
        if not applied_texts:
            return
        async with self._tx() as session:
            settings = await self._settings_row(session, user_id)
            profile_enabled = bool(settings.profile_enabled) if settings is not None else False
        if not profile_enabled:
            return
        from app.agent.prompts import render_prompt, resolve_prompt

        profile_item = None
        try:
            profile_item = await self._store.aget(("users", user_id, "profile"), "main")
        except Exception:  # noqa: BLE001 —— 读失败按空文档处理
            profile_item = None
        current_markdown = (
            str(dict(profile_item.value).get("markdown") or "")
            if profile_item is not None
            else ""
        )
        profile_max_tokens = int(
            _memory_spec(self._spec()).get(
                "profile_max_tokens", _PROFILE_MAX_TOKENS_DEFAULT
            )
        )
        prompt = render_prompt(
            resolve_prompt("memory.profile_update"),
            {
                "profile_max_tokens": str(profile_max_tokens),
                "profile_block": current_markdown or "（空）",
                "facts_block": "\n".join(f"- {t}" for t in applied_texts),
            },
        )
        try:
            content, delta = await self._call_llm(
                run_name="memory.profile_update",
                prompt_text=prompt,
                schema=None,
                callbacks=callbacks,
                metadata=metadata,
            )
        except Exception as exc:  # noqa: BLE001 —— profile 生成为增强层（失败保留旧版）
            AgentLog(
                message=f"profile_update 调用失败——保留旧版画像：{type(exc).__name__}",
                graph="memory",
            ).warning()
            return
        for key in usage_acc:
            usage_acc[key] += int(delta.get(key) or 0)
        # 长度帽 ≤2000 对齐 REST 面（schemas.PROFILE_MARKDOWN_MAX_CHARS 单一事实源
        # ——评审 f22：管道产出原无帽直落库；帽后**再**扫，扫描窗=帽=落库终形全量，
        # 杜绝「写面长度域 > 扫描窗」组合盲区）
        markdown = content.strip()[:PROFILE_MARKDOWN_MAX_CHARS]
        verdict = await self._scan_candidate_text(
            markdown, max_chars=PROFILE_MARKDOWN_MAX_CHARS
        )
        if verdict is not None or not markdown:
            AgentLog(
                message="profile_update 产出 PII 门命中或为空——整版不写入保留旧版（零 payload）",
                graph="memory",
            ).warning()
            return
        await self._store.aput(
            ("users", user_id, "profile"),
            "main",
            {"kind": "profile", "markdown": markdown, "updated_at": _utcnow().isoformat()},
        )
        AgentLog(
            message=f"profile 画像更新（actor=pipeline，len={len(markdown)}，零内容）：job_id={job.id}",
            graph="memory",
        ).info()

    # ---- 任务状态收口（短事务） ----

    async def _mark_running(self, job_id: str) -> None:
        async with self._tx() as session:
            row = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            if row is not None and row.status == "pending":
                row.status = "running"
                row.started_at = _utcnow()

    async def _finish_skipped(self, job_id: str, *, reason: str) -> None:
        async with self._tx() as session:
            row = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            if row is None or row.status not in ("pending", "running"):
                return
            row.status = "skipped"
            row.finished_at = _utcnow()
        AgentLog(
            message=f"memory 抽取任务 skipped（{reason}）：job_id={job_id}",
            graph="memory",
        ).info()

    async def _finish_completed(
        self,
        job_id: str,
        *,
        candidates: list[dict[str, Any]],
        applied: list[dict[str, Any]],
        usage: dict[str, Any],
    ) -> None:
        async with self._tx() as session:
            row = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            if row is None or row.status != "running":
                return
            row.status = "completed"
            row.candidates = candidates
            row.applied = applied
            row.usage = {**usage, "cost_usd": None}  # USD 通道不可得（M2 先例）
            row.finished_at = _utcnow()

    async def _finish_failed(self, job_id: str, exc: Exception) -> None:
        async with self._tx() as session:
            row = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            if row is None or row.status != "running":
                return
            row.status = "failed"
            # 零内部细节泄漏（§0 降级原则同形）：message 只带异常类型名
            row.error = {"code": "500001", "message": type(exc).__name__}
            row.finished_at = _utcnow()
        AgentLog(
            message=f"memory 抽取任务 failed：job_id={job_id} {type(exc).__name__}",
            graph="memory",
        ).warning(exc)


# ---- 进程内运行时（worker 循环 + idle 计时器 + startup_recover；对齐 KB 队列模式） ----


class ExtractionRuntime:
    """抽取任务进程内运行时：worker 循环（单任务串行消费）+ trigger A idle 计时器 +
    startup_recover（进程内队列无持久化、对齐 KB 队列模式，§3.3）。

    依赖全部构造注入（session_factory/store_provider/spec_provider/model_factory/
    enqueue_hook）——单测零网络假体直构；生产由 get_extraction_runtime() 单例 +
    main.py lifespan start()/stop()/startup_recover 接线。
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any] | None = None,
        store_provider: Callable[[], Any] | None = None,
        spec_provider: Any = load_spec_payload,
        model_factory: Callable[[], Any] | None = None,
        idle_delay_seconds: float | None = None,
        enqueue_hook: Callable[[str], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._store_provider = store_provider
        self._spec_provider = spec_provider
        self._model_factory = model_factory
        self._idle_delay_seconds = idle_delay_seconds  # 测试缝：覆盖 spec idle 分钟
        self._enqueue_hook = enqueue_hook
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._idle_timers: dict[str, asyncio.Task[None]] = {}
        self._stopped = False

    # ---- 生命周期 ----

    def start(self) -> None:
        if self._worker_task is not None:
            return
        self._stopped = False
        self._worker_task = asyncio.create_task(self._worker_loop(), name="memory-extraction-worker")

    async def stop(self) -> None:
        self._stopped = True
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._worker_task = None
        for task in list(self._idle_timers.values()):
            task.cancel()
        for task in list(self._idle_timers.values()):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._idle_timers.clear()

    # ---- 队列 ----

    def enqueue(self, job_id: str) -> None:
        """入队（非阻塞；测试缝 enqueue_hook 同步回调供断言）。"""
        self._queue.put_nowait(str(job_id))
        if self._enqueue_hook is not None:
            self._enqueue_hook(str(job_id))

    async def _worker_loop(self) -> None:
        while True:
            job_id = await self._queue.get()
            try:
                await self._run_one(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 单任务失败不中断 worker 循环
                AgentLog(
                    message=f"memory 抽取 worker 执行异常（继续下个任务）：{type(exc).__name__}",
                    graph="memory",
                ).warning(exc)
            finally:
                self._queue.task_done()

    async def _run_one(self, job_id: str) -> None:
        service = self._build_service()
        await service.run_job(job_id)

    def _build_service(self) -> MemoryExtractionService:
        from app.db.session import get_session_factory  # noqa: PLC0415 —— 缺省生产装配

        return MemoryExtractionService(
            None,
            self._store(),
            session_factory=self._session_factory or get_session_factory(),
            spec_payload_provider=self._spec_provider,
            model_factory=self._model_factory,
            enqueue=self.enqueue,
        )

    def _store(self) -> Any:
        if self._store_provider is not None:
            return self._store_provider()
        from app.dependencies import get_store  # noqa: PLC0415

        return get_store()

    # ---- trigger A：idle 计时（无痕轮 done 同样参与——TurnRunner 活动钩子承载） ----

    def note_activity(self, thread_id: str) -> None:
        """线程活动信号（done/新轮）：重置该线程 idle 计时器（无新轮语义）。"""
        if self._stopped:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # 无事件循环（编程误用防御）——静默跳过
        old = self._idle_timers.pop(str(thread_id), None)
        if old is not None:
            old.cancel()
        delay = (
            self._idle_delay_seconds
            if self._idle_delay_seconds is not None
            else self._idle_minutes_from_spec() * 60.0
        )
        self._idle_timers[str(thread_id)] = asyncio.create_task(
            self._idle_fire(str(thread_id), delay)
        )

    def _idle_minutes_from_spec(self) -> float:
        spec = self._spec_provider()
        node = {}
        if isinstance(spec, Mapping):
            memory = spec.get("memory")
            if isinstance(memory, Mapping):
                extraction = memory.get("extraction")
                if isinstance(extraction, Mapping):
                    node = extraction
        try:
            return float(node.get("trigger_idle_minutes", _TRIGGER_IDLE_MINUTES_DEFAULT))
        except (TypeError, ValueError):
            return float(_TRIGGER_IDLE_MINUTES_DEFAULT)

    async def _idle_fire(self, thread_id: str, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._idle_timers.pop(thread_id, None)
        try:
            service = self._build_service()
            job_id = await service.spawn_idle_job(thread_id)
            if job_id:
                self.enqueue(job_id)
        except Exception as exc:  # noqa: BLE001 —— idle 触发失败不扩散（下轮活动重建）
            AgentLog(
                message=f"memory idle 触发入队失败：thread_id={thread_id} {type(exc).__name__}",
                graph="memory",
            ).warning(exc)

    # ---- startup_recover（启动钩子；进程内队列无持久化的恢复面） ----

    async def startup_recover(self) -> int:
        """恢复 pending/running 任务：running 复位 pending（started_at 清零——重跑
        整链，**不得以已落库 candidates 作为 apply 输入**，§4.2 钉注）+ 全量入队。
        返回恢复任务数。"""
        from app.db.session import get_session_factory  # noqa: PLC0415

        factory = self._session_factory or get_session_factory()
        job_ids: list[str] = []
        async with factory() as session:
            rows = (
                await session.scalars(
                    select(MemoryExtractionJob).where(
                        MemoryExtractionJob.status.in_(("pending", "running"))
                    )
                )
            ).all()
            for row in rows:
                if row.status == "running":
                    row.status = "pending"
                    row.started_at = None
                job_ids.append(str(row.id))
            await session.commit()
        for job_id in job_ids:
            self.enqueue(job_id)
        if job_ids:
            AgentLog(
                message=f"startup_recover 恢复 memory 抽取任务 {len(job_ids)} 条（入队续跑）",
                graph="memory",
            ).info()
        return len(job_ids)


_RUNTIME: ExtractionRuntime | None = None


def get_extraction_runtime() -> ExtractionRuntime:
    """进程级单例（main.py lifespan start/stop 接线；幂等构造）。"""
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = ExtractionRuntime()
    return _RUNTIME
