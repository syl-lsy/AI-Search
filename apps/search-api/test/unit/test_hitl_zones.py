"""unit 层：门三段置信带路由纯函数（REQ-073/A59，批次 1）——分区/轮级聚合/step1
片段级字面命中/配置读取/审计 payload zones 键（zone-OQ-01~14 已裁决默认值）。

契约锚点（2026-12-09 修复轮用户裁决覆盖方案原文）：
- 分区轴固定 rerank_top1、不设轴键（zone-OQ-01）；top1_rerank=None 归 low
  （「管道缺口不是零命中」）；
- **轮级聚合保守化（用户裁决②）**：pure 直答仅当全部子问题 zone=pure；任一子问题
  非 pure（gray/low/empty）→ 整轮弹窗；全空=no_hit（不再「一通全通」取最高者）；
- **阶梯只在灰带跑（用户裁决①）**：`[gray_min, pure_kb_min)` 子问题进升级阶梯；
  low 带（`[noise_floor, gray_min)`）不进阶梯、直接弹窗；
- step1=片段级（专名 term 匹配形出现在门内该子问题 **rerank 后 preview 子集**
  文本里）；ASCII 字母数字 term 走词边界匹配且最短 4 字符（`"AI"` 不得命中
  `said/main`——评审 P1-1）；
- `zones` 缺节/enabled=false → 审计 payload 整键省略（G3 存量审计行逐字节不变）；
- 运行面第二道防线（v1.66 二元化）：阈值值域越界 → 回落 enabled=false；地板 rerank
  腿阈值 ≥ gray_min → 回落 enabled=false；**gray_min 与 pure_kb_min 大小关系合法
  不受限**（gray≥pure 形态不失效——双轴判定树天然兼容）。
"""

from typing import Any

import pytest

from app.agent.nodes.kb_gate import (
    _audit_payload,
    _evaluate_zones_ladder,
    _ZonesConfig,
    _zones_params,
    GateQueryResult,
    literal_hit_in_entries,
    round_zone_of,
    zone_of,
)


def test_zone_of_thresholds_inclusive_and_none():
    """分区边界：≥pure→pure；[gray,pure)→gray；<gray 且非 None→low；None→low。"""
    assert zone_of(0.95, pure_kb_min=0.95, gray_min=0.80) == "pure"
    assert zone_of(0.99, pure_kb_min=0.95, gray_min=0.80) == "pure"
    assert zone_of(0.80, pure_kb_min=0.95, gray_min=0.80) == "gray"
    assert zone_of(0.94, pure_kb_min=0.95, gray_min=0.80) == "gray"
    assert zone_of(0.42, pure_kb_min=0.95, gray_min=0.80) == "low"
    assert zone_of(0.0, pure_kb_min=0.95, gray_min=0.80) == "low"
    assert zone_of(None, pure_kb_min=0.95, gray_min=0.80) == "low"


def test_round_zone_conservative_aggregation():
    """轮级聚合保守化（用户裁决②）：全部 pure 才 pure；全空=no_hit；含 gray→gray；
    其余（low / pure 混杂 low·empty）→ low（一律弹窗）。"""
    assert round_zone_of(["pure", "pure"]) == "pure"
    assert round_zone_of(["pure"]) == "pure"
    # 任一分区非 pure → 整轮不直答（旧「一通全通」形态废止）
    assert round_zone_of(["pure", "gray"]) == "gray"
    assert round_zone_of(["pure", "low"]) == "low"
    assert round_zone_of(["pure", "empty"]) == "low"
    assert round_zone_of(["gray", "low"]) == "gray"
    assert round_zone_of(["low", "low"]) == "low"
    assert round_zone_of(["empty", "low"]) == "low"
    assert round_zone_of(["empty", "empty"]) == "no_hit"
    assert round_zone_of([]) == "no_hit"


