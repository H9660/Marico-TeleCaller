"""Starting a browser call (the demo channel, plan 7.0 2026-12-09; api_design §4).

The operator picks a retailer and the backend creates the live call session. The browser then
connects its audio to that session (api/voice.py) or types turns (api/conversations.py). The
retailer is fixed by the session from here on (ADR-003).
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.campaigns import service as campaigns
from app.retailers import service as retailers
from app.retailers.schemas import RetailerListItem

router = APIRouter(prefix="/calls", tags=["calls"])


class BrowserCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retailer_id: str = Field(pattern=r"^R\d{3}$")  # workbook IDs verbatim (R001)


class BrowserCallResponse(BaseModel):
    session_id: str
    retailer_id: str
    status: str


@router.get("/retailers", response_model=list[RetailerListItem])
def list_retailers(request: Request) -> list[RetailerListItem]:
    """The retailer picker. Do-not-call retailers are listed, flagged, and cannot be called."""
    with request.app.state.session_factory() as session:
        return retailers.list_retailers(session)


@router.post("/browser", response_model=BrowserCallResponse, status_code=201)
def start_browser_call(body: BrowserCallRequest, request: Request) -> BrowserCallResponse:
    state = request.app.state
    with state.session_factory() as session, session.begin():
        view = campaigns.start_browser_call(session, state.clock, body.retailer_id)
    return BrowserCallResponse(
        session_id=view.session_id, retailer_id=view.retailer_id, status=view.status
    )
