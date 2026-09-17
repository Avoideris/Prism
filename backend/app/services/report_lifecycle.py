"""报告产物的落盘生命周期：三支报告的根目录、命名约定、孤儿判定与清理（§1.6）。

**为什么需要这个模块**：三支报告各写各的根目录，但"清理"必须一起看。删执行记录、
删单条报告行、删压测结果、删项目——四条路径各自只记得自己那一支，于是
``reports_output/perf/result-N`` 掉在了所有路径之外：既没人删，也没人扫。
它不像 html/allure 那两支那么显眼（那两支有 ``purge_report`` 成对出现），
但压测报告目录里有 request_samples / error_samples 全文，单次就能到几十 MB。

**目录名把归属 id 编码在名字里**（``record-N`` / ``result-N``），这是本模块成立的前提：
"某个目录还有没有主人"不需要查报告行、也不需要 ``report_path``，只看名字里的 id
在不在库里即可。``record_purge.purge_orphans`` 的 docstring 曾断言"磁盘产物此刻已无从
查起"——那句话对 ``report_path`` 成立，对**目录名**不成立，所以存量清理一直是可做的，
只是没人做。

**只按目录名判定，不读目录内容**：报告目录里有没有文件、文件是不是最新，都不影响
"主人还在不在"。读内容只会在"报告生成到一半"时给出错误结论。
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution import ExecutionRecord, PerfResult
from app.services.allure import ALLURE_ROOT
from app.services.html_report import HTML_ROOT
from app.services.perf_report import PERF_ROOT


@dataclass(frozen=True)
class ReportRoot:
    """一支报告产物的落盘根：目录名前缀 + 谁才是它的主人。"""

    key: str
    """报告族名（``html`` / ``allure`` / ``perf``），用作返回值与日志的键。"""

    path: str
    """根目录，**相对后端工作目录**（与 `HTML_ROOT` / `ALLURE_ROOT` / `PERF_ROOT` 同源）。"""

    prefix: str
    """目录名前缀。``record-`` 归执行记录，``result-`` 归压测结果。"""

    owner: str
    """主人的表名，决定拿哪一张表的 id 集合来判"还活着"。"""

    @property
    def abs_path(self) -> str:
        """绝对路径，**每次读的时候才算**。

        为什么不能在 import 期固化：报告根是相对路径、按后端 CWD 解析，而测试用
        `monkeypatch.chdir(tmp_path)` 把整个 `reports_output` 挪进临时目录做磁盘隔离
        （见 `tests/test_report_delete_cleanup.py` 的 autouse fixture）。在模块级
        `abspath` 一次，chdir 就失效了——轻则用例之间互相干扰，重则**清理函数删掉
        开发机上真实的报告目录**。
        """
        return os.path.abspath(self.path)


# 三支报告的根目录**只在这里声明一次**。加上第四支（比如以后来个 JUnit XML 导出）
# 只需要往这个元组里加一项，`orphan_report_dirs` / `sweep_orphan_report_dirs`
# 以及所有走本模块的清理路径就同时认识它了。
#
# 根目录常量本身仍由各服务定义（`HTML_ROOT` / `ALLURE_ROOT` / `PERF_ROOT`）——
# 那是它们各自的静态挂载点依据（main.py 按同一常量挂 StaticFiles），在这里重抄一份
# 会漂。这里原样引用，路径解析交给 `abs_path`（见它 docstring 里的理由）。
REPORT_ROOTS: tuple[ReportRoot, ...] = (
    ReportRoot("html", HTML_ROOT, "record-", "execution_records"),
    ReportRoot("allure", ALLURE_ROOT, "record-", "execution_records"),
    ReportRoot("perf", PERF_ROOT, "result-", "perf_results"),
)

_BY_KEY = {r.key: r for r in REPORT_ROOTS}


def report_root(key: str) -> ReportRoot:
    """按族名取根；族名不认识直接报错（静默回 None 会让调用方把产物当"没有"）。"""
    try:
        return _BY_KEY[key]
    except KeyError:
        raise ValueError(f"未知的报告族「{key}」，已知：{'/'.join(_BY_KEY)}") from None


def iter_report_dirs(root: ReportRoot) -> list[tuple[int, str]]:
    """列出 ``root`` 下形如 ``<prefix><id>`` 的目录，返回 ``[(id, 绝对路径)]``。

    认不出的名字（不是目录、id 不是数字）一律跳过：根目录下可能有人手放的
    ``README`` 或临时目录，为它们报错会让整个清理停摆。
    """
    base = root.abs_path
    if not os.path.isdir(base):
        return []
    out: list[tuple[int, str]] = []
    for name in sorted(os.listdir(base)):
        if not name.startswith(root.prefix):
            continue
        path = os.path.join(base, name)
        if not os.path.isdir(path):
            continue
        try:
            owner_id = int(name[len(root.prefix):])
        except ValueError:
            continue
        out.append((owner_id, os.path.abspath(path)))
    return out


def dirs_for(key: str, owner_ids: Iterable[int]) -> list[str]:
    """指定报告族里属于这些 id、且**当下真实存在**的目录。

    "真实存在"这条不能省：删项目的影响预览要拿它显示"将清理 N 个报告目录"，
    把不存在的路径也算进去，弹窗上的数就对不上磁盘了（`_count_items` 同口径）。
    """
    root = report_root(key)
    wanted = set(owner_ids)
    return [path for owner_id, path in iter_report_dirs(root) if owner_id in wanted]


def existing_report_dirs(record_ids: Iterable[int]) -> list[str]:
    """执行记录名下的报告目录（html + allure 两支，都按 ``record-N`` 命名）。"""
    ids = list(record_ids)
    return dirs_for("html", ids) + dirs_for("allure", ids)


def existing_perf_dirs(result_ids: Iterable[int]) -> list[str]:
    """压测结果名下的报告目录（``result-N``）。"""
    return dirs_for("perf", result_ids)


def orphan_report_dirs(
    live_record_ids: Iterable[int], live_perf_ids: Iterable[int]
) -> list[str]:
    """没有主人的报告目录（纯函数，便于直接测）。

    ``live_record_ids`` / ``live_perf_ids`` 是**库里当下还在**的 id。不在其中的目录
    就是历史遗留——可能是删记录时清盘失败（文件被占用）、也可能是删除路径还没补全
    perf 那一支时留下的。
    """
    live = {
        "execution_records": set(live_record_ids),
        "perf_results": set(live_perf_ids),
    }
    found: list[str] = []
    for root in REPORT_ROOTS:
        for owner_id, path in iter_report_dirs(root):
            if owner_id not in live[root.owner]:
                found.append(path)
    return found


def remove_dirs(paths: Iterable[str]) -> int:
    """删目录，返回**真的删掉了**的个数。删不掉不抛：卡在一个被占用的目录上，
    比留下它更糟（与 `project_purge.purge_disk` 同一纪律）。"""
    removed = 0
    for path in paths:
        if not os.path.isdir(path):
            continue
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.isdir(path):
            removed += 1
    return removed


async def sweep_orphan_report_dirs(db: AsyncSession) -> dict[str, int]:
    """扫掉 ``reports_output`` 下所有无主的报告目录，按族返回删除数。

    **只清磁盘、不动数据库**：这里的判据完全来自"库里还有没有这个 id"，
    没有需要修的库行（报告行/通知的孤儿由 `record_purge.purge_orphans` 管）。

    与 `record_purge.purge_orphans` 的分工是一条清晰的线：
    **库里的孤儿在那边清，盘上的孤儿在这边清**。两边都需要，因为它们的产生原因不同——
    库行孤儿来自"删父行没级联"（外键是关的），盘上孤儿来自"删除路径漏了一支"。
    """
    live_records = set((await db.execute(select(ExecutionRecord.id))).scalars().all())
    live_results = set((await db.execute(select(PerfResult.id))).scalars().all())

    counts: dict[str, int] = {}
    for root in REPORT_ROOTS:
        doomed = [
            path
            for owner_id, path in iter_report_dirs(root)
            if owner_id
            not in (live_records if root.owner == "execution_records" else live_results)
        ]
        counts[root.key] = remove_dirs(doomed)
    return counts
