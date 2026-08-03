## Task 2: 新增用例详情接口

**Files:**
- Modify: `backend/app/api/v1/testdesign.py`（在 `list_cases` 之后、`create_case` 之前插入）

**Interfaces:**
- Consumes: 无
- Produces: `GET /api/v1/design/cases/{case_id}` → `CaseOut`（裸对象，非 `{code,data}` 包装体）。Task 5 的 `useCase` hook 依赖此端点。

**背景：** 后端现有 `GET /design/cases`（列表）、`POST`、`PUT/{id}`、`DELETE/{id}`，唯独缺单条查询。详情页要支持刷新和分享 URL，必须有它。

**路由顺序说明：** FastAPI 按注册顺序匹配。`/cases/{case_id}` 与同文件的 `/cases`、`/scripts`、`/apis`、`/modules` 路径段不同，不存在吞噬问题。但**必须放在 `@router.get("/cases")` 之后**以保持代码可读性（列表在前、详情在后）。

- [ ] **Step 1: 实现**

在 `backend/app/api/v1/testdesign.py` 中，找到 `list_cases` 函数结尾（`return result.scalars().all()`）与 `@router.post("/cases", response_model=CaseOut)` 之间，插入：

```python
@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用例详情（供详情页加载）。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    return case
```

无需新增 import——`TestCase`、`CaseOut`、`NotFoundError`、`get_current_user_dep`、`get_db`、`Depends`、`AsyncSession` 在该文件顶部均已导入。

- [ ] **Step 2: 启动后端验证端点存在**

```bash
cd "F:/new_ai/backend" && python -c "
from app.main import app
routes = [f'{list(r.methods)[0]:6} {r.path}' for r in app.routes if hasattr(r, 'methods') and 'cases' in r.path]
print('\n'.join(sorted(routes)))
"
```

预期输出含：`GET    /api/v1/design/cases/{case_id}`

- [ ] **Step 3: 确认现有测试未受影响**

```bash
cd "F:/new_ai/backend" && python -m pytest tests/ -v
```

预期：全部 PASS。

⚠️ 按设计文档决策，本端点**不写集成测试**——现有 `tests/` 无 API 层基建（无 httpx AsyncClient fixture、无 DB fixture），为单个 12 行端点搭一套基建不成比例。

- [ ] **Step 4: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add backend/app/api/v1/testdesign.py && git commit -m "feat(api): 新增用例详情接口 GET /design/cases/{id}"
```

---

