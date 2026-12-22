"""SQLAlchemy ORM models for 知面 ZHIMIAN backend.

Every table carries the audit trail needed by the anti-hallucination design:
frozen session snapshots, claims, claim evidence, verification records and
published report versions.
"""
from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

# SQLite stores INTEGER as 64-bit; BigInteger works fine and documents intent.


class Guest(Base):
    __tablename__ = "guests"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    last_seen_at: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    guest_id: Mapped[str] = mapped_column(String(48), index=True)
    scope: Mapped[str] = mapped_column(String(200))
    key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[str] = mapped_column(Text)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (
        UniqueConstraint("guest_id", "scope", "key", name="uq_idem_guest_scope_key"),
    )


class InterviewSession(Base):
    __tablename__ = "interview_sessions"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    guest_id: Mapped[str] = mapped_column(String(48), index=True)
    job_id: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    turn: Mapped[int] = mapped_column(Integer, default=0)
    answered: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    current_main_index: Mapped[int] = mapped_column(Integer, default=0)
    current_question_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    current_is_follow_up: Mapped[bool] = mapped_column(Boolean, default=False)
    follow_ups_used: Mapped[int] = mapped_column(Integer, default=0)
    last_seq: Mapped[int] = mapped_column(Integer, default=0)
    last_event_id: Mapped[int] = mapped_column(Integer, default=0)
    last_generation_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    started_at: Mapped[int] = mapped_column(BigInteger)
    ended_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    paused_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_paused_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    question_bank_version: Mapped[str] = mapped_column(String(80))
    rubric_version: Mapped[str] = mapped_column(String(80))
    knowledge_version: Mapped[str] = mapped_column(String(80))
    snapshot_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    report_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    report_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class SessionStep(Base):
    __tablename__ = "session_steps"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("interview_sessions.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(40))
    question_id: Mapped[str] = mapped_column(String(48))
    question_type: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24), default="pending")  # pending|current|answered|skipped
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True)  # answered|skipped
    follow_up_done: Mapped[bool] = mapped_column(Boolean, default=False)
    answer_message_id: Mapped[str | None] = mapped_column(String(48), nullable=True)

    __table_args__ = (UniqueConstraint("session_id", "index", name="uq_step_session_index"),)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("interview_sessions.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))  # interviewer|candidate|system
    text: Mapped[str] = mapped_column(Text)
    at: Mapped[int] = mapped_column(BigInteger)
    main_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parent_question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    follow_up: Mapped[bool] = mapped_column(Boolean, default=False)
    generation_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    modality: Mapped[str | None] = mapped_column(String(16), nullable=True)
    original_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_text_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confirmation_id: Mapped[str | None] = mapped_column(String(48), nullable=True)

    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_message_session_seq"),
        Index("ix_messages_session_seq", "session_id", "seq"),
    )


class Answer(Base):
    __tablename__ = "answers"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    message_id: Mapped[str] = mapped_column(String(48), unique=True)
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parent_question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    main_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    modality: Mapped[str] = mapped_column(String(16))
    original_text: Mapped[str] = mapped_column(Text)
    final_text: Mapped[str] = mapped_column(Text)
    final_text_sha256: Mapped[str] = mapped_column(String(64))
    answer_revision: Mapped[int] = mapped_column(Integer, default=1)
    confirmation_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class Generation(Base):
    __tablename__ = "generations"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    trigger_type: Mapped[str] = mapped_column(String(16))  # answer|skip|retry
    trigger_message_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending|running|completed|failed|cancelled
    decision: Mapped[str | None] = mapped_column(String(24), nullable=True)
    result_message_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    version_before: Mapped[int] = mapped_column(Integer)
    committed_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_of: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    error_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    completed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class SessionEvent(Base):
    __tablename__ = "session_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (Index("ix_events_session_id", "session_id", "id"),)


class SessionSnapshot(Base):
    __tablename__ = "session_snapshots"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    session_version: Mapped[int] = mapped_column(Integer)
    through_seq: Mapped[int] = mapped_column(Integer)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    question_bank_version: Mapped[str] = mapped_column(String(80))
    rubric_version: Mapped[str] = mapped_column(String(80))
    knowledge_version: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[int] = mapped_column(BigInteger)


