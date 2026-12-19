"""Behavior contracts for the StageGuard AWS scheduler.

The scheduler is intentionally unimplemented. The tests use this expected interface:
``StageGuardScheduler(ec2_client=..., rds_client=..., schedule=..., dry_run=...,
hourly_rates=..., audit_logger=...).run_once(now)`` returns a mapping with ``actions``,
``skipped``, and ``estimated_savings_usd`` fields.
"""

from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import boto3
import pytest
from moto import mock_aws

import stageguard_engine.scheduler as scheduler_module
from stageguard_engine.reconciler import ResourceReconciler

MANAGED_TAG = {"Key": "stageguard:managed", "Value": "true"}
SCHEDULE = {
    "name": "weekday-daytime",
    "timezone": "Asia/Kolkata",
    "weekdays": (0, 1, 2, 3, 4),
    "start_time": time(9, 0),
    "end_time": time(19, 0),
}


@pytest.fixture
def aws_clients():
    """Provide isolated moto EC2 and RDS clients."""
    with mock_aws():
        yield (
            boto3.client("ec2", region_name="ap-south-1"),
            boto3.client("rds", region_name="ap-south-1"),
        )


def _scheduler(aws_clients, **kwargs):
    scheduler_class = getattr(scheduler_module, "StageGuardScheduler", None)
    if scheduler_class is None:
        pytest.fail("StageGuardScheduler is not implemented yet")
    ec2_client, rds_client = aws_clients
    return scheduler_class(
        ec2_client=ec2_client,
        rds_client=rds_client,
        schedule=SCHEDULE,
        **kwargs,
    )


def _create_ec2(ec2_client, *, managed: bool, name: str):
    tags = [{"Key": "Name", "Value": name}, {"Key": "Environment", "Value": "production"}]
    if managed:
        tags.append(MANAGED_TAG)
    response = ec2_client.run_instances(
        ImageId="ami-12345678",
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        TagSpecifications=[{"ResourceType": "instance", "Tags": tags}],
    )
    return response["Instances"][0]["InstanceId"]


def _create_rds(rds_client, *, identifier: str, managed: bool = True):
    tags = [MANAGED_TAG] if managed else [{"Key": "Environment", "Value": "production"}]
    response = rds_client.create_db_instance(
        DBInstanceIdentifier=identifier,
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        MasterUsername="stageguard",
        MasterUserPassword="local-test-password",
        AllocatedStorage=20,
        Tags=tags,
    )
    return response["DBInstance"]["DBInstanceArn"], identifier


def test_discovery_only_returns_resources_with_management_tag(aws_clients):
    ec2, rds = aws_clients
    managed_ec2 = _create_ec2(ec2, managed=True, name="dev-managed")
    _create_ec2(ec2, managed=False, name="production-unmanaged")
    managed_rds_arn, managed_rds = _create_rds(rds, identifier="stageguard-managed")
    _create_rds(rds, identifier="production-unmanaged", managed=False)

    found = _scheduler(aws_clients).discover_managed_resources()

    resources = {(item["resource_type"], item["resource_id"]): item for item in found}
    identities = set(resources)
    assert identities == {("ec2", managed_ec2), ("rds", managed_rds)}
    assert resources[("rds", managed_rds)]["arn"] == managed_rds_arn


def test_weekday_window_uses_asia_kolkata_local_time(aws_clients):
    scheduler = _scheduler(aws_clients)
    kolkata = ZoneInfo("Asia/Kolkata")
    monday_0900_utc = datetime(2026, 12, 14, 3, 30, tzinfo=UTC)
    monday_1900_local = datetime(2026, 12, 14, 19, 0, tzinfo=kolkata)
    sunday_1000_local = datetime(2026, 12, 13, 10, 0, tzinfo=kolkata)

    assert scheduler.is_active_window(monday_0900_utc) is True
    assert scheduler.is_active_window(monday_1900_local) is False
    assert scheduler.is_active_window(sunday_1000_local) is False


def test_rds_restarted_after_seven_day_limit_is_restopped_and_audited(aws_clients):
    _, rds = aws_clients
    _, identifier = _create_rds(rds, identifier="weekly-sleep-db")
    # Model AWS's automatic wake after seven days stopped: the instance is available again
    # while the configured schedule is still outside its active window.
    rds.stop_db_instance(DBInstanceIdentifier=identifier)
    rds.start_db_instance(DBInstanceIdentifier=identifier)
    audit_events = []
    scheduler = _scheduler(aws_clients, audit_logger=audit_events.append)
    sleep_started_at = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    now = sleep_started_at + timedelta(days=7)  # Monday, 20:30 in Kolkata

    report = scheduler.run_once(now)

    actions = report["actions"]
    assert any(
        item["resource_id"] == identifier and item["action"] == "rds_restop" for item in actions
    )
    assert any(event.get("action") == "rds_restop" for event in audit_events)
    assert rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"][0][
        "DBInstanceStatus"
    ] == "stopped"


