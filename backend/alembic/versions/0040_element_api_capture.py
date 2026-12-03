"""elements: 抓取接口元素（element_kind / api_match / api_extractors）

UI 自动化此前的元素只能是「页面定位器」。新增「接口」类型元素：录制/执行时
抓取页面自己发出的 XHR/fetch 响应并提取返回数据，供后续步骤 ${var} 使用。

三列分两组：
- **种类**：`element_kind`（element=普通定位器 / api=抓取接口）。老数据默认 element，
  检索与执行路径逐位不变。
- **接口配置**（element_kind='api' 时）：
  - `api_match`  JSON `{"url_pattern": "**/api/v1/search*", "method": "POST"|""}`
  - `api_extractors` JSON `[{"name": "firstId", "jsonpath": "$.data.list[0].id"}]`

回填只在真正补出该列时执行；重放迁移不冲掉已有数据。老元素的 element_kind
由 server_default 落 'element'，api_* 留 NULL。
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0040_element_api_capture"
down_revision: Union[str, None] = "0039_kb_document_authoring"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "elements",
        sa.Column("element_kind", sa.String(length=16), nullable=False, server_default="element"),
        sa.Column("api_match", sa.Text(), nullable=True),
        sa.Column("api_extractors", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("elements", schema=None) as batch_op:
        for name in ("element_kind", "api_match", "api_extractors"):
            batch_op.drop_column(name)