def test_literal_hit_ascii_word_boundary_and_min_len():
    """step1 硬化（评审 P1-1）：ASCII term 词边界匹配 + 最短 4 字符。

    - `"AI"`（2 字符 ASCII）不参与 step1——即使文本含 ai 子串也不得命中；
    - 4+ 字符 ASCII term 只整词命中：`said`/`main` 内的 `ai` 不算 `AI` 命中，
      但独立词 `AI` 也因长度门槛不参与（门槛先于边界）；
    - `"main"`/`"said"` 之类的无关文本对 `"AI"` 必须 miss。
    """
    # "AI" 长度 <4——直接不参与匹配（哪怕文本里有独立 "AI" 词也不升格）
    assert not literal_hit_in_entries(("AI",), [{"content": "AI 是缩写"}])
    # "AI" 不得被 said/main 的 ai 子串命中（负向单测，评审原样本）
    assert not literal_hit_in_entries(
        ("AI",), [{"content": "he said the main point"}]
    )
    # 4+ 字符 ASCII term 走词边界：`redis` 命中独立词，不命中长词内部
    assert literal_hit_in_entries(
        ("Redis",), [{"content": "使用 redis 做缓存"}]
    )
    # 词边界负向：main 不命中 domain / read 不命中 thread（子串但非整词）
    assert not literal_hit_in_entries(("Main",), [{"content": "this domain is broad"}])
    assert not literal_hit_in_entries(("Read",), [{"content": "a thread of posts"}])
    assert literal_hit_in_entries(("Main",), [{"content": "the main idea"}])
    # 中文 term 仍按词（子串）处理
    assert literal_hit_in_entries(("量子计算",), [{"content": "量子计算入门"}])
    # 零 term=miss
    assert not literal_hit_in_entries((), [{"content": "任意"}])


def test_literal_hit_in_entries_matches_content_title_heading():
    """step1：专名 term 匹配形（原形/空格形/压扁形）出现在条目 content/title/
    heading_path 文本即命中；零 term=miss。"""
    terms = ("DeepSeek-R1",)
    assert literal_hit_in_entries(
        terms, [{"content": "关于 DeepSeek-R1 的评测", "title": "", "heading_path": []}]
    )
    # 空格形（连字符→空格）
    assert literal_hit_in_entries(
        terms, [{"content": "deepseek r1 简介", "title": "", "heading_path": []}]
    )
    # title / heading_path 面
    assert literal_hit_in_entries(
        terms, [{"content": "无关", "title": "DeepSeek-R1", "heading_path": []}]
    )
    assert literal_hit_in_entries(
        terms, [{"content": "无关", "title": "", "heading_path": ["DeepSeek-R1 架构"]}]
    )
    # 不命中
    assert not literal_hit_in_entries(
        terms, [{"content": "完全无关内容", "title": "", "heading_path": []}]
    )
    # 零 term=miss
    assert not literal_hit_in_entries((), [{"content": "任意", "title": "", "heading_path": []}])


def test_literal_hit_in_entries_case_insensitive_nfkc():
    """大小写不敏感 + NFKC 归一（全角/半角、大小写均命中）。"""
    assert literal_hit_in_entries(
        ("Redis",), [{"content": "使用 REDIS 做缓存", "title": "", "heading_path": []}]
    )


def test_zones_params_disabled_by_default_and_strict():
    """缺节/非 Mapping/非严格 True → enabled=False；阈值缺省 0.95/0.80；ladder 缺省开。"""
    for section in (None, {}, [], "x", {"enabled": "true"}, {"enabled": 1}):
        cfg = _zones_params(section)
        assert isinstance(cfg, _ZonesConfig)
        assert cfg.enabled is False
        assert cfg.pure_kb_min == 0.95
        assert cfg.gray_min == 0.80
        assert cfg.ladder_enabled is True
        assert cfg.widen_top_k_mult == 2
        assert cfg.widen_rerank_cap == 20


def test_zones_params_parses_enabled_and_ladder():
    cfg = _zones_params(
        {
            "enabled": True,
            "pure_kb_min": 0.9,
            "gray_min": 0.6,
            "ladder": {"enabled": False, "widen_top_k_mult": 3, "widen_rerank_cap": 15},
        }
    )
    assert cfg.enabled is True
    assert cfg.pure_kb_min == 0.9
    assert cfg.gray_min == 0.6
    assert cfg.ladder_enabled is False
    assert cfg.widen_top_k_mult == 3
    assert cfg.widen_rerank_cap == 15


