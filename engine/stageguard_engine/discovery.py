"""Discover AWS resources explicitly opted into StageGuard management."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from botocore.exceptions import ClientError

LOGGER = logging.getLogger(__name__)
MANAGED_TAG_KEY = "stageguard:managed"
MANAGED_TAG_VALUE = "true"


def _tag_map(tags: list[dict[str, Any]] | None) -> dict[str, str]:
    return {str(tag.get("Key", "")): str(tag.get("Value", "")) for tag in tags or []}


def _ec2_instances(client: Any) -> Iterator[tuple[dict[str, Any], str | None]]:
    token = None
    while True:
        request = {"NextToken": token} if token else {}
        try:
            response = client.describe_instances(**request)
        except ClientError:
            LOGGER.exception("Could not list EC2 instances; continuing discovery with RDS")
            return
        for reservation in response.get("Reservations", []):
            for instance in reservation.get("Instances", []):
                yield instance, reservation.get("OwnerId")
        token = response.get("NextToken")
        if not token:
            return


def _rds_instances(client: Any) -> Iterator[dict[str, Any]]:
    marker = None
    while True:
        request = {"Marker": marker} if marker else {}
        try:
            response = client.describe_db_instances(**request)
        except ClientError:
            LOGGER.exception("Could not list RDS instances; continuing with discovered resources")
            return
        yield from response.get("DBInstances", [])
        marker = response.get("Marker")
        if not marker:
            return


def discover_managed_resources(
    ec2_client: Any,
    rds_client: Any,
    *,
    tag_key: str = MANAGED_TAG_KEY,
    tag_value: str = MANAGED_TAG_VALUE,
) -> list[dict[str, Any]]:
    """Return normalized EC2/RDS resources carrying the exact management tag.

    RDS tags are fetched one instance at a time so an access or transient error on
    one instance cannot hide the remaining resources.
    """
    found: list[dict[str, Any]] = []

    for instance, owner_id in _ec2_instances(ec2_client):
        tags = _tag_map(instance.get("Tags"))
        if tags.get(tag_key) != tag_value:
            continue
        state = instance.get("State", {})
        found.append(
            {
                "resource_type": "ec2",
                "resource_id": instance["InstanceId"],
                "arn": instance.get("InstanceArn"),
                "name": tags.get("Name"),
                "tags": tags,
                "status": state.get("Name", "unknown"),
                "state": state.get("Name", "unknown"),
                "region": getattr(getattr(ec2_client, "meta", None), "region_name", None),
                "aws_account_id": owner_id,
                "raw": instance,
            }
        )

    for instance in _rds_instances(rds_client):
        arn = instance.get("DBInstanceArn")
        identifier = instance.get("DBInstanceIdentifier")
        if not arn or not identifier:
            LOGGER.warning("Skipping malformed RDS instance response without identifier or ARN")
            continue
        try:
            tag_response = rds_client.list_tags_for_resource(ResourceName=arn)
        except ClientError:
            LOGGER.exception("Could not read tags for RDS instance %s; skipping it", identifier)
            continue
        tags = _tag_map(tag_response.get("TagList"))
        if tags.get(tag_key) != tag_value:
            continue
        found.append(
            {
                "resource_type": "rds",
                "resource_id": identifier,
                "arn": arn,
                "name": tags.get("Name", identifier),
                "tags": tags,
                "status": instance.get("DBInstanceStatus", "unknown"),
                "state": instance.get("DBInstanceStatus", "unknown"),
                "region": getattr(getattr(rds_client, "meta", None), "region_name", None),
                "aws_account_id": arn.split(":")[4] if len(arn.split(":")) > 4 else None,
                "read_replicas": instance.get("ReadReplicaDBInstanceIdentifiers", []),
                "read_replica_source": instance.get("ReadReplicaSourceDBInstanceIdentifier"),
                "raw": instance,
            }
        )

    return found


class ResourceDiscovery:
    """Small object wrapper for callers that prefer a reusable discovery service."""

    def __init__(self, ec2_client: Any, rds_client: Any) -> None:
        self.ec2_client = ec2_client
        self.rds_client = rds_client

    def discover(self) -> list[dict[str, Any]]:
        return discover_managed_resources(self.ec2_client, self.rds_client)
