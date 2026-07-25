from sqlalchemy import text
from sqlalchemy.orm import Session

# This is the core of the "graph" problem, expressed as a relational query
# instead of a graph-DB traversal:
#
#   - Two files are an "edge" if they were touched by the same commit.
#   - We self-join commit_files on commit_id, then join each side up to its
#     FileIdentity (identity_a < identity_b to avoid double-counting/self-
#     pairs) -- so a rename doesn't fracture one file's co-change history
#     into two disconnected identities on either side of the rename commit.
#   - Mega-commits (see config.mega_commit_file_threshold) are excluded:
#     a commit touching k files contributes k*(k-1)/2 pairs, so a handful of
#     huge commits (vendored deps, formatter runs) would dominate every
#     file's neighborhood with noise.
#   - We report association-rule-style metrics rather than a raw count,
#     because raw co-occurrence count is dominated by file popularity:
#       support(A,B)        = P(commit touches both A and B)
#       confidence(A -> B)  = P(commit touches B | it touched A)
#       lift(A,B)           = confidence(A->B) / P(touches B)
#     lift > 1 means A and B change together more than chance would predict
#     given how often B changes on its own -- this is what actually surfaces
#     "these files are coupled" rather than "these files are both popular".
#
# The composite index on commit_files(file_id, commit_id) is what keeps this
# join tractable; see models.py.

_RECOMPUTE_SQL = text(
    """
    WITH commit_totals AS (
        SELECT count(*) AS total
        FROM commits
        WHERE repo_id = :repo_id AND NOT is_mega_commit
    ),
    identity_totals AS (
        SELECT fp.identity_id, count(DISTINCT cf.commit_id) AS commit_count
        FROM commit_files cf
        JOIN commits c ON c.id = cf.commit_id
        JOIN file_paths fp ON fp.id = cf.file_id
        WHERE c.repo_id = :repo_id AND NOT c.is_mega_commit
        GROUP BY fp.identity_id
    ),
    pairs AS (
        SELECT a_fp.identity_id AS identity_a_id, b_fp.identity_id AS identity_b_id,
               count(DISTINCT a.commit_id) AS pair_count
        FROM commit_files a
        JOIN commit_files b ON a.commit_id = b.commit_id
        JOIN file_paths a_fp ON a_fp.id = a.file_id
        JOIN file_paths b_fp ON b_fp.id = b.file_id
        JOIN commits c ON c.id = a.commit_id
        WHERE c.repo_id = :repo_id AND NOT c.is_mega_commit
          AND a_fp.identity_id < b_fp.identity_id
        GROUP BY a_fp.identity_id, b_fp.identity_id
    )
    INSERT INTO cochange_pairs
        (repo_id, identity_a_id, identity_b_id, pair_count, support,
         confidence_a_to_b, confidence_b_to_a, lift)
    SELECT
        :repo_id,
        p.identity_a_id,
        p.identity_b_id,
        p.pair_count,
        p.pair_count::float / ct.total,
        p.pair_count::float / ia.commit_count,
        p.pair_count::float / ib.commit_count,
        (p.pair_count::float / ia.commit_count) / (ib.commit_count::float / ct.total)
    FROM pairs p
    JOIN identity_totals ia ON ia.identity_id = p.identity_a_id
    JOIN identity_totals ib ON ib.identity_id = p.identity_b_id
    CROSS JOIN commit_totals ct
    WHERE ct.total > 0
    """
)

_DELETE_SQL = text("DELETE FROM cochange_pairs WHERE repo_id = :repo_id")


def recompute_cochange_pairs(db: Session, repo_id: int) -> None:
    db.execute(_DELETE_SQL, {"repo_id": repo_id})
    db.execute(_RECOMPUTE_SQL, {"repo_id": repo_id})
    db.commit()


def top_cochanges_for_file(
    db: Session, repo_id: int, identity_id: int, limit: int = 20, min_support: float = 0.0
):
    """
    Returns co-change neighbors of a file identity ordered by lift (strength
    of correlation), regardless of which side of the pair it landed on when
    identity_a < identity_b was enforced at insert time. other_file_path is
    that neighbor identity's *current* path, even if the coupling was
    originally observed against an older name on either side.
    """
    sql = text(
        """
        SELECT
            fi.current_path AS other_file_path,
            CASE WHEN identity_a_id = :identity_id THEN identity_b_id ELSE identity_a_id END AS other_identity_id,
            pair_count,
            support,
            CASE WHEN identity_a_id = :identity_id THEN confidence_a_to_b ELSE confidence_b_to_a END AS confidence,
            lift
        FROM cochange_pairs cp
        JOIN file_identities fi
          ON fi.id = CASE WHEN cp.identity_a_id = :identity_id THEN cp.identity_b_id ELSE cp.identity_a_id END
        WHERE cp.repo_id = :repo_id AND (cp.identity_a_id = :identity_id OR cp.identity_b_id = :identity_id)
          AND support >= :min_support
        ORDER BY lift DESC, pair_count DESC
        LIMIT :limit
        """
    )
    return db.execute(
        sql, {"repo_id": repo_id, "identity_id": identity_id, "min_support": min_support, "limit": limit}
    ).mappings().all()