"""unit：scripts/hotswap_m7_filegen.py 的合并/翻键/回读出口（零网络零凭据）。

脚本在受版本控制的 scripts/ 下（M7 收尾运维交付物），核心逻辑须有 unit 防线：
- 保留面：prompts 合并保留其他提示词键与顶层运行态手改键；spec 合并保留 hitl 双轴
  （0.42/0.70）、vision.enabled、updated_at 等运行态手改值；
- 幂等：diff=0 → 「已一致，跳过发布」退出码 0 且零发布调用；
- spec 节缺失时按 defaults 十键整节种子化（含三个开关键）；
- P1 回归锁：--spec 重跑不得触碰 shadow/fast_enabled/deep_enabled 三开关
  （先 --set-fast 再 --spec，fast_enabled 保持 true；被跳过键打印「保留运行态现值」）；
- 回读不一致 → 退出码 1 并打印差异路径。

全部 mock：login/fetch_current/publish 一律替身，真实网络与 Nacos 凭据零参与。
"""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from app.config_center.defaults import PROMPTS_CONFIG, SPEC_CONFIG

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT_PATH = _REPO / "scripts" / "hotswap_m7_filegen.py"
PROMPTS_DATA_ID = "ai_search.agent.prompts.json"
SPEC_DATA_ID = "ai_search.agent.spec.json"


