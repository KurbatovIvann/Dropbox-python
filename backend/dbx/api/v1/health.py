"""Health endpoints: /healthz (liveness) and /readyz (readiness)."""

from fastapi import APIRouter
from pydantic import BaseModel

from dbx.api.deps import HealthServiceDep
from dbx.api.problems import ProblemError, problems

router = APIRouter(tags=["health"])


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
async def healthz(service: HealthServiceDep) -> HealthStatus:
    return HealthStatus(**service.liveness())


@router.get(
    "/readyz",
    summary="Readiness probe (Postgres and storage)",
    responses=problems(503),
)
async def readyz(service: HealthServiceDep) -> ReadinessStatus:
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
