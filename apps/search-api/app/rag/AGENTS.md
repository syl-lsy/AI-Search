# rag — 知识库入库与检索管线（归一化 → 树 IR → 切分 → 上传流水线 → 存储/检索）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `pipeline.py` | 入库六态状态机 worker（normalizing → chunking → indexing → ready/failed，乐观状态卫） |
| `import_worker.py` / `import_service.py` | 飞书导入 worker（多空间游标）与导入任务 REST 业务层 |
| `service.py` | KB REST 业务层（上传校验/URL 收藏/投影/删除级联） |
| `retrieval.py` | KB 检索通道封装（ES BM25 与 pgvector 双通道原语） |
| `chunker.py` | 逐级切分（IR → kb_chunks，窗 800/120、代码整块、表格聚合、PUA 不跨块） |
| `storage.py` | MinIO KB 对象读写（`ir.json`；装载内置 `rebuild_siblings`） |
| `ir_schema.py` / `tree_assembler.py` / `tree_view.py` | 统一树 IR 模型与序列化、两层树装配、完全树视图投影 |
| `feishu_client.py` / `feishu_mapper.py` | 飞书 SDK 封装与 blocks→IR 映射（纯函数） |
| `normalizers/` | 归一化组件（registry 路由；markitdown / docling_adapter / paddle_engine） |
| `indexers/` | ES 写入通道（es_client / es_mapping / es_indexer，bulk 可重试分型） |
| `image_sandbox.py` / `image_text.py` / `image_backfill.py` / `kb_image_ticket.py` | KB 图片管线：沙箱净化、OCR→VLM caption、回填编排、中继票据 |
| `embedding.py` | embedding 输入构造（标题轨迹前置单一事实源）与网关客户端 |

## 硬规则
1. **图外组件**：本包不进图拓扑、不发 SSE 事件；`import_worker` 重启由启动钩子重入队未完成任务。
2. **pg 为事实源、ES 可重建**：向量/BM25 索引失效可经 `make kb-es-backfill`（四模式含 hash-realign）重建；检索语句全参数绑定，禁止拼接 SQL。
3. 契约锚点：data-model.md §1.7/§1.17/§1.18/§1.23、api.md §4.1~§4.10、ADR-017/018/022；本包代码为实现事实源。
4. 上传/入库状态推进用乐观卫 `UPDATE ... WHERE status IN expect`（rowcount 0 即 abort 不覆盖他人状态）；失败原因 `{stage}: {detail}` 封闭枚举，零内容回显。
5. 归一化组件按 `kb.normalizer` 键路由（pdf_engine ∈ docling|markitdown，ocr_engine ∈ paddleocr|rapidocr），白名单外显式拒绝不猜。
6. 图片是文档附属物：图片级失败不上调为文档失败；`kb.image.enabled=false`（缺省）时图片路径不调用。
7. 凭据只从 settings 单例读；日志/异常脱敏零内容回显；依赖方向 `services → rag` 合法，`rag` 不 import `services`。
8. 改契约面先改 [data-model.md](../../../../docs/contract/data-model.md) 与 [api.md](../../../../docs/contract/api.md)，补对应 `test_kb_*` / `test_rag_*` 用例。
