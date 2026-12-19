"""SQLAlchemy models for managed resources, schedules, and audit history."""

import uuid
from datetime import datetime, time
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Time,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base metadata for StageGuard persistence models."""


class ManagedResource(Base):
    """An AWS resource enrolled in StageGuard management."""

    __tablename__ = "managed_resources"
    __table_args__ = (
        UniqueConstraint(
            "aws_account_id",
            "region",
            "resource_type",
            "resource_id",
            name="uq_managed_resource_identity",
        ),
        Index("ix_managed_resources_resource_type", "resource_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    aws_account_id: Mapped[str] = mapped_column(String(12), nullable=False)
    region: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(255), nullable=False)
    arn: Mapped[str | None] = mapped_column(String(512))
    name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown", server_default="unknown"
    )
    wake_override_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    tags: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    schedule_links: Mapped[list["ResourceSchedule"]] = relationship(
        back_populates="resource", cascade="all, delete-orphan"
    )
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="resource")


class Schedule(Base):
    """A named recurring schedule expressed as a cron string and timezone."""

    __tablename__ = "schedules"
    __table_args__ = (UniqueConstraint("name", name="uq_schedules_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    cron_expression: Mapped[str] = mapped_column(String(120), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="UTC", server_default="UTC"
    )
    active_start: Mapped[time] = mapped_column(
        Time, nullable=False, default=time(9), server_default="09:00:00"
    )
    active_end: Mapped[time] = mapped_column(
        Time, nullable=False, default=time(19), server_default="19:00:00"
    )
    weekdays: Mapped[list[int]] = mapped_column(
        JSON, nullable=False, default=lambda: [0, 1, 2, 3, 4], server_default="[0,1,2,3,4]"
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    resource_links: Mapped[list["ResourceSchedule"]] = relationship(
        back_populates="schedule", cascade="all, delete-orphan"
    )


class ResourceSchedule(Base):
    """Association connecting a managed resource to a schedule."""

    __tablename__ = "resource_schedules"

    resource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("managed_resources.id", ondelete="CASCADE"), primary_key=True
    )
    schedule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("schedules.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    resource: Mapped[ManagedResource] = relationship(back_populates="schedule_links")
    schedule: Mapped[Schedule] = relationship(back_populates="resource_links")


class AuditLog(Base):
    """An immutable record of an action taken against a managed resource."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_resource_occurred_at", "managed_resource_id", "occurred_at"),
        Index("ix_audit_logs_occurred_at", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    managed_resource_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("managed_resources.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    resource: Mapped[ManagedResource | None] = relationship(back_populates="audit_logs")
