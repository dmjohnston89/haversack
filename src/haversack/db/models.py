"""SQLAlchemy models. Timestamps are timezone-aware UTC."""

from datetime import datetime, timezone

from sqlalchemy import (
    JSON, BigInteger, Boolean, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, func, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from haversack.db.types import UTCDateTime


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class SourceRoot(Base):
    __tablename__ = "source_root"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    path: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_scan_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    last_scan_status: Mapped[str | None] = mapped_column(String)


class File(Base):
    """A unique piece of content; exists only once its full hash is known."""

    __tablename__ = "file"

    id: Mapped[int] = mapped_column(primary_key=True)
    hash: Mapped[str] = mapped_column(String, unique=True)
    size: Mapped[int] = mapped_column(BigInteger)
    ext: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)


class Location(Base):
    __tablename__ = "location"

    id: Mapped[int] = mapped_column(primary_key=True)
    root_id: Mapped[int] = mapped_column(ForeignKey("source_root.id"))
    rel_path: Mapped[str] = mapped_column(String)
    member_path: Mapped[str | None] = mapped_column(String)
    archive_location_id: Mapped[int | None] = mapped_column(ForeignKey("location.id"))
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    ext: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    quick_fp: Mapped[str | None] = mapped_column(String)
    file_id: Mapped[int | None] = mapped_column(ForeignKey("file.id"))
    is_leftover: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    # Unpack outcome of an archive Location; kept apart from `error` because hashing resets that one.
    unpack_error: Mapped[str | None] = mapped_column(Text)
    unpack_retryable: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    unpack_attempted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        # SQLite treats NULLs as distinct, so COALESCE member_path to make (root, path, NULL) unique.
        Index("uq_location_root_path_member", root_id, rel_path, func.coalesce(member_path, ""), unique=True),
        Index("ix_location_file_id", file_id),
        Index("ix_location_size_quick_fp", size, quick_fp),
        Index("ix_location_root_missing", root_id, missing),
    )


MESH_SIGNATURE_STATUSES = ("ok", "empty", "too_large", "unreadable", "unavailable")


class MeshSignature(Base):
    """Derived from a mesh File's triangles (see meshdup/signature.py); recomputed when `version` is old."""

    __tablename__ = "mesh_signature"

    file_id: Mapped[int] = mapped_column(ForeignKey("file.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String)  # see MESH_SIGNATURE_STATUSES
    error: Mapped[str | None] = mapped_column(Text)
    geometry_hash: Mapped[str | None] = mapped_column(String)
    centered_hash: Mapped[str | None] = mapped_column(String)
    triangles: Mapped[int | None] = mapped_column(Integer)
    size_x: Mapped[float | None] = mapped_column(Float)
    size_y: Mapped[float | None] = mapped_column(Float)
    size_z: Mapped[float | None] = mapped_column(Float)
    area: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[float | None] = mapped_column(Float)
    d2: Mapped[bytes | None] = mapped_column(LargeBinary)  # float32 histogram
    radial: Mapped[bytes | None] = mapped_column(LargeBinary)  # float32 histogram
    computed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    __table_args__ = (
        Index("ix_mesh_signature_geometry_hash", geometry_hash),
        Index("ix_mesh_signature_centered_hash", centered_hash),
        Index("ix_mesh_signature_volume", volume),
    )


class SceneSignature(Base):
    """One row per scanned slicer scene File (a Lychee .lys): what was found inside it."""

    __tablename__ = "scene_signature"

    file_id: Mapped[int] = mapped_column(ForeignKey("file.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String)  # see MESH_SIGNATURE_STATUSES
    error: Mapped[str | None] = mapped_column(Text)
    meshes: Mapped[int] = mapped_column(Integer, default=0)  # model meshes signed (see SceneMesh)
    skipped: Mapped[int] = mapped_column(Integer, default=0)  # mesh blobs that could not be read
    helpers: Mapped[int] = mapped_column(Integer, default=0)  # hollowing helper meshes, never models
    has_preview: Mapped[bool] = mapped_column(Boolean, default=False)
    computed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class SceneMesh(Base):
    """The signature of one model mesh stored inside a scene File. Same columns as MeshSignature."""

    __tablename__ = "scene_mesh"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("scene_signature.file_id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)  # the blob's name inside the scene
    geometry_hash: Mapped[str] = mapped_column(String)
    centered_hash: Mapped[str | None] = mapped_column(String)
    triangles: Mapped[int] = mapped_column(Integer)
    size_x: Mapped[float] = mapped_column(Float)
    size_y: Mapped[float] = mapped_column(Float)
    size_z: Mapped[float] = mapped_column(Float)
    area: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)
    d2: Mapped[bytes] = mapped_column(LargeBinary)
    radial: Mapped[bytes] = mapped_column(LargeBinary)

    __table_args__ = (Index("ix_scene_mesh_file_id", file_id),)


class ScanRun(Base):
    __tablename__ = "scan_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    root_id: Mapped[int] = mapped_column(ForeignKey("source_root.id"))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    status: Mapped[str] = mapped_column(String, default="running")
    seen: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    unchanged: Mapped[int] = mapped_column(Integer, default=0)
    missing: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    error_log: Mapped[str | None] = mapped_column(Text)


class Job(Base):
    __tablename__ = "job"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    payload: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String, default="queued")  # queued | running | done | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    progress: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


PLAN_STATUSES = ("building", "draft", "approved", "superseded")
ITEM_STATUSES = (
    "planned",
    "excluded",  # archive check said no models
    "review",  # 7z/rar in a check_archives source
    "copied",
    "verified",
    "source_changed",
    "source_missing",
    "conflict",
    "failed",
    "verify_failed",
)


class ConsolidationPlan(Base):
    __tablename__ = "consolidation_plan"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    status: Mapped[str] = mapped_column(String, default="draft")  # see PLAN_STATUSES
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    target: Mapped[str] = mapped_column(String)
    summary: Mapped[str] = mapped_column(Text, default="{}")  # JSON text


class ConsolidationItem(Base):
    __tablename__ = "consolidation_item"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("consolidation_plan.id", ondelete="CASCADE"))
    root: Mapped[str] = mapped_column(String)
    rel_path: Mapped[str] = mapped_column(String)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String)
    dest_rel: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)  # see ITEM_STATUSES
    src_hash: Mapped[str | None] = mapped_column(String)
    dst_hash: Mapped[str | None] = mapped_column(String)
    error: Mapped[str | None] = mapped_column(Text)
    copied_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    __table_args__ = (
        Index("uq_consolidation_item_plan_root_path", plan_id, root, rel_path, unique=True),
        Index("ix_consolidation_item_plan_status", plan_id, status),
    )


