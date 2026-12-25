"""unit：scripts/hotswap_memory_prompts.py 的 diff/自检/幂等出口（零网络零凭据）。

脚本在受版本控制的 scripts/ 下（非 .zcode/tmp 一次性先例），核心逻辑须有 unit 防线：
- `_diff_paths` 叶子级差异路径正确性（嵌套/新增/类型变更）；
- 自检位：diff 含第三键（模拟合并逻辑 bug）→ 退出码 1 且零发布调用；
- diff=0 → 幂等出口「已一致，跳过发布」退出码 0 且零发布调用。

全部 mock：login/fetch_current/publish 一律替身，真实网络与 Nacos 凭据零参与。
"""
import importlib.util
import json
from pathlib import Path

import pytest

from app.config_center.defaults import PROMPTS_CONFIG

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT_PATH = _REPO / "scripts" / "hotswap_memory_prompts.py"


@pytest.fixture(scope="module")
def hotswap():
    """按路径加载脚本模块（有 __main__ 守卫，导入不触发发布；同 TestNacosInitScriptParity 先例）。"""
    spec = importlib.util.spec_from_file_location("hotswap_memory_prompts_unit", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _serialized(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


@pytest.fixture
def runtime_env(hotswap, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """凭据环境变量 + 备份路径改道 tmp_path（不落工作区）+ login/fetch/publish 替身。

    返回 replace_fetch(current_text) 与 publish_calls 列表供各用例断言。
    """
    monkeypatch.setenv("NACOS_INIT_USER", "unit-admin")
    monkeypatch.setenv("NACOS_INIT_PASS", "unit-pass")
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setattr(hotswap, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(hotswap, "BACKUP_PATH", tmp_path / "backup-prompts.json")
    monkeypatch.setattr(hotswap.ni, "login", lambda user, password: "unit-token")

    state: dict = {"current": _serialized(PROMPTS_CONFIG)}
    publish_calls: list[dict] = []

    def fake_fetch(token: str, data_id: str):
        return state["current"], 200

    def fake_publish(token: str, data_id: str, payload: dict):
        publish_calls.append({"data_id": data_id, "payload": payload})
        return True, 200

    monkeypatch.setattr(hotswap.ni, "fetch_current", fake_fetch)
    monkeypatch.setattr(hotswap.ni, "publish", fake_publish)

    def replace_fetch(current_text: str) -> None:
        state["current"] = current_text

    yield replace_fetch, publish_calls


# ---- ① _diff_paths 正确性 ----


def test_diff_paths_leaf_level(hotswap) -> None:
    base = {"a": {"b": 1, "c": "x"}, "d": [1, 2], "e": None}
    assert hotswap._diff_paths(base, json.loads(json.dumps(base))) == []  # 等值 → 零差异
    assert hotswap._diff_paths(base, {**base, "a": {"b": 2, "c": "x"}}) == ["a.b"]
    assert hotswap._diff_paths(base, {"a": {"b": 1, "c": "x"}, "d": [1, 2]}) == ["e"]
    assert hotswap._diff_paths(base, {**base, "f": 0}) == ["f"]
    # 类型变更（str → list）算差异，且路径停在叶子父级
    assert hotswap._diff_paths({"p": {"k": "v"}}, {"p": {"k": ["v"]}}) == ["p.k"]
    # 多路径按 key 排序稳定返回
    assert hotswap._diff_paths(
        {"prompts": {"z": "1", "a": "1"}}, {"prompts": {"z": "2", "a": "2"}}
    ) == ["prompts.a", "prompts.z"]


def test_diff_paths_on_prompts_payload(hotswap) -> None:
    changed = json.loads(json.dumps(PROMPTS_CONFIG))
    changed["prompts"]["memory.extract"] = "旧版五字段教形"
    changed["prompts"]["memory.consolidate"] = "旧版 consolidate"
    assert hotswap._diff_paths(PROMPTS_CONFIG, changed) == [
        "prompts.memory.consolidate",
        "prompts.memory.extract",
    ]


# ---- ② 自检位：diff 含第三键 → 退出码 1，零发布 ----


def test_third_key_drift_aborts_without_publish(
    hotswap, runtime_env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """模拟合并逻辑 bug：deepcopy 后顺手改了非目标键 fast.rewrite。

    只替身模块内 `copy` 引用（不动全局 copy 模块），真实 _diff_paths 自检须拦下并零发布。
    """
    replace_fetch, publish_calls = runtime_env
    old_payload = json.loads(json.dumps(PROMPTS_CONFIG))
    old_payload["prompts"]["memory.extract"] = "旧版五字段教形"
    replace_fetch(_serialized(old_payload))

    import copy as real_copy

    class _BuggyCopy:
        @staticmethod
        def deepcopy(obj):
            out = real_copy.deepcopy(obj)
            if isinstance(out, dict) and isinstance(out.get("prompts"), dict):
                out["prompts"]["fast.rewrite"] = "合并 bug 注入"
            return out

    monkeypatch.setattr(hotswap, "copy", _BuggyCopy)
    assert hotswap.main([]) == 1  # 空 argv = 缺省键（memory 两键），不吃 pytest 命令行
    assert publish_calls == []
    assert "自检异常" in capsys.readouterr().err


# ---- ③ diff=0 → 幂等出口 0，零发布 ----


def test_idempotent_exit_when_already_equal(
    hotswap, runtime_env, capsys: pytest.CaptureFixture[str]
) -> None:
    # 运行态两键已等于 defaults 目标值（= 本批发布后的稳态）
    replace_fetch, publish_calls = runtime_env
    assert hotswap.main([]) == 0  # 空 argv = 缺省键
    assert publish_calls == []
    assert "已一致，跳过发布" in capsys.readouterr().out


# ---- ④ 回读退避：读延迟窗口内不一致 → 退避重读，第三次读取才判定 ----


def test_readback_backoff_retries_until_consistent(
    hotswap, runtime_env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nacos 读延迟：发布后前两次回读仍读到旧值，第 3 次读到新值 → DONE-OK。

    锁死退避窗（1.5/2.0/4.0s，8.0s 未用）与「不因一次读延迟误报失败/误导回滚」。
    """
    _, publish_calls = runtime_env
    old_payload = json.loads(json.dumps(PROMPTS_CONFIG))
    old_payload["prompts"]["memory.extract"] = "旧版五字段教形"

    seq: dict = {"readbacks": 0, "published": None}

    def fake_fetch(token: str, data_id: str):
        if seq["published"] is None:  # 发布前备份读
            return _serialized(old_payload), 200
        seq["readbacks"] += 1
        if seq["readbacks"] < 3:  # 读延迟窗口：仍读到旧值
            return _serialized(old_payload), 200
        return _serialized(seq["published"]), 200

    def fake_publish(token: str, data_id: str, payload: dict):
        seq["published"] = payload
        publish_calls.append({"data_id": data_id, "payload": payload})
        return True, 200

    sleeps: list[float] = []
    monkeypatch.setattr(hotswap.ni, "fetch_current", fake_fetch)
    monkeypatch.setattr(hotswap.ni, "publish", fake_publish)
    monkeypatch.setattr(hotswap.time, "sleep", sleeps.append)

    assert hotswap.main([]) == 0
    assert len(publish_calls) == 1
    assert sleeps == [1.5, 2.0, 4.0]  # 第三次回读一致，8.0s 档未用
    out = capsys.readouterr().out
    assert out.count("退避重读") == 2
    assert "DONE-OK" in out
