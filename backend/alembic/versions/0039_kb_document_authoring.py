"""kb_documents: 在线创作与编辑（doc_type / content_json / 乐观锁 / 索引新鲜度）

知识库文档此前只能「上传文件 + 用 Textarea 改纯文本」。要支持在线新建与编辑
Markdown（Notion 式）、Word、Excel（腾讯文档式），文档实体必须从"一段纯文本"
升级为"结构化内容 + 由它派生的纯文本"。七个新列分四组：

- **类型与来源**：`doc_type`（md/docx/xlsx/text）、`source`（upload/created）
- **原始二进制**：`source_file_path`。**这是修一个既有缺陷**：`_persist_edited_text`
  对 docx/pdf 会写 sidecar `.txt` 并把 `file_path` 改指过去，原始 `.docx` 从此
  在库里没有任何引用。日后切 OnlyOffice 必须就地编辑真 `.docx`，所以原始路径
  必须单独留一列、一次写入永不改写。
- **真相源与并发**：`content_json`、`content_version`（乐观锁）
- **索引新鲜度**：`index_status`。与既有 `status` 是两件事：保存正文不动切片，
  此时 `status` 仍是 `done` 而 `index_status` 是 `stale`。
- **编辑面**：`editor_kind`（tiptap/onlyoffice）。是数据不是常量——切换编辑器
  只改这一列，不用再动数据模型。

回填只在**本次真正补出该列**时执行（`add_missing_columns` 的返回值即判据）：
重放迁移不该冲掉已经人工归类过的数据。

- `doc_type` 按 `filename` 扩展名认。认不出的保持默认 `text`——**老库因此继续走
  原来的纯文本切片路径，检索结果逐位不变**。
- `source_file_path` 取当前 `file_path`，但跳过已经是指向 sidecar 的
  （`_edited.txt` 结尾）——那种行原始二进制已经丢了引用，指过去等于把 txt 当成 docx。
- `index_status`：`status='failed'` 的行标 `failed`，其余保持 `fresh`（它们的切片
  确实与文本来源一致）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0039_kb_document_authoring"
down_revision: Union[str, None] = "0038_llm_config_max_tokens"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 编辑 sidecar 的命名是 `doc_{id}_edited.txt`（services/knowledge._persist_edited_text）。
# 转义符用 `!` 而不是反斜杠：反斜杠在 MySQL 的字符串字面量里本身是转义符，
# 写成 `ESCAPE '\'` 会在那边变成另一回事。`!` 在 SQLite / MySQL / PostgreSQL 上一致。
_SIDECAR_PATTERN = "%!_edited.txt"


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    added = add_missing_columns(
        "kb_documents",
        sa.Column("doc_type", sa.String(length=16), nullable=False, server_default="text"),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="upload"),
        sa.Column("source_file_path", sa.String(length=1024), nullable=True),
        sa.Column("editor_kind", sa.String(length=16), nullable=False, server_default="tiptap"),
        sa.Column("content_json", sa.Text(), nullable=True),
        sa.Column("content_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("index_status", sa.String(length=16), nullable=False, server_default="fresh"),
    )
    if not added:
        return

    if "doc_type" in added:
        # 顺序无关：这几个后缀两两不重叠（`.md` 不匹配 `.mdx`/`.markdown`）。
        for doc_type, patterns in (
            ("md", ("%.md", "%.markdown", "%.mdx")),
            ("docx", ("%.docx",)),
            ("xlsx", ("%.xlsx", "%.xlsm")),
        ):
            clause = " OR ".join(f"lower(filename) LIKE '{p}'" for p in patterns)
            op.execute(sa.text(f"UPDATE kb_documents SET doc_type = '{doc_type}' WHERE {clause}"))

    if "source_file_path" in added:
        op.execute(
            sa.text(
                "UPDATE kb_documents SET source_file_path = file_path "
                "WHERE file_path IS NOT NULL AND file_path <> '' "
                f"AND file_path NOT LIKE '{_SIDECAR_PATTERN}' ESCAPE '!'"
            )
        )

    if "index_status" in added:
        op.execute(
            sa.text("UPDATE kb_documents SET index_status = 'failed' WHERE status = 'failed'")
        )


def downgrade() -> None:
    with op.batch_alter_table("kb_documents", schema=None) as batch_op:
        for name in (
            "doc_type",
            "source",
            "source_file_path",
            "editor_kind",
            "content_json",
            "content_version",
            "index_status",
        ):
            batch_op.drop_column(name)
