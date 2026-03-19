from __future__ import annotations

from typing import Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.core.config import settings

_client: Optional[AsyncIOMotorClient] = None


def get_client() -> AsyncIOMotorClient:
    """
    Create a single Motor client for the process.
    Serverless deployments benefit from connection pooling handled by Motor/PyMongo.
    """

    global _client
    if _client is None:
        if not settings.mongodb_uri:
            raise RuntimeError(
                "MONGODB_URI is not configured. Set it in the environment or a .env file."
            )

        # Serverless Mongo providers often expect short-lived connections; Motor still manages pooling.
        _client = AsyncIOMotorClient(
            settings.mongodb_uri,
            serverSelectionTimeoutMS=10_000,
            connectTimeoutMS=10_000,
        )
    return _client


def get_database() -> AsyncIOMotorDatabase:
    return get_client()[settings.mongodb_db]


def get_transactions_collection():
    return get_database()[settings.mongodb_transactions_collection]


def get_settlements_collection():
    return get_database()[settings.mongodb_settlements_collection]


def get_reconciliation_runs_collection():
    return get_database()[settings.mongodb_reconciliation_runs_collection]


def get_reconciliation_results_collection():
    return get_database()[settings.mongodb_reconciliation_results_collection]

