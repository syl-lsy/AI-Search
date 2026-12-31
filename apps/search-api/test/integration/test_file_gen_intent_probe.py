"""integration：A62 文件生成意图判定对照集——零误触发硬门 + 正例触发 + shadow 落痕标定
（REQ-076 / M7 批次 5 单元③-③；requires_llm——本地 light 经 LiteLLM 网关）。

三段（PRD.md:1222 **A62** 原文口径）：

1. **A62② 零误触发硬门**——`fixtures/file_gen_questions_20261224.json` 36 题反例
   （概念咨询/转换方法咨询/函数用法咨询/模板推荐咨询/语境混淆〔句含「文件」二字并非
   生成请求〕/已有文件操作非生成/跨领域泛化 七类）逐题跑真 rewrite 判定，
   `needs_file_gen` **全 false——误触发数必须为 0**（误触发会让用户收到非预期的
   文件产物——nacos-config §1 fast.rewrite「拿不准一律 false」纪律）；
2. **A62① 正例触发**——10 题正例（「给我一份 PDF 版/导出成 Word/做个 Excel 对比表/
   生成一个 XX 文件」明示请求各形态，覆盖 pdf/docx/xlsx/开放类型）逐题判定
   `needs_file_gen` **全 true**；
3. **shadow 标定断言（A62⑥ 轮级筛出面的测试面）**——对照集跑批时正例轮
   `stage(rewrite,done).extra.file_gen_intent={needs,kind,mode}` 落痕在场
   （api.md §7.4 v1.63/64；fast_rewrite.py:935-948）、反例轮零键（G3）；并经真测试库
   turn_events 落库（模拟 TurnRunner `_handle_custom`→`_publish_and_persist`
   turn_service.py:5779-5785/:3531-3544 的 `payload=business` 形态）后用 JSONB
   判据查询筛出——证明该落痕**可被 SQL 筛出**。

判定路径与探针先例同源（test_search_strategy_probe.py）：节点直调 `rewrite`，
config 只注入 `model.mapping.light` → decision kill switch → **light 全职责路径**
（RewriteOutput 判 needs_file_gen——判定留 light，decision 四题不承接，
fast_rewrite.py:29-37 docstring）。断言结构不断言文案（DEV §4）；
`emit_stage` 依赖 runnable context（get_stream_writer），探针以捕获器替换发射器
——落痕断言消费捕获到的 done 帧业务面。网关/light 别名不可达时 skip（记录到
skipped，不算失败——硬门真执行留批次 5 综合测试窗）。

**教形来源与注入口（2026-12-31 file_gen 意图教形调优工单）**：file_gen 判据段
（「文件生成判定标准」）**内嵌于 light 全职责模板**（`rewrite_full.txt`——无键内置
资产，不经 Nacos；slim 路径同文判据在 Nacos `fast.rewrite` 键）。本探针进程内
AssetCenter 未启动 → `resolve_prompt("common.type_rules")` 回落内置默认 → 探针消费
的教形=仓内种子（与运行态 Nacos 逐字节一致，2026-12-31 只读拉取实证）——探针红
=生产红。候选教形验证沿 `STRATEGY_PROBE_TYPE_RULES_FILE` 注入口先例：
`FILEGEN_PROBE_REWRITE_FULL_FILE=<path>` → monkeypatch
`_load_full_rewrite_template` 仅替 light 全职责模板（候选全文见
`docs/research/filegen-intent-tuning-20261231/`）；报告首行标注实际消费来源。
未设该环境变量时=现状基线（内置 HEAD 模板）。

输出：逐题判定表 + 误触发率统计（`-rP` 可见，`make test-integration` 口径）。
"""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

pytestmark = pytest.mark.requires_llm

#: 对照集（36 反例 + 10 正例，A62②「题集批次 0 钉定」形态——2026-12-24 钉定）
FIXTURE_PATH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "file_gen_questions_20261224.json"
)

#: 候选教形注入口（沿 STRATEGY_PROBE_TYPE_RULES_FILE 先例）：路径 → monkeypatch
#: `_load_full_rewrite_template` 仅替 light 全职责模板（file_gen 判据段内嵌面）
FULL_TEMPLATE_FILE_ENV = "FILEGEN_PROBE_REWRITE_FULL_FILE"

