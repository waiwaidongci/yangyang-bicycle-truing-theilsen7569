from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Parameters
from src.enums import RunState


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    parameters: Parameters = Parameters()
    # Present only when this batch re-measures an already published plan.
    # The new run is appended to that plan's revision chain instead of
    # replacing it, and the other run stays readable.
    supersedes_run_id: UUID | None = None


class RunItem(BaseModel):
    id: UUID
    dataset_id: UUID
    state: RunState
    parameters: Parameters
    attempts: int
    created_at: datetime
    finished_at: datetime | None
    failure: str | None
    # Revision lineage.  An amended batch gets revision 2+, follows the same
    # root run and keeps the original plan's approval readable.
    supersedes_run_id: UUID | None = None
    root_run_id: UUID | None = None
    revision: int = Field(default=1, ge=1)


class RunDetail(RunItem):
    report: dict[str, Any] | None
