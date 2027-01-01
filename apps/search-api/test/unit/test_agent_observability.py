"""unit 层：deep/travel 轮线上评估 metadata 发射面（app/agent/observability.py）。

契约载体 docs/research/deep-travel-eval-coverage-plan-20261223.md §2.1 / §8.3：
- 键表：eval_answer / eval_plan / eval_mode / user_query / sources_compact /
  sources_ledger_size；deep 不写 search_strategy / query_type（书面契约声明）；
- config 浅拷贝：callbacks/configurable 原对象、既有 metadata 键（langgraph_node/
  turn_id/mode）全部保留——langgraph messages 放行门（turn_service 读
  langgraph_node）依赖此语义；
- `sources_compact` 支持两口径：fast 位置编号（ref_no_key=None）、deep 取条目
  ref_no 字段（ref_no_key="ref_no"），截断上限单一常量 200；
- AST 哨兵：agent/nodes/ 下全部 LLM 调用点要么挂 helper 要么在豁免清单并注明理由。
"""

import ast
from pathlib import Path
from typing import Any

import pytest

from app.agent.observability import (
    METADATA_VALUE_MAX_CHARS,
    sources_compact,
    with_eval_metadata,
)

_NODES_DIR = Path(__file__).resolve().parents[2] / "app" / "agent" / "nodes"

#: 评估声明键装配 helper 名（synthesis 薄别名 + 共享 helper——AST 哨兵白名单）。
#: travel 批次 2 第二段增 `merge_config_metadata`：travel_intake 的 intake GENERATION
#: 投影形态=metadata 根键 `mode=travel` + `intake_brief_compact`（PRD A73——intake
#: 投影归批次 2），**不发 eval_* 键**（eval_answer/eval_plan 归 travel_writer/
#: orchestrate 批次 4）——故经共享浅拷贝 helper 挂 metadata 即算 wired。
_WIRED_HELPERS: frozenset[str] = frozenset(
    {"with_eval_metadata", "_with_strategy_metadata", "merge_config_metadata"}
)

#: 豁免清单（**模块+函数作用域粒度**）：模块名 → {作用域点路径: 不挂评估键的理由}。
#: 整模块豁免已收窄：豁免模块内新增节点的未挂 helper 调用点同样会被哨兵报出。
#: 扫描域说明：本哨兵只扫 `app/agent/nodes/`。扫描域外唯一同类调用点
#: `app/agent/safety/reply.py:124`（model.ainvoke）属输入安全链 Layer 1 拒答话术
#: 生成——非答案/计划评估对象，不挂评估键，故不纳入扫描面（豁免理由记录于此）。
_EXEMPT_CALL_SITES: dict[str, dict[str, str]] = {
    "fast_rewrite": {
        "_invoke": "fast 路由决策面（改写/路由判定），评估键归 synthesis 生成 span——route judge 键在重写阶段不可知",
    },
    "deep_reflect": {
        "_invoke": "deep 内部反思判定节点（结构化 {sufficient,gaps}），非用户可见产出面",
    },
    "deep_research": {
        "_SubagentGate.run": "子代理门控内层 graph run（R14③ 子代理帧零泄漏面）",
        "research": "research 主 agent 编排调用（非用户可见产出面）",
    },
    "travel_experts": {
        "TravelExpertGate.run": (
            "travel 四专家门控内层 graph run（deep_research._SubagentGate.run 同型先例——"
            "travel 版 _SubagentGate，钉定书 §三3.1）；评估器挂点=统筹/writer（立项 §3.10 表"
            "#1#2：tools_summary_compact/trip_plan_compact 均 挂 travel_writer GENERATION），"
            "专家门控调用非评估对象面"
        ),
    },
    "deep_code_exec": {
        "_generate_code": "code_exec 代码生成调用（沙箱执行技术面），非答案/计划产出面",
    },
    "fast_file_gen": {
        "_generate_script": "file_gen 脚本生成调用（沙箱执行技术面——deep_code_exec._generate_code 同类先例），非答案/计划产出面",
    },
    "safety_check": {
        "_classify": "输入安全 grey 分类调用（Layer 1），非评估对象",
    },
    "summarize": {
        "summarize": "短期记忆摘要压缩调用，非用户可见产出面",
    },
}


