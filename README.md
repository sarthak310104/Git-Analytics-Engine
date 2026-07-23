# Git History Analytics Engine

Ingests a repository's full commit history and exposes a queryable backend
over three questions that plain `git log` can't answer directly:

1. **Churn** — which files get rewritten the most, and when?
2. **Co-change** — which files change together more often than chance would predict?
3. **Ownership drift** — who "owns" a file, and has that changed over time?

The interesting problem here isn't parsing git — it's modeling files and
commits as a graph and answering neighborhood/correlation queries over it
**using plain Postgres**, without reaching for a graph database.

## Architecture

```
POST /repos --> Celery task queued (Redis broker) --> worker process picks it up
                                                              |
                                     clone/fetch --> git log --numstat --> parse --> Postgres
                                                                                        |
                                                                     precomputed co-change pairs
                                                                                        |
                                                      FastAPI read endpoints (churn / cochange / ownership)
```

- `app/ingest/clone.py` — clones (or fetches, if already cloned) a repo to local disk.
- `app/ingest/parser.py` — streams `git log --no-merges --numstat` and yields structured commits.
- `app/ingest/pipeline.py` — orchestrates clone → parse → bulk insert → aggregate, updating `repos.status` as it goes.
- `app/tasks.py` / `app/celery_app.py` — the Celery task that runs the pipeline, and its broker/backend config. The API process only enqueues; a separate worker process does the actual clone/parse/load, so a slow ingest can't block request handling and can be scaled out independently.
- `app/models.py` — the relational schema (see below).
- `app/services/*.py` — the actual analytics queries, in raw SQL for the heavy ones.
- `app/routers/*.py` — thin FastAPI endpoints over the services.

## Data model

```
repos (1) --- (N) commits (1) --- (N) commit_files (N) --- (1) file_paths
                                                                    |
repos (1) --------------------------------------------- (N) cochange_pairs
```

`commit_files` is the edge table everything derives from: one row per
(commit, file) pair touched, with additions/deletions/change_type.
`cochange_pairs` is a **materialized** table, recomputed after each ingest,
so read queries don't re-run the expensive self-join live.

## The co-change algorithm (the core of the project)

Two files "co-change" if the same commit touches both. Modeled relationally,
that's a self-join of `commit_files` on `commit_id`:

```sql
SELECT a.file_id, b.file_id, count(DISTINCT a.commit_id)
FROM commit_files a
JOIN commit_files b ON a.commit_id = b.commit_id AND a.file_id < b.file_id
GROUP BY a.file_id, b.file_id
```

Two design decisions make this tractable and useful instead of noisy:

1. **Mega-commit exclusion.** A commit touching *k* files contributes
   `k*(k-1)/2` pairs to the join. A single 2,000-file commit (a formatter
   run, a vendored dependency bump) would generate ~2M pairs and dominate
   every file's neighborhood with noise. Commits above
   `MEGA_COMMIT_FILE_THRESHOLD` (default 50) are still stored for
   churn/ownership but excluded from co-change aggregation.

2. **Association-rule metrics, not raw counts.** Raw co-occurrence count is
   dominated by file popularity — `README.md` co-occurs with everything
   because it's touched constantly, not because it's *coupled* to anything.
   Instead we compute, per pair (A, B):
   - `support`    = P(a commit touches both A and B)
   - `confidence` = P(touches B | touches A)  (and the reverse)
   - `lift`       = confidence(A→B) / P(touches B)

   `lift > 1` means A and B change together *more than chance would
   predict* given how often B changes on its own. That's what actually
   surfaces hidden coupling (e.g. a model file and its serializer that
   always move together despite neither being individually "hot").

A composite index on `commit_files(file_id, commit_id)` is what keeps the
join affordable at scale — see `models.py` for the full indexing rationale.

## Ownership drift

For a file, bucket its commits by quarter (configurable), compute each
author's share of commits in that bucket, and take the plurality author per
bucket (`ROW_NUMBER() OVER (PARTITION BY period ORDER BY commit_count DESC)`).
Comparing the plurality author across consecutive buckets is how a caller
detects a drift event — the file's de facto owner changed.

`bus_factor_risk()` is the inverse query: files where one author holds
≥ 75% of all commits — a single-point-of-failure list.

## Running it

```bash
docker compose up -d          # starts Postgres (5432) and Redis (6379)
pip install -r requirements.txt
uvicorn app.main:app --reload             # terminal 1: API
celery -A app.tasks worker --loglevel=info  # terminal 2: ingest worker
```

The API only enqueues ingest jobs — nothing will actually get cloned/parsed
until the worker process is also running.

Then:

```bash
curl -X POST localhost:8000/repos -d '{"url": "https://github.com/psf/requests"}' -H 'Content-Type: application/json'
# -> {"id": 1, "status": "pending", ...}

curl localhost:8000/repos/1                       # poll until status == "ready"
curl "localhost:8000/repos/1/churn/top?limit=10"
curl "localhost:8000/repos/1/cochange?path=requests/models.py"
curl "localhost:8000/repos/1/ownership?path=requests/models.py"
curl "localhost:8000/repos/1/ownership/drift?path=requests/models.py"
curl "localhost:8000/repos/1/ownership/bus-factor?threshold=0.8"
```

Ingest runs as a FastAPI background task; poll `GET /repos/{id}` for status
(`pending` → `cloning` → `parsing` → `aggregating` → `ready`, or `failed`
with `error_message` set).

## API reference

| Endpoint | Purpose |
|---|---|
| `POST /repos` | Register a repo URL and kick off ingest |
| `GET /repos` / `GET /repos/{id}` | List / poll ingest status |
| `GET /repos/{id}/churn/top` | Highest-churn files (`limit`, `since`, `until`) |
| `GET /repos/{id}/churn/timeseries?path=` | Additions/deletions over time for one file (`bucket`) |
| `GET /repos/{id}/cochange?path=` | Co-change neighbors ranked by lift (`limit`, `min_support`) |
| `GET /repos/{id}/ownership?path=` | Author breakdown for one file |
| `GET /repos/{id}/ownership/drift?path=` | Dominant author per time bucket |
| `GET /repos/{id}/ownership/bus-factor` | Files with a single dominant owner (`threshold`, `min_commits`) |

## Known limitations / future work

- **Rename lineage**: a rename is resolved to its new path at ingest time
  (`ingest/parser.py:resolve_rename`), so churn/ownership *before* a rename
  aren't currently linked to the file's post-rename identity. Proper
  lineage would need a `file_identity` table tracking rename chains — noted
  as the natural next feature rather than solved here.
- **Merge commits are excluded** from churn/co-change (`--no-merges`):
  their numstat diff conflates two lines of history into one changeset,
  which would distort both signals. This means a merge-heavy workflow
  (e.g. squash-free PR merges) will show less churn than actually occurred;
  worth revisiting with `--first-parent` semantics if that matters for a
  given repo.
- **Ingest is not idempotent against a partial prior run.** Re-running
  ingest for a repo that already has some commits stored will hit the
  `(repo_id, sha)` unique constraint on the commits already loaded.
  This is why the Celery task (`app/tasks.py`) does **not** use automatic
  retries — a retry would replay the same failing insert. Fixing this
  properly means switching the bulk insert to `INSERT ... ON CONFLICT DO
  NOTHING` (or checking existing shas before insert) so ingest can resume
  or re-run safely; that's the natural next piece of work before enabling
  retries or supporting "re-ingest to pick up new commits" for real.
- **No auth** — this is a read-mostly analytics API with no multi-tenant
  concerns yet; would need API keys / rate limiting before being exposed
  publicly.