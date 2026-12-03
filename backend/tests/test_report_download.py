"""报告下载 / 打包（§3.14 报告生命周期的最后一段）。

**本组守的不是"能不能下载"，是"下载下来的东西打不打得开"**：

1. 四种报告的产物形态不同（无产物 / 单文件 / 一整棵目录），下载语义必须跟着形态分。
   allure 单文件下载要**明确拒绝**并点名去打包——给一个永远转圈的 index.html，比
   "不能下载"更坏（人以为自己拿到了报告）。
2. `builtin` / `native_html` 的截图是 `/uploads/...` 相对 URL，离线包必须把图一并带走
   **并改写引用**；带不走的那些要**保持原样 + 报数**，不许改成同样打不开的相对路径
   （那是把"图没了"伪装成"路径写错了"）。
3. 产物在库里登记着而磁盘上没了时，**不许**回一个只装着摘要的 zip 说"下载成功"。
4. `report_path` 是一列普通 TEXT，越界形态（`..` / 报告根之外）一律拒，不静默读盘。

磁盘隔离照 `test_report_delete_cleanup.py` 的老规矩：autouse 的 `monkeypatch.chdir(tmp_path)`
把 `reports_output/*` 两个相对根挪进 tmp，并把 `settings.UPLOAD_DIR` 也指到 tmp——
否则跑一次测试就会往开发机真实的 uploads/ 与报告目录里写东西。
"""
from __future__ import annotations

import io
import json
import os
import zipfile

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1.reports import download_report, package_report
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import Base
from app.models.execution import ExecutionRecord, TestReport
from app.services import report_package
from app.services.allure import ALLURE_ROOT
from app.services.html_report import HTML_ROOT


@pytest_asyncio.fixture
async def db(tmp_path):
    """文件库而非 :memory:（后者在 aiosqlite 下走 StaticPool，事务隔离是假的）。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reports.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_disk(tmp_path, monkeypatch):
    """把工作目录与上传目录一起挪进 tmp。**autouse 是刻意的**（漏一个就打真目录）。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    return tmp_path


# ---- 造数辅助 -------------------------------------------------------------

def _write(path: str, content: str) -> str:
    # `or "."`：写 cwd 下的裸文件名时 dirname 是空串，`os.makedirs("")` 会抛 FileNotFoundError
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def _write_bytes(path: str, content: bytes) -> str:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return path


async def _mk_record(db, name: str = "执行 1 个用例") -> ExecutionRecord:
    rec = ExecutionRecord(project_id=1, name=name, target_id=1)
    db.add(rec)
    await db.flush()
    return rec


async def _mk_report(db, record_id: int, report_type: str, report_path=None, summary=None) -> TestReport:
    rep = TestReport(
        record_id=record_id,
        report_type=report_type,
        report_path=report_path,
        summary=json.dumps(summary, ensure_ascii=False) if summary is not None else None,
    )
    db.add(rep)
    await db.flush()
    return rep


