"""Pydantic row models for the tables the v0 repos read and write.

Ids are `uuid.UUID`, instants are aware UTC datetimes, closed value sets are the StrEnums in
`store.enums`; `store.db` hands the database's UUID and TIMESTAMP columns over as those types.
Imports nothing from deepdive outside the store.
"""

import json
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from deepdive.store.enums import (
    AgendaItemStatus,
    CharterDriver,
    CheckpointChoice,
    CheckpointStudent,
    ClaimStatus,
    DiscoveryEffect,
    DiscoveryTargetType,
    EvidenceStance,
    ProbeRunStatus,
    QuestionAsker,
    QuestionEdgeRelation,
    QuestionStatus,
    SessionStudentMode,
    TopicStatus,
)


def _from_json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class Topic(BaseModel):
    id: UUID
    title: str
    parent_topic_id: UUID | None
    status: TopicStatus
    pinned: bool


class TopicNode(Topic):
    """A topic with its one level of children, as `topics.list_all` returns it."""

    children: list[Topic] = Field(default_factory=list)


class TopicStats(Topic):
    """A topic with the counts `/topics` shows."""

    charter_version: int | None
    agenda_done: int
    agenda_total: int
    open_questions: int
    parked_questions: int
    last_session_at: AwareDatetime | None


class TopicOverview(TopicStats):
    children: list[TopicStats] = Field(default_factory=list)


class Charter(BaseModel):
    topic_id: UUID
    version: int
    core_questions: list[str]
    in_scope: list[str]
    parked: list[str]
    done_when: str
    session_id: UUID | None
    search_terms: list[str]
    driver: CharterDriver | None
    decision_choice: str | None
    decision_reasons: str | None

    _decode = field_validator(
        "core_questions", "in_scope", "parked", "search_terms", mode="before"
    )(_from_json)


class Bookmark(BaseModel):
    """Where a session left off; stored as JSON in `session.bookmark`."""

    agenda_item_id: UUID | None = None
    question_id: UUID | None = None
    note: str | None = None


class Session(BaseModel):
    id: UUID
    topic_id: UUID
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    bookmark: Bookmark | None
    summary: str | None
    student_mode: SessionStudentMode
    grading: bool
    searches_used: int

    _decode = field_validator("bookmark", mode="before")(_from_json)


class AgentSession(BaseModel):
    agent_session_id: UUID
    session_id: UUID
    attached_at: AwareDatetime


class AgendaItem(BaseModel):
    id: UUID
    topic_id: UUID
    facet: str
    status: AgendaItemStatus
    order: int
    session_id: UUID | None


class Question(BaseModel):
    id: UUID
    topic_id: UUID
    session_id: UUID | None
    asker: QuestionAsker
    raw_text: str
    clean_text: str
    status: QuestionStatus
    answer_summary: str | None


class Checkpoint(BaseModel):
    id: UUID
    session_id: UUID
    student: CheckpointStudent
    question_id: UUID | None
    choice: CheckpointChoice | None
    opened_at: AwareDatetime
    chosen_at: AwareDatetime | None


class QuestionEdge(BaseModel):
    from_id: UUID
    to_id: UUID
    relation: QuestionEdgeRelation
    confidence: float | None
    classifier: str | None
    repeat: bool
    created_at: AwareDatetime | None  # NULL for edges written before migration 0007


class Source(BaseModel):
    id: UUID
    url: str | None
    doi: str | None
    kind: str  # the domain pack's source kinds, so not an enum here
    tier: int
    first_seen_at: AwareDatetime
    session_id: UUID | None


class Concept(BaseModel):
    id: UUID
    name: str
    domain: str | None
    parent_concept_id: UUID | None


class Rubric(BaseModel):
    """What a good answer to a student question covers and the mistakes to watch for."""

    question_id: UUID
    key_points: list[str]
    misconceptions: list[str]

    _decode = field_validator("key_points", "misconceptions", mode="before")(_from_json)


class ConceptLink(BaseModel):
    """Two questions in different topics tagged with the same concept."""

    from_id: UUID
    to_id: UUID
    concept: str


class Claim(BaseModel):
    id: UUID
    topic_id: UUID
    text: str
    status: ClaimStatus
    session_id: UUID | None


class Evidence(BaseModel):
    id: UUID
    claim_id: UUID
    source_id: UUID
    stance: EvidenceStance
    excerpt_summary: str | None
    session_id: UUID | None


class TopicOutcome(StrEnum):
    """How one topic went in a probe run; lives inside `probe_run.topics` JSON, not a column."""

    PLANNED = "planned"
    OK = "ok"
    BUDGET_EXHAUSTED = "budget_exhausted"
    FAILED = "failed"
    SKIPPED = "skipped"  # nothing on its agenda


class ProbeTopic(BaseModel):
    topic_id: UUID
    outcome: TopicOutcome = TopicOutcome.PLANNED


class ProbeRun(BaseModel):
    id: UUID
    started_at: AwareDatetime
    topics: list[ProbeTopic]
    searches_used: int
    status: ProbeRunStatus
    _decode = field_validator("topics", mode="before")(_from_json)


class Discovery(BaseModel):
    id: UUID
    topic_id: UUID
    probe_run_id: UUID
    source_id: UUID
    target_type: DiscoveryTargetType
    target_id: UUID
    effect: DiscoveryEffect
    relevance: float
    summary: str
    read_at: AwareDatetime | None


class Finding(BaseModel):
    """A discovery with the words a reader needs: what it targets and where it came from."""

    id: UUID
    topic_id: UUID
    effect: DiscoveryEffect
    target_type: DiscoveryTargetType
    target_text: str
    summary: str
    relevance: float
    source_url: str  # the source's url, else its doi link
