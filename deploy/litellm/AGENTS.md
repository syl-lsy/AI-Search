# deploy/litellm — LLM 网关配置与回调

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `config.yaml` | 模型别名、`fallbacks`/熔断唯一落地处、`drop_params`、`request_timeout=120`、callbacks 注册 |
| `litellm_callbacks.py` | GLM 腿 thinking 参数剥离、OTel decisions 兼容垫片、网关失败告警 |

## 硬规则
1. 现行 11 个别名：`chat-standard`(`-glm`/`-deepseek`)、`chat-speed`(`-glm`/`-deepseek`)、`chat-multimodal-glm`、`qwen3.5-4b-ollama`、`text-embedding-v4`、`qwen3-rerank`、`decision-model`。
2. fallbacks 为每档三节链（qwen→glm→deepseek 全序）；light 为本地 ollama → `chat-speed` 兜底。
3. 运行时模型映射切换走 Nacos `model.mapping`，**不改本文件**；本文件只管静态熔断/fallback。
4. 目录级 bind 挂载：改 `config.yaml` 即生效；改 callbacks 注册或实现须 `docker compose --project-directory . restart litellm`（模块启动时 import 一次）。
5. 上游密钥不进本文件，由 `.env` 经 compose 注入（密钥纪律见根级）；镜像 digest 钉版不落 latest。