# ---- sources_compact：fast 位置编号口径 / deep 取条目 ref_no 口径 ----


def test_sources_compact_fast_positional_ref_no() -> None:
    """fast 口径：ref_no 由位置生成（1..N）、snippet 截断 ≤200、缺失字段回落空串。"""
    items = [
        {"url": "https://a/1", "title": "T1", "snippet": "字" * 500},
        {"url": "https://b/2", "title": "T2", "snippet": "片段"},
        {"title": "no url"},
    ]

    compact = sources_compact(items)

    assert [item["ref_no"] for item in compact] == [1, 2, 3]
    assert len(compact[0]["snippet"]) == METADATA_VALUE_MAX_CHARS == 200
    assert compact[1] == {
        "ref_no": 2,
        "url": "https://b/2",
        "title": "T2",
        "snippet": "片段",
    }
    assert compact[2] == {"ref_no": 3, "url": "", "title": "no url", "snippet": ""}


def test_sources_compact_deep_uses_item_ref_no() -> None:
    """deep 口径：ref_no 取条目字段（collected_sources 自带 ref_no）、snippet ≤200。"""
    items = [
        {"ref_no": 3, "url": "https://c/3", "title": "T3", "snippet": "字" * 300},
        {"ref_no": 7, "url": "https://g/7", "title": "T7", "snippet": "s7"},
    ]

    compact = sources_compact(items, ref_no_key="ref_no")

    assert [item["ref_no"] for item in compact] == [3, 7]
    assert len(compact[0]["snippet"]) == 200
    assert compact[1]["snippet"] == "s7"


# ---- with_eval_metadata：键产出 / 空供给省略 / ledger 口径 / config 浅拷贝 ----


def _config_with_metadata() -> tuple[dict[str, Any], list[Any], dict[str, Any], dict[str, Any]]:
    callbacks = [object()]
    configurable = {"thread_id": "th-1", "turn_id": "t-1"}
    metadata = {"langgraph_node": "writer", "turn_id": "t-1", "mode": "deep"}
    config: dict[str, Any] = {
        "configurable": configurable,
        "callbacks": callbacks,
        "metadata": metadata,
    }
    return config, callbacks, configurable, metadata


def test_with_eval_metadata_answer_target() -> None:
    """target="answer"：eval_answer=True + eval_mode + user_query（≤200）+ 来源面键；
    不写 search_strategy / query_type / eval_plan（deep 契约声明）。"""
    config, _, _, _ = _config_with_metadata()
    sources = [{"ref_no": 1, "url": "https://a/1", "title": "T1", "snippet": "s1"}]

    out = with_eval_metadata(
        config,
        {"query": "问" * 500, "mode": "deep"},
        target="answer",
        sources=sources,
        ledger_size=12,
        ref_no_key="ref_no",
    )

    metadata = out["metadata"]
    assert metadata["eval_answer"] is True
    assert metadata["eval_mode"] == "deep"
    assert len(metadata["user_query"]) == 200
    assert metadata["sources_ledger_size"] == 12
    assert metadata["sources_compact"] == [
        {"ref_no": 1, "url": "https://a/1", "title": "T1", "snippet": "s1"}
    ]
    assert "eval_plan" not in metadata
    assert "search_strategy" not in metadata
    assert "query_type" not in metadata


def test_with_eval_metadata_plan_target() -> None:
    """target="plan"：eval_plan=True + eval_mode + user_query；无 eval_answer、
    无 sources_compact / sources_ledger_size（键集合精确锁）。"""
    out = with_eval_metadata(
        {"configurable": {"thread_id": "th-1"}},
        {"query": "pgvector 怎么选？", "mode": "deep"},
        target="plan",
    )

    assert out["metadata"] == {
        "user_query": "pgvector 怎么选？",
        "eval_mode": "deep",
        "eval_plan": True,
    }


def test_with_eval_metadata_empty_sources_omits_compact_and_ledger_zero() -> None:
    """空供给：sources_compact 键省略（键可省口径）、sources_ledger_size=0。"""
    out = with_eval_metadata(
        {},
        {"query": "q", "mode": "deep"},
        target="answer",
        sources=[],
        ledger_size=0,
    )

    metadata = out["metadata"]
    assert "sources_compact" not in metadata
    assert metadata["sources_ledger_size"] == 0
    assert metadata["eval_answer"] is True


