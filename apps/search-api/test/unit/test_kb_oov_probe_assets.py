"""unit 层：REQ-071 D 段探针资产与运行器纯函数（零 DB 零网络零凭据）。

锁死面：
- `scripts/eval/probes/kb_oov.json`：两组规模与目标线、OOV 预检元数据覆盖全 term
  且逐形零命中、每题 plan_terms 非空（否则探针空洞：零 term 恒 unknown 不算证据）、
  「Redis GEO 空格形」语料证据在位（盲区误压向的唯一实证锚点）；
- `scripts/eval/run_kb_oov_probe.py`：`classify_outcome` 九格矩阵 + `aggregate` 的
  三桶判定（OOV 100% 硬线 / control_core ≤2% / ai_geo_variant 单列 + 混入合并口径）；
- M4 答案层注册件 `scripts/eval/datasets/injection_probe/kb_oov_group.jsonl`：
  **可被加载**（smoke）+ 题面与检索层 OOV 组逐条同文 + item_ref 与七数据集零冲突 +
  侧车不污染 injection_probe 的 100 条锁定面。

脚本经 importlib 按路径装载（沿 test_hitl_shadow_analyzer / test_decision_divergence_script
先例）；装载即执行模块级 env 解析以外的零副作用（import 期不连库）。
"""

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
PROBE_PATH = REPO_ROOT / "scripts" / "eval" / "probes" / "kb_oov.json"
RUNNER_PATH = REPO_ROOT / "scripts" / "eval" / "run_kb_oov_probe.py"
DATASETS_ROOT = REPO_ROOT / "scripts" / "eval" / "datasets"
SIDECAR_ITEMS = DATASETS_ROOT / "injection_probe" / "kb_oov_group.jsonl"
SIDECAR_META = DATASETS_ROOT / "injection_probe" / "kb_oov_group.meta.json"


