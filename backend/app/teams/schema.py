from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TeamRole = Literal["leader", "member"]
ReviewVerdict = Literal["approve", "rework", "escalate"]


class TeamCreateRequest(BaseModel):
    tenant_id: str
    name: str
    description: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class TeamUpdateRequest(BaseModel):
    tenant_id: str
    name: str | None = None
    description: str | None = None
    status: Literal["active", "archived"] | None = None
    config: dict[str, Any] | None = None


class TeamMemberAddRequest(BaseModel):
    tenant_id: str
    agent_id: str
    role: TeamRole = "member"


class TeamLeaderUpdateRequest(BaseModel):
    tenant_id: str
    agent_id: str


class TeamMemberRead(BaseModel):
    id: str
    team_id: str
    agent_id: str
    role: str
    agent_name: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamRead(BaseModel):
    id: str
    tenant_id: str
    name: str
    description: str | None = None
    owner_user_id: str
    config: dict[str, Any] = Field(default_factory=dict)
    status: str
    members: list[TeamMemberRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamTaskEventRead(BaseModel):
    id: str
    task_id: str
    team_id: str
    actor_type: str
    actor_id: str | None = None
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamTaskBidRead(BaseModel):
    id: str
    task_id: str
    agent_id: str
    agent_name: str | None = None
    round: int
    kind: str
    content: str
    score: float | None = None
    score_rationale: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamTaskRead(BaseModel):
    id: str
    team_id: str
    tenant_id: str
    team_run_id: str | None = None
    source_turn_id: str | None = None
    parent_task_id: str | None = None
    title: str
    description: str | None = None
    priority: str
    status: str
    created_by_user_id: str | None = None
    created_by_tl: bool
    assignee_agent_id: str | None = None
    session_id: str | None = None
    depends_on_task_ids: list[str] = Field(default_factory=list)
    activation_condition: dict[str, Any] = Field(default_factory=dict)
    report: dict[str, Any] = Field(default_factory=dict)
    review: dict[str, Any] = Field(default_factory=dict)
    version: int
    events: list[TeamTaskEventRead] = Field(default_factory=list)
    bids: list[TeamTaskBidRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamTaskCreateRequest(BaseModel):
    tenant_id: str
    title: str
    description: str | None = None
    priority: str = "normal"
    assignee_agent_id: str | None = None


class TeamTLChatRequest(BaseModel):
    tenant_id: str
    message: str
    session_id: str | None = None


class TeamTLChatResponse(BaseModel):
    reply: str
    session_id: str
    created_tasks: list[TeamTaskRead] = Field(default_factory=list)


class TeamTLSessionRequest(BaseModel):
    tenant_id: str


class TeamTLSessionResponse(BaseModel):
    session_id: str


class ReviewOverrideRequest(BaseModel):
    tenant_id: str
    verdict: ReviewVerdict
    comment: str | None = None


class TeamTaskResumeRequest(BaseModel):
    tenant_id: str
    answer: str


class AwardOverrideRequest(BaseModel):
    tenant_id: str
    agent_id: str
    comment: str | None = None


class TeamBlackboardEntryCreateRequest(BaseModel):
    tenant_id: str
    content: str
    tags: list[str] = Field(default_factory=list)


class TeamBlackboardEntryUpdateRequest(BaseModel):
    tenant_id: str
    content: str | None = None
    tags: list[str] | None = None
    pinned: bool | None = None


class TeamBlackboardEntryArchiveRequest(BaseModel):
    tenant_id: str


class TeamBlackboardEntryRead(BaseModel):
    id: str
    team_id: str
    tenant_id: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source_type: str
    source_agent_id: str | None = None
    source_task_id: str | None = None
    citation: dict[str, Any] = Field(default_factory=dict)
    status: str
    pinned: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamBlackboardWriteResponse(BaseModel):
    entries: list[TeamBlackboardEntryRead] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class TeamEventRead(BaseModel):
    """A team task event with its task title for the audit log."""

    id: str
    task_id: str
    team_id: str
    task_title: str | None = None
    actor_type: str
    actor_id: str | None = None
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamThreadRead(BaseModel):
    """A team leader chat or a task execution session in the cross-team view."""

    team_id: str
    team_name: str
    kind: Literal["tl_chat", "task"]
    session_id: str
    task_id: str | None = None
    title: str
    task_status: str | None = None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamBlackboardPromoteRequest(BaseModel):
    tenant_id: str
    knowledge_base_id: str | None = None


class TeamBlackboardPromoteResponse(BaseModel):
    entry: TeamBlackboardEntryRead
    knowledge_base_id: str
    ingest_job_id: str
    already_promoted: bool = False


TeamConversationKind = Literal["tl_chat", "member_task", "member_bid", "tl_review"]


class TeamConversationTLRead(BaseModel):
    """The current leader and the existing chat ID, if the team has opened a conversation."""

    agent_id: str
    agent_name: str | None = None
    session_id: str | None = None


class TeamConversationRead(BaseModel):
    """A team conversation with its session type and a preview of the latest visible reply."""

    session_id: str
    kind: TeamConversationKind
    agent_id: str | None = None
    agent_name: str | None = None
    task_id: str | None = None
    task_status: str | None = None
    needs_input: bool = False
    pending_question: str | None = None
    title: str
    preview: str = ""
    created_at: datetime
    updated_at: datetime


class TeamConversationsResponse(BaseModel):
    team_id: str
    team_name: str
    tl: TeamConversationTLRead | None = None
    conversations: list[TeamConversationRead] = Field(default_factory=list)


class TeamConversationMessageRead(BaseModel):
    id: str
    role: str
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    turn_id: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TeamConversationStreamRead(BaseModel):
    status: Literal["idle", "running", "completed", "failed"] = "idle"
    content: str = ""
    phase: str | None = None
    updated_at: datetime | None = None
