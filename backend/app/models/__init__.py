"""汇总导入所有模型，确保 SQLAlchemy metadata 注册完整（供 Alembic autogenerate）。"""
from app.models.system import User, Role, user_role, Menu  # noqa: F401
from app.models.project import (  # noqa: F401
    Project,
    Environment,
    Variable,
    DBConnection,
)
from app.models.testdesign import (  # noqa: F401
    ApiModule,
    Api,
    ElementPage,
    Element,
    TestScript,
    TestCase,
    Suite,
    SuiteItem,
)
from app.models.execution import (  # noqa: F401
    ExecutionRecord,
    TestReport,
    PerfPlan,
    PerfThreadGroup,
    PerfResult,
    NotifyConfig,
    CiTrigger,
)
from app.models.ai import (  # noqa: F401
    LLMConfig,
    ChatSession,
    ChatMessage,
    KnowledgeBase,
    KBDocument,
    KBChunk,
    Skill,
    SkillArtifact,
)

__all__ = [
    "User", "Role", "user_role", "Menu",
    "Project", "Environment", "Variable", "DBConnection",
    "ApiModule", "Api", "ElementPage", "Element", "TestScript",
    "TestCase", "Suite", "SuiteItem",
    "ExecutionRecord", "TestReport", "PerfPlan", "PerfThreadGroup",
    "PerfResult", "NotifyConfig", "CiTrigger",
    "LLMConfig", "ChatSession", "ChatMessage", "KnowledgeBase",
    "KBDocument", "KBChunk", "Skill", "SkillArtifact",
]
