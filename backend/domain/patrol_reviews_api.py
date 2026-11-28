from fastapi import APIRouter, Depends

from core.auth import actor, allow
from core.audit import record
from core.db import transaction
from domain import patrol_reviews_service as service
from domain.patrol_reviews_schemas import ClaimTicket, RecomputeReviews

router = APIRouter()


@router.get('/patrol_reviews/tickets')
def list_tickets(user=Depends(actor)):
    with transaction() as conn:
        return service.list_tickets(conn)


@router.get('/patrol_reviews/corrections')
def list_corrections(user=Depends(actor)):
    with transaction() as conn:
        return service.list_corrections(conn)


@router.get('/patrol_reviews/checks')
def list_checks(user=Depends(actor)):
    with transaction() as conn:
        return service.list_checks(conn)


@router.get('/patrol_reviews/series')
def list_series(user=Depends(actor)):
    with transaction() as conn:
        return service.list_series(conn)


@router.post('/patrol_reviews/claim-ticket')
def claim_ticket(data: ClaimTicket, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.claim_ticket(conn, user, data)
        record(conn, user, 'patrol_reviews.claim_ticket')
        return output


@router.post('/patrol_reviews/recompute')
def recompute(data: RecomputeReviews, user=Depends(actor)):
    allow(user, ('operator', 'reviewer'))
    return service.recompute_job(transaction, user, data)


@router.get('/patrol_reviews/recompute/{token}')
def recompute_status(token: str, user=Depends(actor)):
    with transaction() as conn:
        return service.view_job(conn, user, token)