MODEL_STATUSES = ("candidate", "accepted", "ignored")
SUPPORT_STATES = ("presupported", "unsupported", "unknown")
SUGGESTION_STATUSES = ("pending", "accepted", "rejected", "superseded")
RULE_KINDS = (
    "variant_token",
    "noise_token",
    "part_token",
    "normalize",
    "path_rule",
    "creator_alias",
    "category_keyword",
)
RULE_ORIGINS = ("builtin", "seed", "correction")


class Creator(Base):
    __tablename__ = "creator"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    url: Mapped[str | None] = mapped_column(String)
    notes: Mapped[str | None] = mapped_column(Text)


class CreatorAlias(Base):
    __tablename__ = "creator_alias"

    id: Mapped[int] = mapped_column(primary_key=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("creator.id", ondelete="CASCADE"))
    pattern: Mapped[str] = mapped_column(String)
    pattern_type: Mapped[str] = mapped_column(String, default="exact")  # exact | prefix | regex
    source: Mapped[str] = mapped_column(String, default="seed")  # seed | correction


class Release(Base):
    __tablename__ = "release"

    id: Mapped[int] = mapped_column(primary_key=True)
    creator_id: Mapped[int | None] = mapped_column(ForeignKey("creator.id"))
    title: Mapped[str] = mapped_column(String)
    date_hint: Mapped[str | None] = mapped_column(String)
    purchased: Mapped[bool] = mapped_column(Boolean, default=False)


class Category(Base):
    __tablename__ = "category"

    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("category.id"))
    name: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String, default="manual", server_default="manual")  # seed | manual


