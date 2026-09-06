"""子进程环境构造：把凭据挡在用户代码之外。

为什么需要这一层：后端有六个子进程启动点，其中四个跑的是**用户自己提供的代码**
（前置脚本、导入的技能、UI 用例、压测脚本）。它们此前一律拿到父进程环境的完整
拷贝，里面有 ``SECRET_KEY`` —— 而这个值同时是 JWT 签名密钥和 ``core/crypto`` 的
Fernet 派生源（见 ``config.py:11``）。拿到它等于既能伪造任意超管令牌，又能解开库里
所有已加密的 LLM API Key 与被测库口令。``DATABASE_URL`` 同理，它本身就带着库口令。

不能指望沙箱兜住这件事：``runner/precondition.py`` 的模块 docstring 自己写着
「这个沙箱的定位是防误伤 + 不污染主进程 + 超时可控，不是防恶意脚本」，
``set_var.__globals__["__builtins__"]`` 那条逃逸路径是作者记录在案的。所以正确的
做法是让子进程环境里**根本没有可偷的东西**，而不是拦住读取它的语法。

**删黑名单，不留白名单。** ``services/browser_recorder.py:174`` 记着踩过的坑：
只往子进程传少量变量会把 ``PATH`` / ``SystemRoot`` 一并抹掉，Windows 上子进程直接
起不来。「保留未知但必要的系统变量」和「敏感项一定不在」这两个要求的唯一交集就是
从完整拷贝里精确删。代价是新增敏感变量时要记得加进来，所以判定同时用精确名单和
名字模式两道，并由 ``tests/test_child_env_guard.py`` 守住调用点不被绕过。
"""
from __future__ import annotations

import os

# 精确名单：本项目真实存在的敏感键（backend/.env.example + docker-compose.yml 的
# backend environment 段）。模式匹配兜不住的都在这里。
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
        # 单给 BASE_URL 偷不到东西，但它会暴露内网 LLM 网关地址，
        # 而且没有任何技能需要它（skills 只拿 PYTHONPATH，见 skill_runtime.py:409）。
        "OPENAI_BASE_URL",
    }
)

# 名字模式：兜住今后新增的凭据类变量，以及 compose / CI 注入的那些。
# 注意只匹配后缀而不是"包含"：CREDENTIAL_STORE_PATH 这类无害路径不该被误删。
_DENY_SUFFIX = (
    "_KEY",
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PASSWD",
    "_CREDENTIAL",
    "_CREDENTIALS",
)

# 数据库服务容器约定的凭据前缀。不含 DM_ / KINGBASE_：那两个是达梦与人大金仓
# 客户端库的安装路径（DM_HOME 之类），删了 UI 用例连不上被测库，而它们不是凭据。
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

    :param inherit_system: ``False``（默认，跑用户代码）剔除全部敏感项；
        ``True`` 完整继承，只给跑**可信二进制**的调用点用——目前是 allure CLI
        与 playwright codegen。这两个进程执行的是我们自己拼的命令行，不是用户
        代码，而它们对环境的要求又格外杂（JAVA_HOME、浏览器驱动路径、图形会话），
        逐项甄别的收益远小于弄坏它们的风险。
    :param extra: 在过滤之后叠加，调用点写死的少量变量走这里。它**不**过敏感
        判定：调用点是我们自己的代码，需要显式加什么就加什么。
    """
    env = dict(os.environ)
    if not inherit_system:
        for name in [k for k in env if is_sensitive(k)]:
            del env[name]
    if extra:
        env.update(extra)
    return env
