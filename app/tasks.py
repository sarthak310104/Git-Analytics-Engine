import logging

from app.celery_app import celery_app
from app.ingest.pipeline import run_ingest

logger = logging.getLogger(__name__)


@celery_app.task(name="ingest_repo", bind=True, max_retries=3, default_retry_delay=60)
def ingest_repo_task(self, repo_id: int) -> None:
    """
    Runs the full clone -> parse -> load -> aggregate pipeline for one repo.

    Retries up to 3 times (60s apart) on any failure. This is safe now that
    the bulk inserts in pipeline.py are idempotent (ON CONFLICT DO NOTHING
    on both commits and commit_files) -- a retry re-walks the full commit
    history but silently no-ops everything already stored, so it resumes
    rather than duplicating or erroring. run_ingest still records the
    failure on the repo row (status, error_message) on every attempt,
    including ones that go on to succeed on retry -- that status is
    transient in that case, the final ready/failed state is what matters.
    """
    try:
        run_ingest(repo_id)
    except Exception as exc:
        raise self.retry(exc=exc)