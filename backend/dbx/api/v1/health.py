"""Health endpoints: /healthz (liveness) and /readyz (readiness)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from dbx.api.problems import ProblemError, problems
from dbx.services.health import HealthService, get_health_service

router = APIRouter(tags=["health"])

HealthDep = Annotated[HealthService, Depends(get_health_service)]


class HealthStatus(BaseModel):
    status: str


class CheckStatus(BaseModel):
    name: str
    ok: bool
    reason: str | None = None


class ReadinessStatus(BaseModel):
    status: str
    checks: list[CheckStatus]


@router.get("/healthz", summary="Liveness probe (no database access)")
async def healthz(service: HealthDep) -> HealthStatus:
    return HealthStatus(**service.liveness())


@router.get(
    "/readyz",
    summary="Readiness probe (Postgres and storage)",
    responses=problems(503),
)
async def readyz(service: HealthDep) -> ReadinessStatus:
    results = await service.readiness()
    checks = [CheckStatus(name=r.name, ok=r.ok, reason=r.reason) for r in results]
    if not all(check.ok for check in checks):
        raise ProblemError(
            503,
            title="Service not ready",
            detail="One or more dependencies are unreachable.",
            checks=[check.model_dump() for check in checks],
        )
    return ReadinessStatus(status="ok", checks=checks)
