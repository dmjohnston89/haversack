"""Pydantic response models for the JSON API."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Health(BaseModel):
    status: str
    version: str


class RootOut(BaseModel):
    name: str
    kind: str
    priority: int
    enabled: bool
    last_scan_at: datetime | None
    last_scan_status: str | None
    location_count: int  # non-missing locations
    missing_count: int
    hashed_count: int  # non-missing locations with a known full hash


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    payload: dict | None
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempts: int = 0
    progress: dict | None = None
    error: str | None = None


class DupLocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    location_id: int
    root: str
    rel_path: str
    is_leftover: bool
    is_primary: bool
    priority: int


class DupGroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    file_id: int
    hash: str
    size: int
    ext: str
    kind: str
    locations: list[DupLocationOut]
    wasted_bytes: int


class DupGroupPage(BaseModel):
    total: int
    items: list[DupGroupOut]


class RootCombo(BaseModel):
    combo: str
    groups: int
    wasted_bytes: int


class DupSummaryOut(BaseModel):
    groups: int
    files: int
    extra_copies: int
    wasted_bytes: int
    by_root_combo: list[RootCombo]
    leftover_only_extra_copies: int
    unhashed_candidates: int


class FolderPairOut(BaseModel):
    a: str
    b: str
    groups: int
    wasted_bytes: int


class MeOut(BaseModel):
    email: str | None
    role: str
