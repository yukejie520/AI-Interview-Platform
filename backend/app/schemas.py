"""Pydantic request models for the public and internal HTTP API."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class GuestCreateRequest(ApiModel):
    reuse: bool = True


class InterviewCreateRequest(ApiModel):
    jobId: str = Field(min_length=1, max_length=40)


class ExpectedVersionRequest(ApiModel):
    expectedVersion: int = Field(ge=0)


class EndRequest(ApiModel):
    expectedVersion: int = Field(ge=0)
    reason: Literal["user", "completed"] = "user"


class AnswerSubmitRequest(ApiModel):
    questionId: str
    turn: int = Field(ge=0)
    expectedVersion: int = Field(ge=0)
    modality: Literal["text", "voice"]
    originalText: str | None = None
    finalText: str
    confirmationId: str | None = None
    confirmForTeaching: Literal[True] | None = None


class SkipRequest(ApiModel):
    questionId: str
    turn: int = Field(ge=0)
    expectedVersion: int = Field(ge=0)


class TranscriptionStartRequest(ApiModel):
    audioId: str
    questionId: str
    language: str | None = Field(default=None, max_length=16)
    retryOf: str | None = None


class ConfirmationRequest(ApiModel):
    questionId: str
    turn: int = Field(ge=0)
    expectedVersion: int = Field(ge=0)
    revision: int = Field(ge=1)
    finalText: str


class AudioMetadata(ApiModel):
    questionId: str
    turn: int = Field(ge=0)
    expectedVersion: int = Field(ge=0)
    mimeType: str | None = None
    durationMs: int = Field(default=0, ge=0)


class ContextRef(ApiModel):
    version: int
    throughSeq: int


class DecisionAnswerRef(ApiModel):
    messageId: str
    questionId: str
    modality: Literal["text", "voice"] = "text"
    finalText: str


class DecisionRequest(ApiModel):
    generationId: str
    jobId: str
    turn: int = Field(ge=0)
    action: Literal["answer", "skip"]
    contextRef: ContextRef | None = None
    answer: DecisionAnswerRef | None = None
    maxFollowUps: int | None = Field(default=None, ge=0, le=2)


class KnowledgeSearchRequest(ApiModel):
    sessionId: str | None = None
    jobId: str
    questionId: str | None = None
    query: str = Field(min_length=1, max_length=2000)
    topK: int | None = None
    knowledgeVersion: str | None = None