def test_rds_with_replicas_or_transitional_state_is_skipped_with_reason(aws_clients):
    _, rds = aws_clients
    _, replica_parent = _create_rds(rds, identifier="replica-parent")
    _, backing_up = _create_rds(rds, identifier="backup-db")
    _, modifying = _create_rds(rds, identifier="modifying-db")
    original_describe = rds.describe_db_instances
    response = original_describe()
    entries = response["DBInstances"]
    for instance in entries:
        identifier = instance["DBInstanceIdentifier"]
        if identifier == "replica-parent":
            instance["ReadReplicaDBInstanceIdentifiers"] = ["replica-child"]
        elif identifier == "backup-db":
            instance["DBInstanceStatus"] = "backing-up"
        elif identifier == "modifying-db":
            instance["DBInstanceStatus"] = "modifying"

    with patch.object(rds, "describe_db_instances", return_value=response), patch.object(
        rds, "stop_db_instance"
    ) as stop_instance:
        report = _scheduler(aws_clients).run_once(
            datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
        )

    skipped = {item["resource_id"]: item["reason"].lower() for item in report["skipped"]}
    assert "replica" in skipped["replica-parent"]
    assert "backing-up" in skipped["backup-db"]
    assert "modifying" in skipped["modifying-db"]
    assert not {replica_parent, backing_up, modifying} & {
        item["resource_id"] for item in report["actions"]
    }
    stop_instance.assert_not_called()


def test_dry_run_reports_savings_without_mutating_aws(aws_clients):
    ec2, rds = aws_clients
    instance_id = _create_ec2(ec2, managed=True, name="dry-run-instance")
    _, db_identifier = _create_rds(rds, identifier="dry-run-db")
    scheduler = _scheduler(
        aws_clients,
        dry_run=True,
        hourly_rates={"ec2": 0.10, "rds": 0.20},
    )
    now = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)

    report = scheduler.run_once(now, estimate_hours=3)

    assert report["estimated_savings_usd"] >= 0.90
    assert ec2.describe_instances(InstanceIds=[instance_id])["Reservations"][0]["Instances"][0][
        "State"
    ]["Name"] == "running"
    assert rds.describe_db_instances(DBInstanceIdentifier=db_identifier)["DBInstances"][0][
        "DBInstanceStatus"
    ] == "available"


@pytest.mark.parametrize("resource_type", ["ec2", "rds"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_reconciler_rejects_forged_tags_on_unmanaged_resources(aws_clients, resource_type, dry_run):
    ec2, rds = aws_clients
    if resource_type == "ec2":
        identifier = _create_ec2(ec2, managed=False, name="production-unmanaged")
        client, operation, status = ec2, "stop_instances", "running"
    else:
        _, identifier = _create_rds(rds, identifier="production-unmanaged", managed=False)
        client, operation, status = rds, "stop_db_instance", "available"
    forged = {
        "resource_type": resource_type,
        "resource_id": identifier,
        "status": status,
        "tags": {"stageguard:managed": "true"},
    }
    with patch.object(client, operation, wraps=getattr(client, operation)) as stop:
        report = ResourceReconciler(ec2, rds).reconcile(
            [forged], should_be_running=False, dry_run=dry_run
        )
    assert report["actions"] == []
    assert len(report["skipped"]) == 1
    stop.assert_not_called()


def test_reconciler_rechecks_tag_after_discovery(aws_clients):
    ec2, rds = aws_clients
    identifier = _create_ec2(ec2, managed=True, name="dev-managed")
    discovered = _scheduler(aws_clients).discover_managed_resources()
    ec2.delete_tags(Resources=[identifier], Tags=[{"Key": "stageguard:managed"}])

    report = ResourceReconciler(ec2, rds).reconcile(discovered, should_be_running=False)

    assert report["actions"] == []
    assert report["skipped"][0]["resource_id"] == identifier
    assert ec2.describe_instances(InstanceIds=[identifier])["Reservations"][0]["Instances"][0][
        "State"
    ]["Name"] == "running"


def test_reconciler_rejects_mismatched_account_and_region(aws_clients):
    ec2, rds = aws_clients
    identifier = _create_ec2(ec2, managed=True, name="dev-managed")
    resource = {"resource_type": "ec2", "resource_id": identifier, "status": "running"}
    reconciler = ResourceReconciler(ec2, rds)
    for identity in ({"aws_account_id": "999999999999"}, {"region": "us-west-2"}):
        report = reconciler.reconcile([{**resource, **identity}], should_be_running=False)
        assert report["actions"] == []
        assert len(report["skipped"]) == 1
    assert ec2.describe_instances(InstanceIds=[identifier])["Reservations"][0]["Instances"][0][
        "State"
    ]["Name"] == "running"
