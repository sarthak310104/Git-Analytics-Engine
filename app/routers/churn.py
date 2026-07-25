from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.routers._common import get_ready_repo, resolve_identity_id
from app.security import enforce_rate_limit, require_api_key
from app.services import churn as churn_service

router = APIRouter(
    prefix="/repos/{repo_id}/churn",
    tags=["churn"],
    dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)],
)


@router.get("/top")
def top_churn(
    repo_id: int,
    limit: int = Query(20, le=200),
    since: datetime | None = None,
    until: datetime | None = None,
    db: Session = Depends(get_db),
):
    get_ready_repo(db, repo_id)
    return churn_service.top_churn(db, repo_id, limit=limit, since=since, until=until)


@router.get("/timeseries")
def churn_timeseries(
    repo_id: int,
    path: str,
    bucket: str = Query("week", pattern="^(day|week|month|quarter)$"),
    db: Session = Depends(get_db),
):
    get_ready_repo(db, repo_id)
    identity_id = resolve_identity_id(db, repo_id, path)
    return churn_service.churn_timeseries(db, repo_id, identity_id, bucket=bucket)