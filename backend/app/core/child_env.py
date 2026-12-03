"""子进程环境构造：把凭据挡在用户代码之外。

后端有六个子进程启动点，四个跑用户提供的代码（前置脚本、导入的技能、UI 用例、压测脚本），
它们此前拿到父进程环境的完整拷贝，里面有 SECRET_KEY（JWT 签名 + Fernet 派生源）与 DATABASE_URL，
拿到就能伪造超管令牌、解开库里所有加密的 Key/口令。

不能指望沙箱兜住（precondition.py 的沙箱只防误伤、不防恶意脚本），正确做法是让子进程环境里
根本没有可偷的东西。删黑名单、不留白名单：只传少量变量会把 PATH/SystemRoot 抹掉、Windows 子进程起不来。
故从完整拷贝里精确删，判定用精确名单 + 名字模式两道，由 tests/test_child_env_guard.py 守住调用点。
"""
from __future__ import annotations

import os

# 精确名单：模式匹配兜不住的敏感键（.env.example + docker-compose backend 段）。
_DENY_EXACT = frozenset(
    {
        "SECRET_KEY",
        # 指向密钥文件的路径也要删：留着等于直接告诉子进程去哪儿读。
        "SECRET_KEY_FILE",
        # 连接串里就带着库口令，删的不只是"配置"。
        "DATABASE_URL",
        "REDIS_URL",
        "ADMIN_INIT_PASSWORD",
        "OPENAI_API_KEY",
        # BASE_URL 偷不到东西但会暴露内网 LLM 网关地址，且没有技能需要它。
        "OPENAI_BASE_URL",
    }
)

# 名字模式：兜住新增的凭据类变量。只匹配后缀而非"包含"，免误删 CREDENTIAL_STORE_PATH 这类无害路径。
_DENY_SUFFIX = (
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PASSWD",
    "_CREDENTIAL",
    "_CREDENTIALS",
)

# 数据库容器约定的凭据前缀。不含 DM_/KINGBASE_（那是达梦/人大金仓客户端安装路径，非凭据）。
_DENY_PREFIX = ("MYSQL_", "POSTGRES_", "PGPASSWORD")


def is_sensitive(name: str) -> bool:
    """这个环境变量名是否属于「不给用户代码看」的一类。"""
    upper = name.upper()
    if upper in _DENY_EXACT:
        return True
    if upper.startswith(_DENY_PREFIX):
        return True
    return upper.endswith(_DENY_SUFFIX)


def build_child_env(
    *,
    inherit_system: bool = False,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """构造子进程环境。

    :param inherit_system: False（默认，跑用户代码）剔除全部敏感项；True 完整继承，
        只给跑可信二进制的调用点（allure CLI、playwright codegen，环境要求杂且非用户代码）。
    :param extra: 过滤之后叠加，不过敏感判定（调用点是我们自己的代码）。
    """
    env = dict(os.environ)
    if not inherit_system:
        for name in [k for k in env if is_sensitive(k)]:
            del env[name]
    if extra:
        env.update(extra)
    return env
