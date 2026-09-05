"""浏览器自带录制器（DevTools Recorder）JSON 导入的转换语义单测。

**为什么能纯文本测**：转换器只做「JSON → pytest 文本」，不起浏览器、不碰数据库。
断言分两层：一层看生成的文本，一层把文本喂给 `parse_codegen_script`，确认下游真的
能把它翻成步骤——只看文本会漏掉「生成了 parser 不认的写法」这类错。

锁定的语义（每条都对应一个错了不会立刻报错的坑）：

1. 选择器优先级 css > xpath > text：css 落进元素管理后用户看得懂、改得动。
2. 只录到 aria/pierce 的步骤必须**跳过并报 warning**：这两种不是 Playwright 的公开
   选择器引擎，硬生成会得到一条永远跑不起来的脚本。
3. `change` 命中 select 元素时走 `select_option`：对 `<select>` 调 `fill()` 直接抛错。
4. `keyDown` 只保留特殊键：普通字符键与 `change` 的整串 value 重复，会把内容打两遍。
5. 选择器里的引号、反斜杠、中文必须转义成合法 Python 字面量——那是可执行文本。
6. 整份内容不可用时抛 `RecorderImportError`（调用方转 400），单步翻不了只记 warning。
"""
from __future__ import annotations

import ast
import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.testdesign import RecorderImportIn, import_recorder_json
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.project import Project
from app.models.testdesign import Element, TestCase, TestScript
from app.services.codegen_parser import parse_codegen_script
from app.services.local_recording import MAX_SCRIPT_BYTES
from app.services.recorder_import import RecorderImportError, convert_recorder_json

LOGIN_RECORDING = {
    "title": "登录并进入用例管理",
    "steps": [
        {"type": "setViewport", "width": 1512, "height": 823, "deviceScaleFactor": 1},
        {"type": "navigate", "url": "http://127.0.0.1:3066/login"},
        {
            "type": "click",
            "target": "main",
            "selectors": [["aria/用户名"], ["#username"], ['xpath///*[@id="username"]'], ["text/用户名"]],
        },
        {
            "type": "change",
            "value": "admin",
            "selectors": [["aria/用户名"], ["#username"]],
        },
        {
            "type": "change",
            "value": "admin123",
            "selectors": [["#password"]],
        },
        {"type": "keyDown", "key": "Enter", "selectors": [["#password"]]},
        {"type": "keyUp", "key": "Enter", "selectors": [["#password"]]},
    ],
}


def test_典型登录录制_翻成可解析脚本():
    result = convert_recorder_json(LOGIN_RECORDING)

    assert result.title == "登录并进入用例管理"
    assert result.url == "http://127.0.0.1:3066/login"
    assert result.warnings == []
    # 生成的文本本身必须是合法 Python（脚本会留档、也可能被当 pytest 跑）
    ast.parse(result.script)
    assert 'page.set_viewport_size({"width": 1512, "height": 823})' in result.script

    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "click", "fill", "fill", "press"]
    assert [s.value for s in parsed.steps] == [
        "http://127.0.0.1:3066/login",
        "",
        "admin",
        "admin123",
        "Enter",
    ]
    # 优先级：同一个元素给了 aria / css / xpath / text 四套，必须落 css
    locators = [s.locator for s in parsed.steps if s.locator]
    assert [(l.locator_type, l.locator_value) for l in locators] == [
        ("css", "#username"),
        ("css", "#username"),
        ("css", "#password"),
        ("css", "#password"),
    ]
    # set_viewport_size 是骨架、不该变成步骤；解析器静默跳过，不该冒出 warning
    assert parsed.warnings == []


def test_只有xpath候选时补前缀并落成xpath元素():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://example.com/"},
                {"type": "click", "selectors": [["xpath///button[1]"]]},
                {"type": "click", "selectors": [["xpath/(//button)[2]"]]},
                {"type": "click", "selectors": [["xpath/div/span"]]},
            ]
        }
    )
    parsed = parse_codegen_script(result.script)
    kinds = [(s.locator.locator_type, s.locator.locator_value) for s in parsed.steps if s.locator]
    assert kinds == [
        ("xpath", "//button[1]"),
        ("xpath", "(//button)[2]"),
        # 相对路径不以 // 开头，必须补 xpath= 前缀，否则会被当 css 落库
        ("xpath", "xpath=div/span"),
    ]


def test_只有text候选时走text引擎():
    result = convert_recorder_json(
        {"steps": [{"type": "navigate", "url": "https://e.com/"}, {"type": "click", "selectors": [["text/立即登录"]]}]}
    )
    assert 'page.click("text=立即登录")' in result.script
    assert result.warnings == []


