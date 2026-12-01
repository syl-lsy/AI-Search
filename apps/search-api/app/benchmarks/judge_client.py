"""JudgeClient 判分调用客户端（D6——经 litellm 网关复用 app.agent 既有 chat model
工厂零新密钥；结构化输出 schema 校验失败重试 2 次仍败 → JudgeSchemaError=judge_error
语义、不计 passed/failed、报告单列、该维度 run 置 failed——pipeline 消费）。

依赖注入缝：`chain_factory(schema) -> chain(.ainvoke(prompt))`——unit 全 mock 注入
fake（零网络零真链路）；缺省工厂按键取 `judge_models.json` 值构建（真链路只在评测
进程触达，CI unit 零触碰）：**定档值非 None → 生产同形 chat 工厂
`build_chat_model(别名)`（OQ-22 定档 `chat-speed`）；None → 沿
`build_light_model(mapping)` light 兜底**（向后兼容）。

装配防御（2026-12-01 缺陷修复）：工厂产物缺 `ainvoke` 或工厂自身抛错 → JudgeChainError
（清晰报错带产物类型，不重试、不裸 AttributeError——此前 harness 把回调 handler 当
runnable `.bind()` 致 53 条 judge 全灭且被误计进分母）。
"""

import json
from pathlib import Path
from typing import Any, Callable, Final

from pydantic import BaseModel

#: 模型键两键（judge_models.json 唯一取值面；CLI --judge-model 覆盖归 cli 面）
JUDGE_MODEL_KEYS: Final[tuple[str, ...]] = ("default", "local")

#: 结构化输出重试上界（首试 + 重试 2 次——D6 口径）
SCHEMA_RETRY_MAX: Final[int] = 2

_MODELS_PATH = Path(__file__).resolve().parent / "judge_models.json"


class JudgeSchemaError(Exception):
    """结构化输出 schema 校验失败且重试耗尽（judge_error 语义——调用方映射 meta 面）。"""


class JudgeChainError(TypeError):
    """chain_factory 装配缺陷（judge_error 语义，不重试——重试修不了装配错）。

    两类来源：工厂自身抛错（如 harness 误对回调 handler 调 `.bind()`）、工厂产物
    不是可调用的 runnable（缺 async `ainvoke`，如误把回调 handler 当链返回）。
    回调正确挂载方式是 `runnable.with_config({"callbacks": [...]})`，或
    `chain.ainvoke(prompt, config={"callbacks": [...]})`。
    """


def load_judge_models(path: Path | None = None) -> dict[str, str | None]:
    """读 judge_models.json 两键（OQ-22 定档后 default=`chat-speed` 显式定值——
    2026-12-01 用户拍板；local 留作本地对照通道，保持 None 不写死）。"""
    target = path or _MODELS_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if set(data) != set(JUDGE_MODEL_KEYS):
        raise ValueError(f"judge_models.json 应恰两键 {JUDGE_MODEL_KEYS}，得到 {sorted(data)}")
    return data


def _default_chain_factory(
    model_key: str = "default",
    mapping: dict | None = None,
    models: dict[str, str | None] | None = None,
) -> Callable[[type[BaseModel]], Any]:
    """缺省真链路工厂（lazy import——CI unit 注入 fake 永不触达）。

    OQ-22 定档接线（2026-12-01 用户拍板=`chat-speed`）——按键取 `judge_models.json` 值：
    - **值非 None → 生产同形 chat 工厂**：`app.agent.llm.build_chat_model(值)`，值=LiteLLM
      别名原样进工厂（不复刻别名解析；与 Nacos `model.mapping.memory` 现值为同一别名
      `chat-speed` 对齐，测试锁 parity）+ `.with_structured_output(schema)`；
    - **值 None（未定档/本地对照通道）→ 沿 `build_light_model(mapping)` light 兜底**
      （向后兼容，零行为变化）。

    `models` 为测试注入缝（缺省读 `judge_models.json` 现盘）。
    """
    resolved = (models if models is not None else load_judge_models()).get(model_key)

    def factory(schema: type[BaseModel]) -> Any:
        if resolved is None:
            from app.agent.nodes.fast_rewrite import build_light_model

            return build_light_model(mapping).with_structured_output(schema)

        from app.agent.llm import build_chat_model

        return build_chat_model(str(resolved)).with_structured_output(schema)

    return factory


class JudgeClient:
    """judge 调用客户端（结构化输出；重试 2 次语义见 SCHEMA_RETRY_MAX）。"""

    def __init__(
        self,
        model_key: str = "default",
        *,
        mapping: dict | None = None,
        chain_factory: Callable[[type[BaseModel]], Any] | None = None,
    ) -> None:
        if model_key not in JUDGE_MODEL_KEYS:
            raise ValueError(f"model_key 应为 {JUDGE_MODEL_KEYS} 之一，得到 {model_key!r}")
        self.model_key = model_key
        self._chain_factory = chain_factory or _default_chain_factory(self.model_key, mapping)

    def _build_chain(self, schema: type[BaseModel]) -> Any:
        """构建并校验单次判分链（装配缺陷 → JudgeChainError，不消耗重试预算）。"""
        try:
            chain = self._chain_factory(schema)
        except Exception as exc:  # noqa: BLE001 —— 工厂自身异常统一包装（保留原始信息）
            raise JudgeChainError(
                f"chain_factory 构建失败（schema={schema.__name__}）: {exc!r}"
            ) from exc
        if not callable(getattr(chain, "ainvoke", None)):
            product = f"{type(chain).__module__}.{type(chain).__qualname__}"
            raise JudgeChainError(
                "chain_factory 产物不是可调用 runnable（缺 ainvoke）: "
                f"{product}——回调 handler 不得当作链返回，"
                '应以 runnable.with_config({"callbacks": [...]}) 挂载'
            )
        return chain

    async def judge_structured(self, prompt: str, schema: type[BaseModel]) -> BaseModel:
        """结构化判分调用：schema 校验失败重试 2 次，仍败抛 JudgeSchemaError。"""
        last_error: Exception | None = None
        for _attempt in range(1 + SCHEMA_RETRY_MAX):
            chain = self._build_chain(schema)
            try:
                result = await chain.ainvoke(prompt)
            except Exception as exc:  # noqa: BLE001 —— 重试面：SDK/解析/网络类失败同口径
                last_error = exc
                continue
            if not isinstance(result, schema):
                last_error = TypeError(f"返回类型非 {schema.__name__}: {type(result).__name__}")
                continue
            return result
        raise JudgeSchemaError(
            f"结构化输出 schema 校验失败（重试 {SCHEMA_RETRY_MAX} 次后仍败）: {last_error!r}"
        )
