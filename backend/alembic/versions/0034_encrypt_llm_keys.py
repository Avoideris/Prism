"""llm_configs: 存量明文 API Key 就地加密（数据迁移，不改结构）

Revision ID: 0034_encrypt_llm_keys
Revises: 0033_execution_queue
Create Date: 2026-09-14

**背景**（`docs/需求覆盖审计_2026-08-20.md` §48）：新建、更新与 cc-switch 导入早已统一
走 Fernet（`services/llm_credentials.store_api_key`），出网边界才解密；但**历史行仍是
明文**。明文行能被正常读取，所以功能上"看起来没问题"，直到有人 dump 一次库 ——
那时泄露的是可以直接拿去花钱的第三方 Key。

**为什么是数据迁移而不是只改代码**：读侧必须继续兼容明文（否则迁移没跑完就全线不可用），
而"兼容"正是明文能一直躺着的原因。必须有一次**写**把存量换成密文。

**幂等**（本仓硬要求，见 `app/migration_guard.py` 模块 docstring）：本迁移要能面对
"这一步其实已经做过了"。判据是 `crypto.looks_encrypted` 的**结构**判定，不是
"能不能解密"——`SECRET_KEY` 轮换过的库里，旧密文解不开但仍是密文；把"解不开"当"是明文"
去重新加密，会把密文再包一层，从此连原密钥也解不回来（详见该函数 docstring）。

**三种行分别处理**：

| 形态 | 处置 |
| --- | --- |
| 明文 | 加密后写回 |
| 密文且当前密钥可解 | 跳过（已迁移） |
| 密文但当前密钥解不开 | **不动**，只告警（密钥轮换问题，正确处置是让用户重填 Key） |
| 空值 | 跳过（走代理的配置 `requires_key=False`，本来就没有 Key） |

**downgrade 是 no-op，且必须是 no-op**：加密不可逆，把密文解回明文既做不到（密钥可能
已轮换）也不应该做——那等于把刚修好的泄露面重新打开。降到本 revision 之前只意味着
"不再有这次迁移的语义"，而不是"把数据还原成明文"。

开发库由 `main.py` lifespan 的 `_encrypt_legacy_llm_keys()` 在每次启动时回填同一件事，
本迁移是生产口径（与 0014 / 0031 的双轨一致）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_encrypt_llm_keys"
down_revision: Union[str, None] = "0033_execution_queue"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.core.crypto import decrypt_or_none, encrypt, looks_encrypted
    from app.migration_guard import has_table

    if not has_table("llm_configs"):
        return

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, api_key FROM llm_configs")).fetchall()

    encrypted = already = unreadable = 0
    for row_id, raw in rows:
        value = (raw or "").strip()
        if not value:
            continue
        if looks_encrypted(value):
            if decrypt_or_none(value) is None:
                unreadable += 1
            else:
                already += 1
            continue
        # 逐行 UPDATE（而不是 executemany）：每行的密文都不同（Fernet 内含随机 IV），
        # 且行数很少（大模型配置是人工维护的个位数量级）。
        bind.execute(
            sa.text("UPDATE llm_configs SET api_key = :key WHERE id = :id"),
            {"key": encrypt(value), "id": row_id},
        )
        encrypted += 1

    if encrypted:
        print(
            f"[0034] encrypted {encrypted} legacy plaintext LLM key(s)"
            f" ({already} already encrypted)",
            flush=True,
        )
    if unreadable:
        print(
            f"[0034][warn] {unreadable} LLM key(s) are ciphertext the current SECRET_KEY "
            f"cannot decrypt (rotated?). Left untouched — re-enter them in 大模型配置.",
            flush=True,
        )


def downgrade() -> None:
    # 见模块 docstring：加密不可逆，且把密文解回明文等于重新打开刚修好的泄露面。
    # 显式写成 no-op（而不是省略）是为了让读到这里的人知道这是**决定**，不是遗漏。
    pass
