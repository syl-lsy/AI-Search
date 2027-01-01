"""travel_writer 真件（TripPlan→markdown 表格答案——钉定书 §八；REQ-079/M8/ADR-026）。

形态（§八逐字）：
- **LLM 流式**（deep_writer.py 先例：``chain.astream(prompt_text)`` 累积→
  ``answer_md``；token 帧经 messages 流翻译——signals.py:34-36 演进边界钉字，
  custom ``emit_token`` 未接线废弃形态不用）；
- **提示词**=``travel.writer.system``（占位符集 {trip_plan_json, brief_block,
  conflicts_block, data_sources_block, max_chars} 契约钉死），输入=TripPlan JSON
  （travel_plan）+ brief 块 + conflicts 标注块 + dataSources 编号表；模型=
  ``build_chat_model(resolve_chat_alias(state, config))``（与统筹同档）；
- **篇幅口径**：提示词软引导（表格紧凑）+ 代码硬帽 ``TRAVEL_ANSWER_MAX_CHARS=16000``
  截断（超限 errors 留痕 ``answer_truncated``，不置 degraded——非熔断语义）；
- **引用与降级标注**（项目铁律）：travel 轮零 sources 帧——引用以 ``[n]``↔
  ``TripPlan.dataSources[]`` 内联；writer 产出后机械对账（越界 [n] 剔除 +
  ``stage(write,done).extra.citation_dropped`` 仅 >0 携带——deep finalize 先例）；
- **失败兜底**：writer LLM 失败→确定性 TripPlan 渲染器最小面（模型 dump→markdown
  表格机械拼装）+ errors 留痕 ``writer_llm_failed``——TripPlan artifact 在产出后
  登记（登记失败不推翻已生成答案，errors 留痕 ``artifact_register_failed``），轮
  终态不置 failed（降级不空票）；
- **产出三件**：①``answer_md``；②trip artifact 登记行（``register_code_artifacts(
  artifact_type="trip")`` 通用透传先例 code_exec.py:659——文件写
  ``threads/{thread_id}/artifacts/trip_{YYYYMMDD_HHMMSS}.json``（同秒碰撞追加
  ``_2``/``_3`` 唯一后缀——B4-11）、``filename=trip_{…}.json``、
  ``content_type='application/json'``、``turn_id`` 恒非空、路径锚定校验沿
  ``_resolve_artifact_path``（artifact_service.py:88）语义内联——分层铁律：
  agent 不得 import services）→ state 新键 ``travel_artifacts``（TurnRunner 旁路
  捕获→``done.artifacts`` 装配，file_gen 同款惯例 turn_service.py:5688）；③评估
  声明键（§7.1 writer=answer 面——``with_eval_metadata(target="answer")``）。
- **G3 缝=执行面注入**（与 orchestrate 同口径）：``configurable["search_chain"]``
  非 SearchChain → 批次 2 桩退化形态（帧/answer 与桩轮逐字节一致）。

unit 锁：test_travel_writer.py。
"""

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.agent.graphs.signals import emit_stage
from app.agent.guards import TurnCanceledSignal
from app.agent.llm import build_chat_model, resolve_chat_alias
from app.agent.nodes.deep_finalize import _normalize_citations
from app.agent.nodes.travel_orchestrate import _brief_block, _travel_section
from app.agent.observability import with_eval_metadata
from app.agent.prompts import render_prompt, resolve_prompt
from app.agent.tools.code_exec import CollectedArtifact, register_code_artifacts
from app.agent.tools.registry import SearchChain
from app.agent.travel_middleware import (
    TOOL_RECORDER_CONFIG_KEY,
    ToolCallRecorder,
    with_travel_writer_metadata,
)
from app.core.config import sandbox_settings
from app.core.logger import AgentLog, redact_secret_query, sanitize_log_text

__all__ = ["TRAVEL_ANSWER_MAX_CHARS", "travel_writer"]

