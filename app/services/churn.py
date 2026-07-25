from sqlalchemy import text
from sqlalchemy.orm import Session


def top_churn(db: Session, repo_id: int, limit: int = 20, since=None, until=None):
    """
    Churn here = additions + deletions, summed per file IDENTITY (i.e.
    merged across any renames -- see models.FileIdentity), not per raw path
    row. This is a proxy for "how much has this file been fought with" --
    distinct from co-change, which is about *which other files* move with
    it. A file can have very high churn (rewritten constantly) while having
    low co-change lift if it's edited in isolation.
    """
    sql = text(
        """
        SELECT
            fi.current_path AS path,
            fi.id AS identity_id,
            count(DISTINCT cf.commit_id) AS commit_count,
            sum(cf.additions) AS total_additions,
            sum(cf.deletions) AS total_deletions,
            sum(cf.additions + cf.deletions) AS total_churn,
            count(DISTINCT c.author_email) AS distinct_authors
        FROM commit_files cf
        JOIN commits c ON c.id = cf.commit_id
        JOIN file_paths fp ON fp.id = cf.file_id
        JOIN file_identities fi ON fi.id = fp.identity_id
        WHERE c.repo_id = :repo_id
          AND (CAST(:since AS timestamptz) IS NULL OR c.committed_at >= CAST(:since AS timestamptz))
          AND (CAST(:until AS timestamptz) IS NULL OR c.committed_at <= CAST(:until AS timestamptz))
        GROUP BY fi.id, fi.current_path
        ORDER BY total_churn DESC
        LIMIT :limit
        """
    )
    return db.execute(
        sql, {"repo_id": repo_id, "limit": limit, "since": since, "until": until}
    ).mappings().all()


def churn_timeseries(db: Session, repo_id: int, identity_id: int, bucket: str = "week"):
    if bucket not in {"day", "week", "month", "quarter"}:
        bucket = "week"
    sql = text(
        f"""
        SELECT
            date_trunc(:bucket, c.committed_at) AS period,
            sum(cf.additions) AS additions,
            sum(cf.deletions) AS deletions,
            count(DISTINCT cf.commit_id) AS commit_count
        FROM commit_files cf
        JOIN commits c ON c.id = cf.commit_id
        JOIN file_paths fp ON fp.id = cf.file_id
        WHERE c.repo_id = :repo_id AND fp.identity_id = :identity_id
        GROUP BY period
        ORDER BY period
        """
    )
    return db.execute(
        sql, {"repo_id": repo_id, "identity_id": identity_id, "bucket": bucket}
    ).mappings().all()