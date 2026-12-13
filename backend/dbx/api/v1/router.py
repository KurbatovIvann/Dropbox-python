"""Aggregates every v1 router under /api/v1."""

from fastapi import APIRouter

from dbx.api.v1 import health

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
