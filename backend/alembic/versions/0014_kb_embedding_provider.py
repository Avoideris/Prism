"""kb embedding provider + dimension provenance

知识库向量化从「写死的 local-hash / 靠 .env 里那把 OPENAI_API_KEY」改成
「绑一条大模型配置，用它库里的 base_url + api_key 调真实 embeddings 接口」（§3.2）。

换模型必然换向量空间，而 cosine 对长度不等的向量直接返 0 —— 不留维度痕迹的话，
换完模型检索会**静默零命中**。所以同时补四列来源信息：
  knowledge_bases.embedding_llm_config_id  绑哪条配置（NULL = 内置 local-hash）
  knowledge_bases.embedding_dim            当前索引维度（首次向量化成功后写入）
  kb_chunks.embedding_model / embedding_dim 每条切片的来源指纹与维度

按切片留痕是为了认出「半迁移」：远端中途失败、或老文档没跟着重算时，库里会同时
存在 256 维与 1536 维两拨向量，只看知识库那一行是看不出来的。

存量回填按**向量实际长度**算，不按"以前只有 local-hash"这个假设写死 256 ——
老实现里远端成功过的话库里真会有 1536 维，写死就等于亲手造一条脏数据。
"""
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import needs_column


revision: str = "0014_kb_embedding_provider"
down_revision: Union[str, None] = "0013_param_dataset"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 本地哈希嵌入的维度与指纹。刻意写成字面量而不是 import app.services.embedding：
# 迁移描述的是"当时"的库状态，代码里的常量以后可能变，变了也不该改写历史迁移。
_LOCAL_DIM = 256
_LOCAL_TAG = "local-hash"


def upgrade() -> None:
    # SQLite 不支持 ALTER 加带外键的列 —— add_column 加的是普通整数列，外键约束
    # 在 SQLite 上不会真正生效。这里刻意不为了一个可空外键去 batch_alter_table
    # 重建 knowledge_bases：kb_documents / kb_chunks 都有指向它的外键，重建时外键
    # 引用被改写的风险远大于收益（同 0007 那次对 llm_configs 的判断）。删配置后的
    # 收尾由应用层做：检索时发现绑的配置不存在就报"需要重新向量化"，不静默降级。
    if needs_column("knowledge_bases", "embedding_llm_config_id"):
        op.add_column(
            "knowledge_bases",
            sa.Column("embedding_llm_config_id", sa.Integer(), nullable=True),
        )
    if needs_column("knowledge_bases", "embedding_dim"):
        op.add_column("knowledge_bases", sa.Column("embedding_dim", sa.Integer(), nullable=True))
    if needs_column("kb_chunks", "embedding_model"):
        op.add_column("kb_chunks", sa.Column("embedding_model", sa.String(length=160), nullable=True))
    if needs_column("kb_chunks", "embedding_dim"):
        op.add_column("kb_chunks", sa.Column("embedding_dim", sa.Integer(), nullable=True))

    # 回填**不加判据**：它按每条向量的实测长度重算同一个值，重跑一次得到的还是那个值。
    # 空库上是 0 行，老库上正好补掉 `_heal_missing_columns` 留下的一片 NULL。
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, kb_id, embedding FROM kb_chunks WHERE embedding IS NOT NULL")
    ).fetchall()
    dims_by_kb: dict[int, set[int]] = {}
    for chunk_id, kb_id, raw in rows:
        try:
            dim = len(json.loads(raw))
        except (TypeError, ValueError):
            continue  # 存的不是合法 JSON 数组：留 NULL，让应用层报"这条切片需重算"
        if dim <= 0:
            continue
        conn.execute(
            sa.text(
                "UPDATE kb_chunks SET embedding_dim = :dim, embedding_model = :tag WHERE id = :id"
            ),
            # 只有 256 维能确定是内置 local-hash；其它维度是老远端算的，具体哪个
            # 模型已无从考证，标成 legacy 让应用层判"来源与当前模型不同 → 需重算"。
            {"dim": dim, "tag": _LOCAL_TAG if dim == _LOCAL_DIM else f"legacy:{dim}d", "id": chunk_id},
        )
        dims_by_kb.setdefault(kb_id, set()).add(dim)

    for kb_id, dims in dims_by_kb.items():
        if len(dims) != 1:
            continue  # 维度本来就不统一：保持 NULL，应用层会照实报"索引处于半迁移状态"
        conn.execute(
            sa.text("UPDATE knowledge_bases SET embedding_dim = :dim WHERE id = :id"),
            {"dim": next(iter(dims)), "id": kb_id},
        )


def downgrade() -> None:
    op.drop_column("kb_chunks", "embedding_dim")
    op.drop_column("kb_chunks", "embedding_model")
    op.drop_column("knowledge_bases", "embedding_dim")
    # 这一列**只能走 batch**：upgrade 里加的是裸整数列（见上），但 `0000_initial` 是按
    # 模型 create_all 建表的，模型上它带着指向 llm_configs 的外键——于是 SQLite 直接拒绝
    # `DROP COLUMN`：`error in table knowledge_bases after drop column: unknown column
    # "embedding_llm_config_id" in foreign key definition`。batch 整表重建时，
    # 约束列不在保留列里就会被一起丢掉（alembic `_transfer_elements_to_new_table`）。
    with op.batch_alter_table("knowledge_bases", schema=None) as batch_op:
        batch_op.drop_column("embedding_llm_config_id")
