import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterator

# Distinctive separator unlikely to appear in author names / commit subjects.
_SEP = "\x1f"
_COMMIT_MARKER = "@@COMMIT@@"

# Matches git's rename-compression syntax, e.g.:
#   "old/name.py => new/name.py"
#   "src/{old => new}/name.py"
_RENAME_ARROW_RE = re.compile(r"\{(?P<old>[^{}]*) => (?P<new>[^{}]*)\}")
_PLAIN_RENAME_RE = re.compile(r"^(?P<old>.*) => (?P<new>.*)$")


@dataclass
class FileChange:
    path: str
    additions: int  # -1 for binary files (git reports "-")
    deletions: int
    change_type: str  # "A" | "M" | "D" | "R"


@dataclass
class ParsedCommit:
    sha: str
    author_name: str
    author_email: str
    committed_at: datetime
    message: str
    files: list[FileChange] = field(default_factory=list)


def resolve_rename(raw_path: str) -> str:
    """
    Given a numstat path field, return the resulting (new) path.
    Handles both the compressed '{old => new}' form and the plain
    'old/path => new/path' form. Non-rename paths pass through unchanged.
    """
    m = _RENAME_ARROW_RE.search(raw_path)
    if m:
        return (raw_path[: m.start()] + m.group("new") + raw_path[m.end() :]).replace("//", "/")
    m = _PLAIN_RENAME_RE.match(raw_path)
    if m:
        return m.group("new").strip()
    return raw_path


def _change_type_for(additions: int, deletions: int, is_rename: bool) -> str:
    if is_rename:
        return "R"
    if additions > 0 and deletions == 0:
        return "A"
    if additions == 0 and deletions > 0:
        return "D"
    return "M"


def iter_commits(repo_dir: str, branch: str) -> Iterator[ParsedCommit]:
    """
    Streams parsed commits from `git log`. We exclude merge commits
    (--no-merges): a merge's numstat diff conflates two lines of history
    into one changeset, which would distort churn and co-change counts
    with changes that no single author actually made together.
    """
    fmt = f"{_COMMIT_MARKER}{_SEP}%H{_SEP}%an{_SEP}%ae{_SEP}%at{_SEP}%s"
    proc = subprocess.Popen(
        ["git", "-C", repo_dir, "log", branch, "--no-merges", "--numstat", f"--pretty=format:{fmt}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    current: ParsedCommit | None = None
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip("\n")
        if not line:
            continue
        if line.startswith(_COMMIT_MARKER):
            if current is not None:
                yield current
            _, sha, an, ae, ts, subject = line.split(_SEP, 5)
            current = ParsedCommit(
                sha=sha,
                author_name=an,
                author_email=ae,
                committed_at=datetime.fromtimestamp(int(ts), tz=timezone.utc),
                message=subject,
            )
            continue

        # numstat line: "<added>\t<deleted>\t<path>"
        parts = line.split("\t")
        if len(parts) != 3 or current is None:
            continue
        added_raw, deleted_raw, raw_path = parts
        is_binary = added_raw == "-" or deleted_raw == "-"
        additions = -1 if is_binary else int(added_raw)
        deletions = -1 if is_binary else int(deleted_raw)
        is_rename = " => " in raw_path
        path = resolve_rename(raw_path)
        current.files.append(
            FileChange(
                path=path,
                additions=additions,
                deletions=deletions,
                change_type=_change_type_for(max(additions, 0), max(deletions, 0), is_rename),
            )
        )

    if current is not None:
        yield current

    stderr = proc.stderr.read() if proc.stderr else ""
    returncode = proc.wait()
    if returncode != 0:
        raise RuntimeError(f"git log failed ({returncode}): {stderr.strip()}")