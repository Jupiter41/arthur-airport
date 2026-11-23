"""Trusted local operator recovery API; deliberately outside gateway routes."""
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from _common.consumer_failures import policies


class RecoveryAction(BaseModel):
    action: Literal["retry", "reject"]
    actor: str = Field(min_length=1, max_length=200, strict=True)
    reason: str = Field(min_length=1, max_length=2000, strict=True)
    request_id: str | None = Field(default=None, min_length=1, max_length=200, strict=True)


class FailureRecord(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    consumer_group: str
    service: str
    topic: str
    partition: int
    offset: int
    raw_document: str
    raw_sha256: str
    status: Literal["open", "recovered", "rejected"]
    category: str
    error: str
    attempts: int
    phase: str


class FailureList(BaseModel):
    failures: list[FailureRecord]
    consumer_groups: dict[str, dict[str, Any]]


class ActionRecord(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    failure_id: str
    consumer_group: str
    action: Literal["retry", "reject"]
    actor: str
    reason: str
    state: str


def install_failure_routes(app: FastAPI, service: str) -> None:
    router = APIRouter(prefix="/internal/consumer-failures", tags=["consumer recovery"])

    def owners() -> list[Any]:
        return [p for p in policies.values() if p.service == service]

    async def find(identity: str) -> tuple[Any, dict]:
        for policy in owners():
            row = await policy.store.get(identity)
            if row:
                return policy, row
        raise HTTPException(404, "Failure not found for this service")

    @router.get("")
    async def list_failures(limit: int = Query(default=100, ge=1, le=100), status: Literal["open", "recovered", "rejected"] = "open") -> FailureList:
        rows = []
        for policy in owners():
            rows.extend(await policy.store.records(status, limit))
        return FailureList(failures=[FailureRecord.model_validate(row) for row in rows[:limit]],
                           consumer_groups={p.group: p.status for p in owners()})

    @router.get("/{identity}")
    async def get_failure(identity: str) -> FailureRecord:
        _, row = await find(identity)
        return FailureRecord.model_validate(row)

    @router.post("/{identity}/actions", status_code=202)
    async def request_action(identity: str, body: RecoveryAction) -> ActionRecord:
        policy, _ = await find(identity)
        try:
            return ActionRecord.model_validate(await policy.store.request(identity, body.action, body.actor, body.reason, body.request_id))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    app.include_router(router)
