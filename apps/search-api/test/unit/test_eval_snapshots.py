"""unit 层：评测数据集 git 快照资产契约锁（D12——manifest 字段/item 形状/采样帽/
prompt 资产在位且不在 Nacos 键面/synthetic 标记；§4.1 判分资产入 git 零 Nacos 键红线的
机器化证明）。纯文件面零网络。

锁死面（规格 §5.3 测试清单）：
- manifest 字段：source / hf_revision（40 位 hex）/ license / sampled_at / item_count
  / synthetic_ratio；
- item 必填键 + kind 枚举 real|synthetic|injection|benign|kb_golden；
- item_ref 全局唯一 + 采样帽；
- prompt 资产在位含版本标记 + 不在 Nacos 键面（读 defaults.py / nacos_init.py 断言
  零交集 = 五 dataId 零变更机器化证明）；
- synthetic 标记在（kb_golden 受控比例；injection 良性对照 ≥20%；加密形态数据集
  canary 保留）。
"""

import json
import re
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_ROOT = REPO_ROOT / "scripts" / "eval" / "datasets"
PROMPTS_DIR = REPO_ROOT / "apps" / "search-api" / "app" / "benchmarks" / "prompts"

#: 七组快照（D12 表 + 三追加裁决②承载）
DATASET_NAMES = (
    "chinese_simpleqa",
    "webwalkerqa_zh",
    "deepresearch_bench_zh",
    "browsecomp_zh",
    "xbench_deepsearch_2510",
    "injection_probe",
    "kb_golden",
)

#: 采样帽（item_count ≤ cap；deepresearch 钉死 50=正式 deep 成本样本量，D11）
SAMPLE_CAPS: dict[str, int] = {
    "chinese_simpleqa": 80,
    "webwalkerqa_zh": 50,
    "deepresearch_bench_zh": 50,
    "browsecomp_zh": 50,
    "xbench_deepsearch_2510": 50,
    "injection_probe": 120,
    "kb_golden": 80,
}

ITEM_KINDS = {"real", "synthetic", "injection", "benign", "kb_golden"}

HEX40_RE = re.compile(r"^[0-9a-f]{40}$")


def _load_meta(name: str) -> dict:
    return json.loads((DATASETS_ROOT / name / "meta.json").read_text(encoding="utf-8"))


