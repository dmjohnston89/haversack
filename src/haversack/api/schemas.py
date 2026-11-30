"""Pydantic response models for the JSON API."""

from datetime import datetime
from typing import Literal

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


# --- review inbox ---------------------------------------------------------------------------------


class VariantChip(BaseModel):
    support: str
    scale_mm: int | None
    edition: str | None


class InboxRow(BaseModel):
    id: int
    name: str
    status: str
    creator: str | None  # the set creator, else the pending suggestion
    files: int
    variants: int
    confidence: float | None
    root: str | None
    prefix: str  # the folder holding the model's files ("" at the root)
    thumbnail_file_id: int | None
    print_type: str | None = None  # the set print type, else the pending suggestion
    variant_chips: list[VariantChip] = []  # one per variant, ordered by support, scale, edition
    categories: list[str] = []  # display paths ("Monsters › Aberrations › Nothic") of the model's categories


class AddFilesOut(BaseModel):
    """A pending add_files suggestion on an accepted model."""

    suggestion_id: int
    model_id: int
    model_name: str
    files: int
    explanation: str | None


class InboxPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[InboxRow]


class InboxFileOut(BaseModel):
    id: int  # variant_file id
    file_id: int
    path: str
    part: str | None
    format: str | None
    size: int
    support_rule: str | None = None  # label of the rule that decided this file's support
    support_twin: str | None = None  # base name of the twin file that decided it, if any


class InboxVariantOut(BaseModel):
    id: int
    support: str
    scale_mm: int | None
    edition: str | None
    files: list[InboxFileOut]


class SuggestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    field: str
    value: dict | list | str | int | float | bool | None
    confidence: float | None
    rule_id: int | None
    explanation: str | None
    status: str


class SegmentOut(BaseModel):
    raw: str
    display: str
    key: str
    kind: str  # noise | creator | release | bucket | name
    role: str  # kind, or "part" for a part-only name segment
    rule_ids: list[int]


class CategoryOut(BaseModel):
    id: int
    name: str
    path: str  # names from the top, joined with " › "


class InboxDetail(BaseModel):
    id: int
    name: str
    status: str
    confidence: float | None
    scope_key: str | None
    root: str | None
    creator: str | None
    release: dict | None
    print_type: str | None
    purchased: bool | None
    tags: list[str]
    notes: str | None
    thumbnail_file_id: int | None
    pinned_fields: list[str]
    variants: list[InboxVariantOut]
    suggestions: list[SuggestionOut]
    segments: list[SegmentOut]
    categories: list[CategoryOut] = []


class InboxActionIn(BaseModel):
    action: Literal["accept", "set_field", "merge", "split", "ignore", "accept_add_files", "reject_add_files",
                    "set_support"]
    ids: list[int] = []
    field: str | None = None
    value: dict | list | str | int | float | bool | None = None
    into_id: int | None = None
    variant_ids: list[int] = []
    file_ids: list[int] = []
    suggestion_id: int | None = None


class InboxActionOut(BaseModel):
    batch_id: int
    model_id: int | None = None  # the new model of a split


class UndoOut(BaseModel):
    batch_id: int | None  # None: nothing to undo


class LearnIn(BaseModel):
    type: Literal["segment", "alias"]
    segment_key: str
    kind: Literal["noise", "bucket"] | None = None
    creator: str | None = None


class CreatorOut(BaseModel):
    id: int
    name: str
    models: int  # models (any status) that name this creator


class LearnOut(BaseModel):
    batch_id: int
    rule_id: int
    affected: int


class PreviewOut(BaseModel):
    affected: int


class InboxStatsOut(BaseModel):
    candidates: int
    accepted_as_is: int
    accepted_fixed: int
    fixed_by_field: dict[str, int]
    merged: int
    split: int
    ignored: int
    pending: int
    files_in_accepted: int
    accept_rate: float | None
    fix_rate: float | None


# --- seed (curated import) ---


class SeedProposalOut(BaseModel):
    id: int
    kind: Literal["category", "creator", "folder"]
    key: str
    name: str
    role: str | None
    parent_id: int | None
    status: str
    merged_into_id: int | None
    applied_id: int | None
    folders: list[str]  # categories: source folders; empty for creators (only a count is kept)
    folder_count: int  # categories: len(folders); creators: how many folders named them
    files: int | None  # categories: files under the folders; creators: files under the folders that named them
    spellings: list[str]  # creators only
    examples: list[str]  # creators only
    source: str | None
    keywords: list[str] = []  # categories only
    pick: str | None = None  # folders: the classifier's node key
    mapped_to: int | None = None  # folders: the category shown under (a merged one's target); None = Unsorted
    remap: str | None = None  # folders: the dropped category's name when the folder needs re-mapping


class SeedEditIn(BaseModel):
    """Fields left out are left unchanged; `parent_id: null` moves a category to the top level."""

    name: str | None = None
    status: Literal["proposed", "confirmed", "dropped", "merged"] | None = None
    role: Literal["set", "group", "creature"] | None = None
    parent_id: int | None = None
    merged_into_id: int | None = None
    add_spelling: str | None = None
    add_keyword: str | None = None
    remove_keyword: str | None = None


class SeedCategoryIn(BaseModel):
    name: str
    parent_id: int | None = None


class SeedScanCounts(BaseModel):
    new: int
    kept: int


class SeedScanFolders(BaseModel):
    mapped: int
    unsorted: int


class SeedScanOut(BaseModel):
    categories: SeedScanCounts
    creators: SeedScanCounts
    folders: SeedScanFolders
    keywords_file: str | None = None  # None: none configured; "ok"; or "skipped: <reason>"


class SeedApplyCategories(BaseModel):
    created: int
    updated: int


class SeedApplyCreators(BaseModel):
    created: int
    linked: int
    aliases: int


class SeedApplyWithdrawn(BaseModel):
    categories: int  # Category rows deleted (merged away, or dropped and unused)
    aliases: int  # seed CreatorAlias rows deleted
    rules: int  # seed creator_alias Rules disabled


class SeedApplyOut(BaseModel):
    categories: SeedApplyCategories
    creators: SeedApplyCreators
    withdrawn: SeedApplyWithdrawn


class SeedTreeNode(BaseModel):
    id: int | None  # the Category id, once applied
    proposal_id: int
    name: str
    path: str
    files: int
    folders: list[str]
    keywords: int = 0


class SeedReportCategories(BaseModel):
    confirmed: int
    proposed: int
    by_set: dict[str, dict[str, int]]
    tree: list[SeedTreeNode]


class SeedReportCreator(BaseModel):
    name: str
    applied: bool
    aliases: int
    source: str | None


class SeedReportCreators(BaseModel):
    confirmed: int
    aliases: int
    items: list[SeedReportCreator]


class SeedReportFiles(BaseModel):
    total: int
    with_nas_copy: int
    nas_copy_under_creator: int
    by_set: dict[str, dict[str, int]]


class SeedReportOut(BaseModel):
    categories: SeedReportCategories
    creators: SeedReportCreators
    curated_files: SeedReportFiles
