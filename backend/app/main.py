"""FastAPI endpoints for StageGuard resources, schedules, reconciliation, and audit."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import Annotated, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from stageguard_engine.demo import DemoSimulator
from stageguard_engine.discovery import discover_managed_resources
from stageguard_engine.reconciler import ResourceReconciler
from stageguard_engine.scheduler import is_active_window

from app.aws_access import UnsafeAwsIdentity, checked_identity
from app.database import SessionLocal, get_db
from app.models import AuditLog, ManagedResource, Schedule
from app.schemas import (
    AuditLogRead,
    ReconcileResponse,
    ResourceRead,
    SavingsSummary,
    ScheduleCreate,
    ScheduleRead,
    ScheduleUpdate,
    WakeResponse,
)

LOGGER = logging.getLogger(__name__)


def require_api_access(request: Request) -> None:
    """Require a bearer token for live deployments and token-protected demos."""
    expected = os.getenv("STAGEGUARD_API_TOKEN", "").strip()
    demo_mode = os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true"
    if not expected:
        if demo_mode:
            return
        raise HTTPException(status_code=503, detail="API access token is not configured")
    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(
            status_code=401,
            detail="A valid API access token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Run one scheduling loop per backend process when enabled."""
    stop = asyncio.Event()
    task = None
    if os.getenv("STAGEGUARD_SCHEDULER_ENABLED", "true").lower() == "true":
        task = asyncio.create_task(_scheduler_loop(application, stop))
    try:
        yield
    finally:
        if task:
            stop.set()
            await task


app = FastAPI(
    title="StageGuard API", version="0.1.0", dependencies=[Depends(require_api_access)],
    lifespan=lifespan,
)
app.state.aws_clients = None
app.state.demo_simulator = None
DbSession = Annotated[Session, Depends(get_db)]


def get_aws_clients(request: Request) -> tuple[Any, Any]:
    """Return configured AWS clients or in-memory demo clients."""
    configured = request.app.state.aws_clients
    if configured is not None:
        return configured

    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"
    if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true":
        simulator = DemoSimulator(region=region)
        request.app.state.demo_simulator = simulator
        configured = (simulator.ec2_client, simulator.rds_client)
    else:
        try:
            session = boto3.Session()
            checked_identity(session, region)
            configured = (
                session.client("ec2", region_name=region),
                session.client("rds", region_name=region),
            )
        except (BotoCoreError, ClientError, UnsafeAwsIdentity) as error:
            raise HTTPException(
                status_code=503, detail="A verified non-root AWS identity is required"
            ) from error
    request.app.state.aws_clients = configured
    return configured


AwsClients = Annotated[tuple[Any, Any], Depends(get_aws_clients)]


def _schedule_window(db: Session) -> dict[str, Any]:
    saved_schedule = db.scalar(
        select(Schedule)
        .where(Schedule.is_enabled.is_(True))
        .order_by(Schedule.updated_at.desc())
        .limit(1)
    )
    if saved_schedule is not None:
        return {
            "timezone": saved_schedule.timezone,
            "weekdays": saved_schedule.weekdays,
            "start_time": saved_schedule.active_start,
            "end_time": saved_schedule.active_end,
        }
    return {
        "timezone": os.getenv("STAGEGUARD_SCHEDULE_TIMEZONE", "Asia/Kolkata"),
        "weekdays": tuple(
            int(day)
            for day in os.getenv("STAGEGUARD_SCHEDULE_WEEKDAYS", "0,1,2,3,4").split(",")
        ),
        "start_time": os.getenv("STAGEGUARD_SCHEDULE_START", "09:00"),
        "end_time": os.getenv("STAGEGUARD_SCHEDULE_END", "19:00"),
    }


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _engine_resource(resource: ManagedResource) -> dict[str, Any]:
    tags = resource.tags or {}
    return {
        "resource_type": resource.resource_type.lower(),
        "resource_id": resource.resource_id,
        "aws_account_id": resource.aws_account_id,
        "region": resource.region,
        "arn": resource.arn,
        "status": resource.status,
        "read_replicas": tags.get("read_replicas", []),
        "read_replica_source": tags.get("read_replica_source"),
        "recently_stopped": tags.get("recently_stopped", False),
    }