def test_zones_params_malformed_thresholds_fall_back_disabled():
    """运行面第二道防线：阈值越界 → enabled 回落 False（等于不设，坏配置不生效）。
    v1.66 二元化：`gray ≥ pure` **不是**畸形（大小关系合法不受限）。"""
    # gray > pure 合法（v1.66 双轴形态）——四值逐一保持
    cfg_dual = _zones_params({"enabled": True, "pure_kb_min": 0.5, "gray_min": 0.9})
    assert cfg_dual.enabled is True
    assert cfg_dual.pure_kb_min == pytest.approx(0.5)
    assert cfg_dual.gray_min == pytest.approx(0.9)
    # 阈值越界回落缺省
    cfg2 = _zones_params({"enabled": True, "pure_kb_min": 2.0, "gray_min": -1.0})
    assert cfg2.enabled is False
    assert cfg2.pure_kb_min == 0.95
    assert cfg2.gray_min == 0.80


@pytest.mark.parametrize("key", ["pure_kb_min", "gray_min"])
@pytest.mark.parametrize(
    "bad", [True, None, "0.42", 0.0, -0.1, 1.01, float("nan"), float("inf")]
)
def test_zones_params_threshold_bad_values_disable(key: str, bad: Any):
    """阈值坏值（布尔/None/字符串/越界/非有限）→ 整节失效且四值回缺省。
    与 `vector_pure_min` 坏值循环对称（运行面第二道防线同一判据）。
    注：`gray 0.9 + pure 0.5` 合法组合不受影响（见上一条用例）。"""
    base = {
        "enabled": True,
        "pure_kb_min": 0.60,
        "gray_min": 0.50,
        "vector_pure_min": 0.65,
    }
    cfg = _zones_params({**base, key: bad})
    assert cfg.enabled is False
    assert cfg.pure_kb_min == 0.95
    assert cfg.gray_min == 0.80
    assert cfg.vector_pure_min == 0.70
    assert cfg.noise_floor_rerank == 0.0


def test_zones_params_runtime_point_keeps_four_values():
    """REQ-073 v1.66 运行点（pure 0.42 / gray 0.80 / vector 0.70 + 地板 rerank
    0.44）：运行面不得静默退化为二值门——enabled=True 且四值逐一保持；floor
    0.44 < gray 0.80 不触发地板守卫。"""
    cfg = _zones_params(
        {
            "enabled": True,
            "pure_kb_min": 0.42,
            "gray_min": 0.80,
            "vector_pure_min": 0.70,
        },
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.44},
    )
    assert cfg.enabled is True
    assert cfg.pure_kb_min == pytest.approx(0.42)
    assert cfg.gray_min == pytest.approx(0.80)
    assert cfg.vector_pure_min == pytest.approx(0.70)
    assert cfg.noise_floor_rerank == pytest.approx(0.44)


def test_zone_of_gray_at_or_above_pure_four_cells():
    """gray ≥ pure 形态（v1.66 运行点 0.42/0.80）四格锁死——灰带=「达线、向量
    不足」单一来源，`gray_min` 不参与首轮分区：
    (0.50, vec 0.75)→pure；(0.50, vec 0.60)→gray；(0.50, None)→gray；
    (0.41, vec 0.90)→low（rerank 未达 pure 线，灰带区间为空）。"""
    kwargs = {"pure_kb_min": 0.42, "gray_min": 0.80, "vector_pure_min": 0.70}
    assert zone_of(0.50, top1_vector_sim=0.75, **kwargs) == "pure"
    assert zone_of(0.50, top1_vector_sim=0.60, **kwargs) == "gray"
    assert zone_of(0.50, top1_vector_sim=None, **kwargs) == "gray"
    assert zone_of(0.41, top1_vector_sim=0.90, **kwargs) == "low"


def test_zone_of_single_axis_fallback_without_vector_axis():
    """单轴回退形态（`vector_pure_min=None`）：旧 rerank 三段判定逐字节不变
    （双轴是 pure 的**附加必要门**——不传向量轴参数时调用方拿到的是历史形态）。"""
    assert zone_of(0.96, pure_kb_min=0.95, gray_min=0.80) == "pure"
    assert zone_of(0.90, pure_kb_min=0.95, gray_min=0.80) == "gray"
    assert zone_of(0.50, pure_kb_min=0.95, gray_min=0.80) == "low"


