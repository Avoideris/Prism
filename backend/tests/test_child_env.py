"""子进程环境过滤：凭据不许随环境流进用户代码。

`SECRET_KEY` 同时是 JWT 签名密钥与 core/crypto 的 Fernet 派生源（config.py:11），
`DATABASE_URL` 本身带库口令。这两个值一旦进了用户脚本的子进程环境，前置脚本沙箱
那条已知的 `__globals__` 逃逸路径（precondition.py 模块 docstring 自述）就直接
兑换成「伪造任意超管令牌 + 解开库里全部加密凭据」。

本文件的重点不只是"敏感项被删了"，还有两条同等重要的反面：

- `inherit_system=True` 时敏感项**还在**——否则这个开关只是摆设，
  而 allure / codegen 那两条链路会在别的地方悄悄坏掉。
- 系统必需变量（PATH 等）**没被顺手删掉**。browser_recorder.py 的注释记着这个坑：
  环境删过头的症状是 Windows 上子进程根本起不来，且现场只有一句 FileNotFoundError。
"""
from __future__ import annotations

import os

import pytest

from app.core.child_env import build_child_env, is_sensitive

# 本项目 docker-compose backend environment 段里真实存在的敏感键
REAL_SENSITIVE = [
    "SECRET_KEY",
    "SECRET_KEY_FILE",
    "DATABASE_URL",
    "REDIS_URL",
    "ADMIN_INIT_PASSWORD",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "VNC_PASSWORD",
]

# 靠名字模式兜住的（今后新增凭据不必改代码就能拦下）
PATTERN_SENSITIVE = [
    "MYSQL_ROOT_PASSWORD",
    "MYSQL_USER",
    "POSTGRES_PASSWORD",
    "PGPASSWORD",
    "SOME_NEW_API_KEY",
    "VENDOR_TOKEN",
    "SIGNING_SECRET",
    "LEGACY_PASSWD",
    "GCP_CREDENTIALS",
]

# 必须留下的：删掉任何一个都会让子进程起不来或跑错
MUST_KEEP = [
    "PATH",
    "PYTHONPATH",
    "PYTHONUTF8",
    "TZ",
    "TEMP",
    "SYSTEMROOT",
    "PLAYWRIGHT_BROWSERS_PATH",
    # 业务开关，不是凭据
    "GITHUB_MIRROR",
    "PRE_SCRIPT_HTTP_ALLOWLIST",
    "PROXY_BYPASS_HOSTS",
    # 达梦 / 人大金仓客户端库的安装路径。名字里没有凭据语义，
    # 删了 UI 用例连不上被测库——前缀名单刻意不含 DM_ / KINGBASE_。
    "DM_HOME",
    "KINGBASE_HOME",
]


@pytest.mark.parametrize("name", REAL_SENSITIVE + PATTERN_SENSITIVE)
def test_sensitive_names_are_recognised(name):
    assert is_sensitive(name)
    assert is_sensitive(name.lower()), "环境变量名在 Windows 上不区分大小写"


@pytest.mark.parametrize("name", MUST_KEEP)
def test_operational_names_are_not_sensitive(name):
    assert not is_sensitive(name), f"{name} 被误判成凭据会让子进程跑不起来"


def test_credentials_are_stripped_for_user_code(monkeypatch):
    for name in REAL_SENSITIVE + PATTERN_SENSITIVE + MUST_KEEP:
        monkeypatch.setenv(name, f"value-of-{name}")

    env = build_child_env()

    leaked = [n for n in REAL_SENSITIVE + PATTERN_SENSITIVE if n in env]
    assert leaked == [], f"这些键仍会流进用户代码：{leaked}"
    # 反面：该留的一个都没少
    missing = [n for n in MUST_KEEP if n not in env]
    assert missing == [], f"环境删过头，子进程会起不来：{missing}"
    # 值也不能靠别的键名夹带出去
    assert "value-of-SECRET_KEY" not in env.values()


def test_trusted_binaries_still_inherit_everything(monkeypatch):
    """inherit_system=True 必须真的什么都不删——否则这个开关是摆设。"""
    monkeypatch.setenv("SECRET_KEY", "s3cret")
    monkeypatch.setenv("DATABASE_URL", "mysql+aiomysql://u:p@h/db")

    env = build_child_env(inherit_system=True)

    assert env["SECRET_KEY"] == "s3cret"
    assert env["DATABASE_URL"] == "mysql+aiomysql://u:p@h/db"


def test_extra_is_applied_after_filtering(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "s3cret")
    monkeypatch.setenv("PYTHONPATH", "/old")

    env = build_child_env(extra={"PYTHONPATH": "/new", "PRISM_HEADLESS": "1"})

    assert env["PYTHONPATH"] == "/new", "调用点显式给的值必须盖住继承来的"
    assert env["PRISM_HEADLESS"] == "1"
    assert "SECRET_KEY" not in env


def test_parent_environment_is_not_mutated(monkeypatch):
    """过滤只作用于返回的拷贝：改错了会把主进程自己的 SECRET_KEY 抹掉。"""
    monkeypatch.setenv("SECRET_KEY", "s3cret")
    build_child_env()
    assert os.environ["SECRET_KEY"] == "s3cret"