def test_with_eval_metadata_answer_requires_ledger_size() -> None:
    """target="answer" 时 ledger_size 必填（漏传即 TypeError——不静默回落 len(sources)
    切片长度，否则 citation 账本上界系统性错小）；plan 面维持可选。"""
    sources = [
        {"ref_no": 1, "url": "https://a/1", "title": "T1", "snippet": "s1"},
        {"ref_no": 2, "url": "https://b/2", "title": "T2", "snippet": "s2"},
    ]
    with pytest.raises(TypeError):
        with_eval_metadata(
            {}, {"query": "q", "mode": "deep"}, target="answer", sources=sources, ref_no_key="ref_no"
        )

    out = with_eval_metadata(
        {},
        {"query": "q", "mode": "deep"},
        target="answer",
        sources=sources,
        ledger_size=12,
        ref_no_key="ref_no",
    )
    assert out["metadata"]["sources_ledger_size"] == 12
    assert [item["ref_no"] for item in out["metadata"]["sources_compact"]] == [1, 2]

    # plan 面不带 ledger_size 合法（无来源面键）
    plan_out = with_eval_metadata({}, {"query": "q", "mode": "deep"}, target="plan")
    assert plan_out["metadata"]["eval_plan"] is True


def test_with_eval_metadata_shallow_copy_preserves_callbacks_configurable_and_metadata() -> None:
    """config 浅拷贝：callbacks/configurable 原对象保留；原 metadata 含 langgraph_node/
    turn_id/mode 全部保留且原字典不被原地污染（langgraph messages 放行门依赖面）。"""
    config, callbacks, configurable, original_metadata = _config_with_metadata()

    out = with_eval_metadata(
        config, {"query": "q", "mode": "deep"}, target="answer", sources=[], ledger_size=0
    )

    assert out is not config
    assert out["callbacks"] is callbacks
    assert out["configurable"] is configurable
    assert out["metadata"] is not original_metadata
    assert original_metadata == {"langgraph_node": "writer", "turn_id": "t-1", "mode": "deep"}
    assert out["metadata"]["langgraph_node"] == "writer"
    assert out["metadata"]["turn_id"] == "t-1"
    assert out["metadata"]["mode"] == "deep"
    assert out["metadata"]["eval_answer"] is True


def test_with_eval_metadata_mode_kwarg_overrides_state() -> None:
    """mode 关键字参数可显式覆盖 state.mode（state.mode="travel" + mode="deep" →
    eval_mode="deep"——真验证 override 生效，而非恒等）。"""
    out = with_eval_metadata(
        {}, {"query": "q", "mode": "travel"}, target="plan", mode="deep"
    )

    assert out["metadata"]["eval_mode"] == "deep"

    state_mode_out = with_eval_metadata({}, {"query": "q", "mode": "travel"}, target="plan")
    assert state_mode_out["metadata"]["eval_mode"] == "travel"


def test_with_eval_metadata_mode_absent_omits_key() -> None:
    """state 未带 mode 且未显式传 mode：eval_mode 键省略（不伪造值）。"""
    out = with_eval_metadata({}, {"query": "q"}, target="answer", sources=[], ledger_size=0)

    assert "eval_mode" not in out["metadata"]
    assert out["metadata"]["eval_answer"] is True


def test_with_eval_metadata_invalid_target_raises() -> None:
    """target 边界校验：非法目标名显式报错（不静默产出半截键）。"""
    with pytest.raises(ValueError):
        with_eval_metadata({}, {"query": "q"}, target="sources")  # type: ignore[arg-type]


def test_with_eval_metadata_tolerates_none_state() -> None:
    """state 为 None/非 Mapping：不抛（防节点防御面异常穿透）。"""
    out = with_eval_metadata({}, None, target="plan")  # type: ignore[arg-type]

    assert out["metadata"]["user_query"] == ""
    assert out["metadata"]["eval_plan"] is True