def _zip_names(body: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return zf.namelist()


def _zip_text(body: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        return zf.read(name).decode("utf-8")


# ---- /download：按产物形态分档 ---------------------------------------------

async def test_json_report_exports_summary(db):
    """json 报告没有磁盘产物，下载 = 把库里的摘要现导出成 .json。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "json", summary={"pass_rate": 87.5, "name": "冒烟"})
    await db.commit()

    resp = await download_report(report_id=rep.id, _=None, db=db)

    assert resp.media_type == "application/json"
    body = json.loads(resp.body.decode("utf-8"))
    assert body["pass_rate"] == 87.5
    cd = resp.headers["content-disposition"]
    assert "attachment" in cd
    # 文件名必须是纯 ASCII：报告名是中文，拼进去要么被截断要么得跟 RFC 5987 纠缠
    assert cd.encode("ascii")
    assert f"prism-report-{rep.id}-record-{rec.id}-json.json" in cd


async def test_native_html_download_returns_the_single_file(db):
    """单文件 HTML 报告：原样回那个文件，且是 attachment（不是在浏览器里打开）。"""
    rec = await _mk_record(db)
    path = _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"), "<html>报告</html>")
    rep = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    await db.commit()

    resp = await download_report(report_id=rep.id, _=None, db=db)

    assert os.path.abspath(str(resp.path)) == os.path.abspath(path)
    assert resp.headers["content-disposition"].startswith("attachment")
    assert resp.filename.endswith(".html")


async def test_old_html_download_inlines_legacy_screenshot_urls(db):
    rec = await _mk_record(db)
    screenshot_dir = os.path.join(settings.UPLOAD_DIR, "ui-screenshots")
    os.makedirs(screenshot_dir, exist_ok=True)
    with open(os.path.join(screenshot_dir, "legacy.png"), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\nlegacy")
    path = _write(
        os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"),
        "<html><img src='/uploads/ui-screenshots/legacy.png'></html>",
    )
    rep = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    await db.commit()

    resp = await download_report(report_id=rep.id, _=None, db=db)

    assert resp.body.startswith(b"<html>")
    assert b"data:image/png;base64," in resp.body
    assert b"/uploads/ui-screenshots/" not in resp.body
    assert resp.headers["content-disposition"].startswith("attachment")
    assert os.path.isfile(path)


async def test_allure_download_refused_and_names_the_package_route(db):
    """allure 单文件下载**必须拒绝**，且话术要点名「打包下载」——不能只说"不支持"。"""
    rec = await _mk_record(db)
    _write(os.path.join(ALLURE_ROOT, f"record-{rec.id}", "html", "index.html"), "<html>allure</html>")
    rep = await _mk_report(
        db, rec.id, "allure", report_path=f"/allure-reports/record-{rec.id}/html/index.html"
    )
    await db.commit()

    with pytest.raises(BadRequestError) as ei:
        await download_report(report_id=rep.id, _=None, db=db)
    assert "打包" in ei.value.message
    assert "index.html" in ei.value.message


async def test_missing_file_hint_tells_a_different_next_step_per_type(db):
    """文件没了要按类型给下一步：原生报告可重画，执行期产物只能重跑。

    合成一句「报告文件丢失」的话，人分不出该点哪个按钮——这正是 §5.27 那条纪律。
    """
    rec = await _mk_record(db)
    native = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    xhtml = await _mk_report(
        db, rec.id, "xhtml", report_path=f"/html-reports/record-{rec.id}/report.html"
    )
    await db.commit()

    with pytest.raises(NotFoundError) as native_err:
        await download_report(report_id=native.id, _=None, db=db)
    with pytest.raises(NotFoundError) as xhtml_err:
        await download_report(report_id=xhtml.id, _=None, db=db)

    assert "生成 HTML 报告" in native_err.value.message
    assert "workers=1" in xhtml_err.value.message
    assert native_err.value.message != xhtml_err.value.message


async def test_report_without_path_is_not_reported_as_lost_file(db):
    """没登记路径 ≠ 文件丢了：前者要重新生成，后者要重跑，话术不能混。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "native_html", report_path=None)
    await db.commit()

    with pytest.raises(NotFoundError) as ei:
        await download_report(report_id=rep.id, _=None, db=db)
    assert "report_path 为空" in ei.value.message


async def test_unknown_report_type_lists_the_downloadable_types(db):
    """`POST /generate` 的 report_type 没有白名单，下载侧遇到生僻值要列出认的类型。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "weird_type")
    await db.commit()

    with pytest.raises(BadRequestError) as ei:
        await download_report(report_id=rep.id, _=None, db=db)
    assert "native_html" in ei.value.message


async def test_missing_report_row_is_404(db):
    with pytest.raises(NotFoundError):
        await download_report(report_id=9999, _=None, db=db)


# ---- report_path 越界：两种形态都要拒 --------------------------------------

async def test_traversal_report_path_is_refused(db):
    """`/html-reports/../../etc/passwd` 走 safe_join，抛 400 而不是读盘。"""
    rec = await _mk_record(db)
    rep = await _mk_report(
        db, rec.id, "native_html", report_path="/html-reports/../../secret.txt"
    )
    await db.commit()
    _write(os.path.join("secret.txt"), "TOP-SECRET")

    with pytest.raises(BadRequestError) as ei:
        await download_report(report_id=rep.id, _=None, db=db)
    assert "非法文件路径" in ei.value.message


async def test_absolute_path_outside_report_roots_is_refused(db):
    """报告根之外的绝对路径（改库/未来新写入点塞进来的）一律拒，且说清是路径形态问题。"""
    rec = await _mk_record(db)
    outside = _write(str(os.path.join(str(os.getcwd()), "outside.html")), "<html>x</html>")
    rep = await _mk_report(db, rec.id, "native_html", report_path=outside)
    await db.commit()

    with pytest.raises(BadRequestError) as ei:
        await download_report(report_id=rep.id, _=None, db=db)
    assert "报告根目录内" in ei.value.message


# ---- /package：离线包 -------------------------------------------------------

async def test_package_localizes_screenshots_and_rewrites_refs(db):
    """截图一并带走 + 就地改写；带不走的**保持原样**并报数。

    同一张图被 `<a href>` 与 `<img src>` 各引一次，包里只许存一份。
    """
    rec = await _mk_record(db)
    _write_bytes(
        os.path.join(settings.UPLOAD_DIR, "ui-screenshots", "shot_1.png"), b"\x89PNG-fake"
    )
    html = (
        "<html><body>"
        "<a href='/uploads/ui-screenshots/shot_1.png'>"
        "<img src='/uploads/ui-screenshots/shot_1.png'></a>"
        "<img src='/uploads/ui-screenshots/gone.png'>"
        "</body></html>"
    )
    _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"), html)
    rep = await _mk_report(
        db,
        rec.id,
        "native_html",
        report_path=f"/html-reports/record-{rec.id}/native.html",
        summary={"pass_rate": 100},
    )
    await db.commit()

    resp = await package_report(report_id=rep.id, _=None, db=db)

    assert resp.media_type == "application/zip"
    names = _zip_names(resp.body)
    assert "native.html" in names
    assert "assets/uploads/ui-screenshots/shot_1.png" in names
    assert report_package.SUMMARY_NAME in names
    assert report_package.README_NAME in names
    assert names.count("assets/uploads/ui-screenshots/shot_1.png") == 1

    packed = _zip_text(resp.body, "native.html")
    assert packed.count("assets/uploads/ui-screenshots/shot_1.png") == 2
    # 引号锚住：改写后的 “assets/uploads/x” 本身就含“/uploads/x”子串，不锚引号这条必红
    assert "='/uploads/ui-screenshots/shot_1.png'" not in packed
    # 带不走的那张：原样留着（改成包内相对路径等于把「图没了」伪装成「路径写错了」）
    assert "src='/uploads/ui-screenshots/gone.png'" in packed

    assert resp.headers["x-prism-shots-copied"] == "1"
    assert int(resp.headers["x-prism-shots-missing"]) >= 1
    readme = _zip_text(resp.body, report_package.README_NAME)
    assert "本地化 1 张" in readme
    assert "未能随包带走" in readme
    assert json.loads(_zip_text(resp.body, report_package.SUMMARY_NAME))["pass_rate"] == 100


async def test_package_does_not_follow_traversal_reference(db):
    """HTML 里出现 `/uploads/../../x`：不收进包、不改写引用（zip-slip 反向的同一道闸）。"""
    rec = await _mk_record(db)
    _write(os.path.join("secret.txt"), "TOP-SECRET")
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    html = "<html><img src='/uploads/../../secret.txt'></html>"
    _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"), html)
    rep = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    await db.commit()

    resp = await package_report(report_id=rep.id, _=None, db=db)

    names = _zip_names(resp.body)
    assert not [n for n in names if "secret" in n]
    packed = _zip_text(resp.body, "native.html")
    assert "src='/uploads/../../secret.txt'" in packed
    assert "TOP-SECRET" not in packed


async def test_selfcontained_xhtml_is_packed_byte_identical(db):
    """xhtml 是 `--self-contained-html` 单文件（截图已是 data: URI）：一个字节都不许动。"""
    rec = await _mk_record(db)
    html = "<html><img src='data:image/png;base64,QUJD'></html>"
    _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "report.html"), html)
    rep = await _mk_report(
        db, rec.id, "xhtml", report_path=f"/html-reports/record-{rec.id}/report.html"
    )
    await db.commit()

    resp = await package_report(report_id=rep.id, _=None, db=db)

    assert _zip_text(resp.body, "report.html") == html
    assert not [n for n in _zip_names(resp.body) if n.startswith("assets/")]
    assert resp.headers["x-prism-shots-copied"] == "0"


async def test_allure_package_keeps_the_whole_tree(db):
    """allure 打包 = 整棵目录树（相对层级不变），入口是 index.html。

    顺带钉住包内固定文件的 `prism-` 前缀：allure 自己就有 `widgets/summary.json`，
    没有前缀的话哪天挪到根上就撞名，解压后人打开的可能是我们写的那份。
    """
    rec = await _mk_record(db)
    base = os.path.join(ALLURE_ROOT, f"record-{rec.id}", "html")
    _write(os.path.join(base, "index.html"), "<html>allure</html>")
    _write(os.path.join(base, "app.js"), "console.log(1)")
    _write(os.path.join(base, "widgets", "summary.json"), '{"a":1}')
    rep = await _mk_report(
        db, rec.id, "allure", report_path=f"/allure-reports/record-{rec.id}/html/index.html"
    )
    await db.commit()

    # 报告行落库的是 index.html（单文件形态），打包要拿到的是它所在的整棵树
    resp = await package_report(report_id=rep.id, _=None, db=db)
    names = _zip_names(resp.body)
    assert "index.html" in names
    assert report_package.SUMMARY_NAME in names
    assert "widgets/summary.json" in names  # 与 prism-summary.json 并存、不互相覆盖
    readme = _zip_text(resp.body, report_package.README_NAME)
    assert "整目录" in readme


async def test_allure_results_dir_form_is_packed(db):
    """allure 没出 HTML 时落库的是磁盘相对路径（results_dir），这形态也要认。"""
    rec = await _mk_record(db)
    results = os.path.join(ALLURE_ROOT, f"record-{rec.id}", "results")
    _write(os.path.join(results, "abc-result.json"), '{"name":"t"}')
    rep = await _mk_report(db, rec.id, "allure", report_path=results.replace(os.sep, "/"))
    await db.commit()

    resp = await package_report(report_id=rep.id, _=None, db=db)

    assert "abc-result.json" in _zip_names(resp.body)
    assert resp.headers["x-prism-package-entry"] == ""  # 这份没有 index.html，不许谎报入口


async def test_package_refuses_when_artifact_is_gone(db):
    """登记着产物而磁盘上没了：**不给只装摘要的 zip**（那是拿"下载成功"盖住"报告没了"）。"""
    rec = await _mk_record(db)
    rep = await _mk_report(
        db,
        rec.id,
        "native_html",
        report_path=f"/html-reports/record-{rec.id}/native.html",
        summary={"pass_rate": 100},
    )
    await db.commit()

    with pytest.raises(NotFoundError):
        await package_report(report_id=rep.id, _=None, db=db)


async def test_package_of_json_report_is_summary_plus_readme(db):
    """json 报告本来就没有产物：打包只有摘要 + 说明，且说明里如实写明这一点。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "json", summary={"pass_rate": 50})
    await db.commit()

    resp = await package_report(report_id=rep.id, _=None, db=db)

    names = sorted(_zip_names(resp.body))
    assert names == sorted([report_package.SUMMARY_NAME, report_package.README_NAME])
    assert "没有 HTML 产物" in _zip_text(resp.body, report_package.README_NAME)


