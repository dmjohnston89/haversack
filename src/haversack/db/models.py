"""SQLAlchemy models. Timestamps are timezone-aware UTC."""

from datetime import datetime, timezone

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, Text, func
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

    __table_args__ = (
        # SQLite treats NULLs as distinct, so COALESCE member_path to make (root, path, NULL) unique.
        Index("uq_location_root_path_member", root_id, rel_path, func.coalesce(member_path, ""), unique=True),
        Index("ix_location_file_id", file_id),
        Index("ix_location_size_quick_fp", size, quick_fp),
        Index("ix_location_root_missing", root_id, missing),
    )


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
