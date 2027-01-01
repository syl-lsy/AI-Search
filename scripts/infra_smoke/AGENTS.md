# scripts/infra_smoke — 基建起栈预检与八组件烟测

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `preflight.py` | 起栈前 12 个宿主端口空闲预检（起栈后跑必假阳性） |
| `gen_env.py` | `.env` 生成/生成型密钥回填（幂等，`LITELLM_MASTER_KEY`↔`LITELLM_API_KEY` 镜像） |
| `*_smoke.py` ×8 | postgres / nacos / minio / langfuse / litellm / sandbox / crawl4ai / elasticsearch 逐一冒烟 |

## 硬规则
1. 仅标准库；只读 `.env` 绝不打印凭据；URL 只指 `127.0.0.1`；docker 命令参数全字面量且从仓库根带 `--project-directory . -f deploy/docker-compose.yml`。
2. 输出约定：stdout 最后一行 = 单行紧凑 JSON 裁决，exit 0 = 全过。
3. `preflight.py` / `gen_env.py` 属起栈前工具，**不进 `make smoke-infra` 循环**；循环序 postgres→nacos→minio→langfuse→litellm→sandbox→crawl4ai→elasticsearch，任一 FAIL 整体非零。
4. 冒烟只判部署面与环境组态，不替代业务链路测试（e2e 负责）。

## 改动流程 / 命令
```bash
make preflight
python3 scripts/infra_smoke/gen_env.py
make smoke-infra
```
