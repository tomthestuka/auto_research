"""Per-role agent support utilities."""

from typing import Any

from auto_research.agents.prompts import (
    FORBIDDEN_RUNTIME_REFERENCES,
    PROMPT_FILENAMES,
    PromptRole,
    load_prompt,
    prompts_dir,
)
from auto_research.agents.roles import (
    AgentRole,
    AnalystAgent,
    CallableModel,
    LibrarianIOAgent,
    ReviewerAgent,
)


def __getattr__(name: str) -> Any:
    # The co-lead is a unit (row C1, ``units.colead``), which imports this package: read on first use.
    if name == "AnalystColeadAgent":
        from auto_research.units.colead import AnalystColeadAgent

        return AnalystColeadAgent
    raise AttributeError(name)


__all__ = [
    "AgentRole",
    "AnalystAgent",
    "AnalystColeadAgent",
    "CallableModel",
    "FORBIDDEN_RUNTIME_REFERENCES",
    "LibrarianIOAgent",
    "PROMPT_FILENAMES",
    "PromptRole",
    "ReviewerAgent",
    "load_prompt",
    "prompts_dir",
]
