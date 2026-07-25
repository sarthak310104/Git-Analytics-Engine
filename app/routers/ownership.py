from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.routers._common import get_ready_repo, resolve_identity_id
from app.security import enforce_rate_limit, require_api_key
from app.services import ownership as ownership_service

router = APIRouter(
    prefix="/repos/{repo_id}/ownership",
    tags=["ownership"],
    dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)],
)


@router.get("")
def ownership(repo_id: int, path: str, db: Session = Depends(get_db)):
    get_ready_repo(db, repo_id)
    identity_id = resolve_identity_id(db, repo_id, path)
    return ownership_service.file_ownership(db, repo_id, identity_id)


@router.get("/drift")
def drift(
    repo_id: int,
    path: str,
    bucket: str = Query("quarter", pattern="^(month|quarter|year)$"),
    db: Session = Depends(get_db),
):
    get_ready_repo(db, repo_id)
    identity_id = resolve_identity_id(db, repo_id, path)
    return ownership_service.ownership_drift(db, repo_id, identity_id, bucket=bucket)


@router.get("/bus-factor")
def bus_factor(
    repo_id: int,
    min_commits: int = Query(5, ge=1),
    threshold: float = Query(0.75, ge=0.0, le=1.0),
    limit: int = Query(50, le=500),
    db: Session = Depends(get_db),
):
    get_ready_repo(db, repo_id)
    return ownership_service.bus_factor_risk(
        db, repo_id, min_commits=min_commits, threshold=threshold, limit=limit
    )