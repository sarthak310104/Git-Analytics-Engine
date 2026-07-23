import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session
from sqlalchemy import insert

from app.config import settings
from app.db import SessionLocal
from app.models import Repo, RepoStatus, Commit, FilePath, CommitFile
from app.ingest.clone import clone_or_update, default_branch, CloneError
from app.ingest.parser import iter_commits
from app.services.cochange import recompute_cochange_pairs

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def run_ingest(repo_id: int) -> None:
    """
    Entry point for a background ingest job. Owns its own DB session since
    it may run in a separate thread/task from the request that triggered it.
    """
    db = SessionLocal()
    try:
        repo = db.get(Repo, repo_id)
        if repo is None:
            return
        _run_ingest(db, repo)
    except Exception as exc:  # noqa: BLE001 - surface any failure onto the repo row
        logger.exception("ingest failed for repo %s", repo_id)
        repo = db.get(Repo, repo_id)
        if repo is not None:
            repo.status = RepoStatus.failed
            repo.error_message = str(exc)
            db.commit()
    finally:
        db.close()


def _run_ingest(db: Session, repo: Repo) -> None:
    repo.status = RepoStatus.cloning
    db.commit()

    try:
        repo_dir = clone_or_update(repo.url)
    except CloneError as exc:
        repo.status = RepoStatus.failed
        repo.error_message = str(exc)
        db.commit()
        return

    branch = default_branch(repo_dir)
    repo.default_branch = branch
    repo.status = RepoStatus.parsing
    db.commit()

    file_id_by_path: dict[str, int] = {
        fp.path: fp.id for fp in db.query(FilePath).filter(FilePath.repo_id == repo.id)
    }

    def get_or_create_file_id(path: str) -> int:
        fid = file_id_by_path.get(path)
        if fid is not None:
            return fid
        fp = FilePath(repo_id=repo.id, path=path)
        db.add(fp)
        db.flush()  # need the PK, but batching keeps this cheap relative to commit volume
        file_id_by_path[path] = fp.id
        return fp.id

    commit_batch: list[dict] = []
    commit_file_rows: list[tuple[str, list[dict]]] = []  # (sha, rows) pending commit_id backfill
    total_commits = 0

    def flush_batch():
        nonlocal commit_batch, commit_file_rows
        if not commit_batch:
            return
        db.execute(insert(Commit), commit_batch)
        db.flush()
        # Map sha -> id for the commits we just inserted, for this repo only.
        shas = [c["sha"] for c in commit_batch]
        id_by_sha = dict(
            db.query(Commit.sha, Commit.id)
            .filter(Commit.repo_id == repo.id, Commit.sha.in_(shas))
            .all()
        )
        cf_rows = []
        for sha, rows in commit_file_rows:
            cid = id_by_sha[sha]
            for r in rows:
                r["commit_id"] = cid
                cf_rows.append(r)
        if cf_rows:
            db.execute(insert(CommitFile), cf_rows)
        db.commit()
        commit_batch = []
        commit_file_rows = []

    for pc in iter_commits(repo_dir, branch):
        is_mega = len(pc.files) > settings.mega_commit_file_threshold
        commit_batch.append(
            {
                "repo_id": repo.id,
                "sha": pc.sha,
                "author_name": pc.author_name,
                "author_email": pc.author_email,
                "committed_at": pc.committed_at,
                "message": pc.message[:2000],
                "files_changed_count": len(pc.files),
                "is_mega_commit": is_mega,
            }
        )
        rows = []
        for fc in pc.files:
            file_id = get_or_create_file_id(fc.path)
            rows.append(
                {
                    "file_id": file_id,
                    "additions": max(fc.additions, 0),
                    "deletions": max(fc.deletions, 0),
                    "change_type": fc.change_type,
                }
            )
        commit_file_rows.append((pc.sha, rows))
        total_commits += 1

        if len(commit_batch) >= BATCH_SIZE:
            flush_batch()

    flush_batch()

    repo.total_commits = total_commits
    repo.status = RepoStatus.aggregating
    db.commit()

    recompute_cochange_pairs(db, repo.id)

    repo.status = RepoStatus.ready
    repo.ready_at = datetime.now(timezone.utc)
    db.commit()
