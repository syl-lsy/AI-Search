# deploy/sandbox — OpenSandbox 配置与代码执行镜像

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `opensandbox_config.toml` | server 配置（端口 8801、docker runtime、capability 裁剪、sqlite 存储、egress 镜像） |
| `Dockerfile.python-node` | 基线 `opensandbox-python-node:1.0` + Pillow → tag `1.1` |
| `Dockerfile.python-node-docs` | 文档库镜像 tag `1.2`（reportlab/python-docx/openpyxl + Noto Sans SC） |
| `fonts/NotoSansSC-Regular.ttf` | 中文字体（sha256 钉值见 Dockerfile 头注，权威供给待上游重推导） |

## 硬规则
1. `opensandbox_config.toml` 为**单文件 bind 挂载**：改后必须 `up -d --force-recreate opensandbox`（restart 无效）。
2. `drop_capabilities` / `no_new_privileges` / `pids_limit=4096` 三项安全约束不得移除。
3. 镜像依赖/字体变更出新 tag、不覆盖已发布 tag；运行侧经 `.env` `SANDBOX_IMAGE` 切换，回退改回旧 tag。
4. server 只绑 127.0.0.1:8801；`OPENSANDBOX_SERVER_API_KEY` 缺失 fail-fast；产物卷 `./data/sandbox` 为事实源。
5. 依赖或字体改动后复跑 `make audit` 与镜像构建。
