# deploy/es — Elasticsearch 8.4.1 + jieba 薄镜像

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `Dockerfile` | 基底 `elasticsearch:8.4.1` + `plugins/jieba` 直拷（属主 1000:0） |
| `PROVENANCE.md` | 供应链钉值、许可证、产物 sha256 留档 |
| `plugins/jieba/` | 自构建插件产物入库（jar/descriptor/plugin.xml + `dic/` 词库三件） |

## 硬规则
1. **版本互锁 8.4.1**：plugin-descriptor 硬校验 ES 版本；升版 = 插件重构建 + client + server 三联动。
2. 重建插件走 `bash scripts/build_es_jieba_plugin.sh`（源 commit 与 sha256 硬校验，产物覆盖前清空）。
3. 换词库/改 descriptor 必须同步改脚本常量与 `PROVENANCE.md`，不得只改一边。
4. compose 镜像 tag `ai-search/elasticsearch-jieba:8.4.1`；basic auth 需 `.env` 的 `ES_PASSWORD`（缺失 fail-fast），改密后 `up -d --force-recreate elasticsearch`；宿主端口 19200。
5. 健康检查/分词黄金断言见 `scripts/infra_smoke/elasticsearch_smoke.py`。
