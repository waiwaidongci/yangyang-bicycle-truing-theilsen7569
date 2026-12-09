from typing import Annotated
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from src.enums import Role, Verdict
from src.security import current_user, require
from src.services import exports, reviews


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Verdict
    note: str = Field(min_length=8, max_length=600)


class ReviewItem(ReviewInput):
    run_id: UUID
    reviewer: str
    created_at: datetime


router = APIRouter(prefix="/runs/{run_id}", tags=["Review and handoff"])


@router.put("/review", response_model=ReviewItem)
def submit_review(run_id: UUID, data: ReviewInput, user=Depends(require(Role.REVIEWER))):
    return reviews.decide(run_id, user["id"], data)


@router.get("/release")
def release(
    run_id: UUID,
    version: Annotated[str, Query(pattern=r"^(served|original|revision)$")] = "served",
    _user=Depends(current_user),
):
    return exports.publication(run_id, version)


@router.get("/release.csv", response_class=Response)
def download(
    run_id: UUID,
    version: Annotated[str, Query(pattern=r"^(served|original|revision)$")] = "served",
    _user=Depends(current_user),
):
    release = exports.publication(run_id, version)
    return Response(
        exports.render_csv(release), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{release["resource"]}-{release["release_id"]}.csv"'},
    )


@router.get("/release/wheel-bench-reservations")
def handoff_plan(
    run_id: UUID,
    capacity: Annotated[int, Query(ge=0, le=500)],
    version: Annotated[str, Query(pattern=r"^(served|original|revision)$")] = "served",
    _user=Depends(current_user),
):
    return exports.allocation(run_id, capacity, version)


@router.get("/release/wheel-bench-reservations/history")
def handoff_history(
    run_id: UUID,
    capacity: Annotated[int, Query(ge=0, le=500)] = 500,
    _user=Depends(current_user),
):
    """Both readable plans of a corrected batch, in the order to read them."""
    return exports.history(run_id, capacity)
