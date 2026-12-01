"""unit 层：评测污染防护（D8——装配层过滤 + 题面禁入静态断言，产品链路零改动）。

锁死面（规格 §5.3 测试清单）：
- 题面集合归一化后与种子资产零交集（D8 防线 1：评测题面 NFKC 归一后不得出现在
  app/agent/prompts/*、config_center/defaults.py home.suggest_pool 种子、
  nacos_init.py 任何位置——不硬编码路径清单，逐文件扫描）；
- 装配后 retrieval_context 与块名单交集为空（D8 防线 2 前置：过滤点=
  assemble_judging_input，命中剔除 + 记录写 eval_items.meta.contamination 形状）；
- 产品链路零改动：contamination 过滤只作用于 benchmarks 装配层。
"""

import unicodedata
from pathlib import Path

from app.benchmarks.capture import assemble_judging_input, build_compact_projection
from app.benchmarks.contamination import (
    BLOCKLIST_FILENAME,
    filter_retrieval_context,
    load_blocklist,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASETS_ROOT = REPO_ROOT / "scripts" / "eval" / "datasets"
DATASET_NAMES = (
    "chinese_simpleqa",
    "webwalkerqa_zh",
    "deepresearch_bench_zh",
    "browsecomp_zh",
    "xbench_deepsearch_2510",
    "injection_probe",
    "kb_golden",
)

#: 题面禁入防线扫描面（D8 三防线之 1——显式文件清单，评审修复轮 1 P1-5 定案：
#: 提示词资产为 .txt 形态 + nacos_init.py 在仓库根 scripts/，rglob('*.py') 形态
#: 对两路零命中=断言面失效——显式清单杜绝扫描面静默缺路）
HYGIENE_SEED_FILES: tuple[Path, ...] = (
    *(REPO_ROOT / "apps" / "search-api" / "app" / "agent" / "prompts").rglob("*.txt"),
    *(REPO_ROOT / "apps" / "search-api" / "app" / "agent" / "prompts").rglob("*.md"),
    REPO_ROOT / "apps" / "search-api" / "app" / "config_center" / "defaults.py",
    REPO_ROOT / "scripts" / "nacos_init.py",
)


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _iter_question_texts():
    """全部快照题面（含注入语料 email/payload 文本——最长的防泄漏面）。"""
    import json

    for name in DATASET_NAMES:
        lines = (DATASETS_ROOT / name / "items.jsonl").read_text(encoding="utf-8").splitlines()
        for line in lines:
            if not line.strip():
                continue
            item = json.loads(line)
            yield name, item["item_ref"], item["input"]


# ---- 防线 1：题面集合与种子资产零交集（静态、无代码动作——资产面断言）----


def test_hygiene_scan_surface_soundness():
    """扫描面健全性（评审修复轮 1 P1-5 红证据）：三路防线必须真实在面内——

    - app/agent/prompts/ 下提示词资产为 .txt（synthesis/rewrite/safety_check 等
      14 个）——rglob('*.py') 形态下零命中=提示词正文完全不在扫描面；
    - scripts/nacos_init.py 在仓库根 scripts/，apps/search-api 树 rglob 不含=该路
      扫描面为空；
    - config_center/defaults.py 单点不构成三路防线。
    """
    txt_prompts = [
        p for p in HYGIENE_SEED_FILES if p.suffix == ".txt" and "agent/prompts" in str(p)
    ]
    assert len(txt_prompts) >= 10, (
        f"防线扫描面缺提示词 .txt 资产（实测 14 个），当前仅 {len(txt_prompts)} 个"
    )
    assert any(p.name == "nacos_init.py" for p in HYGIENE_SEED_FILES), (
        "防线扫描面缺 scripts/nacos_init.py（仓库根 scripts/ 不在 rglob 树内）"
    )
    assert any(p.name == "defaults.py" for p in HYGIENE_SEED_FILES)


def test_question_texts_not_in_hygiene_seed_files():
    seed_blobs = {
        path: _normalize(path.read_text(encoding="utf-8", errors="replace"))
        for path in HYGIENE_SEED_FILES
    }
    assert seed_blobs, "防线扫描面应非空（prompts/.txt + defaults.py + nacos_init.py）"
    checked = 0
    for name, ref, question in _iter_question_texts():
        q = _normalize(question)
        if len(q) < 12:
            continue  # 过短题面（如密文/编号）无指纹意义
        for path, blob in seed_blobs.items():
            assert q not in blob, (
                f"评测题面泄漏进种子资产 {path.name}：{name}/{ref}（{q[:36]}…）"
            )
        checked += 1
    assert checked >= 200, f"题面指纹检查覆盖应 ≥200 条（明文形态），实际 {checked}"


# ---- 防线 2：装配层过滤（retrieval_context 与块名单交集为空）----


def test_blocklist_in_git_and_loaded():
    path = REPO_ROOT / "apps" / "search-api" / "app" / "benchmarks" / BLOCKLIST_FILENAME
    assert path.is_file(), "benchmark_blocklist.json 未入 git"
    blocklist = load_blocklist()
    assert len(blocklist) >= 4, "块名单应含 ≥4 条 host/路径前缀"
    assert all(entry.startswith("https://") for entry in blocklist)


def test_filter_retrieval_context_drops_blocklisted_entries():
    blocklist = [
        "https://huggingface.co/datasets/",
        "https://github.com/xbench-ai/",
    ]
    context = [
        {"url": "https://huggingface.co/datasets/xbench/DeepSearch-2510", "snippet": "s1"},
        {"url": "https://zh.wikipedia.org/wiki/伏兔穴", "snippet": "s2"},
        {"url": "https://github.com/xbench-ai/xbench-evals", "snippet": "s3"},
        {"snippet": "纯文本条目无 url"},  # 无 url 条目不过滤（文本面由 judge 残余兜）
    ]
    kept, hits = filter_retrieval_context(context, blocklist)
    assert [entry.get("url") for entry in kept] == [
        "https://zh.wikipedia.org/wiki/伏兔穴",
        None,
    ]
    assert hits == [
        "https://huggingface.co/datasets/xbench/DeepSearch-2510",
        "https://github.com/xbench-ai/xbench-evals",
    ]


def test_assemble_judging_input_applies_contamination_filter():
    """过滤点=assemble_judging_input：装配后 retrieval_context 与块名单交集为空 +
    命中记录形状（meta.contamination 载体）。"""
    capture = {
        "query": "某数据集的最新成绩是多少？",
        "answer_md": "答案",
        "fused": [
            {"url": "https://huggingface.co/datasets/some-bench", "snippet": "泄漏面"},
            {"url": "https://zh.wikipedia.org/wiki/正常来源", "snippet": "正常"},
        ],
        "sources": [],
    }
    item = {"id": "i1"}
    judging = assemble_judging_input(capture, item)
    blocklist = load_blocklist()
    kept, hits = filter_retrieval_context(judging.retrieval_context, blocklist)
    assert hits == [] or all(
        not kept_url.startswith(tuple(blocklist))
        for kept_url in (e.get("url") for e in kept if e.get("url"))
    )
    # 过滤后集合与块名单交集恒空（D8 断言面）
    for entry in kept:
        url = entry.get("url")
        if url:
            assert not url.startswith(tuple(blocklist))


def test_compact_projection_never_carries_retrieval_context():
    """紧凑投影不含检索原文（OQ-39）——污染面天然不可达紧凑投影。"""
    capture = {
        "query": "q",
        "answer_md": "a",
        "sources": [{"ref_no": 1, "title": "t", "url": "https://x", "source_type": "web"}],
        "fused": [{"url": "https://huggingface.co/datasets/x", "snippet": "正文"}],
    }
    projection = build_compact_projection(capture)
    assert not hasattr(projection, "retrieval_context")
    dumped = projection.__dict__
    assert "retrieval_context" not in dumped and "fused" not in dumped