def test_zone_of_dual_axis_strict_requires_both():
    """双轴严格（v1.65 新语义，AND 合取）：rerank 够 ∧ 向量够 → pure；
    rerank 够但向量 < `vector_pure_min` → gray（弹窗——核心新语义用例）。"""
    kwargs = {"pure_kb_min": 0.95, "gray_min": 0.80, "vector_pure_min": 0.70}
    assert zone_of(0.96, top1_vector_sim=0.85, **kwargs) == "pure"
    # 边界含等号：恰在向量门上仍判 pure
    assert zone_of(0.96, top1_vector_sim=0.70, **kwargs) == "pure"
    # 核心新语义：rerank 达 pure 线但向量不足 → gray（不直答）
    assert zone_of(0.96, top1_vector_sim=0.69, **kwargs) == "gray"
    assert zone_of(0.99, top1_vector_sim=0.40, **kwargs) == "gray"


def test_zone_of_dual_axis_vector_gap_degrades_to_gray():
    """向量腿缺分（None）/非有限=管道缺口 → 不得直答（gray 弹窗，保守方向）；
    非 pure 区间的单轴分段不受向量门牵动（双轴只给 pure 加必要门）。"""
    kwargs = {"pure_kb_min": 0.95, "gray_min": 0.80, "vector_pure_min": 0.70}
    assert zone_of(0.99, top1_vector_sim=None, **kwargs) == "gray"
    assert zone_of(0.99, top1_vector_sim=float("nan"), **kwargs) == "gray"
    assert zone_of(0.99, top1_vector_sim=float("inf"), **kwargs) == "gray"
    # 灰带/低带判定不因向量高而升格
    assert zone_of(0.85, top1_vector_sim=0.95, **kwargs) == "gray"
    assert zone_of(0.50, top1_vector_sim=0.95, **kwargs) == "low"


def test_zones_params_vector_pure_min_default_and_malformed():
    """v1.65：`vector_pure_min` 键缺失=种子缺省 0.70（**不做缺键退单轴**）；
    显式值消费原值；布尔/越界/非数值→整节失效（运行面第二道防线）。"""
    base = {"enabled": True, "pure_kb_min": 0.95, "gray_min": 0.80}
    assert _zones_params(dict(base)).vector_pure_min == 0.70
    assert _zones_params({**base, "vector_pure_min": 0.66}).vector_pure_min == pytest.approx(
        0.66
    )
    for bad in (True, 0.0, -0.1, 1.01, "0.7", float("nan"), float("inf")):
        assert _zones_params({**base, "vector_pure_min": bad}).enabled is False