# ---- AST 哨兵：agent/nodes/ 下 LLM 调用点必须挂 helper 或在豁免清单 ----


def _call_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _iter_scope_nodes(body: list[ast.stmt]) -> list[ast.AST]:
    """作用域内节点（跳过嵌套函数/类定义——各自独立扫描）。"""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _expr_is_wired(expr: ast.AST, wired_names: set[str]) -> bool:
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Call):
            if _call_name(sub) in _WIRED_HELPERS:
                return True
        elif isinstance(sub, ast.Name) and sub.id in wired_names:
            return True
    return False


def _scan_llm_call_sites(source: str) -> list[tuple[int, str, bool]]:
    """扫描模块全部 `.astream` / `.ainvoke` 调用点 → [(lineno, scope_path, wired)]。

    scope_path = 外层函数/类点路径（如 `_SubagentGate.run` / `_invoke`）；
    wired = config 关键字含 helper 调用或本作用域内由 helper 赋值的变量。
    """
    tree = ast.parse(source)
    sites: list[tuple[int, str, bool]] = []

    def scan(body: list[ast.stmt], scope_path: str) -> None:
        nodes = _iter_scope_nodes(body)
        wired_names: set[str] = set()
        for node in nodes:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                if _call_name(node.value) in _WIRED_HELPERS:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            wired_names.add(target.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
                if _call_name(node.value) in _WIRED_HELPERS and isinstance(node.target, ast.Name):
                    wired_names.add(node.target.id)
        for node in nodes:
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"astream", "ainvoke"}
            ):
                continue
            config_kw = next((kw for kw in node.keywords if kw.arg == "config"), None)
            wired = config_kw is not None and _expr_is_wired(config_kw.value, wired_names)
            sites.append((node.lineno, scope_path, wired))

    def direct_defs(body: list[ast.stmt]) -> list[ast.AST]:
        found: list[ast.AST] = []
        stack: list[ast.AST] = list(body)
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found.append(node)
                continue
            stack.extend(ast.iter_child_nodes(node))
        return found

    def visit_def(node: ast.AST, stack: list[str]) -> None:
        stack.append(str(getattr(node, "name", "")))
        body = getattr(node, "body", [])
        scan(body, ".".join(stack))
        for child in direct_defs(body):
            visit_def(child, stack)
        stack.pop()

    scan(
        [
            n
            for n in tree.body
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ],
        "<module>",
    )
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            visit_def(node, [])
    return sorted(sites, key=lambda item: item[0])


def _llm_call_sites(source: str) -> list[tuple[int, str]]:
    """模块内全部 LLM 调用点（`.astream` / `.ainvoke` 属性调用）→ [(行号, 作用域)]。"""
    return [(lineno, scope) for lineno, scope, _ in _scan_llm_call_sites(source)]


def _unwired_llm_call_sites(source: str) -> list[tuple[int, str]]:
    """未挂评估 helper 的 LLM 调用点 → [(行号, 作用域)]。"""
    return [
        (lineno, scope)
        for lineno, scope, wired in _scan_llm_call_sites(source)
        if not wired
    ]


def _is_exempt(module: str, scope: str) -> bool:
    """豁免判定（模块+函数作用域粒度）：仅豁免清单显式列出的作用域放行。"""
    return scope in _EXEMPT_CALL_SITES.get(module, {})


def test_ast_sentinel_checker_flags_unwired_and_accepts_wired() -> None:
    """哨兵自测（正/负例）：裸 config 被标记；内联/变量传递 helper 放行；无 config 被标记。"""
    unwired = (
        "async def f(chain, prompt, config):\n"
        "    return await chain.ainvoke(prompt, config=config)\n"
    )
    assert _unwired_llm_call_sites(unwired) == [(2, "f")]

    inline = (
        "async def f(chain, prompt, config, state):\n"
        "    return await chain.ainvoke(prompt, config=with_eval_metadata(config, state, target='plan'))\n"
    )
    assert _unwired_llm_call_sites(inline) == []

    tracked = (
        "async def f(chain, prompt, config, state):\n"
        "    cfg = with_eval_metadata(config, state, target='answer')\n"
        "    return await chain.ainvoke(prompt, config=cfg)\n"
    )
    assert _unwired_llm_call_sites(tracked) == []

    no_config = (
        "async def f(chain, prompt):\n"
        "    return await chain.ainvoke(prompt)\n"
    )
    assert _unwired_llm_call_sites(no_config) == [(2, "f")]


