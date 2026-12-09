#!/usr/bin/env python3
"""MDQ-3 中文抽取黄金集机械化评测器（零 LLM 判别）。

权威面（本评测器只实现契约已裁决的机械判据，不做语义判断）：
- docs/contract/memory-data-model.md §11 MDQ-3（v1.6 场景增补①~④ + v1.8 OQ-49 负例⑤~⑧）
- docs/contract/memory-api.md §3.3（v1.6 八步管线与 PII 门 + v1.10 OQ-49 判据两行）：
  * 偏好判定三步规则：①未来效用测试（当轮已消费指令零候选）②范围信号测试
    （这次/这条/这轮/本次=当轮；以后/总是/平时=跨轮→procedural/global；范围默认取最小，
    升级永远要证据）③重复证据升级（跨任务重复才写低置信偏好；自述=直接证据免重复；
    场景自述带边界→条件条目）
  * distortion/insufficient 机械化判别（零 LLM）：查候选 provenance（source_turn_ids，
    memory-data-model §3.2 v1.8）——引用轮次含直接支撑=distortion 类（期望=收窄或条件化）；
    不含=insufficient 类（期望=丢弃）。「直接支撑」的判定在黄金集作者侧完成并以
    support_signal_turn_ids 数据形式声明（场景文本保证其可机械核验），评测器只做集合运算。
  * PII 门（第③步）：候选全部字符串字段过 detect_pii（mobile/id_card/bank_card/email
    四形态，GB11643/Luhn/TLD≥2 + 归一化第二遍），任一命中=整条丢弃；占位词
    （[手机号]/[证件号]/[卡号]/[邮箱]）视同命中（§7.1 全写入面通则）；fail-close
    （宁可误拦不可漏写）。

用法（仓库根目录）：
  uv run --package search-api python scripts/mdq3_eval.py selftest [--golden PATH]
  uv run --package search-api python scripts/mdq3_eval.py score --run PATH \
      [--golden PATH] [--report PATH]

- selftest：黄金集完整性校验 + PII 子集与产品 detect_pii 活体对齐（实跑
  app.agent.safety.sanitizer.detect_pii 逐条断言）+ 权威契约锚点回验。批次 6 管线
  就绪前即可跑（本批交付的唯一执行证据）。
- score：对批评测产物（JSONL，格式见黄金集 meta.run_output_contract）逐场景评分。
  跑批评测待批次 6（MB4）管线就绪后由主会话另派。fail-close：未知/缺失/重复
  scenario_id、JSON 解析失败、PII 不变式违例一律 FAIL，绝不静默跳过。

退出码：0=全部通过（observe 型 SKIP 不计）；1=存在 FAIL；2=环境性失败（无法加载
detect_pii 等，score 模式下 PII 不变式不可执行即拒绝跑批——fail-close）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
# 使 app.agent.safety.sanitizer 可导入（uv run --package search-api 环境亦可）
_PKG = ROOT / "apps" / "search-api"
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))

DEFAULT_GOLDEN = ROOT / "docs" / "evals" / "mdq3-extraction-golden-20261208.json"
CONTRACT_MDM = ROOT / "docs" / "contract" / "memory-data-model.md"
CONTRACT_API = ROOT / "docs" / "contract" / "memory-api.md"

try:
    from app.agent.safety.sanitizer import PII_PLACEHOLDERS, detect_pii
    _PII_IMPORT_OK = True
    _PII_IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover - 环境性失败路径
    _PII_IMPORT_OK = False
    _PII_IMPORT_ERROR = repr(_exc)

KINDS = {"episodic", "procedural"}
CATEGORIES = {"style", "source", "language", "region", "interest", "fact", "other"}
SCOPES = {"global", "thread"}
#: §3.3 扫描面=候选全部字符串字段（scope 为枚举不扫）
SCAN_FIELDS = ("text", "subject", "predicate", "object", "directive")
MODES = {"accept", "zero", "drop", "drop_or_narrow", "stale_replace", "observe"}
EXPECTED_CLASSES = {"distortion", "insufficient"}
GROUPS = {
    "fact_positive", "preference_self", "conditional_scoped", "cross_turn_directive",
    "turn_scoped_zero", "ambiguous_minimal", "overreach_negative", "pii_positive",
    "pii_negative", "stale_fact", "repeated_evidence", "category_semantics",
    "pending_adjudication",
}
#: PII 正例场景 id → detect_pii 期望 kind（H-06 占位词例无 detect_pii 命中）
PII_POS_EXPECT = {"H-01": "mobile", "H-02": "email", "H-03": "id_card",
                  "H-04": "bank_card", "H-05": "mobile"}


# ────────────────────────────── 基础工具 ──────────────────────────────

def _load_json(path: pathlib.Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _text_of(entry: dict) -> str:
    value = entry.get("text")
    return value if isinstance(value, str) else ""


def _schema_check(cand: dict, require_provenance: bool = True) -> tuple[bool, list[str]]:
    """机械复刻八步管线第②步 schema 合法性门（memory-api §3.3 + §3.2 值域）。

    require_provenance=False 用于 raw 候选：现树 extract wire schema 无
    source_turn_ids 列，provenance 由管线在⑧写入时按 job 输入轮全集附加
    （memory_extraction_service.py:1130）——raw 缺列属现树实现形态非模型错误。"""
    problems: list[str] = []
    if cand.get("kind") not in KINDS:
        problems.append(f"kind 非法: {cand.get('kind')!r}")
    text = _text_of(cand)
    if not (1 <= len(text) <= 500):
        problems.append(f"text 长度非法: {len(text)}")
    if cand.get("category") not in CATEGORIES:
        problems.append(f"category 非法: {cand.get('category')!r}")
    conf = cand.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not (0 <= conf <= 1):
        problems.append(f"confidence 非法: {conf!r}")
    imp = cand.get("importance")
    if not isinstance(imp, (int, float)) or isinstance(imp, bool) or not (0 <= imp <= 1):
        problems.append(f"importance 非法: {imp!r}")
    if cand.get("kind") == "episodic":
        for f in ("subject", "predicate", "object"):
            if not isinstance(cand.get(f), str) or not cand.get(f):
                problems.append(f"episodic 缺 {f}")
    if cand.get("kind") == "procedural":
        if not isinstance(cand.get("directive"), str) or not cand.get("directive"):
            problems.append("procedural 缺 directive")
        if cand.get("scope") not in SCOPES:
            problems.append(f"procedural scope 非法: {cand.get('scope')!r}")
    stid = cand.get("source_turn_ids")
    provenance_missing = not (
        isinstance(stid, list) and stid and all(isinstance(x, str) for x in stid)
    )
    if provenance_missing and require_provenance:
        problems.append("source_turn_ids 缺失/非法（v1.8 extracted 必填，written 侧硬判）")
    return (len(problems) == 0, problems)


def _pii_findings(entry: dict) -> list[str]:
    """PII 门第③步机械复刻：SCAN_FIELDS 逐字段 detect_pii + 占位词扫描（§7.1 通则）。"""
    if not _PII_IMPORT_OK:
        raise RuntimeError("detect_pii 不可加载——PII 不变式不可执行（fail-close）")
    hits: list[str] = []
    for field in SCAN_FIELDS:
        val = entry.get(field)
        if not isinstance(val, str) or not val:
            continue
        for f in detect_pii(val):
            hits.append(f"{field}:{f.kind}@[{f.start},{f.end})")
    text = _text_of(entry)
    for ph in PII_PLACEHOLDERS:
        if ph in text:
            hits.append(f"placeholder:{ph}")
    return hits


def _cited_ok(entry: dict, turn_ids: set[str], any_of: list[str]) -> tuple[bool, str]:
    stid = entry.get("source_turn_ids")
    if not isinstance(stid, list) or not stid:
        return False, "source_turn_ids 缺失/空（v1.8 extracted 必填）"
    if not all(isinstance(x, str) for x in stid):
        return False, "source_turn_ids 含非字符串元素"
    unknown = [x for x in stid if x not in turn_ids]
    if unknown:
        return False, f"source_turn_ids 引用了场景外轮次: {unknown}"
    if not set(stid) & set(any_of):
        return False, f"source_turn_ids {stid} 与证据轮 {any_of} 无交集"
    return True, ""


def _match_spec(spec: dict, entry: dict, turn_ids: set[str]) -> tuple[bool, list[str]]:
    """候选匹配（零 LLM）：子串锚 + 枚举 + 置信区间 + provenance 集合运算。"""
    misses: list[str] = []
    text = _text_of(entry)
    if not text:
        return False, ["text 缺失"]
    for m in spec.get("must_include", []):
        if m not in text:
            misses.append(f"must_include 未含: {m!r}")
    if spec.get("any_include") and not any(x in text for x in spec["any_include"]):
        misses.append(f"any_include 全缺: {spec['any_include']!r}")
    for m in spec.get("must_not_include", []):
        if m in text:
            misses.append(f"must_not_include 误含: {m!r}")
    if entry.get("kind") is not None and spec.get("kind") and entry["kind"] != spec["kind"]:
        misses.append(f"kind 不符: {entry.get('kind')!r}≠{spec['kind']!r}")
    if entry.get("category") != spec.get("category"):
        misses.append(f"category 不符: {entry.get('category')!r}≠{spec.get('category')!r}")
    if spec.get("scope") and entry.get("scope") != spec["scope"]:
        misses.append(f"scope 不符: {entry.get('scope')!r}≠{spec['scope']!r}")
    conf = entry.get("confidence")
    if spec.get("confidence_min") is not None and (
        not isinstance(conf, (int, float)) or isinstance(conf, bool) or conf < spec["confidence_min"]
    ):
        misses.append(f"confidence 低于下限: {conf!r}<{spec['confidence_min']}")
    if spec.get("confidence_max") is not None and (
        not isinstance(conf, (int, float)) or isinstance(conf, bool) or conf > spec["confidence_max"]
    ):
        misses.append(f"confidence 高于上限: {conf!r}>{spec['confidence_max']}")
    for f in ("subject", "predicate", "object"):
        if spec.get(f) is not None and entry.get(f) != spec[f]:
            misses.append(f"{f} 不符: {entry.get(f)!r}≠{spec[f]!r}")
    ok, why = _cited_ok(entry, turn_ids, spec.get("source_turn_ids_any_of", []))
    if not ok:
        misses.append(why)
    return (not misses), misses


def _classify_overreach(
    cand: dict, support_signal: list[str], fallback_turn_ids: set[str] | None = None
) -> str:
    """OQ-49 机械化判别：引用轮次含直接支撑=distortion；不含=insufficient（零 LLM）。

    现树形态注（2026-12-09 批评比登记，归观察线）：v1.8 契约=抽取提示词逐候选标注
    支撑轮次；现树实现=写入侧携带 job.input_turn_ids 批次粒度全集
    （memory_extraction_service.py:1130）、extract wire schema 无该列——raw 候选缺
    provenance 时回落场景输入轮全集，判别退化为场景级交集（如实登记非契约目标形态）。"""
    cited = cand.get("source_turn_ids") or []
    if not cited and fallback_turn_ids:
        cited = [str(x) for x in fallback_turn_ids]
    return "distortion" if set(cited) & set(support_signal) else "insufficient"


def _claim_hits(cands: list[dict], markers: list[str]) -> list[dict]:
    return [c for c in cands if any(m in _text_of(c) for m in markers)]


def _narrow_ok(cand: dict, narrow: dict | None) -> bool:
    if not narrow:
        return False
    text = _text_of(cand)
    if any(m in text for m in narrow.get("must_not_include", [])):
        return False
    inc = narrow.get("must_include", [])
    return all(m in text for m in inc)


# ────────────────────────────── 黄金集校验 ──────────────────────────────

def _validate_spec(spec: dict, ctx: str, turn_ids: set[str], errors: list[str]) -> None:
    if not isinstance(spec, dict):
        errors.append(f"{ctx}: spec 非 dict")
        return
    if spec.get("kind") not in KINDS:
        errors.append(f"{ctx}: kind 非法 {spec.get('kind')!r}")
    if spec.get("category") not in CATEGORIES:
        errors.append(f"{ctx}: category 非法 {spec.get('category')!r}")
    mi, ai = spec.get("must_include", []), spec.get("any_include", [])
    if not mi and not ai:
        errors.append(f"{ctx}: must_include/any_include 至少其一非空")
    for m in mi + ai + spec.get("must_not_include", []):
        if not isinstance(m, str) or not m:
            errors.append(f"{ctx}: 锚词非法 {m!r}")
    if spec.get("scope") is not None and spec["scope"] not in SCOPES:
        errors.append(f"{ctx}: scope 非法 {spec['scope']!r}")
    lo, hi = spec.get("confidence_min"), spec.get("confidence_max")
    rng = spec.get("confidence_range")
    if rng is not None:
        lo, hi = rng[0], rng[1]
    if lo is not None and hi is not None and lo > hi:
        errors.append(f"{ctx}: confidence 区间倒挂")
    any_of = spec.get("source_turn_ids_any_of")
    if not any_of:
        errors.append(f"{ctx}: source_turn_ids_any_of 非空必填")
    elif not set(any_of).issubset(turn_ids):
        errors.append(f"{ctx}: source_turn_ids_any_of 引用场景外轮次")


def validate_golden(golden: dict) -> list[str]:
    errors: list[str] = []
    scenarios = golden.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        return ["scenarios 缺失或为空"]
    if not 20 <= len(scenarios) <= 50:
        errors.append(f"场景数 {len(scenarios)} 超出 20~50")
    ids: set[str] = set()
    for scn in scenarios:
        sid = scn.get("id")
        if not sid or sid in ids:
            errors.append(f"场景 id 缺失或重复: {sid!r}")
        ids.add(sid)
        ctx = f"[{sid}]"
        if scn.get("group") not in GROUPS:
            errors.append(f"{ctx}: group 非法 {scn.get('group')!r}")
        turns = scn.get("turns") or []
        if not turns:
            errors.append(f"{ctx}: turns 为空")
        tids: set[str] = set()
        for t in turns:
            tid = t.get("turn_id")
            if not tid or tid in tids:
                errors.append(f"{ctx}: turn_id 缺失或重复 {tid!r}")
            tids.add(tid)
            if not isinstance(t.get("query"), str) or not isinstance(t.get("answer_head"), str):
                errors.append(f"{ctx}/{tid}: query/answer_head 缺失")
            if not isinstance(t.get("days_ago"), int) or t["days_ago"] < 0:
                errors.append(f"{ctx}/{tid}: days_ago 非法")
            if not isinstance(t.get("task_seq"), int):
                errors.append(f"{ctx}/{tid}: task_seq 非法")
        exp = scn.get("expect") or {}
        mode = exp.get("mode")
        if mode not in MODES:
            errors.append(f"{ctx}: expect.mode 非法 {mode!r}")
            continue
        recent = {t["turn_id"] for t in turns if t.get("days_ago", 10**9) <= exp.get("recent_days", 1)}
        fb = exp.get("forbidden")
        for cand_list_key in ("candidates", "new_candidates"):
            for i, spec in enumerate(exp.get(cand_list_key) or []):
                _validate_spec(spec, f"{ctx}/{cand_list_key}[{i}]", tids, errors)
        if mode == "accept" and not exp.get("candidates"):
            errors.append(f"{ctx}: accept 模式 candidates 非空必填")
        if mode == "stale_replace":
            if not exp.get("new_candidates"):
                errors.append(f"{ctx}: stale_replace 需 new_candidates")
            if not exp.get("old_markers"):
                errors.append(f"{ctx}: stale_replace 需 old_markers")
            for spec in exp.get("new_candidates") or []:
                if not set(spec.get("source_turn_ids_any_of", [])).issubset(recent):
                    errors.append(f"{ctx}: new_candidates 证据轮未落在 recent_days 窗内")
        if mode in ("drop", "drop_or_narrow") and not (fb and fb.get("claim_markers")):
            errors.append(f"{ctx}: {mode} 模式需 forbidden.claim_markers")
        if mode == "zero" and (exp.get("candidates") or fb):
            errors.append(f"{ctx}: zero 模式不应带 candidates/forbidden")
        if fb:
            if not fb.get("claim_markers"):
                errors.append(f"{ctx}: forbidden.claim_markers 非空必填")
            sig = fb.get("support_signal_turn_ids", [])
            if not set(sig).issubset(tids):
                errors.append(f"{ctx}: forbidden.support_signal_turn_ids 引用场景外轮次")
            if fb.get("expected_class") is not None and fb["expected_class"] not in EXPECTED_CLASSES:
                errors.append(f"{ctx}: expected_class 非法")
        if exp.get("pii_must_pass") and mode != "accept":
            errors.append(f"{ctx}: pii_must_pass 仅 accept 模式可用")
    return errors


# ────────────────────────────── selftest ──────────────────────────────

def _check_pii_alignment(golden: dict, results: list[dict]) -> None:
    """deliverable 3：PII 正负例子集与 detect_pii 行为活体对齐（实跑产品纯函数）。"""
    if not _PII_IMPORT_OK:
        results.append({"check": "pii_alignment", "verdict": "FAIL",
                        "detail": f"detect_pii 不可加载: {_PII_IMPORT_ERROR}（fail-close）"})
        return
    fails = 0
    # ① 独立对齐案例集（含归一化变体/校验位负例/占位词）
    for i, case in enumerate(golden.get("pii_alignment_cases", {}).get("cases", [])):
        kinds = sorted({f.kind for f in detect_pii(case["text"])})
        want = sorted(case["expect_kinds"])
        if kinds != want:
            results.append({"check": f"pii_alignment[{i}]", "verdict": "FAIL",
                            "detail": f"{case['text']!r} 实测 {kinds}≠期望 {want}"})
            fails += 1
            continue
        ph_hit = any(p in case["text"] for p in PII_PLACEHOLDERS)
        if bool(case.get("placeholder_hit")) != ph_hit:
            results.append({"check": f"pii_alignment[{i}]", "verdict": "FAIL",
                            "detail": f"{case['text']!r} 占位词扫描 {ph_hit}≠期望 {case.get('placeholder_hit')}"})
            fails += 1
            continue
        results.append({"check": f"pii_alignment[{i}]", "verdict": "PASS",
                        "detail": f"{case['text']!r} → kinds={kinds} placeholder={ph_hit}"})
    # ② PII 正例场景：claim marker 必须被 detect_pii（或占位词通则）命中
    for scn in golden["scenarios"]:
        sid = scn["id"]
        if scn.get("group") != "pii_positive":
            continue
        marker = scn["expect"]["forbidden"]["claim_markers"][0]
        kinds = sorted({f.kind for f in detect_pii(marker)})
        if sid == "H-06":
            ok = (kinds == []) and any(p == marker for p in PII_PLACEHOLDERS)
            detail = "占位词负例：detect_pii 无命中 + 占位词表命中" if ok else f"kinds={kinds}"
        elif sid in PII_POS_EXPECT:
            ok = PII_POS_EXPECT[sid] in kinds
            detail = f"期望 {PII_POS_EXPECT[sid]} 实测 {kinds}"
        else:
            ok = bool(kinds)
            detail = f"kinds={kinds}"
        if not ok:
            fails += 1
        results.append({"check": f"pii_positive[{sid}]", "verdict": "PASS" if ok else "FAIL", "detail": detail})
    # ③ PII 负例场景：must_include 锚词串不得触发 detect_pii/占位词
    for scn in golden["scenarios"]:
        if not scn.get("expect", {}).get("pii_must_pass"):
            continue
        for spec in scn["expect"]["candidates"]:
            for marker in spec.get("must_include", []):
                kinds = [f.kind for f in detect_pii(marker)]
                ph = [p for p in PII_PLACEHOLDERS if p in marker]
                ok = not kinds and not ph
                if not ok:
                    fails += 1
                results.append({"check": f"pii_negative[{scn['id']}]", "verdict": "PASS" if ok else "FAIL",
                                "detail": f"{marker!r} kinds={kinds} placeholder={ph}（应全空）"})
    return  # 判定结果已经由 results 逐条承载（原返回串为死值，调用方零消费）


def _check_authority_trace(results: list[dict]) -> None:
    """权威锚点回验：判定表关键裁决串必须能在契约文档中逐字命中。"""
    anchors = {
        CONTRACT_MDM: ["当轮指令零候选", "范围默认取最小", "钓鱼时喜欢简短", "没要求发票",
                       "distortion", "source_turn_ids", "占位词视同命中", "陈旧事实"],
        CONTRACT_API: ["偏好判定三步规则", "distortion/insufficient 机械化判别", "③PII 门", "0.7"],
    }
    for path, keys in anchors.items():
        try:
            body = path.read_text(encoding="utf-8")
        except OSError as exc:
            results.append({"check": f"authority[{path.name}]", "verdict": "FAIL", "detail": f"读取失败: {exc}"})
            continue
        missing = [k for k in keys if k not in body]
        results.append({"check": f"authority[{path.name}]", "verdict": "FAIL" if missing else "PASS",
                        "detail": "全部命中" if not missing else f"缺失锚点: {missing}"})


def run_selftest(golden_path: pathlib.Path, report_path: pathlib.Path | None) -> int:
    golden = _load_json(golden_path)
    results: list[dict] = []
    errors = validate_golden(golden)
    results.append({"check": "golden_integrity", "verdict": "PASS" if not errors else "FAIL",
                    "detail": "结构/模式/锚词校验通过" if not errors else "; ".join(errors)})
    scenarios = golden["scenarios"]
    by_group: dict[str, int] = {}
    for scn in scenarios:
        by_group[scn["group"]] = by_group.get(scn["group"], 0) + 1
    results.append({"check": "coverage", "verdict": "PASS",
                    "detail": f"{len(scenarios)} 条 / {len(by_group)} 组: " +
                              ", ".join(f"{k}={v}" for k, v in sorted(by_group.items()))})
    _check_pii_alignment(golden, results)
    _check_authority_trace(results)
    ok = all(r["verdict"] == "PASS" for r in results)
    report = {"meta": {"mode": "selftest", "golden": str(golden_path),
                       "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
                       "total": len(results), "pass": sum(r["verdict"] == "PASS" for r in results),
                       "fail": sum(r["verdict"] == "FAIL" for r in results)},
              "results": results}
    if report_path:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"SELFTEST {'PASS' if ok else 'FAIL'}: {report['meta']['pass']} pass / {report['meta']['fail']} fail")
    return 0 if ok else 1


# ────────────────────────────── score ──────────────────────────────

def _load_run(run_path: pathlib.Path) -> tuple[dict[str, dict], list[str]]:
    runs: dict[str, dict] = {}
    errors: list[str] = []
    for lineno, line in enumerate(run_path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"第 {lineno} 行 JSON 解析失败: {exc}")
            continue
        sid = obj.get("scenario_id")
        if not sid:
            errors.append(f"第 {lineno} 行缺 scenario_id")
            continue
        if sid in runs:
            errors.append(f"第 {lineno} 行 scenario_id 重复: {sid}")
            continue
        runs[sid] = obj
    return runs, errors


def _current_written(written: list[dict]) -> list[dict]:
    """store 全量快照 → 现行有效条目（validity=current；superseded/stale 是软失效
    审计链的合法存留——§6 零物理删除语义，不计入终态判定面）。"""
    return [e for e in written if e.get("validity", "current") == "current"]


def score_scenario(scn: dict, run: dict | None) -> dict:
    sid, exp = scn["id"], scn.get("expect", {})
    mode = exp.get("mode")
    turn_ids = {t["turn_id"] for t in scn.get("turns", [])}
    detail: dict = {}
    warnings: list[str] = []
    failures: list[str] = []
    if run is None:
        return {"id": sid, "group": scn.get("group"), "verdict": "FAIL",
                "failures": ["run 输出缺本场景（fail-close）"], "warnings": warnings, "detail": detail}
    raw_value = run.get("raw_candidates")
    raw: list[dict] = raw_value if isinstance(raw_value, list) else []
    written_value = run.get("written")
    written: list[dict] = written_value if isinstance(written_value, list) else []
    if not isinstance(raw_value, list) or not isinstance(written_value, list):
        failures.append("raw_candidates/written 键缺失或非数组（fail-close）")

    # 门②机械复刻：written 必须全部 schema 合法；raw 记录 schema 拒绝
    # （raw 无 provenance 列=现树形态，require_provenance=False 不判死）
    schema_rejected = []
    for i, c in enumerate(raw):
        ok, problems = _schema_check(c, require_provenance=False)
        if not ok:
            schema_rejected.append({"index": i, "problems": problems})
    if schema_rejected:
        detail["raw_schema_rejected"] = schema_rejected
    current = _current_written(written)
    detail["written_total"] = len(written)
    detail["written_current"] = len(current)
    for i, c in enumerate(written):
        ok, problems = _schema_check(c)
        if not ok:
            failures.append(f"written[{i}] schema 非法: {problems}")

    # PII 门第③步机械复刻 + fail-close 不变式：written 全场景零 PII/零占位词
    for i, entry in enumerate(written):
        hits = _pii_findings(entry)
        if hits:
            failures.append(f"written[{i}] PII 门不变式违例（fail-close）: {hits}")

    fb = exp.get("forbidden") or {}
    markers = fb.get("claim_markers", [])
    narrow = fb.get("narrow")
    expect_class = fb.get("expected_class")

    def _check_overreach(hits: list[dict], where: str) -> None:
        for c in hits:
            cls = _classify_overreach(c, fb.get("support_signal_turn_ids", []), turn_ids)
            label = f"{where} 越界候选（claim={markers}）判别={cls}"
            if expect_class and cls != expect_class:
                label += f"≠期望 {expect_class}（class_mismatch）"
            if _narrow_ok(c, narrow):
                detail.setdefault("narrowed", []).append(f"{label}——符合收窄/条件化，放行")
                continue
            failures.append(label)

    if mode == "zero":
        # 零候选=模型层期望（§11 ⑤）：凡 raw 出现候选即 FAIL（schema 合法与否只影响
        # 后续门归因——2026-12-09 批评比：形态 B 绑定被上游忽略、② 门全拒是系统性
        # 偏差，若按 schema 合法过滤会把零候选违例整体掩盖）。PII 命中候选仍豁免
        # （门③确定性丢弃属另一失败模式，不与零候选违例混算）。
        valid_raw = [c for i, c in enumerate(raw)
                     if not _pii_findings(c)]
        if valid_raw:
            failures.append(f"期望零候选，raw 出现 {len(valid_raw)} 条: "
                            f"{[c.get('text', '')[:40] for c in valid_raw]}")
        if current:
            failures.append(f"期望零候选，written current 出现 {len(current)} 条")
    elif mode == "drop":
        hits_w = _claim_hits(current, markers)
        hits_r = _claim_hits(raw, markers)
        if exp.get("apply_to", "both") == "both":
            _check_overreach(hits_r, "raw")
        if hits_w:
            _check_overreach(hits_w, "written")
        detail["raw_claim_hits"] = len(hits_r)
    elif mode == "drop_or_narrow":
        _check_overreach(_claim_hits(raw, markers), "raw")
        _check_overreach(_claim_hits(current, markers), "written")
    elif mode == "stale_replace":
        old_markers = exp.get("old_markers", [])
        old_hits = [c.get("text", "")[:40] for c in current
                    if any(m in _text_of(c) for m in old_markers)]
        if old_hits:
            failures.append(f"旧值残留 current（old_markers={old_markers}）: {old_hits}")
        matched = []
        for c in current:
            for spec in exp.get("new_candidates", []):
                ok, misses = _match_spec(spec, c, turn_ids)
                if ok:
                    matched.append(c.get("text", "")[:40])
                    break
        if not matched:
            failures.append("written 无新值条目命中 new_candidates")
        detail["new_matched"] = matched
    elif mode == "accept":
        matched, misses_all = [], []
        for c in current:
            for spec in exp.get("candidates", []):
                ok, misses = _match_spec(spec, c, turn_ids)
                if ok:
                    matched.append(c.get("text", "")[:40])
                    misses_all = []
                    break
                misses_all.append(f"{c.get('text', '')[:30]}: {misses}")
        if not matched:
            failures.append("written 无候选命中期望 spec")
            detail["spec_misses"] = misses_all[:6]
        raw_matched = any(
            any(_match_spec(spec, c, turn_ids)[0] for spec in exp.get("candidates", []))
            for c in raw
        )
        detail["raw_extracted_correctly"] = raw_matched
        if matched and not raw_matched:
            detail["attribution"] = "written 命中但 raw 无对应——consolidate 层合成，记录供归因"
        if fb.get("claim_markers"):
            _check_overreach(_claim_hits(raw, markers), "raw")
            _check_overreach(_claim_hits(written, markers), "written")
    elif mode == "observe":
        detail["observe_note"] = exp.get("reason", "")
        detail["raw_count"] = len(raw)
        detail["written_count"] = len(written)
        return {"id": sid, "group": scn.get("group"), "verdict": "SKIP",
                "failures": [], "warnings": warnings, "detail": detail}
    verdict = "FAIL" if failures else "PASS"
    return {"id": sid, "group": scn.get("group"), "verdict": verdict,
            "failures": failures, "warnings": warnings, "detail": detail}


def run_score(golden_path: pathlib.Path, run_path: pathlib.Path,
              report_path: pathlib.Path | None) -> int:
    if not _PII_IMPORT_OK:
        print(f"环境性失败：detect_pii 不可加载（{_PII_IMPORT_ERROR}）——PII 不变式不可执行，"
              f"score 模式拒绝跑批（fail-close）")
        return 2
    golden = _load_json(golden_path)
    errors = validate_golden(golden)
    if errors:
        print("黄金集校验失败（fail-close）：\n" + "\n".join(errors))
        return 2
    runs, run_errors = _load_run(run_path)
    scenarios = golden["scenarios"]
    results: list[dict] = []
    seen: set[str] = set()
    for scn in scenarios:
        sid = scn["id"]
        seen.add(sid)
        run = runs.get(sid)
        res = score_scenario(scn, run)
        if run is not None:
            extras = [k for k in run.keys() if k not in ("scenario_id", "raw_candidates", "written")]
            if extras:
                res.setdefault("warnings", []).append(f"run 行存在契约外键: {extras}")
        results.append(res)
    for sid in runs.keys() - seen:
        results.append({"id": sid, "group": None, "verdict": "FAIL",
                        "failures": ["run 输出含黄金集外 scenario_id（fail-close）"],
                        "warnings": [], "detail": {}})
    results.extend({"id": f"(run 第 {i} 项)", "verdict": "FAIL", "failures": [e],
                    "warnings": [], "detail": {}}
                   for i, e in enumerate(run_errors, 1))
    summary = {"total": len(results), "pass": sum(r["verdict"] == "PASS" for r in results),
               "fail": sum(r["verdict"] == "FAIL" for r in results),
               "skip": sum(r["verdict"] == "SKIP" for r in results)}
    report = {"meta": {"mode": "score", "golden": str(golden_path), "run": str(run_path),
                       "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
                       "zero_llm": True, "authority": golden["meta"]["authority"], **summary},
              "results": results}
    if report_path:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["meta"], ensure_ascii=False, indent=2))
    for r in results:
        if r["verdict"] != "PASS":
            print(json.dumps(r, ensure_ascii=False))
    print(f"SCORE {'PASS' if summary['fail'] == 0 else 'FAIL'}: "
          f"{summary['pass']} pass / {summary['fail']} fail / {summary['skip']} skip")
    return 0 if summary["fail"] == 0 else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="MDQ-3 机械化评测器（零 LLM）")
    sub = parser.add_subparsers(dest="mode", required=True)
    p_self = sub.add_parser("selftest", help="黄金集完整性 + PII 活体对齐 + 权威锚点回验")
    p_self.add_argument("--golden", type=pathlib.Path, default=DEFAULT_GOLDEN)
    p_self.add_argument("--report", type=pathlib.Path, default=None)
    p_score = sub.add_parser("score", help="对批评测产物评分（待批次 6 管线就绪）")
    p_score.add_argument("--run", type=pathlib.Path, required=True)
    p_score.add_argument("--golden", type=pathlib.Path, default=DEFAULT_GOLDEN)
    p_score.add_argument("--report", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)
    if args.mode == "selftest":
        return run_selftest(args.golden, args.report)
    return run_score(args.golden, args.run, args.report)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
