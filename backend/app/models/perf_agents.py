"""压测机群（PPA · Prism Perf Agent）注册表。

一套 Prism 部署可能横跨多台施压机，每台跑一个 `app.services.perf_agent` 守护进程，
**出站**长轮询后端领任务（NAT / 防火墙友好，施压机无需暴露端口）。
这张表是「谁在、在不在、正在跑什么」的唯一事实来源。

四个设计决定，改表前先读：

1. **只存令牌哈希，绝不存明文**。agent 用 `name` + 令牌认证（独立于用户 JWT：
   施压机不是用户，不该拥有一份长期有效的用户令牌）。注册时后端生成随机令牌，
   **在响应里回一次**（agent 落到 `/tmp/perf_agent_token`），库里只留 `token_hash`。
   这样即使整库被拖走，也换不出可用的 agent 身份。

2. **`capabilities` / `host_info` 是 JSON 文本，不是 JSON 列**。与
   `execution.PerfResult.metrics` 同源：SQLite 没有 JSON 类型、MySQL 的 JSON 类型
   行为又与 SQLite 不同，落 `Text` + `json.dumps` 让两种库读写一致（本仓的库有三种
   来路，见 `app/migration_guard.py` 的模块 docstring）。里面存的是
   `{"http":true,"db":false,"max_users":500}` 与
   `{"hostname","ip","cpu_count","mem_mb","version"}`，只做展示与调度参考，
   **不参与任何判据**，所以不值得让 schema 去约束它。

3. **`last_heartbeat_at` 是掉线判定的唯一依据**，因此单独可空 + 建索引：
   清扫循环要频繁问「谁的心跳超时了」，那是全表最热的查询。NULL 表示
   「注册过但从未上报」（或老数据），清扫端按最保守处理——不当作在线。
   心跳是**独立旁路**，与压测线程解耦（施压机被 CPU 压满时心跳仍要跳得动，
   否则会被误判掉线，这正是 `docs/性能测试_任务清单.md:76` 否决「worker 代理采样」
   的同一条理由）。

4. **`current_run_id` 刻意不加外键**。它是「现在正忙哪一次压测」的**瞬时指针**，
   空闲时清 NULL；与 `audit_logs.actor_id`、`notifications.source_id` 同源的理由：
   删掉一次历史运行不该被外键阻塞，也不该顺手把机器记录一起带走。
   指向的行不在了，最坏情况只是显示一个取不到的 id，读端退化即可。

`total_runs` / `total_requests` 是**反规范化计数器**（机器列表页要显示"这台累计打了多少"），
不构成第二份事实来源：真值永远在 `perf_results` 里，这两个数字丢了也只是少个概览。
"""
from datetime import datetime

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime

# 机器状态。三态而非布尔：busy 不只是"在线"，它还决定调度端会不会再往这台派活。
STATUS_ONLINE = "online"    # 心跳正常、空闲，可派活
STATUS_BUSY = "busy"        # 心跳正常、正在跑某次压测（current_run_id 非空）
STATUS_OFFLINE = "offline"  # 心跳超时，或注册后从未上报；不派活


class PerfAgent(IDMixin, TimestampMixin, Base):
    """一台压测施压机。一行 = 一个 agent 身份（`name` 唯一）。"""

    __tablename__ = "perf_agents"

    # 机器别名，运维起的名字（如 "perf-node-1"）。唯一：令牌是绑在它上面的。
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    # sha256 十六进制 = 64 字符；留到 128 是为了将来换算法不用再动 schema。
    token_hash: Mapped[str] = mapped_column(String(128))
    # 无 server_default：默认值一律走 Python 侧（见 mixins.utcnow 的注释，DB 侧默认值
    # 会踩 SQLite/MySQL 时区与方言不一致的坑）。index=True 供"在线机器有哪几台"。
    status: Mapped[str] = mapped_column(String(16), default=STATUS_OFFLINE, index=True)
    # JSON 文本：{"http":bool,"db":bool,"max_users":int}
    capabilities: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON 文本：{"hostname","ip","cpu_count","mem_mb","version"}
    host_info: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 掉线判定唯一依据；索引给清扫循环。NULL = 从未上报，按不在线处理。
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True, index=True
    )
    # 瞬时指针，不加外键（理由见模块 docstring 第 4 条）。空闲时为 NULL。
    current_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 反规范化计数器，真值在 perf_results。
    total_runs: Mapped[int] = mapped_column(Integer, default=0)
    total_requests: Mapped[int] = mapped_column(Integer, default=0)
