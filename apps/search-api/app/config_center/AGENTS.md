# config_center — Nacos 资产中心（五 dataId、四级降级、热更换版）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：AI 行为类配置（提示词/模型映射/Agent Spec/技能/MCP）的运行时热更中心——五 dataId 拉取、校验、原子换版、磁盘快照与降级阶梯。

## 目录地图
| 文件 | 职责 |
|---|---|
| `__init__.py` | `AssetCenter`（启动阶梯 L4→L3→L1、`apply_remote` 换版、`DegradationLevel`）+ `start_asset_center()` / `get_asset_center()` |
| `client.py` | `NacosAssetClient`（SDK `v2.nacos`：建连/监听/拉取；SDK 日志钉 ERROR 防 token 泄露） |
| `cache.py` | `AssetSnapshot`（frozen 只读映射）、`AssetStore`（原子换版 version++）、磁盘快照原子写读（临时文件 + `os.replace`）、md5 防抖 |
| `validator.py` | `validate_asset`：五 dataId pydantic 结构校验 + `sniff_secret_violations` 密钥嗅探拒收；`AssetValidationError` 只含 JSON 路径不含值 |
| `defaults.py` | `DATA_IDS` 五常量 + `BUILTIN_DEFAULTS`（L4 初值，与 `scripts/nacos_init.py` 种子 parity 锁死） |

## 硬规则
1. **五 dataId 固定**（`ai_search.{domain}.{asset}.json`）：prompts / mcp / spec / skills / model.mapping；键位契约见 [nacos-config.md](../../../../docs/contract/nacos-config.md)，改键位先改契约再改 `validator.py`。
2. **降级阶梯**：启动先装 L4 内置 → L3 磁盘快照 → L1 Nacos（阻塞 ≤ `NACOS_STARTUP_TIMEOUT_S`）；运行期 L2=内存快照保留；**production 落 L4 拒绝启动（503001）**；降级逐级留痕（L2/L3 WARN、L4 ERROR），不静默。
3. **热更链路**：监听/初始拉取共用 `apply_remote`——md5 防抖 → 解析 → `validate_asset` → 原子换版 `version++` → 磁盘覆写 → `ConfigLog` INFO 留痕；失败保留旧版、单 dataId 失败不影响其余四个。
4. **不变量**：置 L1 必落磁盘快照（L3 预热依赖）；快照不可变（整体引用切换），消费方捕获引用即隔离热更。
5. **密钥绝不进 Nacos**：`validator.py` 嗅探到疑似密钥形态/敏感字段名的非 env 值即整版拒收（ADR-005）。
6. **消费出口唯一**：业务经 `dependencies.get_asset_center()` / `get_asset_snapshot(data_id)` 取；不得直捣本包内部；轮内捕获快照（轮次启动时一次取引用、整轮沿用，OQ-11）——热更仅对新轮生效。
7. **连接配置只读 `core/config` 的 `NACOS_` 组**；validator 是 spec 结构校验唯一处；`defaults.py` 与 `scripts/nacos_init.py` 初值 parity 由单测锁死。

## 改动流程 / 命令
- 改键位：先改契约 [nacos-config.md](../../../../docs/contract/nacos-config.md) → `validator.py` + `defaults.py` + `scripts/nacos_init.py` 三处同步 → `make test-unit`。
- 发布种子：`make nacos-init`（覆盖加 `NACOS_INIT_FORCE=1`）；运行态热更走 `scripts/hotswap_*.py`。
