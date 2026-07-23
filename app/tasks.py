import logging

from app.celery_app import celery_app
from app.ingest.pipeline import run_ingest

logger = logging.getLogger(__name__)


@celery_app.task(name="ingest_repo")
def ingest_repo_task(repo_id: int) -> None:
    """
    Runs the full clone -> parse -> load -> aggregate pipeline for one repo.

    Deliberately NOT configured with automatic retries: run_ingest is not
    yet idempotent against a partially-completed prior run (re-inserting a
    commit sha that's already stored hits the (repo_id, sha) unique
    constraint - see README "Known limitations"). A retry here would just
    fail the same way. run_ingest already catches its own exceptions and
    records them on the repo row (status=failed, error_message set), so a
    human/UI can decide whether to re-trigger via POST /repos.
    """
    run_ingest(repo_id)