def test_ast_sentinel_exempt_is_function_granular() -> None:
    """修复 3：豁免为「模块+函数作用域」粒度——豁免模块内新增未挂 helper 的函数调用点
    仍被哨兵报出（整模块豁免旧形态的绕行面已堵）。"""
    assert _is_exempt("fast_rewrite", "_invoke") is True
    assert _is_exempt("fast_rewrite", "rewrite") is False  # 同模块新增函数不在豁免清单
    assert _is_exempt("new_node", "_invoke") is False  # 新模块不在豁免清单
    assert _is_exempt("fast_rewrite", "Klass.method") is False  # 类方法作用域精确匹配

    synthetic = (
        "async def _invoke(chain, config):\n"
        "    return await chain.ainvoke('p', config=config)\n"
        "async def added_node(chain, config):\n"
        "    return await chain.ainvoke('p', config=config)\n"
    )
    unwired = _unwired_llm_call_sites(synthetic)
    assert [scope for _, scope in unwired] == ["_invoke", "added_node"]
    flagged = [scope for _, scope in unwired if not _is_exempt("fast_rewrite", scope)]
    assert flagged == ["added_node"]


def test_ast_sentinel_all_node_llm_call_sites_wired_or_exempt() -> None:
    """AST 哨兵：agent/nodes/ 下所有 LLM 调用点要么挂 with_eval_metadata /
    _with_strategy_metadata，要么按「模块+函数作用域」在豁免清单（附理由）。"""
    scanned: set[str] = set()
    offenders: list[str] = []
    for path in sorted(_NODES_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        sites = _llm_call_sites(source)
        if not sites:
            continue
        scanned.add(path.stem)
        for lineno, scope in _unwired_llm_call_sites(source):
            if not _is_exempt(path.stem, scope):
                offenders.append(f"{path.name}:{lineno}:{scope}")

    assert {"synthesis", "deep_writer", "deep_degraded_writer", "deep_planner"} <= scanned
    assert offenders == [], f"LLM 调用点未挂评估 metadata helper: {offenders}"
    assert all(
        reason.strip()
        for reasons in _EXEMPT_CALL_SITES.values()
        for reason in reasons.values()
    )


def test_ast_sentinel_exempt_entries_match_exact_call_sites() -> None:
    """豁免清单与真实扫描面精确一致（模块+作用域粒度）：无过期条目、无漏登记的
    未挂调用点。"""
    scanned = {
        (path.stem, scope)
        for path in sorted(_NODES_DIR.glob("*.py"))
        for _, scope in _unwired_llm_call_sites(path.read_text(encoding="utf-8"))
    }
    declared = {
        (module, scope)
        for module, reasons in _EXEMPT_CALL_SITES.items()
        for scope in reasons
    }
    assert scanned == declared


def test_eval_metadata_helper_only_used_by_deep_nodes() -> None:
    """混染防护结构锁：`with_eval_metadata` 只允许 deep_ 前缀节点与 travel 面两个
    评估挂点引用——fast 面（synthesis 等）走 `_with_strategy_metadata`
    （search_strategy 键族），不写任何 eval_* 键；未调 helper 的假模型测试桩天然无
    eval_answer（规则不串线的根基）。
    travel 增量（钉定书 §7.1 契约钉面：eval_answer/eval_plan 归 travel_writer/
    orchestrate 批次 4——writer=answer 面〔travel_writer.py:293 已接线〕、
    orchestrate=plan 面〔travel_orchestrate.py 已接线〕；intake 面**不发** eval_*
    键——批次 2 注记与本文件头注一致，故 travel_intake 不在允许集）。"""
    users = {
        path.stem
        for path in sorted(_NODES_DIR.glob("*.py"))
        if "with_eval_metadata" in path.read_text(encoding="utf-8")
    }
    assert users == {
        "deep_writer",
        "deep_degraded_writer",
        "deep_planner",
        "travel_writer",
        "travel_orchestrate",
    }