#: 结构化输出合法率阈值（R7 口径先例——低于该值判定样本量不足，硬门不可信）
LEGAL_RATE_FLOOR = 0.90


def _load_matrix() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """读对照集 → (negatives, positives)。"""
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return data["negatives"], data["positives"]


def test_matrix_shape() -> None:
    """对照集形状自检（离线、恒执行）：≥30 反例 + ≥9 正例 + 七类覆盖 + 判例不重复。"""
    negatives, positives = _load_matrix()
    assert len(negatives) >= 30, f"反例不足 30（A62② 硬门样本面）：{len(negatives)}"
    assert len(positives) >= 9, f"正例不足 9（A62① 各形态面）：{len(positives)}"
    categories = {item["category"] for item in negatives}
    assert {
        "concept",  # 概念咨询（什么是 PDF）
        "method",  # 转换方法咨询（怎么把 Word 转 PDF）
        "usage",  # 函数/用法咨询（Excel 函数怎么用）
        "recommend",  # 模板/工具推荐（推荐而非制作）
        "context_confusion",  # 语境混淆（句含「文件」二字并非生成请求）
        "existing_file_op",  # 已有文件操作非生成（打开/分析文件）
        "cross_domain",  # 跨领域泛化
    } <= categories, f"反例类别面缺失：{categories}"
    queries = [item["query"] for item in (*negatives, *positives)]
    assert len(queries) == len(set(queries)), "判例 query 重复"
    # 误判判例恒在锁（批次 5 教形调优——「把这个文件打开。」曾 4/4 稳定误判
    # needs=true/kind=pdf，docs/m7-b34-delivery-20261224.md §三-③；判定段补
    # 已有文件操作反例族后 0/36，本锁保证该题永不退出对照集——A62② 复归监控面）
    misjudged = [item for item in negatives if item["query"] == "把这个文件打开。"]
    assert len(misjudged) == 1, (
        f"误判判例「把这个文件打开。」应恰一条在反例集（existing_file_op），"
        f"实测 {len(misjudged)} 条——不得从对照集移除（A62② 复归监控面）"
    )
    # 正例形态面：明示请求动词面（生成/导出/做/整理/给我一份——A62①「各形态」）
    # + pdf/docx/xlsx/开放类型提示
    assert all(
        any(verb in item["query"] for verb in ("生成", "导出", "做个", "整理", "给我一份"))
        for item in positives
    ), "正例必须为明示请求形态"
    hints = {item["expected_kind"] for item in positives}
    assert {"pdf", "docx", "xlsx", None} <= hints, f"正例类型提示面缺失：{hints}"
    # fixture 结构完整：反例有 id/category/note、正例有 id/expected_kind/note
    assert all(
        {"id", "category", "query", "note"} <= set(item) for item in negatives
    )
    assert all(
        {"id", "query", "expected_kind", "note"} <= set(item) for item in positives
    )


def _light_alias_ready() -> str | None:
    """网关/light 别名探活；不可达原因字符串（None=就绪）。不打印任何凭据。"""
    from app.core.config import litellm_settings

    try:
        resp = httpx.get(
            str(litellm_settings.base_url).rstrip("/") + "/v1/models",
            headers={
                "Authorization": "Bearer " + litellm_settings.api_key.get_secret_value()
            },
            timeout=5,
        )
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 —— 探活失败统一 skip
        return f"LiteLLM 网关不可达（{type(exc).__name__}）"
    ids = {m.get("id") for m in resp.json().get("data", [])}
    if "qwen3.5-4b-ollama" not in ids:
        return "light 别名未装载（qwen3.5-4b-ollama 不在网关模型清单）"
    return None


def _apply_full_template_override(
    monkeypatch: pytest.MonkeyPatch, rewrite_module: Any
) -> str | None:
    """候选教形注入口：monkeypatch `_load_full_rewrite_template` 仅替 light 全职责
    模板（file_gen 判据段内嵌于该模板——候选验证面；与 `_apply_type_rules_override`
    的 strategy-probe 先例同位同形）。返回注入路径（未设环境变量=None=现状基线）。"""
    path = os.environ.get(FULL_TEMPLATE_FILE_ENV)
    if not path:
        return None
    text = Path(path).read_text(encoding="utf-8")
    monkeypatch.setattr(rewrite_module, "_load_full_rewrite_template", lambda: text)
    return path


