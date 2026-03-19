from __future__ import annotations

from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Typed configuration loaded from environment variables (typically via .env).
    Keep defaults for non-secret values so modules can be imported without a DB.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # MongoDB (serverless-friendly): required when running reconciliation with persistence enabled.
    mongodb_uri: Optional[str] = Field(default=None, validation_alias="MONGODB_URI")
    mongodb_db: str = Field(default="reviver", validation_alias="MONGODB_DB")

    # Collections
    mongodb_transactions_collection: str = Field(default="transactions", validation_alias="MONGODB_COLLECTION_TRANSACTIONS")
    mongodb_settlements_collection: str = Field(default="settlements", validation_alias="MONGODB_COLLECTION_SETTLEMENTS")
    mongodb_reconciliation_runs_collection: str = Field(
        default="reconciliation_runs", validation_alias="MONGODB_COLLECTION_RECONCILIATION_RUNS"
    )
    mongodb_reconciliation_results_collection: str = Field(
        default="reconciliation_results", validation_alias="MONGODB_COLLECTION_RECONCILIATION_RESULTS"
    )

    # Reconciliation config
    amount_tolerance_minor_units: int = Field(default=2, validation_alias="AMOUNT_TOLERANCE_MINOR_UNITS")


settings = Settings()

