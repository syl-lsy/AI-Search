"""unit：KB 图片进答案面（REQ-072/A58，KB 图片管线批 3——images 事件 origin/ref_no）。

钉住的语义（api.md v1.58 §7.2 / img-OQ-04 / img-OQ-08 缺省裁决 / S8）：
- `select_images` 接收 KB 描述符（`candidate["image"]` 路径① / `candidate["child_images"]`
  路径②），条目加可选键 `origin:"kb"` + `ref_no`（指向所属 KB 来源卡 [n]）；
- 排序：web 主序图 + KB 图同按 fused 序；KB 图优先于 web 次级池（images_raw 余量）；
  合计 ≤3 不变量原样；
- `answer_enabled=false`（缺省）：KB 描述符整体不进、SSE 事件逐字节现状（G3）；
- **url_guard 豁免（S8）**：仅 `origin=kb` 描述符豁免（同源相对路径非外部 URL）；
  web 描述符路径 url_guard 调用零变更（单测双锁）。
"""

import json
import uuid
from typing import Any

import pytest

from app.agent.nodes import fuse_rerank as fuse_module
from app.agent.safety import content_guard


def _kb_candidate(
    chunk_id: str,
    *,
    image: dict[str, Any] | None = None,
    child_images: list[dict[str, Any]] | None = None,
    node_id: str | None = None,
) -> dict[str, Any]:
    card: dict[str, Any] = {
        "chunk_id": chunk_id,
        "kb_doc_id": "44444444-4444-4444-8444-000000000001",
        "title": "第一章",
        "content": f"KB 正文 {chunk_id}",
        "snippet": f"KB 正文 {chunk_id}",
        "score": 0.05,
        "origin": "kb",
        "heading_path": ["示例文档", "第一章"],
        "node_id": node_id or f"loc:blk:{chunk_id}",
    }
    if image is not None:
        card["image"] = image
    if child_images is not None:
        card["child_images"] = child_images
    return card


def _web(url: str, *, img_src: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "url": url,
        "title": f"t:{url}",
        "snippet": "s",
        "score": 0.9,
        "origin": "tavily",
    }
    if img_src is not None:
        item["img_src"] = img_src
    return item


_IMG1 = {"image_id": "11111111-1111-4111-8111-000000000001", "width": 800, "height": 600}
_IMG2 = {"image_id": "22222222-2222-4222-8222-000000000002", "width": 1200, "height": 900}


# ---------------------------------------------------------------------------
# select_images 纯函数
# ---------------------------------------------------------------------------


def test_select_images_kb_entry_shape_and_ref_no() -> None:
    fused = [_kb_candidate("kb-1", image=_IMG1)]
    selected = fuse_module.select_images(fused, [], include_kb=True)
    assert selected == [
        {
            "url": "/api/v1/kb/images/11111111-1111-4111-8111-000000000001",
            "origin": "kb",
            "ref_no": 1,
            "title": "第一章",
            "width": 800,
            "height": 600,
        }
    ]


def test_select_images_ignores_kb_when_answer_disabled() -> None:
    """include_kb=False（answer_enabled=false 投影）→ KB 描述符整体不进（G3）。"""
    fused = [_kb_candidate("kb-1", image=_IMG1), _kb_candidate("kb-2", child_images=[_IMG2])]
    assert fuse_module.select_images(fused, [], include_kb=False) == []


def test_select_images_kb_owns_then_children_in_fused_order() -> None:
    fused = [
        _kb_candidate("kb-1", child_images=[_IMG2]),
        _kb_candidate("kb-2", image=_IMG1),
    ]
    selected = fuse_module.select_images(fused, [], include_kb=True, limit=3)
    assert [item["url"] for item in selected] == [
        "/api/v1/kb/images/22222222-2222-4222-8222-000000000002",
        "/api/v1/kb/images/11111111-1111-4111-8111-000000000001",
    ]
    assert [item["ref_no"] for item in selected] == [1, 2]