def test_只录到aria或pierce的步骤跳过并报warning():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "click", "selectors": [["aria/提交"], ["pierce/#inner"]]},
            ]
        }
    )
    assert "page.click" not in result.script
    assert result.action_count == 1  # 只剩 goto
    assert len(result.warnings) == 1
    assert "aria/pierce" in result.warnings[0] and "第 2 步" in result.warnings[0]


def test_select元素改用select_option():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "change", "value": "shanghai", "selectors": [["#form > select#city"]]},
                {"type": "change", "value": "guangzhou", "selectors": [['select[name="area"]']]},
                {"type": "change", "value": "别误伤", "selectors": [["#selection-box"]]},
            ]
        }
    )
    assert 'page.select_option("#form > select#city", "shanghai")' in result.script
    assert 'page.select_option("select[name=\\"area\\"]", "guangzhou")' in result.script
    # #selection-box 里出现了 select 子串但不是标签，不能被启发式误伤
    assert 'page.fill("#selection-box", "别误伤")' in result.script

    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "select_option", "select_option", "fill"]


def test_普通字符键不成步骤_特殊键无定位器时按在body上():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "keyDown", "key": "a", "selectors": [["#kw"]]},
                {"type": "keyUp", "key": "a", "selectors": [["#kw"]]},
                {"type": "keyDown", "key": "Escape"},
            ]
        }
    )
    assert '"a"' not in result.script
    assert 'page.press("body", "Escape")' in result.script
    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "press"]


def test_waitForElement变断言可见():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "waitForElement", "selectors": [["#toast"]], "count": 1},
            ]
        }
    )
    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "expect_visible"]


def test_不支持的步骤类型留注释并报warning():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "scroll", "x": 0, "y": 400},
                {"type": "customStep", "name": "doSomething"},
                {"type": "click", "selectors": [["#ok"]]},
                {"type": "close"},
            ]
        }
    )
    # 不认识的步骤不能拖累后面的步骤
    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "click"]
    assert len(result.warnings) == 2
    assert any("scroll" in w for w in result.warnings)
    assert any("customStep" in w for w in result.warnings)
    # 注释留在脚本里，用户能看出哪几步没进来；注释不影响 ast 解析
    assert "# 未转换的录制步骤：scroll" in result.script


def test_多段定位器串联并报warning():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "click", "selectors": [["#host", "#shadow-btn"]]},
            ]
        }
    )
    assert 'page.click("#host >> #shadow-btn")' in result.script
    assert len(result.warnings) == 1
    assert "iframe" in result.warnings[0]


def test_选择器带引号和反斜杠不会拼出坏脚本():
    nasty = 'input[placeholder="他说\\"你好\\""]'
    result = convert_recorder_json(
        {"steps": [{"type": "navigate", "url": "https://e.com/"}, {"type": "change", "value": 'a"b', "selectors": [[nasty]]}]}
    )
    ast.parse(result.script)  # 拼错引号这里就炸
    parsed = parse_codegen_script(result.script)
    assert parsed.steps[-1].action == "fill"
    assert parsed.steps[-1].value == 'a"b'
    assert parsed.steps[-1].locator.locator_value == nasty


def test_接受字符串与bytes两种入参():
    text = json.dumps(LOGIN_RECORDING, ensure_ascii=False)
    from_str = convert_recorder_json(text)
    from_bytes = convert_recorder_json(text.encode("utf-8"))
    assert from_str.script == from_bytes.script


@pytest.mark.parametrize(
    "raw, keyword",
    [
        ("", "内容为空"),
        ("   ", "内容为空"),
        ("{不是 json", "JSON 解析失败"),
        ("[1, 2, 3]", "顶层应该是对象"),
        ('{"title": "x"}', "没有 steps"),
        ('{"steps": []}', "没有 steps"),
    ],
)
def test_整份内容不可用时抛错(raw, keyword):
    with pytest.raises(RecorderImportError) as exc:
        convert_recorder_json(raw)
    assert keyword in str(exc.value)


def test_只有窗口尺寸和滚动时抛错():
    with pytest.raises(RecorderImportError) as exc:
        convert_recorder_json(
            {"steps": [{"type": "setViewport", "width": 800, "height": 600}, {"type": "scroll", "y": 10}]}
        )
    assert "没有可转换的操作步骤" in str(exc.value)