#: 篇幅硬帽（§6.3——代码常量，纯逻辑值入代码；配置三分法不设热更键）
TRAVEL_ANSWER_MAX_CHARS: int = 16000

#: 轮包络缺省（spec.travel.turn_timeout_s 提案值 600——TurnDeadline 缺席回落面）
_DEFAULT_WRITER_ENVELOPE_S: float = 600.0

#: 桩轮占位报告（确定性——零 LLM；批次 2 桩逐字节迁移，G3 零外部行为差异）
_STUB_ANSWER_MD_TEMPLATE = (
    "# 行程规划（批次 2 桩轮）\n\n"
    "> 本轮为 travel 子图批次 2 桩轮输出（确定性占位，零 LLM/零外部数据源）——"
    "travel 专家与冲突引擎真件归批次 4，行程内容暂不可用作决策依据。\n\n"
    "- 目的地意图：{query}\n"
    "- 交通 / 住宿 / 景点 / 餐饮四域卡片：桩占位"
    "（stage(orchestrate) 四域进度帧同源）\n"
    "- 冲突校验：零冲突（stage(conflict,done).extra.fixed=0 同源）\n"
)


def _text_of(chunk: Any) -> str:
    """流式 chunk → 文本（content str | 分段 list 双形态——deep_writer 同款）。"""
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, Mapping):
                parts.append(str(part.get("text") or ""))
        return "".join(parts)
    return ""


def _has_surface(configurable: Mapping[str, Any]) -> bool:
    """真件执行面注入判据（configurable.search_chain 为 SearchChain——orchestrate 同口径）。"""
    return isinstance(configurable.get("search_chain"), SearchChain)


def _conflicts_block(conflicts: Any) -> str:
    """冲突清单 → 标注块（ConflictFinding dict/dataclass 双形态防御；零冲突固定行）。"""
    if not isinstance(conflicts, list) or not conflicts:
        return "（零冲突）"
    lines: list[str] = []
    for finding in conflicts:
        if isinstance(finding, Mapping):
            severity = str(finding.get("severity") or "")
            rule_id = str(finding.get("rule_id") or "")
            suggestion = str(finding.get("suggestion") or "")
            entities = finding.get("entities")
            entity_text = "、".join(str(e) for e in entities) if isinstance(entities, list) else ""
        else:
            severity = str(getattr(finding, "severity", "") or "")
            rule_id = str(getattr(finding, "rule_id", "") or "")
            suggestion = str(getattr(finding, "suggestion", "") or "")
            entities = getattr(finding, "entities", None)
            entity_text = "、".join(str(e) for e in entities) if isinstance(entities, list) else ""
        tail = suggestion or entity_text or "（无修复建议）"
        lines.append(f"- [{severity}] {rule_id}: {tail}")
    return "\n".join(lines)


def _sources_block(plan: Mapping[str, Any]) -> str:
    """TripPlan.dataSources → [n] 编号表（零来源=禁止引用引导行——反编造）。"""
    rows = plan.get("data_sources")
    if not isinstance(rows, list) or not rows:
        return "（本轮无登记来源——禁止在答案中使用 [n] 引用标注）"
    lines: list[str] = []
    for row in rows:
        if isinstance(row, Mapping):
            lines.append(
                f"[{row.get('ref_no')}] {row.get('title')}（{row.get('url')}，{row.get('date')}）"
            )
    return "\n".join(lines)