def test_select_images_kb_prioritized_over_secondary_pool() -> None:
    fused = [
        _web("https://a.example/1", img_src="https://i.example/web-primary.png"),
        _kb_candidate("kb-1", image=_IMG1),
    ]
    selected = fuse_module.select_images(
        fused, [{"url": "https://i.example/pool.png"}], include_kb=True, limit=3
    )
    assert [item["url"] for item in selected] == [
        "https://i.example/web-primary.png",
        "/api/v1/kb/images/11111111-1111-4111-8111-000000000001",
        "https://i.example/pool.png",
    ]
    # KB 图优先于 web 次级池（即使池在前半张名额）
    assert selected[1]["origin"] == "kb"


def test_select_images_kb_respects_three_limit_and_dedup() -> None:
    fused = [
        _kb_candidate("kb-1", image=_IMG1),
        _kb_candidate("kb-2", image=_IMG1),  # 同图去重
        _kb_candidate("kb-3", child_images=[_IMG2]),
        _web("https://a.example/1", img_src="https://i.example/extra.png"),
    ]
    selected = fuse_module.select_images(fused, [], include_kb=True)
    assert len(selected) == 3
    assert [item["url"] for item in selected] == [
        "/api/v1/kb/images/11111111-1111-4111-8111-000000000001",
        "/api/v1/kb/images/22222222-2222-4222-8222-000000000002",
        "https://i.example/extra.png",
    ]


def test_select_images_web_shape_unchanged_without_kb_flag() -> None:
    """负例不变式：include_kb 缺省 False 时 web 主/次级路径逐字节现状。"""
    fused = [_web("https://a.example/1", img_src="https://i.example/1.png")]
    selected = fuse_module.select_images(fused, [{"url": "https://i.example/2.png"}])
    assert selected == [
        {"url": "https://i.example/1.png", "source_url": "https://a.example/1", "title": "t:https://a.example/1"},
        {"url": "https://i.example/2.png"},
    ]
    assert "origin" not in selected[0] and "ref_no" not in selected[0]


# ---------------------------------------------------------------------------
# url_guard 豁免（S8）：KB 描述符不调 validate_url；web 路径零变更
# ---------------------------------------------------------------------------


def test_url_guard_exemption_source_sentinel() -> None:
    """双锁源码哨兵：KB 分支先于 validate_url 调用（web 路径调用不变）。"""
    import inspect

    source = inspect.getsource(content_guard.filter_image_items)
    kb_branch = source.index('item.get("origin") == "kb"')
    validate_call = source.index("validate_url(")
    assert kb_branch < validate_call
    assert "verdicts.append(True)" in source
    # fuse_rerank 侧：KB 条目塑形不走 http/https 协议白名单
    fuse_source = inspect.getsource(fuse_module._image_item)
    assert fuse_source.index('entry.get("origin") == "kb"') < fuse_source.index("_url_allowed(")


async def test_filter_image_items_exempts_kb_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent.safety.config import load_content_guard_config

    guard = load_content_guard_config({}).url_guard
    assert guard is not None and guard.enabled is True
    seen: list[str] = []
    real_validate = content_guard.validate_url

    def _tracking(url: str, cfg: Any, *, resolver: Any = None) -> Any:
        seen.append(url)
        return real_validate(url, cfg, resolver=resolver)

    monkeypatch.setattr(content_guard, "validate_url", _tracking)
    items = [
        {"url": "/api/v1/kb/images/11111111-1111-4111-8111-000000000001", "origin": "kb", "ref_no": 1},
        {"url": "https://i.example/ok.png", "source_url": "https://a.example/1"},
    ]
    kept, errors = await content_guard.filter_image_items(items, guard)
    assert [item["url"] for item in kept] == [item["url"] for item in items]
    assert errors == []
    # KB 条目零 validate_url 调用；web 条目 url + source_url 两次调用
    assert seen == ["https://i.example/ok.png", "https://a.example/1"]


