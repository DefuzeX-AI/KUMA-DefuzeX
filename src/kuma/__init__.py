"""Public KUMA Python SDK API.

Importing this module only binds types and functions; it does not read
credentials, inspect the environment, access the network, or create files.
"""

from ._agent import agent
from ._capture_upload import upload_capture
from ._tool import tool
from ._version import __version__
from .agent_trace import AgentTrace, agent_events_to_atif
from .api import configure, create_run
from .capture import (
    CaptureSession,
    active_capture,
    capture,
    export_capture,
    judge_capture,
)
from .capture_atif import capture_to_atif
from .capture_block import block
from .capture_store import list_captures
from .client import DEFAULT_BASE_URL, KumaClient
from .contracts import (
    CaptureComponent,
    CaptureStatus,
    Case,
    FileChange,
    FileEvidence,
    HistoryItem,
    JudgeBatchResult,
    KumaInput,
    Submission,
    TestReport,
)
from .errors import (
    AuthenticationError,
    CaseIntegrityError,
    ConfigurationError,
    DockerRequiredError,
    EvidenceCaptureError,
    InputProtocolError,
    LimitExceededError,
    PermissionDeniedError,
    ProviderError,
    RepoStateMismatchError,
    RunAlreadyActiveError,
    SensitiveDataError,
    ServiceBusyError,
    ServiceError,
    ValidationError,
)
from .evidence.public_messages import collect_public_messages
from .exceptions import (
    KumaAPIError,
    KumaAuthenticationError,
    KumaError,
    KumaPermissionError,
    KumaRateLimitError,
    KumaTimeoutError,
)
from .instrument import instrument
from .login import login, logout, set_auto_upload
from .observation import ObservationSession, observe
from .repository.strategy_groups import (
    STRATEGY_GROUP_CATALOG_SCHEMA_VERSION,
    STRATEGY_GROUP_SELECTION_SCHEMA_VERSION,
    ResolvedStrategyGroup,
    StrategyGroup,
    StrategyGroupCatalog,
    StrategyGroupDeclaration,
    validate_strategy_group_catalog,
    validate_strategy_group_declaration,
    validate_strategy_group_wire_selection,
)
from .repository.tool_capabilities import (
    AGENT_CAPABILITIES_SCHEMA_VERSION,
    AgentCapabilities,
    ResourceScope,
    ToolCapability,
    scan_agent_tools,
    validate_agent_capabilities,
)
from .repository.tool_capability_io import (
    load_agent_capabilities,
    save_agent_capabilities,
    scan_agent_tool_manifest,
)
from .requests import RequestRecord, list_requests, resume_request, show_request
from .serialization import to_json
from .trajectory_privacy import RawContentWarning
from .updates import check_for_updates

__all__ = [
    "AGENT_CAPABILITIES_SCHEMA_VERSION",
    "DEFAULT_BASE_URL",
    "STRATEGY_GROUP_CATALOG_SCHEMA_VERSION",
    "STRATEGY_GROUP_SELECTION_SCHEMA_VERSION",
    "AgentCapabilities",
    "AgentTrace",
    "AuthenticationError",
    "CaptureComponent",
    "CaptureSession",
    "CaptureStatus",
    "Case",
    "CaseIntegrityError",
    "ConfigurationError",
    "DockerRequiredError",
    "EvidenceCaptureError",
    "FileChange",
    "FileEvidence",
    "HistoryItem",
    "InputProtocolError",
    "JudgeBatchResult",
    "KumaAPIError",
    "KumaAuthenticationError",
    "KumaClient",
    "KumaError",
    "KumaInput",
    "KumaPermissionError",
    "KumaRateLimitError",
    "KumaTimeoutError",
    "LimitExceededError",
    "ObservationSession",
    "PermissionDeniedError",
    "ProviderError",
    "RawContentWarning",
    "RepoStateMismatchError",
    "RequestRecord",
    "ResolvedStrategyGroup",
    "ResourceScope",
    "RunAlreadyActiveError",
    "SensitiveDataError",
    "ServiceBusyError",
    "ServiceError",
    "StrategyGroup",
    "StrategyGroupCatalog",
    "StrategyGroupDeclaration",
    "Submission",
    "TestReport",
    "ToolCapability",
    "ValidationError",
    "__version__",
    "active_capture",
    "agent",
    "agent_events_to_atif",
    "block",
    "capture",
    "capture_to_atif",
    "check_for_updates",
    "collect_public_messages",
    "configure",
    "create_run",
    "export_capture",
    "instrument",
    "judge_capture",
    "list_captures",
    "list_requests",
    "load_agent_capabilities",
    "login",
    "logout",
    "observe",
    "resume_request",
    "save_agent_capabilities",
    "scan_agent_tool_manifest",
    "scan_agent_tools",
    "set_auto_upload",
    "show_request",
    "to_json",
    "tool",
    "upload_capture",
    "validate_agent_capabilities",
    "validate_strategy_group_catalog",
    "validate_strategy_group_declaration",
    "validate_strategy_group_wire_selection",
]
