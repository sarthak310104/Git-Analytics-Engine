import enum

from sqlalchemy import (
    Column,
    Integer,
    BigInteger,
    String,
    Text,
    DateTime,
    ForeignKey,
    Boolean,
    Float,
    UniqueConstraint,
    Index,
    Enum,
)
from sqlalchemy.orm import relationship

from app.db import Base


class RepoStatus(str, enum.Enum):
    pending = "pending"
    cloning = "cloning"
    parsing = "parsing"
    aggregating = "aggregating"
    ready = "ready"
    failed = "failed"


class ChangeType(str, enum.Enum):
    added = "A"
    modified = "M"
    deleted = "D"
    renamed = "R"


class Repo(Base):
    __tablename__ = "repos"

    id = Column(Integer, primary_key=True)
    url = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    status = Column(Enum(RepoStatus), nullable=False, default=RepoStatus.pending)
    error_message = Column(Text, nullable=True)
    task_id = Column(String, nullable=True)  # Celery task id for the current/last ingest run
    default_branch = Column(String, nullable=True)
    total_commits = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default="now()")
    ready_at = Column(DateTime(timezone=True), nullable=True)

    commits = relationship("Commit", back_populates="repo", cascade="all, delete-orphan")
    files = relationship("FilePath", back_populates="repo", cascade="all, delete-orphan")


class FileIdentity(Base):
    """
    A file's logical identity across renames. FilePath rows are literal path
    strings that ever existed in the repo; several FilePath rows can share
    one FileIdentity if a rename chain connects them (old.py -> mid.py ->
    new.py all point to the same identity). Churn, co-change, and ownership
    are all computed per identity, not per raw path, so a file's history
    survives being renamed instead of silently splitting into two unrelated
    files (see ingest/pipeline.py for how the chain gets built at ingest
    time, and README "Rename lineage" for the reasoning).
    """

    __tablename__ = "file_identities"

    id = Column(Integer, primary_key=True)
    repo_id = Column(Integer, ForeignKey("repos.id", ondelete="CASCADE"), nullable=False)
    # The most recent known path for this identity -- the display name used
    # everywhere a query needs "the" path (churn tables, graph node labels).
    current_path = Column(Text, nullable=False)

    repo = relationship("Repo")


Index("ix_file_identities_repo", FileIdentity.repo_id)


class FilePath(Base):
    """
    A literal path string that existed at some point in the repo's history.
    Belongs to exactly one FileIdentity, which is what ties it to its
    pre-/post-rename siblings (see FileIdentity docstring).
    """

    __tablename__ = "file_paths"
    __table_args__ = (UniqueConstraint("repo_id", "path", name="uq_repo_path"),)

    id = Column(Integer, primary_key=True)
    repo_id = Column(Integer, ForeignKey("repos.id", ondelete="CASCADE"), nullable=False)
    identity_id = Column(Integer, ForeignKey("file_identities.id", ondelete="CASCADE"), nullable=False)
    path = Column(Text, nullable=False)
    is_deleted = Column(Boolean, nullable=False, default=False)

    repo = relationship("Repo", back_populates="files")
    identity = relationship("FileIdentity")


Index("ix_file_paths_identity", FilePath.identity_id)


class Commit(Base):
    __tablename__ = "commits"
    __table_args__ = (UniqueConstraint("repo_id", "sha", name="uq_repo_sha"),)

    id = Column(BigInteger, primary_key=True)
    repo_id = Column(Integer, ForeignKey("repos.id", ondelete="CASCADE"), nullable=False)
    sha = Column(String(40), nullable=False)
    author_name = Column(String, nullable=False)
    author_email = Column(String, nullable=False)
    committed_at = Column(DateTime(timezone=True), nullable=False)
    message = Column(Text, nullable=False)
    files_changed_count = Column(Integer, nullable=False, default=0)
    # Excluded from co-change pair generation (see config.mega_commit_file_threshold)
    is_mega_commit = Column(Boolean, nullable=False, default=False)

    repo = relationship("Repo", back_populates="commits")
    file_changes = relationship("CommitFile", back_populates="commit", cascade="all, delete-orphan")


Index("ix_commits_repo_committed_at", Commit.repo_id, Commit.committed_at)
Index("ix_commits_repo_author", Commit.repo_id, Commit.author_email)


class CommitFile(Base):
    """One row per (commit, file) touched — the edge table everything else derives from."""

    __tablename__ = "commit_files"
    __table_args__ = (
        UniqueConstraint("commit_id", "file_id", name="uq_commit_file"),
    )

    id = Column(BigInteger, primary_key=True)
    commit_id = Column(BigInteger, ForeignKey("commits.id", ondelete="CASCADE"), nullable=False)
    file_id = Column(Integer, ForeignKey("file_paths.id", ondelete="CASCADE"), nullable=False)
    additions = Column(Integer, nullable=False, default=0)
    deletions = Column(Integer, nullable=False, default=0)
    change_type = Column(Enum(ChangeType), nullable=False, default=ChangeType.modified)

    commit = relationship("Commit", back_populates="file_changes")
    file = relationship("FilePath")


Index("ix_commit_files_commit", CommitFile.commit_id)
Index("ix_commit_files_file", CommitFile.file_id)
# This composite index is what makes the co-change self-join affordable.
Index("ix_commit_files_file_commit", CommitFile.file_id, CommitFile.commit_id)


class CoChangePair(Base):
    """
    Materialized/precomputed co-change edges for a repo, refreshed after each
    ingest (see services/cochange.py). Precomputing avoids re-running the
    O(files^2 per commit) self-join on every API request.

    Keyed by FileIdentity, not FilePath: two files that co-changed before
    one of them got renamed should still show up as one coupled pair
    afterward, not silently split across old-path/new-path.
    """

    __tablename__ = "cochange_pairs"
    __table_args__ = (
        UniqueConstraint("repo_id", "identity_a_id", "identity_b_id", name="uq_repo_pair"),
    )

    id = Column(BigInteger, primary_key=True)
    repo_id = Column(Integer, ForeignKey("repos.id", ondelete="CASCADE"), nullable=False)
    identity_a_id = Column(Integer, ForeignKey("file_identities.id", ondelete="CASCADE"), nullable=False)
    identity_b_id = Column(Integer, ForeignKey("file_identities.id", ondelete="CASCADE"), nullable=False)
    pair_count = Column(Integer, nullable=False)  # commits touching both A and B
    support = Column(Float, nullable=False)  # pair_count / total_commits
    confidence_a_to_b = Column(Float, nullable=False)  # pair_count / commits touching A
    confidence_b_to_a = Column(Float, nullable=False)  # pair_count / commits touching B
    lift = Column(Float, nullable=False)  # confidence / P(B) -- >1 means correlated beyond chance


Index("ix_cochange_repo_a", CoChangePair.repo_id, CoChangePair.identity_a_id)
Index("ix_cochange_repo_b", CoChangePair.repo_id, CoChangePair.identity_b_id)