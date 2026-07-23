from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RepoCreate(BaseModel):
    url: str


class RepoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    name: str
    status: str
    error_message: str | None = None
    task_id: str | None = None
    default_branch: str | None = None
    total_commits: int
    created_at: datetime
    ready_at: datetime | None = None
