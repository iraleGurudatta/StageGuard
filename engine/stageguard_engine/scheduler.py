"""Timezone-aware scheduler and resource reconciliation entry point."""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import boto3

from stageguard_engine.cost_calculator import CostCalculator
from stageguard_engine.demo import DemoSimulator
from stageguard_engine.discovery import ResourceDiscovery
from stageguard_engine.reconciler import ResourceReconciler


def _setting(schedule: Any, key: str, default: Any = None) -> Any:
    if isinstance(schedule, Mapping):
        return schedule.get(key, default)
    return getattr(schedule, key, default)


def _parse_time(value: time | str | None) -> time | None:
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        try:
            return time.fromisoformat(value)
        except ValueError:
            return None
    return None


def is_active_window(when: datetime, schedule: Any) -> bool:
    """Return whether an aware instant is inside a configured local-time window."""
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("Schedule evaluation requires a timezone-aware datetime")
    timezone_name = _setting(schedule, "timezone", "UTC")
    try:
        local_time = when.astimezone(ZoneInfo(str(timezone_name)))
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"Unknown schedule timezone: {timezone_name}") from error

    weekdays = _setting(schedule, "weekdays", (0, 1, 2, 3, 4))
    if isinstance(weekdays, str):
        weekdays = [int(day.strip()) for day in weekdays.split(",") if day.strip()]
    start = _parse_time(_setting(schedule, "start_time"))
    end = _parse_time(_setting(schedule, "end_time"))
    if start is None or end is None or start.tzinfo or end.tzinfo or start == end:
        raise ValueError("Schedule hours must be distinct local times without UTC offsets")
    try:
        days = {int(day) for day in weekdays}
    except (TypeError, ValueError) as error:
        raise ValueError("Schedule weekdays must be numbers from 0 to 6") from error
    if not days or not days <= set(range(7)):
        raise ValueError("Schedule weekdays must be numbers from 0 to 6")
    current = local_time.timetz().replace(tzinfo=None)
    schedule_day = local_time.weekday()
    if start > end and current < end:
        schedule_day = (schedule_day - 1) % 7
    if schedule_day not in days:
        return False
    if start <= end:
        return start <= current < end
    return current >= start or current < end


class StageGuardScheduler:
    """Discover resources, evaluate their local schedule, and reconcile AWS state."""

    def __init__(
        self,
        *,
        ec2_client: Any,
        rds_client: Any,
        schedule: Any,
        dry_run: bool = False,
        hourly_rates: Mapping[str, float] | None = None,
        audit_logger: Any = None,
        demo_simulator: DemoSimulator | None = None,
    ) -> None:
        self.ec2_client = ec2_client
        self.rds_client = rds_client
        self.schedule = schedule
        self.dry_run = dry_run
        self.demo_simulator = demo_simulator
        self.discovery = ResourceDiscovery(ec2_client, rds_client)
        self.cost_calculator = CostCalculator(hourly_rates)
        self.reconciler = ResourceReconciler(
            ec2_client,
            rds_client,
            audit_logger=audit_logger,
        )

    @classmethod
    def from_environment(
        cls,
        *,
        schedule: Any | None = None,
        region: str | None = None,
        dry_run: bool = False,
        hourly_rates: Mapping[str, float] | None = None,
        audit_logger: Any = None,
    ) -> StageGuardScheduler:
        """Construct real boto3 clients or credential-free demo clients from env config."""
        selected_region = region or os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"
        selected_schedule = schedule or {
            "name": "weekday-daytime",
            "timezone": "Asia/Kolkata",
            "weekdays": (0, 1, 2, 3, 4),
            "start_time": "09:00",
            "end_time": "19:00",
        }
        demo_simulator = None
        if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true":
            demo_simulator = DemoSimulator(region=selected_region)
            ec2_client, rds_client = demo_simulator.ec2_client, demo_simulator.rds_client
            if hourly_rates is None:
                hourly_rates = {"ec2": 0.0416, "rds": 0.068}
        else:
            ec2_client = boto3.client("ec2", region_name=selected_region)
            rds_client = boto3.client("rds", region_name=selected_region)
        return cls(
            ec2_client=ec2_client,
            rds_client=rds_client,
            schedule=selected_schedule,
            dry_run=dry_run,
            hourly_rates=hourly_rates,
            audit_logger=audit_logger,
            demo_simulator=demo_simulator,
        )

    def discover_managed_resources(self) -> list[dict[str, Any]]:
        """Discover EC2 and RDS resources with the exact StageGuard opt-in tag."""
        return self.discovery.discover()

    def is_active_window(self, when: datetime) -> bool:
        """Return whether a timezone-aware instant falls inside the configured window."""
        return is_active_window(when, self.schedule)

    def run_once(self, now: datetime, *, estimate_hours: float = 1.0) -> dict[str, Any]:
        """Run one reconciliation pass and return actions, skips, errors, and savings."""
        active = self.is_active_window(now)
        resources = self.discover_managed_resources()
        result = self.reconciler.reconcile(
            resources,
            should_be_running=active,
            dry_run=self.dry_run,
            rds_restop=not active,
        )
        saving_resources = [
            resource
            for resource in resources
            if any(
                action["resource_id"] == resource["resource_id"]
                and action["action"] in {"ec2_stop", "rds_stop", "rds_restop"}
                for action in result["actions"]
            )
        ]
        result["estimated_savings_usd"] = self.cost_calculator.estimate_savings(
            saving_resources, estimate_hours
        )
        result["savings_by_resource"] = self.cost_calculator.savings_by_resource(
            saving_resources, estimate_hours
        )
        result["is_active_window"] = active
        result["dry_run"] = self.dry_run
        result["demo_mode"] = self.demo_simulator is not None
        return result
