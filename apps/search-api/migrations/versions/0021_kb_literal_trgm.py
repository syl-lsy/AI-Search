"""kb literal trgm (REQ-071/A57 专名字面验证腿 pg_trgm GIN 索引——R49 代价治本)

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-05

0021_kb_literal_trgm（REQ-071 批 1.5，ARCHITECTURE.md §10 **R49**（pg ILIKE 扫描
代价）预案分支；计划 `.zcode/plans/plan-kb-retrieval-relevance-20261204.md` §3.1
「R-b ILIKE 全量扫描在语料增长后变慢」——回退门内已授权的另开迁移）：

- **背景实测（批 1 上报 + 本批同法复测）**：`kb_literal_vet` 的 pg 字面验证
  （`app/rag/retrieval.py::_build_literal_exists_sql`，`ILIKE '%term%'` 子串语义）
  在 dev 语料（26,106 chunk）上：单子问题 absent（2 匹配形）P50≈222ms、4 子问题
  6 匹配形 P50≈471ms / max≈650ms，逼近 1s 包络（`LITERAL_VET_TIMEOUT_S`）。
- **本迁移只动物理层，SQL 语义零变更**（`retrieval.py` 不动）：`ILIKE '%term%'`
  的子串匹配对应 `pg_trgm` 的三元组匹配，`gin_trgm_ops` GIN 索引可将全表顺序扫描
  转为索引扫描/位图扫描——absent（零命中）情形从「扫全表」变为「GIN 倒排零结果」。
- **两索引（唯一 SQL 面增量）**：
  - `idx_kb_chunks_content_trgm`：`kb_chunks.content`（正文腿，主代价源）；
  - `idx_kb_docs_title_trgm`：`kb_documents.title`（标题腿；表仅 ~1k 行，
    常规扫描已极快，索引属对称完整性与标题腿未来增长的提前量）。
  两侧均 `USING gin (col gin_trgm_ops)`，对应 ORM 声明见 `app/db/models/kb.py`
  （KbChunk/KbDocument `__table_args__`）——否则 `alembic check` 会把库侧索引
  报成漂移（批 0.5 三段用例断言零漂移）。
- **extension 生命周期**：upgrade 内 `CREATE EXTENSION IF NOT EXISTS pg_trgm`
  （PG 13+ 为 trusted extension，非超级用户在有库 CREATE 权限时即可安装；PG
  17.11 实测通过）。**downgrade 只 drop 两索引、保留 extension**——drop extension
  有连带风险（同库其它对象的 trgm 依赖会被级联删除/阻塞），且 extension 本身
  零数据、零运行时副作用。
- **构建代价与线上影响注解**：dev 库 26,106 chunk（kb_chunks 总 412MB，含 HNSW
  与 TOAST）实测构建耗时见批 1.5 交付报告；本迁移走常规（非 CONCURRENTLY）建索引，
  在 Alembic 事务内完成，**构建期对 `kb_chunks`/`kb_documents` 写入有阻塞**。
  当前语料量级为秒级、可接受；若上线时语料显著更大，应先以
  `CREATE INDEX CONCURRENTLY` 单独预热或改 `autocommit_block` 形态（需另批）。

全部语句为 op.* / 固定字面量 SQL（零用户输入拼接；0017~0020 先例）。
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0021'
down_revision: Union[str, Sequence[str], None] = '0020'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """装 pg_trgm 扩展 + 两列 GIN trgm 索引（字面验证腿代价治本，SQL 语义不变）。"""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        'idx_kb_chunks_content_trgm',
        'kb_chunks',
        ['content'],
        postgresql_using='gin',
        postgresql_ops={'content': 'gin_trgm_ops'},
    )
    op.create_index(
        'idx_kb_docs_title_trgm',
        'kb_documents',
        ['title'],
        postgresql_using='gin',
        postgresql_ops={'title': 'gin_trgm_ops'},
    )


def downgrade() -> None:
    """drop 两索引；extension 保留（drop extension 有连带风险——见 docstring）。"""
    op.drop_index('idx_kb_docs_title_trgm', table_name='kb_documents')
    op.drop_index('idx_kb_chunks_content_trgm', table_name='kb_chunks')