@pytest.fixture(scope="module")
def hotswap():
    """按路径加载脚本模块（有 __main__ 守卫，导入不触发发布；同 hotswap_memory_prompts 先例）。"""
    spec = importlib.util.spec_from_file_location("hotswap_m7_filegen_unit", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _serialized(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


@pytest.fixture
def runtime_env(hotswap, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """凭据环境变量 + 备份路径改道 tmp_path（不落工作区）+ login/fetch/publish 替身。

    返回 (state, publish_calls)：state["docs"] 为 dataId→运行态文本（测试可改）；
    state["tamper"] 可设 callable(text)->text 模拟回读不一致。
    """
    monkeypatch.setenv("NACOS_INIT_USER", "unit-admin")
    monkeypatch.setenv("NACOS_INIT_PASS", "unit-pass")
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setattr(hotswap, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(hotswap.ni, "login", lambda user, password: "unit-token")
    monkeypatch.setattr(hotswap.time, "sleep", lambda seconds: None)

    state: dict = {
        "docs": {
            PROMPTS_DATA_ID: _serialized(PROMPTS_CONFIG),
            SPEC_DATA_ID: _serialized(SPEC_CONFIG),
        },
        "tamper": None,
    }
    publish_calls: list[dict] = []

    def fake_fetch(token: str, data_id: str):
        return state["docs"].get(data_id), 200

    def fake_publish(token: str, data_id: str, payload: dict):
        publish_calls.append({"data_id": data_id, "payload": payload})
        text = _serialized(payload)
        tamper = state["tamper"]
        if tamper is not None:
            text = tamper(text)
        state["docs"][data_id] = text
        return True, 200

    monkeypatch.setattr(hotswap.ni, "fetch_current", fake_fetch)
    monkeypatch.setattr(hotswap.ni, "publish", fake_publish)

    yield state, publish_calls


# ---- ① 保留面：运行态手改键字节级不变 ----


def test_prompts_merge_preserves_other_keys(hotswap, runtime_env) -> None:
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(PROMPTS_CONFIG)
    runtime["updated_at"] = "2026-12-01T00:00:00+08:00"
    runtime["prompts"]["fast.rewrite"] = "旧教形"
    runtime["prompts"]["memory.extract"] = "运行态手动键"
    runtime["manual_runtime_key"] = {"x": 1}
    state["docs"][PROMPTS_DATA_ID] = _serialized(runtime)

    assert hotswap.main(["--apply"]) == 0
    assert len(publish_calls) == 1
    published = publish_calls[0]["payload"]
    assert published["prompts"]["fast.rewrite"] == PROMPTS_CONFIG["prompts"]["fast.rewrite"]
    assert published["prompts"]["memory.extract"] == "运行态手动键"
    assert published["updated_at"] == "2026-12-01T00:00:00+08:00"
    assert published["manual_runtime_key"] == {"x": 1}


def test_spec_merge_preserves_runtime_manual_values(hotswap, runtime_env) -> None:
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(SPEC_CONFIG)
    runtime["updated_at"] = "2026-12-01T00:00:00+08:00"
    runtime["hitl"]["enabled"] = True
    runtime["hitl"]["zones"]["enabled"] = True
    runtime["hitl"]["zones"]["pure_kb_min"] = 0.42
    runtime["hitl"]["zones"]["gray_min"] = 0.70
    runtime["vision"]["enabled"] = True
    runtime["manual_runtime_key"] = {"k": "v"}
    runtime["file_gen"]["max_files"] = 2  # 非开关键：归 --spec 合并回 defaults 值
    state["docs"][SPEC_DATA_ID] = _serialized(runtime)

    assert hotswap.main(["--spec", "--apply"]) == 0
    assert len(publish_calls) == 1
    published = publish_calls[0]["payload"]
    assert published["updated_at"] == "2026-12-01T00:00:00+08:00"
    assert _serialized(published["hitl"]) == _serialized(runtime["hitl"])
    assert published["vision"]["enabled"] is True
    assert published["manual_runtime_key"] == {"k": "v"}
    assert published["file_gen"]["max_files"] == SPEC_CONFIG["file_gen"]["max_files"]


# ---- ② 幂等：diff=0 → 跳过发布 ----


def test_idempotent_diff_zero_skips_publish(hotswap, runtime_env, capsys) -> None:
    state, publish_calls = runtime_env
    assert hotswap.main(["--apply"]) == 0
    assert publish_calls == []
    assert "已一致，跳过发布" in capsys.readouterr().out


# ---- ③ 节缺失：defaults 十键整节种子化 ----


def test_spec_missing_section_seeds_all_ten_default_keys(hotswap, runtime_env) -> None:
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(SPEC_CONFIG)
    runtime.pop("file_gen")
    state["docs"][SPEC_DATA_ID] = _serialized(runtime)

    assert hotswap.main(["--spec", "--apply"]) == 0
    assert len(publish_calls) == 1
    published = publish_calls[0]["payload"]
    assert published["file_gen"] == SPEC_CONFIG["file_gen"]
    assert len(published["file_gen"]) == 10
    assert published["hitl"] == runtime["hitl"]


# ---- ④ P1 回归锁：--spec 重跑不动三个灰度开关键 ----


def test_spec_rerun_does_not_reset_grayscale_toggles(
    hotswap, runtime_env, capsys
) -> None:
    """红绿用例（P1）：先 --set-fast 再 --spec，fast_enabled 必须保持 true。

    修复前：--spec 按 defaults 十键覆写，会把 fast_enabled 从 true 静默置回 false
    且回读照常 DONE-OK。修复后：节已存在时 --spec 只合并非开关键，三开关保留
    运行态现值，diff 计划对被跳过键打印「保留运行态现值」。
    """
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(SPEC_CONFIG)
    runtime["file_gen"]["max_files"] = 2  # 让 --spec 有真实可合并 diff
    state["docs"][SPEC_DATA_ID] = _serialized(runtime)

    assert hotswap.main(["--set-fast", "--apply"]) == 0
    assert publish_calls[-1]["payload"]["file_gen"]["fast_enabled"] is True

    assert hotswap.main(["--spec", "--apply"]) == 0
    published = publish_calls[-1]["payload"]
    assert published["file_gen"]["fast_enabled"] is True
    assert published["file_gen"]["shadow"] is True
    assert published["file_gen"]["deep_enabled"] is False
    assert published["file_gen"]["max_files"] == SPEC_CONFIG["file_gen"]["max_files"]

    out = capsys.readouterr().out
    assert "file_gen.shadow: 保留运行态现值" in out
    assert "file_gen.fast_enabled: 保留运行态现值" in out
    assert "file_gen.deep_enabled: 保留运行态现值" in out


def test_spec_rerun_preserves_shadow_and_deep_flips(hotswap, runtime_env) -> None:
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(SPEC_CONFIG)
    runtime["file_gen"]["max_files"] = 2
    state["docs"][SPEC_DATA_ID] = _serialized(runtime)

    assert hotswap.main(["--set-shadow", "false", "--apply"]) == 0
    assert hotswap.main(["--set-deep", "--apply"]) == 0
    assert hotswap.main(["--set-fast", "--apply"]) == 0
    assert hotswap.main(["--spec", "--apply"]) == 0
    file_gen = publish_calls[-1]["payload"]["file_gen"]
    assert file_gen["shadow"] is False
    assert file_gen["deep_enabled"] is True
    assert file_gen["fast_enabled"] is True
    assert file_gen["max_files"] == SPEC_CONFIG["file_gen"]["max_files"]


# ---- ⑤ 回读不一致：退出码 1 + 差异路径 ----


def test_readback_mismatch_exits_one_with_diff_path(
    hotswap, runtime_env, capsys
) -> None:
    state, publish_calls = runtime_env
    runtime = copy.deepcopy(SPEC_CONFIG)
    runtime["file_gen"]["max_files"] = 2
    state["docs"][SPEC_DATA_ID] = _serialized(runtime)
    state["tamper"] = lambda text: text.replace('"max_files": 3', '"max_files": 4')

    assert hotswap.main(["--spec", "--apply"]) == 1
    assert len(publish_calls) == 1
    err = capsys.readouterr().err
    assert "回读与目标不一致：file_gen.max_files" in err
    assert "回读仍不一致" in err