def test_zones_params_floor_coherence_runtime_guard():
    """OQ-11 运行面第二道防线（P2-10）：地板 rerank 腿激活且阈值 ≥ gray_min →
    zones 整节失效（该配置会让灰区被地板静默清空成 no_hit=最坏失效方向）。
    地板关闭时同一阈值不拒收（阈值 0.0 语义=腿不激活）。"""
    zones = {"enabled": True, "pure_kb_min": 0.95, "gray_min": 0.8}
    # 地板启用 + rerank 阈值 0.85 ≥ gray_min 0.8 → 失效
    assert _zones_params(
        zones,
        noise_floor={"enabled": True, "vector_sim_min": 0.3, "rerank_top1_min": 0.85},
    ).enabled is False
    # 地板关闭 → 阈值无意义，不触发第二道（与 validator P3-13 同口径）
    assert _zones_params(
        zones,
        noise_floor={"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.85},
    ).enabled is True
    # 地板启用但 rerank 阈值 < gray_min → 正常启用
    assert _zones_params(
        zones,
        noise_floor={"enabled": True, "vector_sim_min": 0.3, "rerank_top1_min": 0.42},
    ).enabled is True


def _audit_kwargs() -> dict[str, Any]:
    return {
        "mode": "fast",
        "gate": "triggered",
        "verdict": "has_hit",
        "subqueries": [{"query_index": 0, "top_k_count": 1, "top1_score": 0.9}],
        "gate_ms": 12,
        "query_type": "factoid",
        "noise_floor": {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0},
    }


def test_audit_payload_omits_zones_when_disabled():
    """G3：zones 缺节/enabled=false → 审计 payload 无 zones 键（存量审计行逐字节不变）。"""
    payload = _audit_payload(**_audit_kwargs(), zones=None)
    assert "zones" not in payload
    payload_off = _audit_payload(
        **_audit_kwargs(),
        zones={"enabled": False, "pure_kb_min": 0.95, "gray_min": 0.8},
    )
    assert "zones" not in payload_off


def test_audit_payload_includes_zones_when_enabled():
    """zones.enabled=true → 审计 payload 带 zones 键（判定时刻阈值快照，非 Nacos 原文）。"""
    zones_block = {
        "enabled": True,
        "pure_kb_min": 0.95,
        "gray_min": 0.8,
        "zone": "gray",
        "zone_before": "low",
        "score": 0.62,
        "ladder": {"step1": "miss", "step2": "stayed"},
    }
    payload = _audit_payload(**_audit_kwargs(), zones=zones_block)
    assert payload["zones"]["zone"] == "gray"
    assert payload["zones"]["zone_before"] == "low"
    # schema_version 维持 1（R30 不受影响）
    assert payload["schema_version"] == 1
    # subqueries 浅拷贝（非同一对象）
    assert payload["subqueries"] is not _audit_kwargs()["subqueries"]


# ---- 运行点（v1.66 双轴，gray≥pure）节点级阶梯锁死 ----


def _runtime_point_cfg(*, floor: float) -> _ZonesConfig:
    """运行点配置读取：pure 0.42 / gray 0.80 / vector 0.70 + 地板 rerank=floor。"""
    return _zones_params(
        {
            "enabled": True,
            "pure_kb_min": 0.42,
            "gray_min": 0.80,
            "vector_pure_min": 0.70,
        },
        noise_floor={
            "enabled": floor > 0,
            "vector_sim_min": 0.0,
            "rerank_top1_min": floor,
        },
    )


def _gray_base_result() -> GateQueryResult:
    """灰带基态：rerank 0.50 达 pure 线（0.42）但向量 0.60 < 0.70 → gray。"""
    return GateQueryResult(
        status="ok",
        entries=[{"content": "候选条目"}],
        preview_entries=[{"content": "候选条目"}],
        top_k_count=1,
        top1_rerank=0.50,
        top1_vector_sim=0.60,
    )


def _widened_result(*, rerank: float, vector: float | None = 0.90) -> GateQueryResult:
    return GateQueryResult(
        status="ok",
        entries=[{"content": "扩档条目"}],
        preview_entries=[{"content": "扩档条目"}],
        top_k_count=1,
        top1_rerank=rerank,
        top1_vector_sim=vector,
    )


async def test_zones_ladder_runtime_point_step2_below_floor_drops():
    """运行点下灰带 step2 扩档 rerank 0.30 < 地板 0.44 → dropped（降格视同空，
    轮级全空 → no_hit/web）。"""
    cfg = _runtime_point_cfg(floor=0.44)

    async def widen(idx: int, query: str) -> GateQueryResult:
        return _widened_result(rerank=0.30)

    judged = await _evaluate_zones_ladder(
        results=[_gray_base_result()],
        queries=["普通问题"],
        zones_cfg=cfg,
        widen_pass=widen,
        node_label="kb_gate",
        graph="fast",
    )
    assert judged.block["zone_before"] == "gray"
    assert judged.final_zones == ["empty"]
    assert judged.zone_srcs == ["widen_drop"]
    assert judged.block["ladder"]["step2"] == "dropped"
    assert judged.round_after == "no_hit"


async def test_zones_ladder_runtime_point_step2_without_floor_stays():
    """地板关闭（rerank_top1_min=0.0=无降格下界）：同一扩档 rerank 0.30 → 维持
    gray→弹窗（stayed），不判无。"""
    cfg = _runtime_point_cfg(floor=0.0)

    async def widen(idx: int, query: str) -> GateQueryResult:
        return _widened_result(rerank=0.30)

    judged = await _evaluate_zones_ladder(
        results=[_gray_base_result()],
        queries=["普通问题"],
        zones_cfg=cfg,
        widen_pass=widen,
        node_label="kb_gate",
        graph="fast",
    )
    assert judged.final_zones == ["gray"]
    assert judged.block["ladder"]["step2"] == "stayed"
    assert judged.round_after == "gray"


def _classic_band_cfg(*, floor: float = 0.44) -> _ZonesConfig:
    """经典带位（pure 0.95 / gray 0.80 / vector 0.70）：rerank 0.85 落灰带——
    P2-3 step1 向量前提三臂的公共配置。"""
    return _zones_params(
        {
            "enabled": True,
            "pure_kb_min": 0.95,
            "gray_min": 0.80,
            "vector_pure_min": 0.70,
        },
        noise_floor={
            "enabled": floor > 0,
            "vector_sim_min": 0.0,
            "rerank_top1_min": floor,
        },
    )


async def test_zones_ladder_runtime_point_step1_literal_upgrades_with_vector_confirmed():
    """REQ-074 修复轮 P2-3（P2-A 用户裁决）：step1 字面命中 + 向量腿确认
    （top1_vector_sim ≥ vector_pure_min）→ 升 pure（本用例锁「现状保持」臂）。"""
    cfg = _classic_band_cfg()
    calls: list[str] = []

    async def widen(idx: int, query: str) -> GateQueryResult:
        calls.append(query)
        raise AssertionError("step1 命中且向量确认后不得触发 step2 扩档")

    judged = await _evaluate_zones_ladder(
        results=[
            GateQueryResult(
                status="ok",
                entries=[{"content": "DeepSeek-R1 介绍"}],
                preview_entries=[{"content": "DeepSeek-R1 介绍"}],
                top_k_count=1,
                top1_rerank=0.85,
                top1_vector_sim=0.82,
            )
        ],
        queries=["DeepSeek-R1 是什么"],
        zones_cfg=cfg,
        widen_pass=widen,
        node_label="kb_gate",
        graph="fast",
    )
    assert judged.block["zone_before"] == "gray"
    assert judged.final_zones == ["pure"]
    assert judged.zone_srcs == ["literal"]
    assert judged.block["ladder"]["step1"] == "hit"
    assert judged.block["ladder"]["step2"] == "skipped"
    assert judged.round_after == "pure"
    assert calls == []


async def test_zones_ladder_step1_literal_hit_vector_gap_blocked_then_step2():
    """P2-3 核心新语义：字面命中但向量 < vector_pure_min → **不升格**（保守方向），
    走 step2 扩档；审计 step1 用可区分值 `vector_blocked`（与 hit/miss 并列，加值
    不改既有键——analyze_hitl_shadow.py 计数面只读兼容）。"""
    cfg = _classic_band_cfg()
    calls: list[str] = []

    async def widen(idx: int, query: str) -> GateQueryResult:
        calls.append(query)
        return _widened_result(rerank=0.96)

    judged = await _evaluate_zones_ladder(
        results=[
            GateQueryResult(
                status="ok",
                entries=[{"content": "DeepSeek-R1 介绍"}],
                preview_entries=[{"content": "DeepSeek-R1 介绍"}],
                top_k_count=1,
                top1_rerank=0.85,
                top1_vector_sim=0.60,  # < 0.70 向量门
            )
        ],
        queries=["DeepSeek-R1 是什么"],
        zones_cfg=cfg,
        widen_pass=widen,
        node_label="kb_gate",
        graph="fast",
    )
    assert calls == ["DeepSeek-R1 是什么"]  # step2 真跑（不升格）
    assert judged.block["ladder"]["step1"] == "vector_blocked"
    assert judged.block["ladder"]["step2"] == "upgraded"
    assert judged.final_zones == ["pure"]
    assert judged.zone_srcs == ["widen"]  # 升格来源=扩档而非字面
    assert judged.round_after == "pure"


async def test_zones_ladder_step1_literal_hit_vector_missing_blocked_then_step2():
    """P2-3：向量通道缺失（top1_vector_sim=None）→ 不升格（保守方向——向量腿
    静默退化到 step2 扩档；扩档向量腿照常检索）。"""
    cfg = _classic_band_cfg()
    calls: list[str] = []

    async def widen(idx: int, query: str) -> GateQueryResult:
        calls.append(query)
        return _widened_result(rerank=0.30)  # < 地板 0.44 → dropped

    judged = await _evaluate_zones_ladder(
        results=[
            GateQueryResult(
                status="ok",
                entries=[{"content": "DeepSeek-R1 介绍"}],
                preview_entries=[{"content": "DeepSeek-R1 介绍"}],
                top_k_count=1,
                top1_rerank=0.85,
                top1_vector_sim=None,
            )
        ],
        queries=["DeepSeek-R1 是什么"],
        zones_cfg=cfg,
        widen_pass=widen,
        node_label="kb_gate",
        graph="fast",
    )
    assert calls == ["DeepSeek-R1 是什么"]
    assert judged.block["ladder"]["step1"] == "vector_blocked"
    assert judged.block["ladder"]["step2"] == "dropped"
    assert judged.final_zones == ["empty"]
    assert judged.round_after == "no_hit"


def test_literal_entry_hits_precompiles_ascii_patterns_once(monkeypatch: pytest.MonkeyPatch):
    """P3-3 修复轮：ASCII 匹配形整词边界正则**每形恰编译一次**复用（原实现
    逐条目×逐形重复 re.compile）；行为零变化（同结果断言——命中面与逐条目粒度
    均保持）。"""
    from app.agent.nodes import kb_literal_vet as literal_module

    calls: list[str] = []
    real = literal_module.ascii_form_pattern

    def _counting(form: str):
        calls.append(form)
        return real(form)

    monkeypatch.setattr(literal_module, "ascii_form_pattern", _counting)
    entries = [
        {"content": "A200 甲"},
        {"content": "A200 乙"},
        {"content": "完全无关"},
    ]
    hits = literal_module.literal_entry_hits(("A200",), entries)

    assert hits == [True, True, False]  # 行为零变化
    # 预编译一次复用：编译次数=匹配形个数（与条目数无关——原实现为 3×形数）
    assert len(calls) == len(literal_module.literal_match_forms("A200"))


# ---------------------------------------------------------------------------
# REQ-074 W3：literal_hit_in_entries 逐条目重构（单 bool → 逐条目 bool；命中面
# 仍限 rerank 后 preview 子集 + 词边界 + stoplist 口径不变，只改返回粒度；
# 修复轮 P3-3 另加匹配形正则预编译复用）
# ---------------------------------------------------------------------------


def test_literal_entry_hits_returns_per_entry_bools():
    """逐条目粒度：返回与条目等长的 bool 列表——命中条目 True、无关条目 False
    （词边界/NFKC/casefold 口径与单 bool 形逐字节同源）。"""
    from app.agent.nodes.kb_literal_vet import literal_entry_hits

    entries = [
        {"content": "A200 机身银灰色金属"},
        {"content": "完全无关的正文"},
        {"content": "另一段 a200 引用"},
    ]
    hits = literal_entry_hits(("A200",), entries)
    assert hits == [True, False, True]  # 逐条目判定（casefold 归一）


def test_literal_entry_hits_word_boundary_per_entry():
    """词边界口径逐条目保持：main 内的 ain 子串不算命中；每条目独立归一化。"""
    from app.agent.nodes.kb_literal_vet import literal_entry_hits

    entries = [
        {"content": "this domain is broad"},
        {"content": "the main idea"},
    ]
    assert literal_entry_hits(("Main",), entries) == [False, True]


def test_literal_entry_hits_empty_terms_or_entries():
    """零 term / 零条目 → 全 False（与单 bool 形 miss 语义一致）。"""
    from app.agent.nodes.kb_literal_vet import literal_entry_hits

    assert literal_entry_hits((), [{"content": "任意"}]) == [False]
    assert literal_entry_hits(("A200",), []) == []


def test_literal_hit_in_entries_is_any_of_per_entry_hits():
    """单 bool 公共面语义保持：任一条目命中即 True（消费侧按任一条目命中接线）；
    拼接后单 bool 的跨条目边界假阳性被逐条目归一消除。"""
    entries = [
        {"content": "无关内容"},
        {"content": "量子计算入门"},
    ]
    assert literal_hit_in_entries(("量子计算",), entries) is True
    assert literal_hit_in_entries(("量子计算",), [entries[0]]) is False