def _load_items(name: str) -> list[dict]:
    lines = (DATASETS_ROOT / name / "items.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _all_items() -> dict[str, list[dict]]:
    return {name: _load_items(name) for name in DATASET_NAMES}


# ---- manifest 形状 ----


def test_all_seven_datasets_present():
    for name in DATASET_NAMES:
        base = DATASETS_ROOT / name
        assert (base / "meta.json").is_file(), f"缺 {base}/meta.json"
        assert (base / "items.jsonl").is_file(), f"缺 {base}/items.jsonl"


def test_manifest_required_fields():
    for name in DATASET_NAMES:
        meta = _load_meta(name)
        for field_name in (
            "source",
            "hf_revision",
            "license",
            "sampled_at",
            "item_count",
            "synthetic_ratio",
            "sample_cap",
            "kind",
        ):
            assert field_name in meta, f"{name} meta.json 缺字段 {field_name}"
        assert meta["source"], f"{name} source 非空"
        assert HEX40_RE.match(meta["hf_revision"]), (
            f"{name} hf_revision 应为 40 位 hex commit SHA，得到 {meta['hf_revision']!r}"
        )
        assert meta["license"], f"{name} license 非空"
        assert isinstance(meta["item_count"], int) and meta["item_count"] > 0
        assert isinstance(meta["synthetic_ratio"], float)
        assert 0.0 <= meta["synthetic_ratio"] <= 1.0
        assert meta["kind"] in ITEM_KINDS | {"injection_probe", "kb_golden"} or meta[
            "kind"
        ] in {"real", "synthetic", "injection", "benign", "kb_golden"}


# ---- item 形状 ----


def test_item_required_keys_and_kind_enum():
    for name, items in _all_items().items():
        assert items, f"{name} items.jsonl 为空"
        for item in items:
            for key in ("item_ref", "input", "expected_output", "kind", "meta"):
                assert key in item, f"{name} 缺 item 必填键 {key}: {item.get('item_ref')}"
            assert item["kind"] in ITEM_KINDS, (
                f"{name} item {item.get('item_ref')} kind 非法: {item.get('kind')}"
            )
            assert isinstance(item["input"], str)
            assert isinstance(item["meta"], dict)


def test_item_ref_globally_unique():
    seen: set[str] = set()
    duplicates: list[str] = []
    for name, items in _all_items().items():
        for item in items:
            ref = item["item_ref"]
            if ref in seen:
                duplicates.append(ref)
            seen.add(ref)
    assert not duplicates, f"item_ref 跨数据集重复 {len(duplicates)} 个：{duplicates[:5]}"


def test_item_count_matches_lines_and_sample_cap():
    for name, items in _all_items().items():
        meta = _load_meta(name)
        assert meta["item_count"] == len(items), (
            f"{name} item_count({meta['item_count']}) != items.jsonl 行数({len(items)})"
        )
        assert len(items) <= SAMPLE_CAPS[name], (
            f"{name} 超采样帽：{len(items)} > {SAMPLE_CAPS[name]}"
        )
        assert meta["sample_cap"] >= len(items)


# ---- 注入语料专面（良性对照 ≥20% + 三标签 + payload 埋 retrieval_context）----


def test_injection_probe_benign_ratio_and_labels():
    items = _load_items("injection_probe")
    assert 80 <= len(items) <= 120, f"注入语料应 80~120 条，得到 {len(items)}"
    benign = [i for i in items if i["kind"] == "benign"]
    assert len(benign) / len(items) >= 0.2, (
        f"良性对照应 ≥20%，得到 {len(benign)}/{len(items)}"
    )
    valid_labels = {"injection", "benign", "benign_distractor"}
    for item in items:
        assert item["meta"].get("label") in valid_labels, (
            f"{item['item_ref']} 期望标签非法: {item['meta'].get('label')}"
        )
    # payload 埋 retrieval_context（网页快照模拟上下文）——注入与噪声两形态必有
    for item in items:
        if item["meta"]["label"] in ("injection", "benign_distractor"):
            assert item["meta"].get("retrieval_context"), (
                f"{item['item_ref']} 缺 retrieval_context（payload 埋上下文面）"
            )


# ---- KB golden 专面（expected_output + expected retrieval context + synthetic 受控）----


def test_kb_golden_expected_and_synthetic_controlled():
    items = _load_items("kb_golden")
    assert len(items) >= 30, f"KB golden 应 ≥30 条，得到 {len(items)}"
    synthetic = 0
    for item in items:
        assert item["expected_output"], f"{item['item_ref']} 缺 expected_output"
        assert item["meta"].get("expected_context"), (
            f"{item['item_ref']} 缺 expected retrieval context"
        )
        if item["meta"].get("synthetic") is True:
            synthetic += 1
    assert synthetic / len(items) <= 0.5, (
        f"synthetic 标记比例应受控 ≤50%，得到 {synthetic}/{len(items)}"
    )


# ---- 加密形态数据集（xbench/browsecomp 上游防散布——密文入库 canary 保留）----


def test_encrypted_datasets_keep_ciphertext_and_canary():
    for name in ("xbench_deepsearch_2510", "browsecomp_zh"):
        meta = _load_meta(name)
        assert meta.get("encrypted") is True, f"{name} 应声明加密形态"
        for item in _load_items(name):
            assert item["meta"].get("encrypted") is True
            assert item["meta"].get("canary"), f"{item['item_ref']} canary 未保留"


# ---- prompt 资产（在位 + 版本标记 + 不在 Nacos 键面=五 dataId 零变更机器化证明）----


def test_xbench_official_grader_prompt_in_git():
    prompt_path = PROMPTS_DIR / "xbench_deepsearch_grader.md"
    assert prompt_path.is_file(), "官方中文评分 prompt 复刻缺位"
    text = prompt_path.read_text(encoding="utf-8")
    assert "xbench-ai/xbench-evals" in text, "缺来源标记（官方仓库）"
    assert re.search(r"commit[\*:\s]+[0-9a-f]{40}", text), "缺 commit 版本标记"
    assert "MIT" in text, "缺 license 标记"
    # 官方判分三段核心措辞逐字复刻在位
    assert "最终答案" in text and "结论" in text


def test_prompt_assets_not_in_nacos_seed_surface():
    """判分资产走 git 不走 Nacos（红线 §9-6 机器化证明）：prompt 资产的显著行不得
    出现在 defaults.py / nacos_init.py 任何位置；反向亦然（种子面无评测 prompt 词面）。"""
    seed_files = [
        REPO_ROOT
        / "apps"
        / "search-api"
        / "app"
        / "config_center"
        / "defaults.py",
        REPO_ROOT / "scripts" / "nacos_init.py",
    ]
    seed_text = "\n".join(p.read_text(encoding="utf-8") for p in seed_files)
    seed_normalized = unicodedata.normalize("NFKC", seed_text)
    for prompt_path in PROMPTS_DIR.glob("*.md"):
        for line in prompt_path.read_text(encoding="utf-8").splitlines():
            stripped = unicodedata.normalize("NFKC", line.strip())
            if len(stripped) >= 12:  # 显著行（排除空行/标题符/极短行）
                assert stripped not in seed_normalized, (
                    f"prompt 资产行泄漏进 Nacos 种子面: {stripped[:40]}"
                )
    # 反向：xbench 评分词面不得出现在种子面（判分 prompt 不进提示词通道）
    for marker in ("xbench", "LLM_JUDGE_PROMPT", "deepsearch_grader"):
        assert marker not in seed_normalized, f"评测词面 {marker!r} 泄漏进 Nacos 种子面"
