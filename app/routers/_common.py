from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Repo, RepoStatus, FilePath


def get_ready_repo(db: Session, repo_id: int) -> Repo:
    repo = db.get(Repo, repo_id)
    if repo is None:
        raise HTTPException(404, "repo not found")
    if repo.status != RepoStatus.ready:
        raise HTTPException(409, f"repo is not ready yet (status={repo.status.value})")
    return repo


def resolve_identity_id(db: Session, repo_id: int, path: str) -> int:
    """
    Looks up the path AS GIVEN and returns its FileIdentity id, not the raw
    FilePath id -- callers want the file's full history including any
    renames, and identity_id is what every query groups on now. Querying by
    an old (pre-rename) path still works and returns the same identity as
    the current path, since both FilePath rows point at it.
    """
    fp = db.query(FilePath).filter(FilePath.repo_id == repo_id, FilePath.path == path).one_or_none()
    if fp is None:
        raise HTTPException(404, f"no file at path '{path}' in this repo")
    return fp.identity_id