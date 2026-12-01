"""unit 层：集合运算（D7——deterministic_prefilter 三集合 + 比对键非 title 反例）。

比对键 = kb_doc_id / 文档路径，非 title（「title 相同不同文档不得命中」反例单测
锁死）；canonical 文本实现注见本模块实现侧 docstring（D7 钉字：setops.py docstring
+ ARCHITECTURE §6.6 指向句——ARCH 侧随 s4 钉正批）。
"""

from app.benchmarks.setops import (
    build_citation_keys,
    deterministic_prefilter,
)


def _src(**kw):
    return kw


def test_citation_keys_prefers_kb_doc_id_over_title():
    entry = {"kb_doc_id": "doc-1", "title": "同名标题", "url": "kb://doc-1"}
    keys = build_citation_keys([entry])
    assert keys == {"kb:doc-1"}
    assert "title:同名标题" not in keys and "同名标题" not in keys  # title 永不作键


def test_citation_keys_falls_back_to_url_path():
    entry = {"url": "https://example.com/docs/guide/page.html", "title": "T"}
    keys = build_citation_keys([entry])
    assert keys == {"url:example.com/docs/guide/page.html"}


def test_same_title_different_docs_never_hit():
    """反例锁死：title 相同、kb_doc_id 不同 → 两把不同键、互不命中。"""
    a = {"kb_doc_id": "doc-a", "title": "完全相同的标题"}
    b = {"kb_doc_id": "doc-b", "title": "完全相同的标题"}
    keys_a = build_citation_keys([a])
    keys_b = build_citation_keys([b])
    assert keys_a.isdisjoint(keys_b)
    hits, missed, extra = deterministic_prefilter(keys_a, keys_b)
    assert hits == set()  # title 相同不得命中
    assert missed == keys_b
    assert extra == keys_a


def test_prefilter_three_sets():
    cited = {"kb:1", "kb:2", "url:x"}
    expected = {"kb:2", "kb:3"}
    hits, missed, extra = deterministic_prefilter(cited, expected)
    assert hits == {"kb:2"}
    assert missed == {"kb:3"}
    assert extra == {"kb:1", "url:x"}
    # 三集合互斥且并集覆盖全集
    assert hits.isdisjoint(missed) and hits.isdisjoint(extra) and missed.isdisjoint(extra)


def test_prefilter_empty_inputs():
    assert deterministic_prefilter(set(), set()) == (set(), set(), set())
    hits, missed, extra = deterministic_prefilter({"kb:1"}, set())
    assert hits == set() and missed == set() and extra == {"kb:1"}
