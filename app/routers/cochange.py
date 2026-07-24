from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.routers._common import get_ready_repo, resolve_file_id
from app.security import enforce_rate_limit, require_api_key
from app.services import cochange as cochange_service

router = APIRouter(
    prefix="/repos/{repo_id}/cochange",
    tags=["cochange"],
    dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)],
)


@router.get("")
def cochange_for_file(
    repo_id: int,
    path: str,
    limit: int = Query(20, le=200),
    min_support: float = Query(0.0, ge=0.0, le=1.0),
    db: Session = Depends(get_db),
):
    get_ready_repo(db, repo_id)
    file_id = resolve_file_id(db, repo_id, path)
    return cochange_service.top_cochanges_for_file(
        db, repo_id, file_id, limit=limit, min_support=min_support
    )