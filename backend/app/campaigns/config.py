"""Campaign runtime settings (plan M7). Config, not code, so they can change per environment."""

from datetime import timedelta

from pydantic import BaseModel, ConfigDict, Field


class CampaignSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    max_attempts: int = Field(default=3, ge=1)  # ADR-003; overridden by MAX_CALL_ATTEMPTS
    retry_backoff: timedelta = timedelta(hours=2)
    lease: timedelta = timedelta(minutes=5)  # how long a worker may hold a job before recovery
    claim_batch: int = Field(default=5, ge=1)
