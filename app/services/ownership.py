from sqlalchemy import text
from sqlalchemy.orm import Session


def file_ownership(db: Session, repo_id: int, identity_id: int):
    """Current-state ownership breakdown for a file identity (spans renames): each author's share of commits and lines."""
    sql = text(
        """
        WITH per_author AS (
            SELECT
                c.author_email,
                max(c.author_name) AS author_name,
                count(DISTINCT cf.commit_id) AS commit_count,
                sum(cf.additions + cf.deletions) AS lines_changed,
                max(c.committed_at) AS last_touched
            FROM commit_files cf
            JOIN commits c ON c.id = cf.commit_id
            JOIN file_paths fp ON fp.id = cf.file_id
            WHERE c.repo_id = :repo_id AND fp.identity_id = :identity_id
            GROUP BY c.author_email
        ),
        totals AS (SELECT sum(commit_count) AS total_commits FROM per_author)
        SELECT
            pa.author_email,
            pa.author_name,
            pa.commit_count,
            pa.lines_changed,
            pa.last_touched,
            pa.commit_count::float / NULLIF(t.total_commits, 0) AS commit_share
        FROM per_author pa CROSS JOIN totals t
        ORDER BY pa.commit_count DESC
        """
    )
    return db.execute(sql, {"repo_id": repo_id, "identity_id": identity_id}).mappings().all()


def ownership_drift(db: Session, repo_id: int, identity_id: int, bucket: str = "quarter"):
    """
    Per time-bucket, each author's share of that file identity's commits
    (spans renames), plus which author was dominant (plurality) that
    period. Comparing `dominant_author` across consecutive rows is how a
    caller detects a drift event -- the file's de facto owner changed.
    """
    if bucket not in {"month", "quarter", "year"}:
        bucket = "quarter"
    sql = text(
        f"""
        WITH bucketed AS (
            SELECT
                date_trunc(:bucket, c.committed_at) AS period,
                c.author_email,
                max(c.author_name) AS author_name,
                count(DISTINCT cf.commit_id) AS commit_count
            FROM commit_files cf
            JOIN commits c ON c.id = cf.commit_id
            JOIN file_paths fp ON fp.id = cf.file_id
            WHERE c.repo_id = :repo_id AND fp.identity_id = :identity_id
            GROUP BY period, c.author_email
        ),
        period_totals AS (
            SELECT period, sum(commit_count) AS total FROM bucketed GROUP BY period
        ),
        ranked AS (
            SELECT
                b.*,
                pt.total AS period_total,
                b.commit_count::float / pt.total AS share,
                row_number() OVER (PARTITION BY b.period ORDER BY b.commit_count DESC) AS rnk
            FROM bucketed b
            JOIN period_totals pt ON pt.period = b.period
        )
        SELECT period, author_email, author_name, commit_count, period_total, share
        FROM ranked
        WHERE rnk = 1
        ORDER BY period
        """
    )
    return db.execute(
        sql, {"repo_id": repo_id, "identity_id": identity_id, "bucket": bucket}
    ).mappings().all()


def bus_factor_risk(db: Session, repo_id: int, min_commits: int = 5, threshold: float = 0.75, limit: int = 50):
    """
    File identities (spans renames) where a single author holds >= threshold
    share of all commits touching that file (and the file has at least
    min_commits total, to avoid flagging brand-new files with one
    contributor by definition). Classic single-point-of-failure /
    bus-factor signal.
    """
    sql = text(
        """
        WITH per_identity_author AS (
            SELECT
                fp.identity_id,
                c.author_email,
                max(c.author_name) AS author_name,
                count(DISTINCT cf.commit_id) AS commit_count
            FROM commit_files cf
            JOIN commits c ON c.id = cf.commit_id
            JOIN file_paths fp ON fp.id = cf.file_id
            WHERE c.repo_id = :repo_id
            GROUP BY fp.identity_id, c.author_email
        ),
        per_identity_totals AS (
            SELECT identity_id, sum(commit_count) AS total_commits
            FROM per_identity_author GROUP BY identity_id
        ),
        ranked AS (
            SELECT
                pia.*,
                pit.total_commits,
                pia.commit_count::float / pit.total_commits AS share,
                row_number() OVER (PARTITION BY pia.identity_id ORDER BY pia.commit_count DESC) AS rnk
            FROM per_identity_author pia
            JOIN per_identity_totals pit ON pit.identity_id = pia.identity_id
        )
        SELECT fi.current_path AS path, r.identity_id, r.author_name, r.author_email, r.commit_count, r.total_commits, r.share
        FROM ranked r
        JOIN file_identities fi ON fi.id = r.identity_id
        WHERE r.rnk = 1 AND r.total_commits >= :min_commits AND r.share >= :threshold
        ORDER BY r.total_commits DESC
        LIMIT :limit
        """
    )
    return db.execute(
        sql,
        {"repo_id": repo_id, "min_commits": min_commits, "threshold": threshold, "limit": limit},
    ).mappings().all()