"""Aggregates every v1 router under /api/v1."""

from fastapi import APIRouter

from dbx.api.v1 import files, folders, health, me, nodes, search, trash, uploads

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
# Every router below needs a signed-in user (route-table test: test_me_api.py).
api_router.include_router(me.router)
api_router.include_router(uploads.router)
api_router.include_router(files.router)
api_router.include_router(folders.router)
api_router.include_router(nodes.router)
api_router.include_router(trash.router)
api_router.include_router(search.router)