def _refresh_resource_status(
    resource: ManagedResource,
    ec2_client: Any,
    rds_client: Any,
    *,
    now: datetime,
) -> None:
    """Refresh one resource's live state before applying an action."""
    if resource.resource_type.lower() == "ec2":
        response = ec2_client.describe_instances(InstanceIds=[resource.resource_id])
        instances = [
            instance
            for reservation in response.get("Reservations", [])
            for instance in reservation.get("Instances", [])
        ]
        if not instances:
            raise ValueError(f"EC2 instance {resource.resource_id} was not found")
        resource.status = instances[0].get("State", {}).get("Name", "unknown")
    elif resource.resource_type.lower() == "rds":
        response = rds_client.describe_db_instances(DBInstanceIdentifier=resource.resource_id)
        instances = response.get("DBInstances", [])
        if not instances:
            raise ValueError(f"RDS instance {resource.resource_id} was not found")
        instance = instances[0]
        resource.status = instance.get("DBInstanceStatus", "unknown")
        tags = dict(resource.tags or {})
        tags["read_replicas"] = instance.get("ReadReplicaDBInstanceIdentifiers", [])
        tags["read_replica_source"] = instance.get("ReadReplicaSourceDBInstanceIdentifier")
        resource.tags = tags
    resource.last_seen_at = now


def _client_error_payload(error: ClientError, resource: ManagedResource) -> dict[str, str]:
    detail = error.response.get("Error", {})
    return {
        "resource_type": resource.resource_type,
        "resource_id": resource.resource_id,
        "code": str(detail.get("Code", "ClientError")),
        "message": str(detail.get("Message", error)),
    }


def _seed_demo_resources(db: Session, ec2_client: Any, rds_client: Any) -> None:
    """Make tagged simulator resources visible through the database-backed API."""
    if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() != "true":
        return
    for item in discover_managed_resources(ec2_client, rds_client):
        account_id = "123456789012"
        arn = item.get("arn")
        if arn:
            parts = arn.split(":", 5)
            if len(parts) > 4 and parts[4]:
                account_id = parts[4]
        region = item.get("region") or "us-east-1"
        identity = (
            ManagedResource.aws_account_id == account_id,
            ManagedResource.region == region,
            ManagedResource.resource_type == item["resource_type"],
            ManagedResource.resource_id == item["resource_id"],
        )
        if db.scalar(select(ManagedResource).where(*identity)) is not None:
            continue
        db.add(
            ManagedResource(
                aws_account_id=account_id,
                region=region,
                resource_type=item["resource_type"],
                resource_id=item["resource_id"],
                arn=arn,
                name=item.get("name"),
                status=item.get("status", "unknown"),
                is_enabled=True,
                tags=item.get("tags", {}),
                last_seen_at=datetime.now(UTC),
            )
        )
    db.flush()


def _write_audit_events(
    db: Session,
    resource: ManagedResource,
    events: list[dict[str, Any]],
    *,
    outcome: str,
    now: datetime,
) -> None:
    for event in events:
        db.add(
            AuditLog(
                managed_resource_id=resource.id,
                action=str(event.get("action", "unknown")),
                actor="stageguard-api",
                outcome=outcome,
                details=event,
                occurred_at=now,
            )
        )


def _write_errors(
    db: Session,
    resource: ManagedResource,
    errors: list[dict[str, Any]],
    *,
    now: datetime,
) -> None:
    for error in errors:
        db.add(
            AuditLog(
                managed_resource_id=resource.id,
                action="reconcile_error",
                actor="stageguard-api",
                outcome="failed",
                details=error,
                occurred_at=now,
            )
        )


def _apply_reconciliation(
    resource: ManagedResource,
    ec2_client: Any,
    rds_client: Any,
    *,
    should_be_running: bool,
    dry_run: bool,
    now: datetime,
) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    result = ResourceReconciler(
        ec2_client,
        rds_client,
        audit_logger=events.append,
    ).reconcile(
        [_engine_resource(resource)],
        should_be_running=should_be_running,
        dry_run=dry_run,
        rds_restop=not should_be_running,
    )
    if not dry_run:
        for action in result["actions"]:
            if action["action"] in {"ec2_start", "rds_start"}:
                resource.status = "running" if action["resource_type"] == "ec2" else "available"
            elif action["action"] in {"ec2_stop", "rds_stop", "rds_restop"}:
                resource.status = "stopped"
            resource.last_seen_at = now
    return {**result, "events": events}


