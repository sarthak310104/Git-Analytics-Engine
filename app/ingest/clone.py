import hashlib
import os
import subprocess

from app.config import settings


class CloneError(RuntimeError):
    pass


def _repo_dir_for_url(url: str) -> str:
    digest = hashlib.sha256(url.encode()).hexdigest()[:16]
    return os.path.join(settings.clone_root, digest)


def clone_or_update(url: str) -> str:
    """
    Clones the repo (full history — we need the whole log, so no --depth)
    into a deterministic local path keyed by URL hash. If it already exists,
    fetches instead of re-cloning, so re-ingesting a repo is cheap.

    Returns the local path to the repo.
    """
    os.makedirs(settings.clone_root, exist_ok=True)
    repo_dir = _repo_dir_for_url(url)

    if os.path.isdir(os.path.join(repo_dir, ".git")):
        result = subprocess.run(
            ["git", "-C", repo_dir, "fetch", "--all", "--prune"],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise CloneError(f"git fetch failed: {result.stderr.strip()}")
        return repo_dir

    result = subprocess.run(
        ["git", "clone", "--no-checkout", url, repo_dir],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise CloneError(f"git clone failed: {result.stderr.strip()}")
    return repo_dir


def default_branch(repo_dir: str) -> str:
    result = subprocess.run(
        ["git", "-C", repo_dir, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip().split("/")[-1]
    return "main"
