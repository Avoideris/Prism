"""汇总导入所有模型，确保 SQLAlchemy metadata 注册完整（供 Alembic autogenerate）。"""
from app.models.system import User, Role, user_role, Menu  # noqa: F401
from app.models.project import (  # noqa: F401
    Project,
    Environment,
    Variable,
    ParamDataset,
    DBConnection,
)
from app.models.testdesign import (  # noqa: F401
    ApiModule,
    Api,
    ElementPage,
    Element,
    TestScript,
    ApiFixture,
    TestCase,
    Suite,
    SuiteItem,
    RecordingSession,
)
from app.models.execution import (  # noqa: F401
    ExecutionRecord,
    TestReport,
    PerfPlan,
    PerfThreadGroup,
    PerfResult,
    NotifyConfig,
    CiTrigger,
    ScheduleTask,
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
from app.models.notification import Notification  # noqa: F401
from app.models.audit import AuditLog  # noqa: F401

__all__ = [
    "User", "Role", "user_role", "Menu",
    "Project", "Environment", "Variable", "ParamDataset", "DBConnection",
    "ApiModule", "Api", "ElementPage", "Element", "TestScript",
    "ApiFixture", "TestCase", "Suite", "SuiteItem", "RecordingSession",
    "ExecutionRecord", "TestReport", "PerfPlan", "PerfThreadGroup",
    "PerfResult", "NotifyConfig", "CiTrigger", "ScheduleTask",
    "LLMConfig", "ChatSession", "ChatMessage", "KnowledgeBase",
    "KBDocument", "KBChunk", "Skill", "SkillArtifact",
    "Notification",
    "AuditLog",
]