async def test_package_asset_bytes_count_toward_limit(db, monkeypatch):
    rec = await _mk_record(db)
    asset = os.path.join(settings.UPLOAD_DIR, "ui-screenshots", "large.png")
    _write_bytes(asset, b"x" * 2048)
    html = f"<img src='{report_package._UPLOAD_PREFIX}/ui-screenshots/large.png'>"
    _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"), html)
    rep = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    await db.commit()
    monkeypatch.setattr(report_package, "MAX_PACKAGE_BYTES", 1024)
    assert os.path.isfile(asset), asset

    resp = await package_report(report_id=rep.id, _=None, db=db)

    assert "assets/uploads/ui-screenshots/large.png" not in _zip_names(resp.body)
    assert _zip_text(resp.body, "native.html") == html
    assert resp.headers["x-prism-shots-missing"] == "1"


async def test_oversized_artifact_is_refused_before_zipping(db, monkeypatch):
    """体积超限先按文件大小求和判定，不许压完再说"太大了"（那已吃掉一份内存）。"""
    rec = await _mk_record(db)
    _write(os.path.join(HTML_ROOT, f"record-{rec.id}", "native.html"), "x" * 4096)
    rep = await _mk_report(
        db, rec.id, "native_html", report_path=f"/html-reports/record-{rec.id}/native.html"
    )
    await db.commit()
    monkeypatch.setattr(report_package, "MAX_PACKAGE_BYTES", 1024)

    with pytest.raises(BadRequestError) as ei:
        await package_report(report_id=rep.id, _=None, db=db)
    assert "打包上限" in ei.value.message

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