class ModelCategory(Base):
    __tablename__ = "model_category"

    model_id: Mapped[int] = mapped_column(ForeignKey("model.id", ondelete="CASCADE"), primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("category.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (Index("ix_model_category_category_id", category_id),)


class SeedProposal(Base):
    """A category or creator proposed from the curated folder tree; written to the library only once confirmed."""

    __tablename__ = "seed_proposal"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String)  # category | creator
    key: Mapped[str] = mapped_column(String)  # normalized; unique together with kind
    name: Mapped[str] = mapped_column(String)  # editable display name
    role: Mapped[str | None] = mapped_column(String)  # set | group | creature (categories)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("seed_proposal.id"))
    status: Mapped[str] = mapped_column(String, default="proposed")  # proposed | confirmed | dropped | merged
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("seed_proposal.id"))
    applied_id: Mapped[int | None] = mapped_column(Integer)  # the written category.id or creator.id
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # folders, files, spellings, examples, source
    edited: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (Index("uq_seed_proposal_kind_key", kind, key, unique=True),)


class Model(Base):
    __tablename__ = "model"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    creator_id: Mapped[int | None] = mapped_column(ForeignKey("creator.id"))
    release_id: Mapped[int | None] = mapped_column(ForeignKey("release.id"))
    print_type: Mapped[str | None] = mapped_column(String)  # resin | fdm | either
    purchased: Mapped[bool | None] = mapped_column(Boolean)
    notes: Mapped[str | None] = mapped_column(Text)
    thumbnail_file_id: Mapped[int | None] = mapped_column(ForeignKey("file.id"))
    status: Mapped[str] = mapped_column(String, default="candidate")  # see MODEL_STATUSES
    pinned_fields: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[float | None] = mapped_column(Float)
    # "<root>|<normalized release/creator prefix>|<normalized model name>"
    scope_key: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_model_scope_key", scope_key), Index("ix_model_status", status))


class Variant(Base):
    __tablename__ = "variant"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("model.id", ondelete="CASCADE"))
    support: Mapped[str] = mapped_column(String, default="unknown")  # see SUPPORT_STATES
    scale_mm: Mapped[int | None] = mapped_column(Integer)
    edition: Mapped[str | None] = mapped_column(String)

    __table_args__ = (Index("ix_variant_model_id", model_id),)


class VariantFile(Base):
    __tablename__ = "variant_file"

    id: Mapped[int] = mapped_column(primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variant.id", ondelete="CASCADE"))
    file_id: Mapped[int] = mapped_column(ForeignKey("file.id"))
    part: Mapped[str | None] = mapped_column(String)
    format: Mapped[str | None] = mapped_column(String)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("location.id"))
    # What decided the file's support: a name-token or twin rule; NULL for an owner edit or older rows.
    support_rule_id: Mapped[int | None] = mapped_column(ForeignKey("rule.id"))
    support_twin_id: Mapped[int | None] = mapped_column(Integer)  # the twin's file_id, when a twin rule decided

    __table_args__ = (
        Index("uq_variant_file_variant_file", variant_id, file_id, unique=True),
        Index("ix_variant_file_file_id", file_id),
    )


class Rule(Base):
    __tablename__ = "rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String)  # see RULE_KINDS
    payload: Mapped[dict] = mapped_column(JSON)
    origin: Mapped[str] = mapped_column(String)  # see RULE_ORIGINS
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)

    __table_args__ = (
        # One builtin rule per (kind, name); correction/seed rules are not constrained.
        Index(
            "uq_rule_builtin_kind_name",
            kind,
            func.json_extract(payload, "$.name"),
            unique=True,
            sqlite_where=text("origin = 'builtin'"),
        ),
    )


class Suggestion(Base):
    __tablename__ = "suggestion"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("model.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(String)  # "add_files" carries {"file_ids": [...], "variant": {...}}
    value: Mapped[dict | list | str | int | float | None] = mapped_column(JSON)
    confidence: Mapped[float | None] = mapped_column(Float)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("rule.id"))
    explanation: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default="pending")  # see SUGGESTION_STATUSES

    __table_args__ = (Index("ix_suggestion_model_status", model_id, status),)


class InboxBatch(Base):
    """One bulk inbox action, with enough state to undo it."""

    __tablename__ = "inbox_batch"

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    snapshot: Mapped[dict | None] = mapped_column(JSON)


class Correction(Base):
    __tablename__ = "correction"

    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int | None] = mapped_column(ForeignKey("model.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String)
    field: Mapped[str | None] = mapped_column(String)
    before: Mapped[dict | list | str | int | float | None] = mapped_column(JSON)
    after: Mapped[dict | list | str | int | float | None] = mapped_column(JSON)
    suggestion_id: Mapped[int | None] = mapped_column(ForeignKey("suggestion.id", ondelete="SET NULL"))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("rule.id", ondelete="SET NULL"))
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("inbox_batch.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
