import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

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

# Local-dev CORS: the frontend is served from this same app at /ui, but this
# also lets you open frontend/index.html directly from disk (file://) or
# serve it separately during development without fighting CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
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


_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="ui")
    logging.getLogger(__name__).info("Serving frontend from %s at /ui", _FRONTEND_DIR)
else:
    logging.getLogger(__name__).warning(
        "frontend/ not found at %s -- /ui will 404 until it exists and the server is restarted "
        "(this check only runs once at startup)",
        _FRONTEND_DIR,
    )


@app.get("/")
def root_redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/ui/")