# ---------------------------------------------------------------------------
# fuse_rerank 节点：answer_enabled 门 + ref_no 对齐 + G3 逐字节
# ---------------------------------------------------------------------------


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    captured: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        fuse_module, "emit_sources",
        lambda batch, total: captured.append(("sources", {"batch": batch, "total": total})),
    )
    monkeypatch.setattr(
        fuse_module, "emit_images", lambda images: captured.append(("images", images))
    )
    monkeypatch.setattr(fuse_module, "emit_rerank_scores", lambda scores: None, raising=False)
    monkeypatch.setattr(
        fuse_module, "emit_stage",
        lambda key, status, **kw: captured.append(("stage", {"stage_key": key, "status": status, **kw})),
    )
    return captured


def _spec(answer_enabled: bool) -> dict[str, Any]:
    return {
        "fast": {"fuse_top_n": 10},
        "kb": {"rerank_timeout_s": 2, "image": {"answer_enabled": answer_enabled}},
    }


async def _run(fused: list[dict[str, Any]], *, answer_enabled: bool, monkeypatch: pytest.MonkeyPatch):
    # source_id 为随机 uuid（既有行为）——G3 逐字节比较前固定之
    monkeypatch.setattr(
        fuse_module.uuid, "uuid4", lambda: uuid.UUID("99999999-9999-4999-8999-999999999999")
    )

    async def _fake_rerank(
        query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float]:
        return [1.0] * len(documents)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake_rerank)
    captured = _capture(monkeypatch)
    await fuse_module.fuse_rerank(
        {"fused": fused, "images_raw": [], "query": "q", "spec": _spec(answer_enabled)},
        {"configurable": {"model_mapping": {"rerank": "qwen3-rerank"}}},
    )
    return captured


async def test_answer_disabled_is_byte_identical_to_no_image_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：answer_enabled=false 时带 KB 描述符的候选 → SSE 发射与无描述符逐字节一致。"""
    with_images = [_kb_candidate("kb-1", image=_IMG1), _kb_candidate("kb-2", child_images=[_IMG2])]
    without = [_kb_candidate("kb-1"), _kb_candidate("kb-2")]
    got = json.dumps(await _run(with_images, answer_enabled=False, monkeypatch=monkeypatch), sort_keys=True)
    baseline = json.dumps(await _run(without, answer_enabled=False, monkeypatch=monkeypatch), sort_keys=True)
    assert got == baseline
    assert "images" not in [kind for kind, _ in json.loads(got)]


async def test_answer_enabled_emits_kb_entry_with_ref_no(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fused = [_kb_candidate("kb-1", image=_IMG1)]
    captured = await _run(fused, answer_enabled=True, monkeypatch=monkeypatch)
    images = [payload for kind, payload in captured if kind == "images"][0]
    assert images == [
        {
            "url": "/api/v1/kb/images/11111111-1111-4111-8111-000000000001",
            "origin": "kb",
            "ref_no": 1,
            "title": "第一章",
            "width": 800,
            "height": 600,
        }
    ]
    # sources 卡 ref_no=1 与该图片指向同一 caption chunk
    sources = [payload for kind, payload in captured if kind == "sources"][0]
    assert sources["batch"][0]["ref_no"] == 1
    assert sources["batch"][0]["kb_chunk_id"] == "kb-1"


async def test_answer_enabled_path2_child_images_ref_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fused = [_kb_candidate("kb-1", child_images=[_IMG2])]
    captured = await _run(fused, answer_enabled=True, monkeypatch=monkeypatch)
    images = [payload for kind, payload in captured if kind == "images"][0]
    assert images[0]["origin"] == "kb" and images[0]["ref_no"] == 1
    assert images[0]["url"].endswith("22222222-2222-4222-8222-000000000002")


async def test_answer_enabled_kb_images_still_pass_url_guard_via_emission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KB 相对路径不经 url_guard 也不会被节点尾部收口拒收（S8 端到端形态）。"""
    fused = [_kb_candidate("kb-1", image=_IMG1)]
    captured = await _run(fused, answer_enabled=True, monkeypatch=monkeypatch)
    images = [payload for kind, payload in captured if kind == "images"][0]
    assert len(images) == 1
