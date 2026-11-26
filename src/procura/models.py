"""Shared data shapes. Every tool and specialist speaks these, so outputs chain cleanly."""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EvidenceState(str, Enum):
    VERIFIED = "verified"
    PARTIAL = "partially_verified"
    CONTRADICTED = "contradicted"
    MISSING = "missing"
    STALE = "stale"
    NOT_APPLICABLE = "not_applicable"


class Source(BaseModel):
    type: str                      # bid | spec | email | schedule | po | datasheet | ...
    ref: str                       # file name, email id, row id
    page: int | None = None
    clause: str | None = None
    row: str | None = None
    quote: str | None = None       # exact supporting text


class Finding(BaseModel):
    text: str
    state: EvidenceState = EvidenceState.VERIFIED
    severity: str = "info"         # info | low | medium | high
    sources: list[Source] = Field(default_factory=list)


class Result(BaseModel):
    """The envelope every specialist and MCP tool returns."""
    job_id: str | None = None
    step: str
    status: str = "ok"             # ok | blocked | needs_human | failed
    confidence: float = 1.0
    findings: list[Finding] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    needs_human: bool = False
    next_action: str | None = None

    def finalize(self, threshold: float = 0.7) -> "Result":
        """Unsure or missing evidence means ask a human. Never guess."""
        bad = {EvidenceState.MISSING, EvidenceState.CONTRADICTED}
        if self.confidence < threshold or any(f.state in bad for f in self.findings):
            self.needs_human = True
            if self.status == "ok":
                self.status = "needs_human"
        return self


class ActionClass(str, Enum):
    READ = "read"
    DRAFT = "draft"
    IRREVERSIBLE = "irreversible"
    PROHIBITED = "prohibited"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    WAITING = "waiting"            # waiting for approval or an outside reply
    FAILED = "failed"
    BLOCKED = "blocked"
