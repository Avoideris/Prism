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
    CaseFolder,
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
from app.models.perf_agents import PerfAgent  # noqa: F401
from app.models.perf_agent_hosts import PerfAgentHost  # noqa: F401
from app.models.ai_testing import (  # noqa: F401
    AITestJob,
    AITestSource,
    AITestRequirement,
    AITestCaseDraft,
    AITestCredential,
    AITestCaseCredential,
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
from app.models.mcp import McpServer, McpToolCall  # noqa: F401

__all__ = [
    "User", "Role", "user_role", "Menu",
    "Project", "Environment", "Variable", "ParamDataset", "DBConnection",
    "ApiModule", "Api", "ElementPage", "Element", "TestScript",
    "ApiFixture", "CaseFolder", "TestCase", "Suite", "SuiteItem", "RecordingSession",
    "ExecutionRecord", "TestReport", "PerfPlan", "PerfThreadGroup",
    "PerfResult", "NotifyConfig", "CiTrigger", "ScheduleTask",
    "PerfAgent", "PerfAgentHost",
    "AITestJob", "AITestSource", "AITestRequirement", "AITestCaseDraft",
    "AITestCredential", "AITestCaseCredential",
    "LLMConfig", "ChatSession", "ChatMessage", "KnowledgeBase",
    "KBDocument", "KBChunk", "Skill", "SkillArtifact",
    "Notification",
    "AuditLog",
    "McpServer", "McpToolCall",
]
