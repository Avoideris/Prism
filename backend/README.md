# AutoTest Platform (ATP) 后端

FastAPI + SQLAlchemy 2.0 (async) + Alembic + Celery + Redis

---

## 技术栈

| 组件 | 版本 | 用途 |
|------|------|------|
| FastAPI | 0.110+ | Web 框架 |
| SQLAlchemy | 2.0+ | 异步 ORM |
| Alembic | 1.13+ | 数据库迁移 |
| Celery | 5.3+ | 异步任务队列 |
| Redis | 5.0+ | 缓存 + 消息代理 |
| pytest | 8.1+ | 测试框架 |
| Playwright | 1.42+ | UI 自动化 |
| Locust | 2.24+ | 性能测试 |

---

## 快速开始

### 1. 环境准备

```bash
# Python 3.10+
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 安装依赖
pip install -r requirements.txt

# 复制配置模板
cp .env.example .env
# 编辑 .env，填写 MySQL / Redis 连接信息和 SECRET_KEY
```

### 2. 数据库初始化

```bash
# 生成首个迁移（已有 models）
alembic revision --autogenerate -m "init tables"

# 执行迁移
alembic upgrade head
```

### 3. 启动服务

```bash
# 启动 API 服务（开发模式）
uvicorn app.main:app --reload --host 0.0.0.0 --port 3088

# 启动 Celery Worker（另一终端）
celery -A app.celery_app worker --loglevel=info
```

### 4. 访问

- API 文档：http://localhost:3088/docs
- Health Check：http://localhost:3088/health

---

## 项目结构

```
backend/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI 应用入口
│   ├── config.py            # 配置管理
│   ├── database.py          # 数据库连接
│   ├── celery_app.py        # Celery 配置
│   ├── core/                # 核心基础设施
│   │   ├── security.py      # JWT / 密码哈希
│   │   ├── exceptions.py    # 自定义异常
│   │   └── response.py      # 统一响应体
│   ├── models/              # SQLAlchemy 模型
│   │   ├── system.py        # 用户/角色
│   │   ├── project.py       # 项目/环境
│   │   ├── testdesign.py    # 接口/元素/用例
│   │   ├── execution.py     # 执行记录/报告
│   │   └── ai.py            # AI 生态
│   ├── schemas/             # Pydantic 验证
│   ├── api/v1/              # API 路由
│   │   ├── auth.py          # 认证登录
│   │   └── projects.py      # 项目管理
│   ├── services/            # 业务逻辑
│   │   └── importer.py      # 接口导入解析
│   └── runner/              # 执行引擎
│       └── api_runner.py    # pytest 用例执行
├── alembic/                 # 数据库迁移
│   ├── versions/
│   └── env.py
├── tests/                   # 单元测试
├── requirements.txt
├── alembic.ini
└── .env.example
```

---

## 核心功能

### 认证与授权
- JWT Bearer 认证
- RBAC 权限模型
- 用户/角色管理

### 项目配置
- 项目/环境/变量/数据库连接 CRUD
- 多数据库方言支持（MySQL/达梦/人大金仓）

### 测试设计
- 接口管理（树结构 + 导入：cURL/OpenAPI/Postman）
- 元素管理（页面 → 元素，UI 定位器中心化）
- 用例管理（断言/提取器/前置条件/脚本库）
- 用例套件

### 测试执行
- Celery 异步执行调度
- pytest/Playwright/Locust Runner（子进程隔离）
- Allure 报告集成
- 执行记录与实时日志（SSE）
- CI 触发（Webhook）
- 通知（邮件/钉钉/飞书）

### AI 生态（框架）
- 大模型配置（OpenAI/Claude/DeepSeek）
- AI 对话（流式 SSE）
- 知识库（向量检索 RAG）
- Skills 市场
- Skills 产物库

---

## 开发指南

### 添加新 API 路由

1. 在 `app/schemas/` 创建 Pydantic 验证模型
2. 在 `app/api/v1/` 创建路由文件
3. 在 `app/main.py` 注册路由

```python
from app.api.v1 import my_module
app.include_router(my_module.router, prefix=settings.API_V1_PREFIX)
```

### 数据库迁移

```bash
# 修改 models 后生成迁移
alembic revision --autogenerate -m "add xxx table"

# 应用迁移
alembic upgrade head

# 回滚
alembic downgrade -1
```

### 运行测试

```bash
pytest tests/ -v
```

---

## 部署（生产）

### Docker Compose

```yaml
version: '3.8'
services:
  api:
    build: .
    command: uvicorn app.main:app --host 0.0.0.0 --port 3088
    ports: ["3088:3088"]
    env_file: .env
    depends_on: [db, redis]
  
  worker:
    build: .
    command: celery -A app.celery_app worker --loglevel=info
    env_file: .env
    depends_on: [redis]
  
  db:
    image: mysql:8.0
    environment:
      MYSQL_ROOT_PASSWORD: root
      MYSQL_DATABASE: atp
  
  redis:
    image: redis:7-alpine
```

### 环境变量（生产）

```bash
DEBUG=false
SECRET_KEY=<生成 64 位随机密钥>
DATABASE_URL=mysql+aiomysql://user:pass@db:3306/atp?charset=utf8mb4
REDIS_URL=redis://redis:6379/0
```

---

## 贡献指南

1. 遵循 PEP 8 代码风格
2. 所有公开 API 需有 docstring
3. 新功能必须包含单元测试
4. 提交前运行 `pytest` 确保通过

---

## 许可证

MIT
