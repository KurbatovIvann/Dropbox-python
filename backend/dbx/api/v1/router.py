"""Aggregates every v1 router under /api/v1."""

from fastapi import APIRouter

from dbx.api.problems import problems
from dbx.api.v1 import files, folders, health, links, me, nodes, search, trash, uploads

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
# For visitors with a link, limited by IP address.
api_router.include_router(links.public_router)
# Every router in this one needs a signed-in user (route-table test: test_me_api.py), so all of its
# routes can answer with the problems of `deps.current_user`.
signed_in = APIRouter(responses=problems(401, 429, 503))
signed_in.include_router(me.router)
signed_in.include_router(uploads.router)
signed_in.include_router(files.router)
signed_in.include_router(folders.router)
signed_in.include_router(nodes.router)
signed_in.include_router(trash.router)
signed_in.include_router(search.router)
signed_in.include_router(links.router)
api_router.include_router(signed_in)
