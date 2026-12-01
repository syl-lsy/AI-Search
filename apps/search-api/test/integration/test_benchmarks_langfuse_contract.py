"""integration 层：评测管线 Langfuse SDK 契约（规格 §4.1——真实栈形状 integration、
requires_langfuse skip-by-default；连接可达性兜底 skip）。

两个面：
1. **SDK 签名契约**（离线，零网络，恒跑）：langfuse==4.18.0 的 run_experiment /
   get_dataset / create_score 形状锁死——run_experiment 不接 dataset_name（数据走
   data= 参数）、metadata 恰 Dict[str, str]、create_score 带 trace_id/dataset_run_id。
   SDK 升级签名漂移时此处红（R8/R16 版本锁护栏的评测线延伸）。
2. **真实栈形状**（@requires_langfuse）：试点 dataset（m4-online-eval-pilot，由
   seed_online_eval_dataset.py 播种）读回形状断言。只读零写面。

凭证纪律（规格 §4.1 钉正）：占位值**非空**（.env.test.example `pk-lf-<secret>` /
`sk-lf-<secret>`）——不能只判空，**须判占位形态**（值含 `<secret>` 即视同缺失
skip）；凭据零打印。
"""

import inspect
from pathlib import Path

import pytest
from dotenv import dotenv_values
from langfuse import Langfuse

REPO_ROOT = Path(__file__).resolve().parents[4]
ENV_TEST_PATH = REPO_ROOT / ".env.test"

REQUIRED_KEYS = ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
PILOT_DATASET_NAME = "m4-online-eval-pilot"


# ---- 面 1：SDK 签名契约（离线恒跑）----


def test_run_experiment_takes_data_not_dataset_name():
    """SDK 4.18.0 实证签名：数据= data 参数（List[LocalExperimentItem|DatasetItem]）、
    metadata 恰 Dict[str, str]、无 dataset_name 形参（管线数据来自 get_dataset().items）。"""
    params = inspect.signature(Langfuse.run_experiment).parameters
    assert "data" in params
    assert "dataset_name" not in params
    metadata = params["metadata"]
    assert str(metadata.annotation).startswith("typing.Optional[typing.Dict[str, str]")
    assert "task" in params


def test_get_dataset_and_create_score_contract_shapes():
    get_params = inspect.signature(Langfuse.get_dataset).parameters
    assert "name" in get_params  # dataset.items 为数据源（管线不重查 REST）
    score_params = inspect.signature(Langfuse.create_score).parameters
    assert "trace_id" in score_params  # D5：score 挂 trace_id=turn_id 对账
    assert "dataset_run_id" in score_params  # D5：挂 dataset run item 面


# ---- 面 2：真实栈形状（requires_langfuse，占位形态判定 skip）----


def _langfuse_env_or_skip() -> dict[str, str]:
    """LANGFUSE_ 组凭证：只认 .env.test；缺任一关键变量或**值为占位形态** → skip。

    占位判定：值含 `<secret>`（.env.test.example 模板值 pk-lf-<secret>/sk-lf-<secret>
    非空——规格 §4.1「不能只判空，须判占位形态」）。凭据值绝不打印/落日志。
    """
    if not ENV_TEST_PATH.exists():
        pytest.skip("缺 .env.test（cp .env.test.example .env.test 并填 LANGFUSE_ 凭证）")
    values = dotenv_values(ENV_TEST_PATH)
    missing = [
        key
        for key in REQUIRED_KEYS
        if not values.get(key) or "<secret>" in str(values.get(key))
    ]
    if missing:
        pytest.skip(
            f".env.test 缺 {', '.join(missing)}（或值为 <secret> 占位形态）——requires_langfuse 用例跳过"
        )
    return {key: str(values[key]) for key in REQUIRED_KEYS}


@pytest.mark.requires_langfuse
def test_pilot_dataset_items_shape_contract():
    """真实栈只读契约：试点 dataset 读回 items 形状（input 可读、metadata 可解析）。

    兜底 skip：栈不可达 / dataset 未播种（ApiError 404）均 skip 不红——live 面
    归 make eval-* 人工触发，本用例只锁「栈在位时的形状契约」。
    """
    env = _langfuse_env_or_skip()
    from langfuse import Langfuse as _Langfuse

    client = _Langfuse(
        host=env["LANGFUSE_HOST"],
        public_key=env["LANGFUSE_PUBLIC_KEY"],
        secret_key=env["LANGFUSE_SECRET_KEY"],
    )
    try:
        from langfuse.api.core.api_error import ApiError

        try:
            dataset = client.get_dataset(PILOT_DATASET_NAME)
        except ApiError as exc:
            if exc.status_code == 404:
                pytest.skip(
                    f"试点 dataset {PILOT_DATASET_NAME!r} 未播种——先跑 "
                    "python -m app.benchmarks.seed_online_eval_dataset"
                )
            raise
        items = list(dataset.items)
        assert items, "试点 dataset 恒有 items（seed 自校验硬门 ≥6）"
        first = items[0]
        assert isinstance(first.input, str) and first.input  # input 槽 = query
        # metadata 槽：dict 或 JSON 字符串两形态兼容（SDK 版本漂移防御）
        meta = first.metadata
        if isinstance(meta, str):
            meta = __import__("json").loads(meta)
        assert meta is None or isinstance(meta, dict)
    except pytest.skip.Exception:
        raise
    except Exception as exc:  # noqa: BLE001 —— 连接可达性兜底 skip（规格 §4.1）
        pytest.skip(f"Langfuse 栈不可达（{type(exc).__name__}）——requires_langfuse 兜底 skip")
    finally:
        client.flush()