@app.get("/api/resources", response_model=list[ResourceRead])
def list_resources(
    request: Request,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ManagedResource]:
    if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true":
        _seed_demo_resources(db, *get_aws_clients(request))
        db.commit()
    statement = (
        select(ManagedResource)
        .order_by(ManagedResource.created_at.desc(), ManagedResource.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(statement))


@app.post("/api/resources/{id}/wake", response_model=WakeResponse)
def wake_resource(
    id: uuid.UUID,
    db: DbSession,
    aws_clients: AwsClients,
) -> WakeResponse:
    resource = db.get(ManagedResource, id)
    if resource is None:
        raise HTTPException(status_code=404, detail="Managed resource not found")

    now = datetime.now(UTC)
    if not resource.is_enabled or resource.resource_type.lower() not in {"ec2", "rds"}:
        raise HTTPException(status_code=409, detail="Resource is disabled or unsupported")
    ec2_client, rds_client = aws_clients
    try:
        _refresh_resource_status(resource, ec2_client, rds_client, now=now)
        result = _apply_reconciliation(
            resource,
            ec2_client,
            rds_client,
            should_be_running=True,
            dry_run=False,
            now=now,
        )
    except ClientError as error:
        result = {
            "actions": [],
            "skipped": [],
            "errors": [_client_error_payload(error, resource)],
            "events": [],
        }
    except ValueError as error:
        result = {
            "actions": [],
            "skipped": [],
            "errors": [
                {
                    "resource_type": resource.resource_type,
                    "resource_id": resource.resource_id,
                    "code": "ResourceNotFound",
                    "message": str(error),
                }
            ],
            "events": [],
        }
    _write_audit_events(db, resource, result["events"], outcome="succeeded", now=now)
    _write_errors(db, resource, result["errors"], now=now)
    if result["errors"] or result["skipped"]:
        db.commit()
        if result["errors"]:
            raise HTTPException(status_code=502, detail="Resource wake could not be completed")
        raise HTTPException(status_code=409, detail=result["skipped"][0]["reason"])
    resource.wake_override_until = now + timedelta(hours=2)
    db.add(
        AuditLog(
            managed_resource_id=resource.id,
            action="wake_override",
            actor="stageguard-api",
            outcome="succeeded",
            details={"until": resource.wake_override_until.isoformat()},
            occurred_at=now,
        )
    )
    db.commit()
    return WakeResponse(
        resource=ResourceRead.model_validate(resource),
        override_minutes=120,
        actions=result["actions"],
        errors=result["errors"],
    )


@app.get("/api/schedules", response_model=list[ScheduleRead])
def list_schedules(db: DbSession) -> list[Schedule]:
    return list(db.scalars(select(Schedule).order_by(Schedule.updated_at.desc())))


@app.post("/api/schedules", response_model=ScheduleRead, status_code=201)
def create_schedule(payload: ScheduleCreate, db: DbSession) -> Schedule:
    schedule = Schedule(**payload.model_dump())
    db.add(schedule)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="A schedule with this name already exists") from error
    db.refresh(schedule)
    return schedule


@app.put("/api/schedules/{schedule_id}", response_model=ScheduleRead)
def update_schedule(
    schedule_id: uuid.UUID,
    payload: ScheduleUpdate,
    db: DbSession,
) -> Schedule:
    schedule = db.get(Schedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    for field, value in payload.model_dump().items():
        setattr(schedule, field, value)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="A schedule with this name already exists") from error
    db.refresh(schedule)
    return schedule


@app.post("/api/reconcile", response_model=ReconcileResponse)
def reconcile_resources(
    db: DbSession,
    aws_clients: AwsClients,
    dry_run: Annotated[bool, Query()] = False,
) -> ReconcileResponse:
    now = datetime.now(UTC)
    try:
        active_window = is_active_window(now, _schedule_window(db))
    except ValueError as error:
        raise HTTPException(status_code=503, detail="Schedule configuration is invalid") from error
    ec2_client, rds_client = aws_clients
    _seed_demo_resources(db, ec2_client, rds_client)
    actions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    resources = list(
        db.scalars(
            select(ManagedResource).where(ManagedResource.is_enabled.is_(True)).order_by(
                ManagedResource.id
            )
        )
    )
    for resource in resources:
        try:
            _refresh_resource_status(resource, ec2_client, rds_client, now=now)
        except ClientError as error:
            item_errors = [_client_error_payload(error, resource)]
            errors.extend(item_errors)
            _write_errors(db, resource, item_errors, now=now)
            continue
        except ValueError as error:
            item_errors = [
                {
                    "resource_type": resource.resource_type,
                    "resource_id": resource.resource_id,
                    "code": "ResourceNotFound",
                    "message": str(error),
                }
            ]
            errors.extend(item_errors)
            _write_errors(db, resource, item_errors, now=now)
            continue
        override_active = bool(
            resource.wake_override_until and _as_utc(resource.wake_override_until) > now
        )
        result = _apply_reconciliation(
            resource,
            ec2_client,
            rds_client,
            should_be_running=active_window or override_active,
            dry_run=dry_run,
            now=now,
        )
        actions.extend(result["actions"])
        skipped.extend(result["skipped"])
        errors.extend(result["errors"])
        _write_audit_events(
            db,
            resource,
            result["events"],
            outcome="planned" if dry_run else "succeeded",
            now=now,
        )
        _write_errors(db, resource, result["errors"], now=now)

    db.commit()
    return ReconcileResponse(
        dry_run=dry_run,
        is_active_window=active_window,
        actions=actions,
        skipped=skipped,
        errors=errors,
    )


