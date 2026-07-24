from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Repo, RepoStatus
from app.schemas import RepoCreate, RepoOut
from app.security import enforce_rate_limit, require_api_key
from app.tasks import ingest_repo_task

router = APIRouter(
    prefix="/repos",
    tags=["repos"],
    dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)],
)


def _name_from_url(url: str) -> str:
    path = urlparse(url).path or url
    return path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


@router.post("", response_model=RepoOut, status_code=202)
def create_repo(payload: RepoCreate, db: Session = Depends(get_db)):
    existing = db.query(Repo).filter(Repo.url == payload.url).one_or_none()
    if existing is not None:
        if existing.status in (RepoStatus.pending, RepoStatus.cloning, RepoStatus.parsing, RepoStatus.aggregating):
            return existing
        # Re-trigger ingest (e.g. to pick up new commits, or retry a failed one).
        existing.status = RepoStatus.pending
        existing.error_message = None
        db.commit()
        result = ingest_repo_task.delay(existing.id)
        existing.task_id = result.id
        db.commit()
        return existing

    repo = Repo(url=payload.url, name=_name_from_url(payload.url), status=RepoStatus.pending)
    db.add(repo)
    db.commit()
    db.refresh(repo)
    result = ingest_repo_task.delay(repo.id)
    repo.task_id = result.id
    db.commit()
    return repo


@router.get("", response_model=list[RepoOut])
def list_repos(db: Session = Depends(get_db)):
    return db.query(Repo).order_by(Repo.created_at.desc()).all()


@router.get("/{repo_id}", response_model=RepoOut)
def get_repo(repo_id: int, db: Session = Depends(get_db)):
    repo = db.get(Repo, repo_id)
    if repo is None:
        raise HTTPException(404, "repo not found")
    return repo