def _envelope_timeout(state: Mapping[str, Any], configurable: Mapping[str, Any]) -> float:
    """600s 轮包络（分级超时先例）：TurnDeadline 剩余面优先，缺回落 spec
    travel.turn_timeout_s，再缺回落 600。"""
    deadline = configurable.get("turn_deadline")
    if deadline is not None:
        try:
            remaining = float(deadline.remaining_s())
            if remaining > 0:
                return remaining
        except Exception:  # noqa: BLE001 —— deadline 异常视同预算充足（观测面不阻塞）
            pass
    section = _travel_section(state)
    try:
        value = float(section.get("turn_timeout_s"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return _DEFAULT_WRITER_ENVELOPE_S
    return value if value > 0 else _DEFAULT_WRITER_ENVELOPE_S


def _fallback_render(plan: Mapping[str, Any] | None) -> str:
    """确定性 TripPlan 渲染器最小面（dump→markdown 表格机械拼装——降级不空票）。"""
    if not isinstance(plan, Mapping) or not plan:
        return (
            "## 行程规划\n\n本轮未能形成结构化行程（TripPlan 缺席/不可装配）——"
            "请补充目的地与出行日期后重新发起规划。\n"
        )
    destination = plan.get("destination")
    destination_name = (
        str(destination.get("name") or "") if isinstance(destination, Mapping) else ""
    )
    lines: list[str] = [
        f"## {plan.get('title') or (destination_name + ' 行程规划')}",
        "",
        f"- 目的地：{destination_name or '（未定）'}",
        f"- 日期：{plan.get('start_date') or '（未定）'} ~ {plan.get('end_date') or '（未定）'}",
        "",
        "### 交通",
        "| 车次/航班 | 出发 | 到达 | 时刻 |",
        "| --- | --- | --- | --- |",
    ]
    transport = plan.get("transport")
    if isinstance(transport, list):
        for item in transport:
            if isinstance(item, Mapping):
                lines.append(
                    f"| {item.get('trip_no')} | {item.get('from_station')} | "
                    f"{item.get('to_station')} | {item.get('depart_time')}-{item.get('arrive_time')} |"
                )
    lines += ["", "### 住宿", "| 酒店 | 入住/离店 |", "| --- | --- |"]
    hotels = plan.get("hotels")
    if isinstance(hotels, list):
        for item in hotels:
            if isinstance(item, Mapping):
                lines.append(
                    f"| {item.get('name')} | {item.get('check_in')} ~ {item.get('check_out')} |"
                )
    lines += ["", "### 景点与餐饮"]
    attractions = plan.get("attractions")
    if isinstance(attractions, list):
        for item in attractions:
            if isinstance(item, Mapping):
                lines.append(f"- 景点：{item.get('name')}（{item.get('city')}）")
    dining = plan.get("dining")
    if isinstance(dining, list):
        for item in dining:
            if isinstance(item, Mapping):
                lines.append(f"- 餐饮：{item.get('name')}（{item.get('city')}）")
    disclosures = plan.get("disclosures")
    if isinstance(disclosures, list) and disclosures:
        lines += ["", "### 未验证与冲突标注"]
        lines += [f"- {item}" for item in disclosures if isinstance(item, str)]
    lines += ["", "> 本答案为确定性兜底渲染（writer LLM 失败降级面）——行程内容不可用作决策依据。"]
    return "\n".join(lines) + "\n"


def _write_trip_artifact_file(
    base: Path, thread_id: str, stamp: str, payload: str
) -> tuple[Path, str, str]:
    """独占创建 trip artifact 文件（同步 IO——调用侧经 asyncio.to_thread 卸载）。

    路径锚定校验内联（artifact_service.py:88 同语义）；B4-11 评审修复：文件名时间戳
    到秒 + 独占创建碰撞后缀（``_2``/``_3``…）——同线程同秒两轮不再互相覆写。
    """
    artifact_dir = base / f"threads/{thread_id}/artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    target: Path | None = None
    basename = ""
    rel_path = ""
    for attempt in range(1, 1000):
        suffix = "" if attempt == 1 else f"_{attempt}"
        candidate_name = f"trip_{stamp}{suffix}.json"
        rel_path = f"threads/{thread_id}/artifacts/{candidate_name}"
        candidate = (base / rel_path).resolve()
        if not candidate.is_relative_to(base.resolve()):
            raise ValueError("产物路径逃逸锚定目录：" + rel_path)
        try:
            # 独占创建（O_EXCL）——并发同秒写也只有一个赢家，其后递增后缀重试
            with open(candidate, "x", encoding="utf-8") as handle:
                handle.write(payload)
        except FileExistsError:
            continue
        target = candidate
        basename = candidate_name
        break
    if target is None:
        raise ValueError("trip artifact 文件名碰撞上限耗尽：" + stamp)
    return target, basename, rel_path


async def _register_trip_artifact(
    state: Mapping[str, Any],
    configurable: Mapping[str, Any],
    plan: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """trip artifact：JSON 文件落盘 + 登记行（register_code_artifacts 通用透传）。

    路径锚定校验内联（artifact_service.py:88 同语义——分层铁律 agent 不 import
    services）；登记行走 ``travel_artifacts`` state 键（TurnRunner 旁路捕获）。
    """
    thread_id = str(state.get("thread_id") or "")
    if not thread_id:
        raise ValueError("thread_id 为空——trip artifact 不落盘")
    turn_id = str(state.get("turn_id") or "")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = Path(sandbox_settings.artifacts_dir)
    payload = json.dumps(plan, ensure_ascii=False)
    target, basename, rel_path = await asyncio.to_thread(
        _write_trip_artifact_file, base, thread_id, stamp, payload
    )
    artifact = CollectedArtifact(
        filename=f"artifacts/{basename}",
        rel_path=rel_path,
        sandbox_path=str(target),
        size_bytes=len(payload.encode("utf-8")),
        content_type="application/json",
    )
    registered = await register_code_artifacts(
        configurable.get("session_factory"),
        user_id=str(state.get("user_id") or ""),
        thread_id=thread_id,
        turn_id=turn_id,
        artifacts=[artifact],
        artifact_type="trip",
    )
    return [dict(row) for row in registered if isinstance(row, Mapping)]


async def travel_writer(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """travel_writer 节点（真件；关闸/无执行面=批次 2 桩退化——G3）。"""
    state_map = state if isinstance(state, Mapping) else {}
    section = _travel_section(state_map)
    configurable = (config or {}).get("configurable") or {}
    if section.get("enabled") is not True or not _has_surface(configurable):
        return _stub_writer(state_map)
    return await _real_writer(state_map, config, configurable)


def _stub_writer(state: Mapping[str, Any]) -> dict[str, Any]:
    """批次 2 桩退化形态（graphs/travel.py 桩逐字节迁移——G3 零外部行为差异）。"""
    emit_stage("write", "running", label="装配行程报告")
    query = str(state.get("query") or "")
    answer_md = _STUB_ANSWER_MD_TEMPLATE.format(query=query)
    emit_stage("write", "done")
    return {"answer_md": answer_md}


async def _real_writer(
    state: Mapping[str, Any],
    config: RunnableConfig | None,
    configurable: Mapping[str, Any],
) -> dict[str, Any]:
    """真件路：流式出票 + 引用对账 + 硬帽截断 + trip artifact 登记。"""
    emit_stage("write", "running", label="装配行程报告")
    errors: list[dict[str, Any]] = []
    raw_plan = state.get("travel_plan")
    plan = raw_plan if isinstance(raw_plan, Mapping) and raw_plan else None
    brief = state.get("travel_brief")
    brief = brief if isinstance(brief, Mapping) else {}
    accumulated: list[str] = []
    recorder = configurable.get(TOOL_RECORDER_CONFIG_KEY)
    recorder = recorder if isinstance(recorder, ToolCallRecorder) else None
    conflicts = state.get("travel_conflicts")
    conflict_count = len(conflicts) if isinstance(conflicts, list) else 0
    try:
        # P2 评审修复：提示词渲染/别名解析/模型构建纳入 try 包络（别名非法/键缺失
        # 等不穿出节点整轮 failed——与 orchestrate 侧 B4-13 对齐，降级不空票）
        prompt_text = render_prompt(
            resolve_prompt("travel.writer.system"),
            {
                "trip_plan_json": json.dumps(plan or {}, ensure_ascii=False),
                "brief_block": _brief_block(brief),
                "conflicts_block": _conflicts_block(state.get("travel_conflicts")),
                "data_sources_block": _sources_block(plan or {}),
                "max_chars": str(TRAVEL_ANSWER_MAX_CHARS),
            },
        )
        alias = resolve_chat_alias(state, config)
        chain = build_chat_model(alias)
        # 评估声明键（§7.1 writer=answer 面）+ 观测投影三 compact 键（§7.1——B4-03
        # 评审接线）：两 helper 均浅拷贝叠加、键面互不相交（eval_* vs 三 compact +
        # mode）——先 eval 后 travel_writer_metadata 叠加（后者在最外层，eval 键
        # 全保留）；recorder=TurnRunner 轮级注入（travel_tool_recorder）与四专家
        # Observation middleware 同轮共享单实例——tools_summary_compact 聚合专家面
        # 全部工具调用；travel 轮零 sources 帧 → 空来源面。内联嵌套写法=让 AST
        # 哨兵（test_agent_observability）在 config 关键字表达式中直接识别到标准
        # 评估 metadata helper。
        async with asyncio.timeout(_envelope_timeout(state, configurable)):
            async for chunk in chain.astream(
                prompt_text,
                config=with_travel_writer_metadata(
                    with_eval_metadata(
                        config, state, target="answer", sources=[], ledger_size=0
                    ),
                    state,
                    recorder=recorder,
                    plan=plan,
                    conflict_count=conflict_count,
                    brief=brief,
                ),
            ):
                accumulated.append(_text_of(chunk))
    except (TurnCanceledSignal, asyncio.CancelledError):
        raise  # 取消非故障：穿透（TurnRunner 取消收尾面直达）
    except Exception as exc:  # noqa: BLE001 —— 传输/超时类失败不终止：兜底产出 + 留痕
        errors.append({"stage": "write", "reason": "writer_llm_failed", "error": type(exc).__name__})
        AgentLog(
            message=(
                "travel writer LLM 调用失败（进兜底产出）："
                f"{type(exc).__name__}: {sanitize_log_text(redact_secret_query(str(exc)), limit=200)}"
            ),
            graph="travel",
            node="writer",
        ).warning()
    answer = "".join(accumulated)
    if not answer.strip():
        answer = _fallback_render(plan)  # 降级不空票（部分产出保留原样）

    if len(answer) > TRAVEL_ANSWER_MAX_CHARS:
        answer = answer[:TRAVEL_ANSWER_MAX_CHARS]
        errors.append({"stage": "write", "reason": "answer_truncated"})

    # 引用机械对账（越界 [n] 剔除；valid=TripPlan.dataSources ref_no 集合）
    valid: set[int] = set()
    if plan is not None:
        rows = plan.get("data_sources")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, Mapping):
                    try:
                        valid.add(int(row.get("ref_no")))  # type: ignore[arg-type]
                    except (TypeError, ValueError):
                        continue
    answer, dropped = _normalize_citations(answer, valid)

    travel_artifacts: list[dict[str, Any]] = []
    if plan is not None:
        try:
            travel_artifacts = await _register_trip_artifact(state, configurable, plan)
        except Exception as exc:  # noqa: BLE001 —— 登记失败不推翻出票面（answer 保留+留痕）
            errors.append(
                {"stage": "write", "reason": "artifact_register_failed", "error": type(exc).__name__}
            )
            AgentLog(
                message=f"travel trip artifact 登记失败（answer 保留）：{type(exc).__name__}",
                graph="travel",
                node="writer",
            ).warning()

    extra: dict[str, Any] | None = {"citation_dropped": dropped} if dropped > 0 else None
    if extra is not None:
        emit_stage("write", "done", extra=extra)
    else:
        emit_stage("write", "done")
    return {"answer_md": answer, "errors": errors, "travel_artifacts": travel_artifacts}