def test_多次navigate都成步骤_url取第一个():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://a.com/"},
                {"type": "click", "selectors": [["#go"]]},
                {"type": "navigate", "url": "https://b.com/"},
            ]
        }
    )
    assert result.url == "https://a.com/"
    parsed = parse_codegen_script(result.script)
    assert [s.action for s in parsed.steps] == ["goto", "click", "goto"]


def test_右键点击跳过并报warning():
    result = convert_recorder_json(
        {
            "steps": [
                {"type": "navigate", "url": "https://e.com/"},
                {"type": "click", "button": "secondary", "selectors": [["#menu"]]},
            ]
        }
    )
    assert "page.click" not in result.script
    assert len(result.warnings) == 1
    assert "secondary" in result.warnings[0]


# ==================== 导入端点 ====================
#
# 端点这一层只测「转换结果怎么落库」：会不会真建出用例/脚本/元素、warning 有没有合并、
# 输入不可用时是不是 400。浏览器、HTTP 栈都不需要——直接调协程 + 内存 SQLite。


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        s.add(Project(id=1, name="p"))
        await s.flush()
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_导入端点建出用例脚本与元素(session):
    payload = RecorderImportIn(
        project_id=1, recorder_json=json.dumps(LOGIN_RECORDING, ensure_ascii=False)
    )

    resp = await import_recorder_json(payload, db=session)

    assert resp["code"] == 200, resp["message"]
    assert "已导入 5 个录制操作" in resp["message"]
    assert resp["data"]["step_count"] == 5
    assert resp["data"]["warnings"] == []

    case = await session.get(TestCase, resp["data"]["case_id"])
    # 用例名缺省取录制标题；起始地址取第一个 navigate，执行时才有地方可打开
    assert case.name == "登录并进入用例管理"
    assert case.url == "http://127.0.0.1:3066/login"
    assert case.case_type == "ui"
    # 原始脚本必须留档：步骤是解析结果，有出入时用户要能对着原文核
    assert "test_imported_recording" in case.script_source

    script = await session.get(TestScript, resp["data"]["script_id"])
    assert script.name.endswith("（录制脚本）")

    elements = (await session.execute(select(Element))).scalars().all()
    # #username 被 click + fill 用到两次，只该建一个元素
    assert sorted((e.locator_type, e.locator_value) for e in elements) == [
        ("css", "#password"),
        ("css", "#username"),
    ]


@pytest.mark.asyncio
async def test_导入端点用name盖掉录制标题(session):
    payload = RecorderImportIn(
        project_id=1, name="  登录冒烟  ", recorder_json=json.dumps(LOGIN_RECORDING)
    )

    resp = await import_recorder_json(payload, db=session)

    case = await session.get(TestCase, resp["data"]["case_id"])
    assert case.name == "登录冒烟"


@pytest.mark.asyncio
async def test_导入端点合并两段warning(session):
    recording = {
        "title": "带跳过步骤",
        "steps": [
            {"type": "navigate", "url": "https://e.com/"},
            {"type": "scroll", "y": 100},
            {"type": "click", "selectors": [["#ok"]]},
        ],
    }

    resp = await import_recorder_json(
        RecorderImportIn(project_id=1, recorder_json=json.dumps(recording)), db=session
    )

    assert resp["code"] == 200
    # 转换阶段的 warning（scroll 没导进来）必须透出来，否则用户以为整段都导入了
    assert any("scroll" in w for w in resp["data"]["warnings"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw, keyword",
    [
        ("{坏 json", "JSON 解析失败"),
        ('{"steps": []}', "没有 steps"),
        ('{"steps": [{"type": "scroll", "y": 1}]}', "没有可转换的操作步骤"),
    ],
)
async def test_导入端点输入不可用回400(session, raw, keyword):
    resp = await import_recorder_json(RecorderImportIn(project_id=1, recorder_json=raw), db=session)

    assert resp["code"] == 400
    assert keyword in resp["message"]
    # 400 时不该留下半个用例
    assert (await session.execute(select(TestCase))).scalars().all() == []


@pytest.mark.asyncio
async def test_导入端点拦超大文件(session):
    huge = json.dumps({"steps": [{"type": "navigate", "url": "https://e.com/"}]}) + " " * (
        MAX_SCRIPT_BYTES + 1
    )

    resp = await import_recorder_json(
        RecorderImportIn(project_id=1, recorder_json=huge), db=session
    )

    assert resp["code"] == 400
    assert "录制文件太大" in resp["message"]


@pytest.mark.asyncio
async def test_导入端点项目不存在(session):
    with pytest.raises(NotFoundError):
        await import_recorder_json(
            RecorderImportIn(project_id=999, recorder_json=json.dumps(LOGIN_RECORDING)),
            db=session,
        )
