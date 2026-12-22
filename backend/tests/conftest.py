"""Shared async test harness for the ZHIMIAN backend."""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx
import pytest_asyncio
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app


@dataclass
class TestEnv:
    app: Any
    settings: Settings

    @asynccontextmanager
    async def client(self) -> AsyncIterator[httpx.AsyncClient]:
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            follow_redirects=True,
        ) as client:
            yield client

    async def create_guest(self, client: httpx.AsyncClient, *, reuse: bool = True) -> dict[str, Any]:
        response = await client.post(
            "/api/v1/guests",
            json={"reuse": reuse},
            headers={"Idempotency-Key": f"guest-{uuid.uuid4().hex}"},
        )
        assert response.status_code == 200, response.text
        return response.json()

    async def create_interview(
        self,
        client: httpx.AsyncClient,
        *,
        job_id: str = "java-backend",
        key: str | None = None,
    ) -> dict[str, Any]:
        response = await client.post(
            "/api/v1/interviews",
            json={"jobId": job_id},
            headers={"Idempotency-Key": key or f"interview-{uuid.uuid4().hex}"},
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def snapshot(self, client: httpx.AsyncClient, session_id: str) -> dict[str, Any]:
        response = await client.get(f"/api/v1/interviews/{session_id}")
        assert response.status_code == 200, response.text
        return response.json()

    async def post(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        json: Any = None,
        key: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        merged = {"Idempotency-Key": key or f"op-{uuid.uuid4().hex}"}
        if headers:
            merged.update(headers)
        return await client.post(path, json=json, headers=merged)

    async def submit_answer(
        self,
        client: httpx.AsyncClient,
        session_id: str,
        *,
        text: str,
        key: str | None = None,
        modality: str = "text",
        confirmation_id: str | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snap = snapshot or await self.snapshot(client, session_id)
        payload: dict[str, Any] = {
            "questionId": snap["currentQuestionId"],
            "turn": snap["turn"],
            "expectedVersion": snap["version"],
            "modality": modality,
            "finalText": text,
        }
        if modality == "voice":
            payload["confirmationId"] = confirmation_id
        response = await self.post(
            client,
            f"/api/v1/interviews/{session_id}/answers",
            json=payload,
            key=key,
        )
        assert response.status_code == 202, response.text
        return response.json()

    async def drain_worker(self, *, max_steps: int = 50) -> int:
        steps = 0
        for _ in range(max_steps):
            did = await self.app.state.worker.run_once()
            if not did:
                return steps
            steps += 1
        raise AssertionError(f"worker did not go idle after {max_steps} tasks")

    @asynccontextmanager
    async def db(self) -> AsyncIterator[Session]:
        session = self.app.state.session_factory()
        try:
            yield session
        finally:
            session.close()


@pytest_asyncio.fixture
async def env(tmp_path) -> AsyncIterator[TestEnv]:
    settings = Settings(
        env="test",
        database_url=f"sqlite:///{(tmp_path / 'zhimian-test.sqlite3').as_posix()}",
        data_dir=tmp_path,
        worker_enabled=False,
        guest_rate_limit_per_minute=1000,
        enforce_origin_check=True,
    )
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield TestEnv(application, settings)


async def wait_for_stream_end(response: httpx.Response, *, timeout: float = 5.0) -> tuple[str, list[str]]:
    async def _collect() -> tuple[str, list[str]]:
        chunks: list[str] = []
        async for line in response.aiter_lines():
            chunks.append(line)
        return "".join(chunks), chunks
    return await asyncio.wait_for(_collect(), timeout=timeout)
