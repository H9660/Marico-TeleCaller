from datetime import datetime

from pydantic import BaseModel, ConfigDict


class CallbackView(BaseModel):
    model_config = ConfigDict(frozen=True)

    callback_id: str
    retailer_id: str
    job_id: str
    requested_at: datetime  # resolved to one concrete IST time
    status: str
    note: str | None = None


class EscalationView(BaseModel):
    model_config = ConfigDict(frozen=True)

    escalation_id: str
    retailer_id: str
    reason_code: str
    status: str


class InsightView(BaseModel):
    model_config = ConfigDict(frozen=True)

    insight_id: str
    retailer_id: str
    category: str


class DoNotCallResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    retailer_id: str
    do_not_call: bool
    cancelled_jobs: int
    cancelled_callbacks: int