def _scheduled_pass(application: FastAPI) -> None:
    """Only enforce schedules explicitly saved and enabled in the database."""
    with SessionLocal() as db:
        schedule_id = db.scalar(select(Schedule.id).where(Schedule.is_enabled.is_(True)).limit(1))
        if schedule_id is None:
            return
        request = Request({"type": "http", "app": application})
        clients = get_aws_clients(request)
        result = reconcile_resources(db, clients, dry_run=False)
        if result.errors:
            LOGGER.warning("Scheduled reconciliation had %s errors", len(result.errors))


async def _scheduler_loop(application: FastAPI, stop: asyncio.Event) -> None:
    try:
        interval = max(15, int(os.getenv("STAGEGUARD_SCHEDULER_INTERVAL_SECONDS", "60")))
    except ValueError:
        LOGGER.error("Invalid scheduler interval; automatic reconciliation disabled")
        return
    while not stop.is_set():
        try:
            await asyncio.to_thread(_scheduled_pass, application)
        except Exception:
            LOGGER.exception("Scheduled reconciliation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass


def _hourly_rate(resource: ManagedResource) -> float:
    tags = resource.tags or {}
    explicit = tags.get("hourly_cost_usd", tags.get("estimated_hourly_cost_usd"))
    if explicit is not None:
        try:
            return max(0.0, float(explicit))
        except (TypeError, ValueError):
            LOGGER.warning("Ignoring invalid hourly cost tag for resource %s", resource.resource_id)
    variable = "STAGEGUARD_EC2_HOURLY_USD" if resource.resource_type.lower() == "ec2" else (
        "STAGEGUARD_RDS_HOURLY_USD"
    )
    default = 0.0416 if resource.resource_type.lower() == "ec2" else 0.068
    return max(0.0, float(os.getenv(variable, str(default))))


def _savings_summary(db: Session, now: datetime) -> SavingsSummary:
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    resources = {
        resource.id: resource
        for resource in db.scalars(select(ManagedResource))
    }
    logs = list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.outcome == "succeeded")
            .order_by(AuditLog.occurred_at, AuditLog.id)
        )
    )
    stopped_at: dict[uuid.UUID, datetime] = {}
    durations: dict[uuid.UUID, float] = {}
    stop_actions = {"ec2_stop", "rds_stop", "rds_restop"}
    start_actions = {"ec2_start", "rds_start"}

    for log in logs:
        resource_id = log.managed_resource_id
        if resource_id is None or resource_id not in resources:
            continue
        event_time = _as_utc(log.occurred_at)
        if log.action in stop_actions:
            stopped_at.setdefault(resource_id, event_time)
        elif log.action in start_actions and resource_id in stopped_at:
            interval_start = max(stopped_at.pop(resource_id), month_start)
            durations[resource_id] = durations.get(resource_id, 0.0) + max(
                0.0, (event_time - interval_start).total_seconds() / 3600
            )

    for resource_id, start in stopped_at.items():
        resource = resources[resource_id]
        if resource.status == "stopped":
            interval_start = max(start, month_start)
            durations[resource_id] = durations.get(resource_id, 0.0) + max(
                0.0, (now - interval_start).total_seconds() / 3600
            )

    hours = sum(durations.values())
    usd = sum(durations[resource_id] * _hourly_rate(resources[resource_id]) for resource_id in durations)
    fx_rate = max(0.0, float(os.getenv("STAGEGUARD_USD_INR_RATE", "83.0")))
    return SavingsSummary(
        hours_saved=round(hours, 2),
        estimated_savings_usd=round(usd, 2),
        estimated_savings_inr=round(usd * fx_rate, 2),
        usd_inr_rate=fx_rate,
    )


@app.get("/api/savings/summary", response_model=SavingsSummary)
def savings_summary(db: DbSession) -> SavingsSummary:
    return _savings_summary(db, datetime.now(UTC))


@app.get("/api/audit-logs", response_model=list[AuditLogRead])
def list_audit_logs(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLog]:
    statement = (
        select(AuditLog)
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(statement))
