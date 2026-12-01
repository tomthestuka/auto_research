"""Pydantic v2 message schemas: the inter-agent protocol."""

from auto_research.schemas.analysis import (
    AnalysisTask,
    AnalystReport,
    AnswerReport,
    JobBrief,
    JobInput,
    ProbeBrief,
    TaskBrief,
)
from auto_research.schemas.artifacts import InputFile, PaperAttribution, Receipt, StoreObject
from auto_research.schemas.base import MessageModel
from auto_research.schemas.figures import (
    DocumentRef,
    FigureCitation,
    FigureRef,
    FiguredReport,
    document_from_file,
)
from auto_research.schemas.hitl import HumanAttachment, HumanQuery, HumanQueryKind, HumanResponse
from auto_research.schemas.merge import (
    GATE_JOBS,
    CheckResult,
    GateJob,
    GateReport,
    MergeFlowResult,
    ToolReviewVerdict,
)
from auto_research.schemas.report import ResearchReport
from auto_research.schemas.requests import ResearchRequest
from auto_research.schemas.review import (
    FollowUpBrief,
    OverseerVerdict,
    ReviewerReport,
    ReviewerSection,
    ReviewerTable,
)
from auto_research.schemas.search import FullTextLink, SearchRequest, SearchResult, SearchSource
from auto_research.schemas.tools import ToolCallRequest, ToolCallReview, ToolKind, ToolResult
from auto_research.schemas.toolspec import (
    AnalystToolRequest,
    AuthoringDecision,
    Dependency,
    ProposedCheck,
    ToolArgument,
    ToolReturn,
    ToolSpec,
    ValidationDataset,
)
from auto_research.schemas.topology import SeatSpec, Topology, TopologyCaps
from auto_research.schemas.unit import ReachSpec, UnitCaps, UnitDefinition

__all__ = [
    "SeatSpec",
    "Topology",
    "TopologyCaps",
    "AnalysisTask",
    "AnalystReport",
    "AnalystToolRequest",
    "AnswerReport",
    "AuthoringDecision",
    "Dependency",
    "CheckResult",
    "GATE_JOBS",
    "GateJob",
    "FigureRef",
    "FollowUpBrief",
    "FigureCitation",
    "FiguredReport",
    "DocumentRef",
    "FullTextLink",
    "GateReport",
    "HumanAttachment",
    "HumanQuery",
    "HumanQueryKind",
    "HumanResponse",
    "InputFile",
    "JobBrief",
    "TaskBrief",
    "JobInput",
    "MergeFlowResult",
    "MessageModel",
    "PaperAttribution",
    "ProbeBrief",
    "Receipt",
    "StoreObject",
    "ResearchReport",
    "ResearchRequest",
    "ReviewerReport",
    "OverseerVerdict",
    "ReviewerSection",
    "ReviewerTable",
    "SearchRequest",
    "SearchResult",
    "SearchSource",
    "ToolCallRequest",
    "ToolCallReview",
    "ToolKind",
    "ToolResult",
    "ToolReviewVerdict",
    "ToolSpec",
    "ProposedCheck",
    "ToolArgument",
    "ToolReturn",
    "ReachSpec",
    "UnitCaps",
    "UnitDefinition",
    "ValidationDataset",
    "document_from_file",
]