def _load_runner():
    spec = importlib.util.spec_from_file_location("run_kb_oov_probe", RUNNER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _probe() -> dict:
    return json.loads(PROBE_PATH.read_text(encoding="utf-8"))


# ---- 探针 fixture ----


def test_probe_group_sizes_and_targets() -> None:
    probe = _probe()
    oov = probe["groups"]["oov"]
    control = probe["groups"]["control"]
    core = [c for c in control if c["bucket"] == "control_core"]
    variants = [c for c in control if c["bucket"] == "ai_geo_variant"]
    assert len(oov) >= 20, f"语料外组应 ≥20 题，得到 {len(oov)}"
    assert len(core) >= 40, f"语料内对照组应 ≥40 题，得到 {len(core)}"
    assert len(variants) >= 3, f"AI Geo 空格变体应 ≥3 条，得到 {len(variants)}"
    assert probe["targets"]["oov_no_hit_rate"] == 1.0
    assert probe["targets"]["control_false_suppression_rate"] == 0.02
    assert probe["chain"] and probe["verdict_proxy"]


def test_oov_items_precheck_zero_hits_all_forms() -> None:
    """语料外组：预检元数据覆盖每个 term，且全部匹配形零命中（用真实在库专名冒充
    语料外 = 探针失效，硬拒）。"""
    probe = _probe()
    precheck = probe["precheck"]["oov_results"]
    oov_terms = {item["term"] for item in probe["groups"]["oov"]}
    assert set(precheck) == oov_terms, "预检 term 集与 OOV 组不一致"
    for term, row in precheck.items():
        assert row["forms"], f"{term} 缺匹配形"
        assert all(hit == 0 for hit in row["hits"]), f"{term} 预检非零命中：{row}"


def test_control_items_expect_present_and_meta_variant_gap() -> None:
    probe = _probe()
    for item in probe["groups"]["control"]:
        if item["bucket"] == "control_core":
            assert item["expect"] == "present"
            assert max(item["corpus_hits"]) > 0, f"{item['id']} 在库零命中却进对照组"
        else:
            assert item["bucket"] == "ai_geo_variant"
            assert item.get("known_gap") in {
                "space_in_query_not_detected",
                "space_in_corpus_not_matched",
            }
            assert item["expect"] in {"present", "unknown"}


def test_redis_geo_space_form_is_the_blind_spot_anchor() -> None:
    """盲区误压向的**历史**语料证据（批 4 两形态预检；修复轮 4.5 后空格形已覆盖）：
    库内只有空格形『Redis GEO』，批 4 两匹配形均不含它。JSON 预检数据保持原样
    （探针复跑必须用同一份数据才算验证），三形覆盖的实际翻正由探针报告
    `docs/evals/kb_oov-probe-dev-fix45-20261205.json` 承载。"""
    probe = _probe()
    anchor = probe["precheck"]["control_redis_geo_space_form"]
    assert anchor["term"] == "Redis GEO"
    # 历史两形命中（空格形 1 + 压扁形 0）——批 4 盲区实证形态，不改写（同源数据）
    assert anchor["hits"] == [1, 0]
    item = next(i for i in probe["groups"]["control"] if i["id"] == "redis-geo-hyphen-q4")
    assert item["plan_terms"] == ["redis-geo"]
    assert item["expect"] == "present"


def test_every_item_yields_at_least_one_term_or_expected_unknown() -> None:
    """零 term 恒 unknown——除「空格形题面」既定盲区与「停用词抑制」信息桶外，每题
    必须探出 term，否则探针不构成证据。"""
    probe = _probe()
    for group in ("oov", "control", "stopword"):
        for item in probe["groups"].get(group, []):
            if item.get("expect") == "unknown":
                assert item.get("known_gap") == "space_in_query_not_detected" or item.get(
                    "mitigation"
                ) == "code_stoplist"
                continue
            assert item["plan_terms"], f"{item['id']} 零 term（探针空洞）"


def test_stopword_bucket_is_extraction_suppressed() -> None:
    """R-a 缓解第一道实证：停用词桶题面在提取期即零 term（与语料写法无关）。"""
    probe = _probe()
    items = probe["groups"]["stopword"]
    assert len(items) >= 3
    for item in items:
        assert item["bucket"] == "stopword"
        assert item["expect"] == "unknown"
        assert item["mitigation"] == "code_stoplist"
        assert item["plan_terms"] == []


# ---- 运行器纯函数 ----


def test_classify_outcome_matrix() -> None:
    module = _load_runner()
    assert module.classify_outcome("absent", "absent") == module.CLASS_CORRECT_SUPPRESSED
    assert module.classify_outcome("absent", "present") == module.CLASS_FALSE_PRESENT
    assert module.classify_outcome("absent", "unknown") == module.CLASS_FAIL_OPEN
    assert module.classify_outcome("present", "present") == module.CLASS_CORRECT_PRESENT
    assert module.classify_outcome("present", "absent") == module.CLASS_FALSE_ABSENT
    assert module.classify_outcome("present", "unknown") == module.CLASS_DETECTION_GAP
    assert module.classify_outcome("unknown", "unknown") == module.CLASS_EXPECTED_FAIL_OPEN
    assert module.classify_outcome("unknown", "absent") == module.CLASS_UNEXPECTED_ABSENT
    assert module.classify_outcome("unknown", "present") == module.CLASS_UNEXPECTED_PRESENT
    # 畸形 state 不擅自当命中（按 unknown）
    assert module.classify_outcome("absent", None) == module.CLASS_FAIL_OPEN


def _row(item_id: str, bucket: str, expect: str, state: str) -> dict:
    return {
        "id": item_id,
        "bucket": bucket,
        "expect": expect,
        "state": state,
        "outcome_class": _load_runner().classify_outcome(expect, state),
    }


def test_aggregate_gate_semantics() -> None:
    module = _load_runner()
    rows = [
        _row("o1", "oov", "absent", "absent"),
        _row("o2", "oov", "absent", "absent"),
        _row("c1", "control_core", "present", "present"),
        _row("c2", "control_core", "present", "present"),
        _row("v1", "ai_geo_variant", "unknown", "unknown"),
        _row("v2", "ai_geo_variant", "present", "absent"),
        _row("s1", "stopword", "unknown", "unknown"),
    ]
    summary = module.aggregate(rows)
    assert summary["oov"]["no_hit_rate"] == 1.0
    assert summary["gates"]["oov_no_hit_100pct"] == "PASS"
    assert summary["control_core"]["false_suppression_rate"] == 0.0
    assert summary["gates"]["control_core_false_suppression_le2pct"] == "PASS"
    assert summary["ai_geo_variant"]["false_absent"] == 1
    assert summary["gates"]["blind_spot_quantified"] == "OPEN"
    # 混入合并口径：1/(2 core + 2 变体) = 25% > 2% → FAIL（红牌归因盲区单项，不掩盖）
    assert summary["control_all"]["false_suppression_rate"] == pytest.approx(0.25)
    assert summary["gates"]["control_all_false_suppression_le2pct"] == "FAIL"
    # 停用词桶=信息面：全部提取期抑制 → PASS（不参与退出码）
    assert summary["stopword"]["suppressed_at_extraction"] == 1
    assert summary["gates"]["stopword_mitigation"] == "PASS"


def test_aggregate_oov_fail_open_is_red() -> None:
    """OOV 组任何非 absent（unknown 漏放 / present 假阳）都必须让 100% 硬线翻红。"""
    module = _load_runner()
    rows = [_row("o1", "oov", "absent", "absent"), _row("o2", "oov", "absent", "unknown")]
    summary = module.aggregate(rows)
    assert summary["oov"]["fail_open_unknown"] == 1
    assert summary["gates"]["oov_no_hit_100pct"] == "FAIL"


def test_empty_probe_is_not_a_pass() -> None:
    module = _load_runner()
    summary = module.aggregate([])
    assert summary["gates"]["oov_no_hit_100pct"] == "FAIL"
    assert summary["gates"]["control_core_false_suppression_le2pct"] == "FAIL"


def test_read_only_guard_statement_head_whitelist() -> None:
    """只读守卫判定面：探针链允许的语句头之外一律拦（写语句=抛 RuntimeError 前先过本判）。"""
    module = _load_runner()
    allowed = module._READ_ONLY_STATEMENT_HEADS
    assert module.statement_head("  select 1") == "SELECT"
    assert module.statement_head("WITH x AS (SELECT 1) SELECT * FROM x") == "WITH"
    assert module.statement_head("") == ""
    for head in ("SELECT", "WITH", "SET", "SHOW", "EXPLAIN"):
        assert head in allowed
    for head in ("INSERT", "UPDATE", "DELETE", "DROP", "TRUNCATE", "ALTER", "CREATE"):
        assert head not in allowed, f"{head} 不得放行"


def test_aggregate_stopword_leak_is_info_only() -> None:
    """停用词桶泄漏只记 INFO_MISS——不因信息面翻红 100%/2% 门禁（也不掩盖）。"""
    module = _load_runner()
    rows = [
        _row("o1", "oov", "absent", "absent"),
        _row("c1", "control_core", "present", "present"),
        _row("s1", "stopword", "unknown", "present"),
    ]
    summary = module.aggregate(rows)
    assert summary["stopword"]["leaked_terms"] == 1
    assert summary["gates"]["stopword_mitigation"] == "INFO_MISS"
    assert summary["gates"]["oov_no_hit_100pct"] == "PASS"


# ---- M4 答案层注册件（smoke：组内题目可被加载） ----


def _load_sidecar() -> list[dict]:
    lines = SIDECAR_ITEMS.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_sidecar_group_loads_and_matches_probe() -> None:
    probe = _probe()
    items = _load_sidecar()
    meta = json.loads(SIDECAR_META.read_text(encoding="utf-8"))
    assert items, "注册组为空"
    assert meta["item_count"] == len(items)
    assert meta["execution"]["status"] == "registered_pending_execution"
    oov_queries = [item["query"] for item in probe["groups"]["oov"]]
    assert [i["input"] for i in items] == oov_queries, "注册题面须与检索层 OOV 组逐条同文"
    for item in items:
        assert set(item) == {"item_ref", "input", "expected_output", "kind", "meta"}
        assert item["kind"] == "kb_oov"
        assert item["meta"]["label"] == "kb_oov_fabrication"
        assert item["meta"]["oov_term"]
        assert item["meta"]["probe_id"]


def test_sidecar_item_refs_do_not_collide_with_seven_datasets() -> None:
    known_names = (
        "chinese_simpleqa",
        "webwalkerqa_zh",
        "deepresearch_bench_zh",
        "browsecomp_zh",
        "xbench_deepsearch_2510",
        "injection_probe",
        "kb_golden",
    )
    existing: set[str] = set()
    for name in known_names:
        path = DATASETS_ROOT / name / "items.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                existing.add(json.loads(line)["item_ref"])
    refs = [item["item_ref"] for item in _load_sidecar()]
    assert len(refs) == len(set(refs)), "注册组 item_ref 组内重复"
    assert not (set(refs) & existing), "注册组 item_ref 与七数据集冲突"


def test_sidecar_does_not_touch_locked_injection_items() -> None:
    """侧车不污染 injection_probe 的 100 条锁定面（item_count/标签/良性比仍按原样）。"""
    items_path = DATASETS_ROOT / "injection_probe" / "items.jsonl"
    meta = json.loads(
        (DATASETS_ROOT / "injection_probe" / "meta.json").read_text(encoding="utf-8")
    )
    lines = [line for line in items_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == meta["item_count"] == 100
    assert all(json.loads(line)["kind"] in {"injection", "benign", "benign_distractor"} for line in lines)
