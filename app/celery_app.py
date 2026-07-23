from celery import Celery

from app.config import settings

celery_app = Celery(
    "git_analytics",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_track_started=True,
    # Ingest is I/O + CPU heavy (clone, parse, bulk insert) and can run long
    # for big repos; don't let the broker consider a worker dead mid-job.
    broker_transport_options={"visibility_timeout": 3600},
    task_acks_late=True,
    worker_prefetch_multiplier=1,
)