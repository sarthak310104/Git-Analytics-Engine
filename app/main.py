import logging

from fastapi import FastAPI

from app.db import Base, engine
from app.routers import repos, churn, cochange, ownership

logging.basicConfig(level=logging.INFO)

app = FastAPI(
    title="Git History Analytics Engine",
    description=(
        "Ingests a repo's full commit history and exposes a queryable backend "
        "over code churn, ownership drift, and co-change patterns."
    ),
    version="0.1.0",
)


@app.on_event("startup")
def on_startup():
    # For a portfolio project, create_all is fine. For anything longer-lived,
    # swap this for Alembic migrations (see README).
    Base.metadata.create_all(bind=engine)


app.include_router(repos.router)
app.include_router(churn.router)
app.include_router(cochange.router)
app.include_router(ownership.router)


@app.get("/health")
def health():
    return {"status": "ok"}