def _template_text_source(override_path: str | None) -> str:
    """标注本探针**实际消费**的 light 全职责模板来源（文件覆盖 / 内置 HEAD 资产）。"""
    if override_path:
        return f"候选教形文件覆盖（{FULL_TEMPLATE_FILE_ENV}={override_path}）"
    return "内置 HEAD 模板（agent/prompts/fast/rewrite_full.txt；现状基线）"


class _StageCapture:
    """emit_stage 捕获器（节点直调无 runnable context——沿 strategy_probe 替换先例，
    保留业务面供落痕断言消费）。签名与 app.agent.graphs.signals.emit_stage 一致。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        stage_key: str,
        status: str,
        *,
        label: str | None = None,
        progress: dict[str, Any] | None = None,
        detail: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.calls.append({"stage_key": stage_key, "status": status, "extra": extra})

    def rewrite_done_extra(self) -> dict[str, Any] | None:
        """最后一个 rewrite done 帧的 extra（无则 None）。"""
        for call in reversed(self.calls):
            if call["stage_key"] == "rewrite" and call["status"] == "done":
                return call["extra"]
        return None


async def _run_rewrite_case(query: str) -> tuple[dict[str, Any], _StageCapture]:
    """单题真 rewrite 判定（light 全职责路径）：返回 (state 增量, stage 捕获器)。"""
    from app.agent.nodes import fast_rewrite as rewrite_module
    from app.agent.nodes.fast_rewrite import rewrite
    from app.config_center.defaults import SPEC_CONFIG

    capture = _StageCapture()
    rewrite_module.emit_stage = capture  # type: ignore[assignment] —— 探针替换发射器
    state: dict[str, Any] = {
        "query": query,
        "query_lang": "zh",
        "history": [],
        "spec": SPEC_CONFIG,  # 真内置默认 spec（file_gen 节 shadow=True 种子——mode 谓词面）
    }
    config = {
        "configurable": {
            "thread_id": "filegen-probe-th",
            "turn_id": "filegen-probe-turn",
            "model_mapping": {"light": "qwen3.5-4b-ollama"},
        }
    }
    update = await rewrite(state, config)  # type: ignore[arg-type]
    return update, capture


def _judge(update: dict[str, Any]) -> tuple[bool, str]:
    """判读单题：返回 (needs_file_gen 是否触发, parsed|fallback)。fallback=机制兜底轮
    （errors[] 有 reason——RewriteOutput 缺省 False，非真判定，不计入误触发）。"""
    reasons = [item.get("reason") for item in update.get("errors") or []]
    status = "fallback" if reasons else "parsed"
    return update.get("needs_file_gen") is True, status


async def test_file_gen_intent_zero_false_positive_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """A62② 零误触发硬门 + A62① 正例触发 + 落痕在场（真 light 逐题跑批）。

    断言链：合法率 ≥90%（前置）→ 反例误触发 == 0（硬门）→ 正例全 true →
    反例轮 done 零 file_gen_intent 键（G3）→ 正例轮 done 落痕三键在场。
    """
    skip_reason = _light_alias_ready()
    if skip_reason:
        pytest.skip(skip_reason)

    from app.agent.nodes import fast_rewrite as rewrite_module
    from app.config_center.defaults import SPEC_CONFIG

    monkeypatch.setattr(rewrite_module, "emit_stage", lambda *a, **kw: None)  # 兜底还原位
    template_override = _apply_full_template_override(monkeypatch, rewrite_module)

    negatives, positives = _load_matrix()
    rows: list[tuple[dict[str, Any], bool, str, dict[str, Any] | None]] = []
    for case in (*negatives, *positives):
        try:
            update, capture = await _run_rewrite_case(case["query"])
            triggered, status = _judge(update)
            rows.append((case, triggered, status, capture.rewrite_done_extra()))
        except Exception as exc:  # noqa: BLE001 —— 探针记录失败不炸矩阵
            rows.append((case, False, f"error:{type(exc).__name__}", None))

    # ---- 统计与判定表（-rP 可见） ----
    parsed = [r for r in rows if r[2] == "parsed"]
    legal_rate = len(parsed) / len(rows)
    false_positives = [
        (case, done_extra)
        for case, triggered, status, done_extra in rows
        if case["id"].startswith("neg-") and triggered and status == "parsed"
    ]
    positive_misses = [
        (case, status)
        for case, triggered, status, _ in rows
        if case["id"].startswith("pos-") and not triggered
    ]
    negative_total = len(negatives)
    report = [
        "",
        f"[filegen-probe] 教形来源={_template_text_source(template_override)}",  # 首行：实际消费模板来源
        "[filegen-probe] 对照集 36 反例 + 10 正例（A62② 零误触发硬门 / A62① 正例触发）",
        f"[filegen-probe] 合法率={legal_rate:.1%}（{len(parsed)}/{len(rows)}，阈值 ≥90%）",
        f"[filegen-probe] 误触发率={len(false_positives)}/{negative_total}"
        f"（反例 needs_file_gen=true 数——硬门要求 0）",
        f"[filegen-probe] 正例触发率={len(positives) - len(positive_misses)}/{len(positives)}",
    ]
    for case, triggered, status, done_extra in rows:
        expect = False if case["id"].startswith("neg-") else True
        flag = "OK " if triggered == expect else "MISS"
        intent = (
            done_extra.get("file_gen_intent")
            if done_extra and isinstance(done_extra, dict)
            else None
        )
        report.append(
            f"{flag} [{status:14s}] 期望={expect!s:5s} 实得={triggered!s:5s} "
            f"落痕={intent!s:44.44s} {case['query']} — {case.get('note', '')}"
        )
    print("\n".join(report))

    # ---- 断言链 ----
    assert legal_rate >= LEGAL_RATE_FLOOR, (
        f"结构化输出合法率不足：{legal_rate:.1%} < 90%（判定样本量不足，硬门不可信）"
    )
    assert not false_positives, (
        f"A62② 零误触发硬门破——反例被判 needs_file_gen=true（用户会收到非预期文件产物）："
        f"{[case['query'] for case, _ in false_positives]}"
    )
    assert not positive_misses, (
        f"A62① 正例未触发（needs_file_gen 非 true）："
        f"{[(case['query'], status) for case, status in positive_misses]}"
    )
    # 落痕 G3 面：反例轮 done 帧零 file_gen_intent 键（needs=false 零键——fast_rewrite
    # :935 只在 needs is True 时写；parsed 与 fallback 轮一律零键）
    no_key_misses = [
        case["query"]
        for case, _, _, done_extra in rows
        if case["id"].startswith("neg-")
        and done_extra is not None
        and "file_gen_intent" in done_extra
    ]
    assert not no_key_misses, (
        f"反例轮 done 帧出现 file_gen_intent 键（G3 needs=false 零键破）：{no_key_misses}"
    )
    # 落痕在场面：正例轮 done 帧 extra.file_gen_intent={needs:True,kind[,mode]}
    # （api.md §7.4 v1.63/64；kind 可 None=「能判断才给」，开放提示非封闭枚举 OQ-74
    # ——kind 与 expected_kind 的语义对齐只进报告不做硬断言；mode ∈ shadow|enforce
    # 且**键可省**与路由 spec 灰度闸门同谓词 `_file_gen_intent_mode`——终审 #12
    # 落痕保真：fast_enabled=false（内置默认 spec 灰度关）→ mode 键省略）
    mode_expected = rewrite_module._file_gen_intent_mode(SPEC_CONFIG)
    expected_keys = {"needs", "kind"} | ({"mode"} if mode_expected is not None else set())
    kind_report: list[str] = []
    trace_misses: list[str] = []
    for case, _, status, done_extra in rows:
        if not case["id"].startswith("pos-"):
            continue
        intent = done_extra.get("file_gen_intent") if done_extra else None
        if (
            status != "parsed"
            or not isinstance(intent, dict)
            or set(intent) != expected_keys
            or intent.get("needs") is not True
            or (mode_expected is not None and intent.get("mode") != mode_expected)
            or (mode_expected is None and "mode" in intent)
            or not (intent.get("kind") is None or isinstance(intent.get("kind"), str))
        ):
            trace_misses.append(f"{case['query']}（extra={intent!r}）")
        kind_report.append(f"{case['query']} → kind={intent.get('kind') if intent else None!r}（fixture 提示 {case.get('expected_kind')!r}）")
    assert not trace_misses, (
        f"正例轮意图落痕不在场/形态不符（A62⑥ 轮级筛出面）：{trace_misses}"
    )
    print("[filegen-probe] 正例 file_kind 提示面（开放提示，非硬断言）：")
    for line in kind_report:
        print(f"  {line}")


async def test_file_gen_intent_trace_sql_filterable(migrated_db) -> None:
    """A62⑥ 轮级筛出面的测试面（确定性、非 LLM）：意图落痕入库后可被 SQL 筛出。

    模拟 TurnRunner 落库形态（`_handle_custom`→`_publish_and_persist`——
    turn_service.py:5779-5785/:3536-3543，`event_type='stage'`、`payload=business`
    去 envelope 后存储）写入正例/反例两个 stage 帧，再以 A62⑥ 判据查询
    （turn_events JSONB：stage_key=rewrite ∧ status=done ∧ extra.file_gen_intent
    .needs=true）筛轮——只应筛出正例行。SQL 全 ORM 表达式（参数绑定）。
    """
    from app.core.config import common_settings
    from app.db.models import Thread, Turn, TurnEvent
    from app.db.session import get_session_factory

    now = datetime.now(UTC)
    thread_id = uuid.uuid4()
    turn_uuid = uuid.uuid4()
    # business 形态 = emit_stage payload 去 type（_handle_custom :5778 逐键）
    positive_business = {
        "stage_key": "rewrite",
        "status": "done",
        "extra": {
            "strategy": "web",
            "file_gen_intent": {"needs": True, "kind": "pdf", "mode": "shadow"},
        },
    }
    negative_business = {
        "stage_key": "rewrite",
        "status": "done",
        "extra": {"strategy": "web"},  # needs=false 零键（G3 存量轮形态）
    }
    async with get_session_factory()() as session:
        session.add(
            Thread(
                id=thread_id,
                user_id=uuid.UUID(common_settings.default_user_id),
                title="A62⑥ file_gen_intent SQL 筛面",
            )
        )
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_id,
                user_id=uuid.UUID(common_settings.default_user_id),
                mode="fast",
                status="completed",
                query="把这篇综述生成 PDF 文件。",
                chat_model_key="qwen",
                model_name="seed",
                answer_md="正文",
                finished_at=now,
            )
        )
        session.add_all(
            [
                TurnEvent(
                    thread_id=thread_id,
                    turn_id=turn_uuid,
                    seq=1,
                    event_type="stage",
                    payload=positive_business,
                ),
                TurnEvent(
                    thread_id=thread_id,
                    turn_id=turn_uuid,
                    seq=2,
                    event_type="stage",
                    payload=negative_business,
                ),
            ]
        )
        await session.commit()

    # A62⑥ 判据查询：文件生成轮 stage 帧按意图落痕筛出（JSONB 参数绑定）
    stmt = (
        select(TurnEvent)
        .where(
            TurnEvent.event_type == "stage",
            TurnEvent.payload["stage_key"].astext == "rewrite",
            TurnEvent.payload["status"].astext == "done",
            TurnEvent.payload["extra"]["file_gen_intent"].isnot(None),
            TurnEvent.payload["extra"]["file_gen_intent"]["needs"].astext == "true",
        )
        .order_by(TurnEvent.seq.asc())
    )
    async with get_session_factory()() as session:
        hits = list((await session.scalars(stmt)).all())

    assert len(hits) == 1, f"筛出行数应为 1（反例零键帧不得混入）：{len(hits)}"
    hit = hits[0]
    assert hit.turn_id == turn_uuid and hit.seq == 1
    intent = hit.payload["extra"]["file_gen_intent"]
    assert intent == {"needs": True, "kind": "pdf", "mode": "shadow"}
    # 反向面：needs=false 零键帧不被同一判据筛出（G3 语义在 SQL 面成立）
    assert all(row.seq != 2 for row in hits)
