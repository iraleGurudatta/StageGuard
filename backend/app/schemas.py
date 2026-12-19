"""Pydantic v2 request and response schemas for the StageGuard API."""

from __future__ import annotations

import uuid
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ResourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    aws_account_id: str
    region: str
    resource_type: str
    resource_id: str
    arn: str | None = None
    name: str | None = None
    status: str
    is_enabled: bool
    tags: dict[str, Any]
    last_seen_at: datetime | None = None
    wake_override_until: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ScheduleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    cron_expression: str = Field(min_length=9, max_length=120)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    active_start: time = time(9)
    active_end: time = time(19)
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4], min_length=1, max_length=7)
    is_enabled: bool = True

    @model_validator(mode="after")
    def validate_hours(self) -> ScheduleCreate:
        if self.active_start.tzinfo or self.active_end.tzinfo or self.active_start == self.active_end:
            raise ValueError("Active hours must be distinct local times without UTC offsets")
        return self

    @field_validator("cron_expression")
    @classmethod
    def validate_cron_shape(cls, value: str) -> str:
        if len(value.split()) != 5:
            raise ValueError("cron_expression must contain five fields")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as error:
            raise ValueError("timezone must be a valid IANA timezone") from error
        return value

    @field_validator("weekdays")
    @classmethod
    def validate_weekdays(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("weekdays must use Python weekday numbers from 0 (Monday) to 6")
        if len(set(value)) != len(value):
            raise ValueError("weekdays must not contain duplicates")
        return value


class ScheduleUpdate(ScheduleCreate):
    pass


class ScheduleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    cron_expression: str
    timezone: str
    active_start: time
    active_end: time
    weekdays: list[int]
    is_enabled: bool
    created_at: datetime
    updated_at: datetime


class WakeResponse(BaseModel):
    resource: ResourceRead
    override_minutes: int = 120
    actions: list[dict[str, Any]]
    errors: list[dict[str, Any]]


class ReconcileResponse(BaseModel):
    dry_run: bool
    is_active_window: bool
    actions: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    errors: list[dict[str, Any]]


class SavingsSummary(BaseModel):
    hours_saved: float
    estimated_savings_usd: float
    estimated_savings_inr: float
    usd_inr_rate: float


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    managed_resource_id: uuid.UUID | None = None
    action: str
    actor: str
    outcome: str
    details: dict[str, Any]
    occurred_at: datetime
