"""Reports over HTTP (M14, FR-18; api_design §11).

- `GET /api/v1/reports/metrics?campaign_id=&segment=&language=&distributor_id=`
- `GET /api/v1/campaigns/{campaign_id}/metrics`: the same, for one campaign.
- `GET /api/v1/reports/trace/{any_id}`: one call end to end, from a session, attempt, job,
  provider call, order or correlation ID.
"""

from fastapi import APIRouter, Query, Request

from app.reporting import service as reporting
from app.reporting.schemas import CallTrace, MetricFilters, Metrics

router = APIRouter(tags=["reports"])


def _metrics(request: Request, filters: MetricFilters) -> Metrics:
    state = request.app.state
    with state.session_factory() as session:
        return reporting.metrics(session, state.settings, filters)


@router.get("/reports/metrics", response_model=Metrics)
def metrics(
    request: Request,
    campaign_id: str | None = Query(default=None, max_length=32),
    segment: str | None = Query(default=None, max_length=32),
    language: str | None = Query(default=None, max_length=32),
    distributor_id: str | None = Query(default=None, pattern=r"^D\d{3}$"),
) -> Metrics:
    filters = MetricFilters(
        campaign_id=campaign_id, segment=segment, language=language, distributor_id=distributor_id
    )
    return _metrics(request, filters)


@router.get("/campaigns/{campaign_id}/metrics", response_model=Metrics)
def campaign_metrics(campaign_id: str, request: Request) -> Metrics:
    return _metrics(request, MetricFilters(campaign_id=campaign_id))


@router.get("/reports/trace/{any_id}", response_model=CallTrace)
def trace(any_id: str, request: Request) -> CallTrace:
    state = request.app.state
    with state.session_factory() as session:
        return reporting.trace(session, state.clock, any_id)
