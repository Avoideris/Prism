# Task 2 审查：新增用例详情接口 GET /design/cases/{case_id}

## 裁定

```
SPEC: ✅
质量: Approved
```

## 逐条核对（brief 验收点 vs diff/现状）

| brief 验收点 | 结果 | 证据 |
|---|---|---|
| 新增 `GET /design/cases/{case_id}` → `CaseOut`（裸对象，非 `{code,data}` 包装） | ✅ | `testdesign.py:287` `@router.get("/cases/{case_id}", response_model=CaseOut)`，函数末尾 `return case`（裸 ORM 对象，由 `response_model` 序列化为 `CaseOut`） |
| 函数体约 12 行：`db.get(TestCase, case_id)` → 不存在抛 `NotFoundError("用例不存在")` → 返回 case | ✅ | `testdesign.py:287-297`，逐字符合 brief 第 19–29 行样板；含装饰器+签名+docstring+空体共 11 行，函数主体 4 行 |
| 放在 `list_cases` 之后、`@router.post("/cases")` 之前 | ✅ | `list_cases` 结尾在 `testdesign.py:284`，新函数 287–297，`@router.post("/cases"...)` 在 300 |
| 无新增 import | ✅ | diff 仅含插入块，无 import 改动；已核对顶部 `testdesign.py:5-23`：`Depends`、`AsyncSession`、`get_current_user_dep`、`NotFoundError`、`get_db`、`User`、`TestCase`、`CaseOut` 均已导入 |
| `response_model=CaseOut` 在位 | ✅ | `testdesign.py:287` |
| `get_current_user_dep` 鉴权依赖在位（登录态保护） | ✅ | `testdesign.py:290` `_: User = Depends(get_current_user_dep)` |
| 路由顺序：`/cases/{case_id}` 不与其它路径段冲突 | ✅ | 同 router 下 cases 路由共 5 条（`:269/:287/:300/:314/:332`），仅 1 个 `GET /cases/{case_id}`；首段 `/cases` 与 `/modules`、`/apis`、`/scripts` 不同，无吞噬 |
| 不写集成测试；现有 13 个 pytest 仍全过 | ✅ | diff 无测试改动；报告 Step 3 输出 13 passed（无法从 diff 复核，但 diff 未触碰 tests/，与「不写集成测试」决策一致） |

## 发现

（无）

无多余改动、无误删、未动到其它函数（`list_cases`/`create_case` 均保持原样，diff 仅 +12 行、0 删除）。`CaseOut` 在 `schemas/testdesign.py:82` 定义且 `class Config: from_attributes = True`（`:100-101`），故 `return case`（ORM 对象）会被 Pydantic 正确序列化为裸 `CaseOut`，符合「裸对象、非 `{code,data}` 包装」要求。YAGNI 原则满足：仅插入 brief 指定的 12 行，无额外抽象。

## ⚠️ Cannot verify from diff

- 路由真实注册顺序在实际启动时是否如静态分析所示——报告 Step 2 已自行启动后端打印 routes 列出 `GET /api/v1/design/cases/{case_id}`，但此为执行者自报，审查者仅看 diff 不可复核（diff 仅含源码插入，不含运行输出）。
- `get_current_user_dep` 鉴权在请求时是否真正拦截未授权访问——需运行期触发 401 才能确认，静态 diff 不可验证。
- 13 个 pytest 是否仍全过——diff 不含测试，无法从 diff 复核；报告自报 PASS，需信任或独立重跑。

## 结论

可进入下一任务。spec 全点满足、代码质量合格、改动范围克制无越界。
