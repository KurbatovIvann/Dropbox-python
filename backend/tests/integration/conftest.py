"""Integration fixtures: a migrated database and a bucket (DBX_INTEGRATION=1, see the CI job)."""

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import boto3
import pytest
from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine

ROOT = Path(__file__).resolve().parents[3]


def alembic_config() -> Config:
    return Config(str(ROOT / "alembic.ini"))


@pytest.fixture(scope="session")
def migrated() -> Iterator[None]:
    """Upgrade the integration database to head once per session (sync: env.py runs its loop)."""
    if os.environ.get("DBX_INTEGRATION") != "1":
        pytest.skip("needs DBX_INTEGRATION=1 with Postgres running")
    command.upgrade(alembic_config(), "head")
    yield


@pytest.fixture
async def session(migrated: None) -> AsyncIterator[AsyncSession]:
    """A session whose work is cleaned up: tables are truncated after each test."""
    engine = get_engine(Settings())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE nodes, users, rate_counters, rate_salts, share_links, link_reports")
        )


# MinIO as the CI job starts it (.github/workflows/ci.yml, job test-backend); the
# DBX_STORAGE_* variables override these throwaway values (compose.yaml uses another password).
def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


@pytest.fixture(scope="session")
def storage_settings() -> Settings:
    """Settings from the environment plus MinIO storage; the bucket is created if missing."""
    if os.environ.get("DBX_INTEGRATION") != "1":
        pytest.skip("needs DBX_INTEGRATION=1 with Postgres and MinIO running")
    settings = Settings(
        storage_endpoint_url=_env("DBX_STORAGE_ENDPOINT_URL", "http://127.0.0.1:9000"),
        storage_bucket=_env("DBX_STORAGE_BUCKET", "dbx-test"),
        storage_access_key_id=_env("DBX_STORAGE_ACCESS_KEY_ID", "dbx"),
        storage_secret_access_key=SecretStr(_env("DBX_STORAGE_SECRET_ACCESS_KEY", "dbx-ci-only")),
    )
    client = boto3.client(
        "s3",
        endpoint_url=settings.storage_endpoint_url,
        aws_access_key_id=settings.storage_access_key_id,
        aws_secret_access_key=settings.storage_secret_access_key.get_secret_value(),
        region_name=settings.storage_region,
    )
    try:
        client.head_bucket(Bucket=settings.storage_bucket)
    except ClientError:
        client.create_bucket(Bucket=settings.storage_bucket)
    return settings