class AudioResource(Base):
    __tablename__ = "audio_resources"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    guest_id: Mapped[str] = mapped_column(String(48))
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(16), default="uploaded")  # uploaded|expired|deleted
    expires_at: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger)
    deleted_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class TranscriptionTask(Base):
    __tablename__ = "transcription_tasks"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    audio_id: Mapped[str] = mapped_column(String(48), index=True)
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending|running|ready|failed
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    error_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    retry_of: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    completed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class TranscriptionConfirmation(Base):
    __tablename__ = "transcription_confirmations"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    task_id: Mapped[str] = mapped_column(String(48), index=True)
    audio_id: Mapped[str] = mapped_column(String(48))
    question_id: Mapped[str] = mapped_column(String(64))
    guest_id: Mapped[str] = mapped_column(String(48))
    revision: Mapped[int] = mapped_column(Integer)
    final_text: Mapped[str] = mapped_column(Text)
    final_text_sha256: Mapped[str] = mapped_column(String(64))
    confirmation_version: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    consumed_message_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class KnowledgeVersion(Base):
    __tablename__ = "knowledge_versions"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="building")  # building|active|retired
    description: Mapped[str] = mapped_column(Text, default="")
    embedding_provider: Mapped[str] = mapped_column(String(40))
    embedding_model: Mapped[str] = mapped_column(String(80))
    embedding_dim: Mapped[int] = mapped_column(Integer)
    chunker_version: Mapped[str] = mapped_column(String(40))
    document_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)
    activated_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    version_id: Mapped[str] = mapped_column(String(80), index=True)
    job_id: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300))
    source_type: Mapped[str] = mapped_column(String(40))
    source_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)
    authority: Mapped[str] = mapped_column(String(24), default="secondary")
    revision: Mapped[str] = mapped_column(String(40), default="v1")
    content_hash: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger)


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    version_id: Mapped[str] = mapped_column(String(80), index=True)
    document_id: Mapped[str] = mapped_column(String(48), index=True)
    job_id: Mapped[str] = mapped_column(String(40), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(String(300), nullable=True)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[bytes] = mapped_column(LargeBinary)
    embedding_dim: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(BigInteger)


class RetrievalRecord(Base):
    __tablename__ = "retrieval_records"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str | None] = mapped_column(String(48), nullable=True, index=True)
    job_id: Mapped[str] = mapped_column(String(40))
    question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    query: Mapped[str] = mapped_column(Text)
    top_k: Mapped[int] = mapped_column(Integer)
    knowledge_version: Mapped[str] = mapped_column(String(80), index=True)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    results: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24))  # ok|empty|degraded
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(BigInteger)


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    claim_type: Mapped[str] = mapped_column(String(32))  # evaluation|technical_fact|summary|recommendation
    criterion_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dimension_key: Mapped[str | None] = mapped_column(String(48), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    proposed_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    answer_message_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    quote_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quote_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    derived_from: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class ClaimEvidence(Base):
    __tablename__ = "claim_evidence"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(48), index=True)
    chunk_id: Mapped[str] = mapped_column(String(48))
    document_id: Mapped[str] = mapped_column(String(48))
    knowledge_version: Mapped[str] = mapped_column(String(80))
    chunk_hash: Mapped[str] = mapped_column(String(64))
    quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    locator: Mapped[str | None] = mapped_column(String(300), nullable=True)
    support_type: Mapped[str] = mapped_column(String(16), default="supports")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class VerificationRecord(Base):
    __tablename__ = "verification_records"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    claim_id: Mapped[str] = mapped_column(String(48), index=True)
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    method: Mapped[str] = mapped_column(String(32))  # deterministic|rule|llm_independent
    status: Mapped[str] = mapped_column(String(16))  # completed|failed
    verdict: Mapped[str | None] = mapped_column(String(24), nullable=True)  # supported|contradicted|insufficient
    independent_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    checks: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verifier_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    verifier_model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    call_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(48), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True)
    report_version: Mapped[int] = mapped_column(Integer, default=1)
    session_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    rubric_version: Mapped[str] = mapped_column(String(80))
    knowledge_version: Mapped[str] = mapped_column(String(80))
    question_bank_version: Mapped[str] = mapped_column(String(80))
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retryable: Mapped[bool] = mapped_column(Boolean, default=False)
    error_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    published_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ReportVersion(Base):
    __tablename__ = "report_versions"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    report_id: Mapped[str] = mapped_column(String(48), index=True)
    version: Mapped[int] = mapped_column(Integer)
    snapshot_id: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(24), default="published")
    content: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    verification_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger)
    published_at: Mapped[int] = mapped_column(BigInteger)

    __table_args__ = (UniqueConstraint("report_id", "version", name="uq_report_version"),)


class BackgroundTask(Base):
    __tablename__ = "background_tasks"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    ref_id: Mapped[str] = mapped_column(String(48), index=True)
    session_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True)  # pending|running|completed|failed|cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=1)
    next_run_at: Mapped[float] = mapped_column(Float, index=True)
    lease_until: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[float] = mapped_column(Float)

    __table_args__ = (UniqueConstraint("kind", "ref_id", name="uq_task_kind_ref"),)


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(40), index=True)
    job_label: Mapped[str] = mapped_column(String(40))
    question_type: Mapped[str] = mapped_column(String(24), index=True)
    type_label: Mapped[str] = mapped_column(String(40))
    difficulty: Mapped[str] = mapped_column(String(16))
    knowledge_module: Mapped[str] = mapped_column(String(64), default="")
    question: Mapped[str] = mapped_column(Text)
    reference_answer: Mapped[str] = mapped_column(Text)
    scoring_points: Mapped[str] = mapped_column(Text)
    follow_up_hints: Mapped[str] = mapped_column(Text)
    source_refs: Mapped[str] = mapped_column(Text)
    is_core: Mapped[bool] = mapped_column(Boolean, default=False)
    bank_version: Mapped[str] = mapped_column(String(80), index=True)
    source_row: Mapped[int] = mapped_column(Integer, default=0)


class QuestionBankVersion(Base):
    __tablename__ = "question_bank_versions"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source_file: Mapped[str] = mapped_column(String(300))
    source_hash: Mapped[str] = mapped_column(String(64))
    question_count: Mapped[int] = mapped_column(Integer)
    imported_at: Mapped[int] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class RubricVersion(Base):
    __tablename__ = "rubric_versions"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(48), primary_key=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(48), index=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger)