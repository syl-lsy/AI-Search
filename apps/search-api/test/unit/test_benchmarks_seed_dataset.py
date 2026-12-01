"""unit 层：存量 seed_online_eval_dataset.py 覆盖率负债清偿（§4.4——逻辑行真实覆盖，
pragma 只盖 if __name__ 守卫行）。纯逻辑面零网络：fake Langfuse client + monkeypatch
降级链 fetcher；凭据零读入（只测缺变量分支与解析函数，不触真 .env 值）。"""

import json

import pytest
from langfuse.api.core.api_error import ApiError

from app.benchmarks import seed_online_eval_dataset as seed


# ---- _parse_env_file / load_repo_env ----


def test_parse_env_file_skips_comments_and_strips_quotes(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# 注释行\n"
        "\n"
        "FOO=bar\n"
        "QUOTED='hello world'\n"
        "DQUOTED=\"double\"\n"
        "WITH_COMMENT=value # 尾注释\n"
        "NO_EQUALS_LINE\n"
        "EMPTY=\n",
        encoding="utf-8",
    )
    parsed = seed._parse_env_file(env_file)
    assert parsed == {
        "FOO": "bar",
        "QUOTED": "hello world",
        "DQUOTED": "double",
        "WITH_COMMENT": "value",
        "EMPTY": "",
    }


def test_parse_env_file_missing_file_returns_empty(tmp_path):
    assert seed._parse_env_file(tmp_path / "nope.env") == {}


def test_load_repo_env_setdefault_keeps_existing(monkeypatch, tmp_path):
    monkeypatch.setattr(seed, "_repo_root", lambda: tmp_path)
    (tmp_path / ".env").write_text("SEED_A=from_file\nSEED_B=from_file\n", encoding="utf-8")
    monkeypatch.setenv("SEED_A", "already_set")
    monkeypatch.delenv("SEED_B", raising=False)
    seed.load_repo_env()
    import os

    assert os.environ["SEED_A"] == "already_set"  # 已设值优先（setdefault 语义）
    assert os.environ["SEED_B"] == "from_file"


# ---- _input_key / _validate_outbound_url / _extract_text ----


def test_input_key_str_passthrough_and_json_fallback():
    assert seed._input_key("题目") == "题目"
    assert seed._input_key({"q": 1}) == json.dumps({"q": 1}, ensure_ascii=False, sort_keys=True)


def test_validate_outbound_url_allows_http_https_only():
    assert seed._validate_outbound_url("http://127.0.0.1:3100/x") == "http://127.0.0.1:3100/x"
    assert seed._validate_outbound_url("https://langfuse.internal") == "https://langfuse.internal"
    with pytest.raises(ValueError, match="http/https"):
        seed._validate_outbound_url("ftp://127.0.0.1")
    with pytest.raises(ValueError, match="http/https"):
        seed._validate_outbound_url("file:///etc/passwd")


def test_extract_text_defensive_shapes():
    assert seed._extract_text("纯文本") == "纯文本"
    assert seed._extract_text({"content": "正文"}) == "正文"
    assert seed._extract_text({"messages": [{"content": "a"}, {"content": "最后一条"}]}) == "最后一条"
    assert seed._extract_text({"messages": []}) == ""
    assert seed._extract_text(42) == ""
    assert seed._extract_text(None) == ""


# ---- build_synthetic_items / build_real_items（降级链，fake fetcher）----


def test_build_synthetic_items_shape():
    items = seed.build_synthetic_items()
    assert len(items) == seed.SYNTHETIC_ITEM_COUNT == 3
    for item in items:
        assert item["input"] and item["metadata"]["kind"] == "synthetic"
        assert item["source_trace_id"] is None


def test_build_real_items_degrades_when_first_source_fails(monkeypatch):
    def boom():
        raise RuntimeError("langfuse down")

    monkeypatch.setattr(seed, "fetch_real_from_langfuse", boom)
    monkeypatch.setattr(
        seed,
        "fetch_real_from_db",
        lambda: [{"query": "问题一", "answer": "答案一", "trace_id": "tr-1"}],
    )
    items, source = seed.build_real_items()
    assert source == "postgres.turns"
    assert len(items) == 1
    assert items[0]["metadata"]["kind"] == "real"
    assert items[0]["metadata"]["answer"] == "答案一"


def test_build_real_items_skips_empty_and_duplicates(monkeypatch):
    monkeypatch.setattr(
        seed,
        "fetch_real_from_langfuse",
        lambda: [
            {"query": "同题", "answer": "a1", "trace_id": "t1"},
            {"query": "同题", "answer": "a2", "trace_id": "t2"},  # 重复查重跳过
            {"query": "", "answer": "a3", "trace_id": "t3"},  # 空 query 跳过
            {"query": "另题", "answer": "a4", "trace_id": "t4"},
        ],
    )
    monkeypatch.setattr(seed, "fetch_real_from_db", lambda: (_ for _ in ()).throw(AssertionError("不应触达第二级")))
    items, source = seed.build_real_items()
    assert source == "langfuse.v2_observations"
    assert [item["input"] for item in items] == ["同题", "另题"]


def test_build_real_items_all_sources_down_returns_none_source(monkeypatch):
    monkeypatch.setattr(seed, "fetch_real_from_langfuse", lambda: [])
    monkeypatch.setattr(seed, "fetch_real_from_db", lambda: [])
    items, source = seed.build_real_items()
    assert items == [] and source == "none"


# ---- ensure_dataset / existing_input_keys / seed_items（fake client）----


class FakeDataset:
    def __init__(self, items):
        self.items = items


class FakeItem:
    def __init__(self, input_value):
        self.input = input_value


class FakeLangfuseClient:
    def __init__(self, *, existing_items=None, get_dataset_exc=None):
        self._items = existing_items or []
        self._exc = get_dataset_exc
        self.created_dataset = False
        self.created_items: list[dict] = []
        self.flushed = False

    def get_dataset(self, name):
        if self._exc is not None:
            raise self._exc
        return FakeDataset(self._items)

    def create_dataset(self, *, name, description):
        self.created_dataset = True

    def create_dataset_item(self, **kwargs):
        self.created_items.append(kwargs)

    def flush(self):
        self.flushed = True


def test_ensure_dataset_reuses_existing():
    client = FakeLangfuseClient(existing_items=[FakeItem("x")])
    seed.ensure_dataset(client)
    assert client.created_dataset is False  # 已存在不重建


def test_ensure_dataset_creates_on_404_only():
    client = FakeLangfuseClient(get_dataset_exc=ApiError(status_code=404, body="not found"))
    seed.ensure_dataset(client)
    assert client.created_dataset is True


def test_ensure_dataset_reraises_non_404():
    client = FakeLangfuseClient(get_dataset_exc=ApiError(status_code=500, body="boom"))
    with pytest.raises(ApiError):
        seed.ensure_dataset(client)


def test_seed_items_dedup_and_counts():
    client = FakeLangfuseClient(existing_items=[FakeItem("已有题")])
    items = [
        {"input": "已有题", "metadata": {"kind": "real"}, "source_trace_id": "t"},
        {"input": "新题", "metadata": {"kind": "synthetic"}, "source_trace_id": None},
    ]
    added, skipped = seed.seed_items(client, items)
    assert (added, skipped) == (1, 1)
    assert client.created_items[0]["dataset_name"] == seed.DATASET_NAME
    assert client.created_items[0]["expected_output"] is None  # 试点期留空（工单口径）


# ---- main（环境变量门 + 全链 fake）----


def test_main_missing_env_returns_1(monkeypatch):
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(seed, "load_repo_env", lambda: None)  # 隔离仓库根 .env 回落
    assert seed.main() == 1


def _happy_fake_client() -> FakeLangfuseClient:
    seeded = [FakeItem(f"题 {i}") for i in range(6)]
    return FakeLangfuseClient(existing_items=seeded)


def test_main_happy_path_returns_0(monkeypatch, capsys):
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.setenv(var, "test-value")  # 非占位假值，仅过门；零真实凭据
    monkeypatch.setattr(seed, "load_repo_env", lambda: None)  # 隔离仓库根 .env（凭据零读入红线）
    monkeypatch.setattr(seed, "Langfuse", lambda: _happy_fake_client())
    monkeypatch.setattr(seed, "fetch_real_from_langfuse", lambda: [])
    monkeypatch.setattr(seed, "fetch_real_from_db", lambda: [])
    assert seed.main() == 0
    out = capsys.readouterr().out
    assert "自校验通过" in out


def test_main_self_check_below_min_returns_1(monkeypatch, capsys):
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.setenv(var, "test-value")
    monkeypatch.setattr(seed, "load_repo_env", lambda: None)  # 隔离仓库根 .env
    client = FakeLangfuseClient(existing_items=[FakeItem("仅一条")])
    monkeypatch.setattr(seed, "Langfuse", lambda: client)
    monkeypatch.setattr(seed, "fetch_real_from_langfuse", lambda: [])
    monkeypatch.setattr(seed, "fetch_real_from_db", lambda: [])
    assert seed.main() == 1
    assert "自校验失败" in capsys.readouterr().err


def test_main_flushes_client(monkeypatch):
    for var in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"):
        monkeypatch.setenv(var, "test-value")
    monkeypatch.setattr(seed, "load_repo_env", lambda: None)  # 隔离仓库根 .env
    client = _happy_fake_client()
    monkeypatch.setattr(seed, "Langfuse", lambda: client)
    monkeypatch.setattr(seed, "fetch_real_from_langfuse", lambda: [])
    monkeypatch.setattr(seed, "fetch_real_from_db", lambda: [])
    seed.main()
    assert client.flushed is True
