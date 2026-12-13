"""Base class for all research agents."""

from __future__ import annotations

import logging
import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional


class AgentState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRY = "retry"


@dataclass
class AgentOutput:
    """Standardized output from any agent."""
    agent_name: str
    state: AgentState
    data: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "agent_name": self.agent_name,
            "state": self.state.value,
            "data": self.data,
            "metadata": self.metadata,
            "error": self.error,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


@dataclass
class AgentContext:
    """Shared context passed between agents via the bus."""
    research_topic: str = ""
    hypothesis: str = ""
    literature_review: dict = field(default_factory=dict)
    experiment_plan: dict = field(default_factory=dict)
    execution_results: dict[str, Any] = field(default_factory=dict)
    analysis: dict = field(default_factory=dict)
    paper_draft: dict = field(default_factory=dict)
    review_feedback: list[dict] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)  # real references retrieved by the Librarian
    revision_round: int = 0  # 0 = first draft; n = n-th revision after peer review
    paper_history: list[dict] = field(default_factory=list)  # one entry per paper version
    artifacts: dict[str, str] = field(default_factory=dict)  # name -> path

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, d: dict) -> AgentContext:
        return cls(**d)


class BaseAgent(ABC):
    """Abstract base class for research agents."""

    ROLE: str = ""
    DESCRIPTION: str = ""

    def __init__(self, name: Optional[str] = None):
        self.name = name or f"{self.ROLE}-agent"
        self.state = AgentState.PENDING
        self.output: Optional[AgentOutput] = None
        # Set by the pipeline: progress(event, **data) reports what happens inside a long step (e.g. each script run)
        self.progress: Optional[Callable[..., None]] = None

    @abstractmethod
    async def execute(self, context: AgentContext) -> AgentOutput:
        """Main execution method for the agent."""
        ...

    def _get_system_prompt(self) -> str:
        """Default system prompt. Override in subclasses."""
        return f"You are a specialized {self.ROLE} agent in the Kiwis Research system.\n{self.DESCRIPTION}"

    def _report(self, event: str, **data) -> None:
        """Tell the pipeline's listeners about progress inside this step; a broken listener never stops the agent."""
        if self.progress is None:
            return
        try:
            self.progress(event, **data)
        except Exception:  # noqa: BLE001
            logging.getLogger(f"kiwis.agent.{self.name}").exception("progress listener failed")

    def _log_event(self, event: str, details: dict | None = None):
        """Log an agent event through the standard logging module (``kiwis.agent.<name>``)."""
        logging.getLogger(f"kiwis.agent.{self.name}").info("%s%s", event, f" {details}" if details else "")

    @classmethod
    def get_role(cls) -> str:
        return cls.ROLE
