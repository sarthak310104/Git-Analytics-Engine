import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.db import SessionLocal
from app.models import Repo, RepoStatus, Commit, FilePath, FileIdentity, CommitFile
from app.ingest.clone import clone_or_update, default_branch, CloneError
from app.ingest.parser import iter_commits
from app.services.cochange import recompute_cochange_pairs

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def run_ingest(repo_id: int) -> None:
    """
    Entry point for a background ingest job. Owns its own DB session since
    it may run in a separate thread/task from the request that triggered it.

    Records the failure on the repo row AND re-raises, so Celery's retry
    logic (see app/tasks.py) sees the task as failed and can retry it. This
    is only safe because the bulk inserts in _run_ingest are now idempotent
    (ON CONFLICT DO NOTHING) -- a retry re-walks the full commit history but
    silently skips everything already stored instead of erroring on it.
    """
    db = SessionLocal()
    try:
        repo = db.get(Repo, repo_id)
        if repo is None:
            return
        _run_ingest(db, repo)
    except Exception as exc:  # noqa: BLE001 - record it on the repo row, then propagate
        logger.exception("ingest failed for repo %s", repo_id)
        repo = db.get(Repo, repo_id)
        if repo is not None:
            repo.status = RepoStatus.failed
            repo.error_message = str(exc)
            db.commit()
        raise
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
        raise

    branch = default_branch(repo_dir)
    repo.default_branch = branch
    repo.status = RepoStatus.parsing
    db.commit()

    # path -> (file_id, identity_id). Preloaded so re-ingesting an existing
    # repo reuses identities instead of creating duplicates.
    path_info: dict[str, tuple[int, int]] = {
        fp.path: (fp.id, fp.identity_id)
        for fp in db.query(FilePath).filter(FilePath.repo_id == repo.id)
    }

    def get_or_create_file(path: str, inherit_identity_id: int | None = None) -> tuple[int, int]:
        """
        Returns (file_id, identity_id) for path, creating the FilePath (and
        a fresh FileIdentity, unless inherit_identity_id is given) if this
        path hasn't been seen yet.

        `git log` walks newest-first, so for a rename commit we always see
        the NEW path before the OLD path (the old path only appears in
        earlier/older commits, processed later in this loop). That means:
        by the time we reach a rename, the new path's identity already
        exists (or gets created fresh here), and the old path -- seen for
        the first time -- inherits it via inherit_identity_id. This is also
        why a brand-new identity's current_path is always correct without
        any extra bookkeeping: the first time we ever see a path for a given
        identity IS the newest one, by construction of the traversal order.
        """
        info = path_info.get(path)
        if info is not None:
            return info
        identity_id = inherit_identity_id
        if identity_id is None:
            fi = FileIdentity(repo_id=repo.id, current_path=path)
            db.add(fi)
            db.flush()
            identity_id = fi.id
        fp = FilePath(repo_id=repo.id, path=path, identity_id=identity_id)
        db.add(fp)
        db.flush()  # need the PK, but batching keeps this cheap relative to commit volume
        path_info[path] = (fp.id, identity_id)
        return fp.id, identity_id

    commit_batch: list[dict] = []
    commit_file_rows: list[tuple[str, list[dict]]] = []  # (sha, rows) pending commit_id backfill
    total_commits = 0

    def flush_batch():
        nonlocal commit_batch, commit_file_rows
        if not commit_batch:
            return
        # ON CONFLICT DO NOTHING makes this safe to re-run: a commit we've
        # already stored (from a prior partial/crashed ingest, or a repeat
        # ingest to pick up new commits) is silently skipped instead of
        # raising on the (repo_id, sha) unique constraint. This is what
        # lets ingest be retried automatically -- see app/tasks.py.
        db.execute(
            pg_insert(Commit).on_conflict_do_nothing(index_elements=["repo_id", "sha"]),
            commit_batch,
        )
        db.flush()
        # Map sha -> id for every commit in this batch, whether it was just
        # inserted or already existed from a prior run.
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
            # Same idempotency guarantee for the edge rows: if the commit
            # already existed, its file changes may or may not have been
            # recorded yet (a prior run could have crashed in between), so
            # we always attempt the insert and let the unique constraint
            # on (commit_id, file_id) silently no-op the ones that exist.
            db.execute(
                pg_insert(CommitFile).on_conflict_do_nothing(index_elements=["commit_id", "file_id"]),
                cf_rows,
            )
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
            if fc.change_type == "R" and fc.old_path:
                # New path first: per get_or_create_file's docstring, it's
                # the one we're guaranteed to have already seen (or are
                # seeing for the newest time right now).
                new_file_id, identity_id = get_or_create_file(fc.path)
                # Old path inherits that identity -- this is the link that
                # makes rename lineage work.
                get_or_create_file(fc.old_path, inherit_identity_id=identity_id)
                file_id = new_file_id
            else:
                file_id, _ = get_or_create_file(fc.path)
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