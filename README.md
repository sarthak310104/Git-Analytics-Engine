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
frontend/ (static, served at /ui) --> fetches --> FastAPI read endpoints
                                                          ^
POST /repos --> Celery task queued (Redis broker) --> worker process picks it up
                                                              |
                                     clone/fetch --> git log --numstat --> parse --> Postgres
                                                                                        |
                                                                     precomputed co-change pairs
```

- `app/ingest/clone.py` — clones (or fetches, if already cloned) a repo to local disk.
- `app/ingest/parser.py` — streams `git log --no-merges --numstat` and yields structured commits.
- `app/ingest/pipeline.py` — orchestrates clone → parse → bulk insert → aggregate, updating `repos.status` as it goes.
- `app/tasks.py` / `app/celery_app.py` — the Celery task that runs the pipeline, and its broker/backend config. The API process only enqueues; a separate worker process does the actual clone/parse/load, so a slow ingest can't block request handling and can be scaled out independently.
- `app/models.py` — the relational schema (see below).
- `app/services/*.py` — the actual analytics queries, in raw SQL for the heavy ones.
- `app/routers/*.py` — thin FastAPI endpoints over the services.
- `app/security.py` — API key auth + Redis-backed rate limiting (see "Auth & rate limiting" below).
- `frontend/` — a static page (no build step) served directly off the FastAPI app at `/ui`: repo ingest + status polling, a churn bar chart, a D3 force-directed co-change graph, an ownership-drift "strata" strip, and a bus-factor table.

## Data model

```
repos (1) --- (N) commits (1) --- (N) commit_files (N) --- (1) file_paths (N) --- (1) file_identities
                                                                                            |
repos (1) --------------------------------------------------------------------- (N) cochange_pairs
```

`commit_files` is the edge table everything derives from: one row per
(commit, file) pair touched, with additions/deletions/change_type.
`file_paths` are literal path strings that ever existed; several can point
at one `file_identities` row when a rename links them (see "Rename lineage"
below) -- that identity, not the raw path, is what churn/co-change/
ownership actually group by.
`cochange_pairs` is a **materialized** table, recomputed after each ingest,
so read queries don't re-run the expensive self-join live.

## The co-change algorithm (the core of the project)

Two files "co-change" if the same commit touches both. Modeled relationally,
that's a self-join of `commit_files` on `commit_id` (simplified here for
clarity -- the actual query in `services/cochange.py` joins each side up to
its `file_identities` row first, so a rename doesn't fracture the pairing;
see "Rename lineage" below):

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

## Rename lineage

A rename shouldn't fracture a file's history into two unrelated files.
`old_name.py` before a rename and `new_name.py` after it should contribute
to the *same* churn total, the *same* co-change edges, the *same* ownership
picture -- not two disconnected ones.

Modeled with a `file_identities` table: `file_paths` rows are literal path
strings that ever existed, and each belongs to exactly one `FileIdentity`.
A rename links the old and new path to the same identity; every query
(churn, co-change, ownership) groups by identity, not raw path.

The one non-obvious part is traversal order. `git log` walks **newest
first**, so by the time we reach a rename commit, we've already seen the
*new* path (from later history) but not yet the *old* path (which only
shows up in older commits, still to come). So inheritance runs the
opposite direction you'd naively guess: the new path's identity (already
known) gets inherited *by* the old path (seen for the first time right
here) -- see `get_or_create_file` in `ingest/pipeline.py` for exactly how,
and the docstring for the reasoning. This also means an identity's
`current_path` is always correct with zero extra bookkeeping: the first
time a path is ever seen for a given identity IS the newest one, by
construction of the traversal order. Tested against a real multi-hop
rename chain (`A -> B -> C`) to confirm it collapses into one identity, not
solely reasoned about in the abstract.

**One honest edge case, not solved here**: if a path name is *reused* for
an unrelated file later (delete `utils.py`, and much later create a
brand-new, unrelated `utils.py`), the path-keyed lookup would incorrectly
link them as one identity. This is the same ambiguity git's own rename
detection has -- there's no stable file ID in git, only heuristics -- and
disambiguating "same path, different file" in general needs content
similarity, not just path matching. Out of scope here.

**A second edge case, this one confirmed against real data, not just
reasoned about**: git's rename detection has a similarity threshold
(~50% by default) -- if a move is bundled with a heavy content rewrite in
the *same* commit, git can't tell it's "the same file" at all, and no flag
recovers that (proved this with a synthetic test: even `-M10%`, an
aggressive override, didn't detect a rename where the new file's content
was ~0% similar to the old one -- see the git history for how). This is
almost certainly what's happening with Flask's own `flask/app.py` ->
`src/flask/app.py` move: it stays as two disconnected identities in our
data even with rename lineage fully working, because the move most likely
bundled real content changes and git itself never recorded a link between
the two paths -- there's no rename event in the diff for us to find,
regardless of how the ingest code is written. `RENAME_SIMILARITY_THRESHOLD`
(env var, passed as `-M<n>%`) is a real lever to try lowering if this
matters for a specific repo, but isn't guaranteed -- below some point of
actual dissimilarity, no threshold helps.

## Running it

> **If you've ingested repos with an older version of this schema**: this
> version added a table (`file_identities`), a column (`file_paths.identity_id`),
> and two unique constraints (`commit_files(commit_id, file_id)`,
> `cochange_pairs(repo_id, identity_a_id, identity_b_id)`). There's no
> migration tool here yet (see "Known limitations"), and `create_all` only
> creates *missing* tables -- it won't alter existing ones. Existing local
> data will hit `column does not exist` errors. Wipe and start clean:
> ```bash
> docker compose down -v   # drops the Postgres volume
> docker compose up -d
> ```
> then re-ingest.

```bash
docker compose up -d          # starts Postgres (5432) and Redis (6379)
pip install -r requirements.txt
uvicorn app.main:app --reload             # terminal 1: API
celery -A app.tasks worker --loglevel=info  # terminal 2: ingest worker
```

The API only enqueues ingest jobs — nothing will actually get cloned/parsed
until the worker process is also running.

Open **`http://localhost:8000/ui/`** for the frontend (repo ingest, churn
chart, co-change graph, ownership drift, bus-factor table) — or drive it
directly:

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

Ingest runs as a Celery task; poll `GET /repos/{id}` for status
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

## Auth & rate limiting

Both are real, both are **off by default** — this is a portfolio/demo
project and the default should work with zero setup, but the mechanism
underneath isn't a stub.

- **API key auth** (`app/security.py:require_api_key`): set `API_KEYS`
  (comma-separated) and every request to `/repos*` needs a matching
  `X-API-Key` header, or it's a `401`. Leave `API_KEYS` unset and auth is
  fully off — no header required. The frontend has an optional "API key"
  field (persisted in `localStorage`) that sends this header when filled in.
- **Rate limiting** (`app/security.py:enforce_rate_limit`): a fixed-window
  counter — requests per identity (API key if set, else client IP) per
  rolling minute, default 60, configurable via `RATE_LIMIT_PER_MINUTE`.
  Backed by the **same Redis instance already running for Celery** — no new
  infra to stand up. Deliberately **fails open**: if Redis is unreachable,
  the limiter logs a warning and lets the request through rather than
  taking the API down over an infra hiccup on a protective-but-not-critical
  path. Auth (`require_api_key`) is the actual security boundary and fails
  closed; rate limiting is not.

```bash
API_KEYS=dev-key-123 RATE_LIMIT_PER_MINUTE=30 uvicorn app.main:app --reload
curl localhost:8000/repos -H "X-API-Key: dev-key-123"
```

What this intentionally does **not** do: per-user accounts, key issuance/
rotation, or scoped permissions. It's a single shared-secret gate plus a
global rate limit — enough to stop casual abuse of a publicly-exposed demo,
not a real multi-tenant auth system.

## Known limitations / future work

- **Merge commits are excluded** from churn/co-change (`--no-merges`), and this
  was investigated rather than left as a guess. The tempting fix is a
  combined/dense diff (`--cc --numstat`, or `--diff-merges=first-parent`) so
  merges contribute their own numstat line instead of nothing. Tested against
  a real merge conflict and rejected: `--cc`'s **patch text** correctly omits
  files that were untouched by the merge (inherited cleanly from one parent),
  but `--cc --numstat`'s line counts do **not** apply that same
  de-duplication — every mode that diffs a merge against its first parent
  (`-c`, `-m`, `--diff-merges=first-parent`) reports the *entire* cumulative
  diff the branch introduced, not just the merge's own edits. Since we also
  walk each feature-branch commit individually in the same traversal, adding
  any of these would double-count every file the branch touched. The only
  clean alternative — `--first-parent` for *traversal*, not just diff display
  — avoids that, but attributes the whole branch's work to whoever performed
  the merge (often not the actual authors on a GitHub PR workflow), which
  would corrupt ownership specifically. Net result: excluding merge commits
  entirely is the least-wrong option, not a placeholder. The real, narrow gap
  is manual conflict-resolution edits made at merge time — genuinely new
  content that exists nowhere else — which would need real unified-diff
  parsing (not numstat) to isolate correctly; not attempted here.
- **No real migration tool.** Schema changes (like this round's rename-lineage
  table/column additions) require wiping the dev database and re-ingesting
  (see the callout in "Running it") instead of an `ALTER TABLE` migration.
  `Base.metadata.create_all` is fine for a portfolio project's first pass;
  Alembic is the natural next step before this schema needs to change again
  without losing data.