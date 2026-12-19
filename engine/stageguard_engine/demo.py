"""Credential-free, in-memory AWS-like clients for deployed product demos."""

from __future__ import annotations

import copy
import os
from types import SimpleNamespace
from typing import Any

from botocore.exceptions import ClientError


def _client_error(code: str, message: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


class DemoEC2Client:
    """Subset of the EC2 boto3 client response shape used by the scheduler."""

    def __init__(self, simulator: DemoSimulator, region: str) -> None:
        self.simulator = simulator
        self.meta = SimpleNamespace(region_name=region)

    def describe_instances(self, *, InstanceIds: list[str] | None = None, **_: Any) -> dict[str, Any]:
        instances = []
        for resource in self.simulator.ec2_instances.values():
            if InstanceIds and resource["InstanceId"] not in InstanceIds:
                continue
            instance = copy.deepcopy(resource)
            instance["State"] = {"Name": resource["_status"]}
            instance.pop("_status", None)
            instances.append(instance)
        return {
            "Reservations": [{"OwnerId": "123456789012", "Instances": instances}]
            if instances else []
        }

    def describe_tags(self, **_: Any) -> dict[str, Any]:
        tags = []
        for instance in self.simulator.ec2_instances.values():
            for tag in instance.get("Tags", []):
                tags.append(
                    {"ResourceId": instance["InstanceId"], "ResourceType": "instance", **tag}
                )
        return {"Tags": tags}

    def stop_instances(self, *, InstanceIds: list[str], **_: Any) -> dict[str, Any]:
        return self._set_state(InstanceIds, "stopped", "StopInstances")

    def start_instances(self, *, InstanceIds: list[str], **_: Any) -> dict[str, Any]:
        return self._set_state(InstanceIds, "running", "StartInstances")

    def _set_state(self, identifiers: list[str], state: str, operation: str) -> dict[str, Any]:
        changes = []
        for identifier in identifiers:
            instance = self.simulator.ec2_instances.get(identifier)
            if instance is None:
                raise _client_error("InvalidInstanceID.NotFound", identifier, operation)
            previous = instance["_status"]
            instance["_status"] = state
            changes.append(
                {
                    "InstanceId": identifier,
                    "CurrentState": {"Name": state},
                    "PreviousState": {"Name": previous},
                }
            )
        return {"StoppingInstances" if state == "stopped" else "StartingInstances": changes}


class DemoRDSClient:
    """Subset of the RDS boto3 client response shape used by the scheduler."""

    def __init__(self, simulator: DemoSimulator, region: str) -> None:
        self.simulator = simulator
        self.meta = SimpleNamespace(region_name=region)

    def describe_db_instances(
        self, *, DBInstanceIdentifier: str | None = None, **_: Any
    ) -> dict[str, Any]:
        resources = self.simulator.rds_instances.values()
        if DBInstanceIdentifier:
            resource = self.simulator.rds_instances.get(DBInstanceIdentifier)
            if resource is None:
                raise _client_error(
                    "DBInstanceNotFound", DBInstanceIdentifier, "DescribeDBInstances"
                )
            resources = [resource]
        return {"DBInstances": [self._response(resource) for resource in resources]}

    def list_tags_for_resource(self, *, ResourceName: str, **_: Any) -> dict[str, Any]:
        for resource in self.simulator.rds_instances.values():
            if resource["DBInstanceArn"] == ResourceName:
                return {"TagList": copy.deepcopy(resource["TagList"])}
        raise _client_error("DBInstanceNotFound", ResourceName, "ListTagsForResource")

    def stop_db_instance(self, *, DBInstanceIdentifier: str, **_: Any) -> dict[str, Any]:
        return self._set_state(DBInstanceIdentifier, "stopped", "StopDBInstance")

    def start_db_instance(self, *, DBInstanceIdentifier: str, **_: Any) -> dict[str, Any]:
        return self._set_state(DBInstanceIdentifier, "available", "StartDBInstance")

    @staticmethod
    def _response(resource: dict[str, Any]) -> dict[str, Any]:
        response = {
            key: copy.deepcopy(value)
            for key, value in resource.items()
            if key not in {"_status", "TagList"}
        }
        response["DBInstanceStatus"] = resource["_status"]
        return response

    def _set_state(self, identifier: str, state: str, operation: str) -> dict[str, Any]:
        resource = self.simulator.rds_instances.get(identifier)
        if resource is None:
            raise _client_error("DBInstanceNotFound", identifier, operation)
        if resource.get("ReadReplicaDBInstanceIdentifiers") and state == "stopped":
            raise _client_error(
                "InvalidDBInstanceState",
                "DB instances with read replicas cannot be stopped by the demo scheduler",
                operation,
            )
        resource["_status"] = state
        return {"DBInstance": self._response(resource)}


class DemoSimulator:
    """An in-memory set of realistic development, staging, and production AWS resources.

    Demo clients implement the response and mutation methods consumed by the scheduler,
    so demo mode never initializes boto3 sessions or needs AWS credentials.
    """

    def __init__(self, region: str = "us-east-1") -> None:
        self.region = region
        self.ec2_instances = self._ec2_fixtures()
        self.rds_instances = self._rds_fixtures(region)
        self.ec2_client = DemoEC2Client(self, region)
        self.rds_client = DemoRDSClient(self, region)

    @classmethod
    def from_environment(cls, region: str = "us-east-1") -> DemoSimulator | None:
        if os.getenv("STAGEGUARD_DEMO_MODE", "false").strip().lower() == "true":
            return cls(region=region)
        return None

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """Return safe, copy-only state for a demo dashboard or API response."""
        return {
            "ec2": [
                {
                    "resource_id": item["InstanceId"],
                    "name": next(
                        (tag["Value"] for tag in item["Tags"] if tag["Key"] == "Name"),
                        item["InstanceId"],
                    ),
                    "status": item["_status"],
                    "tags": copy.deepcopy(item["Tags"]),
                }
                for item in self.ec2_instances.values()
            ],
            "rds": [
                {
                    "resource_id": item["DBInstanceIdentifier"],
                    "name": item["DBInstanceIdentifier"],
                    "status": item["_status"],
                    "tags": copy.deepcopy(item["TagList"]),
                }
                for item in self.rds_instances.values()
            ],
        }

    @staticmethod
    def _ec2_fixtures() -> dict[str, dict[str, Any]]:
        return {
            "i-0a1234567890abcde": {
                "InstanceId": "i-0a1234567890abcde",
                "InstanceType": "t3.medium",
                "Placement": {"AvailabilityZone": "us-east-1a"},
                "Tags": [
                    {"Key": "Name", "Value": "dev-api-01"},
                    {"Key": "Environment", "Value": "dev"},
                    {"Key": "stageguard:managed", "Value": "true"},
                ],
                "_status": "running",
            },
            "i-0b1234567890abcde": {
                "InstanceId": "i-0b1234567890abcde",
                "InstanceType": "t3.small",
                "Placement": {"AvailabilityZone": "us-east-1b"},
                "Tags": [
                    {"Key": "Name", "Value": "staging-worker-01"},
                    {"Key": "Environment", "Value": "staging"},
                    {"Key": "stageguard:managed", "Value": "true"},
                ],
                "_status": "stopped",
            },
            "i-0c1234567890abcde": {
                "InstanceId": "i-0c1234567890abcde",
                "InstanceType": "m6i.large",
                "Placement": {"AvailabilityZone": "us-east-1a"},
                "Tags": [
                    {"Key": "Name", "Value": "production-api-01"},
                    {"Key": "Environment", "Value": "production"},
                ],
                "_status": "running",
            },
        }

    @staticmethod
    def _rds_fixtures(region: str) -> dict[str, dict[str, Any]]:
        def instance(
            identifier: str,
            status: str,
            environment: str,
            managed: bool,
            *,
            replicas: list[str] | None = None,
        ) -> dict[str, Any]:
            tags = [
                {"Key": "Name", "Value": identifier},
                {"Key": "Environment", "Value": environment},
            ]
            if managed:
                tags.append({"Key": "stageguard:managed", "Value": "true"})
            return {
                "DBInstanceIdentifier": identifier,
                "DBInstanceArn": f"arn:aws:rds:{region}:123456789012:db:{identifier}",
                "DBInstanceClass": "db.t3.medium",
                "Engine": "postgres",
                "EngineVersion": "16.4",
                "Endpoint": {"Address": f"{identifier}.demo.{region}.rds.amazonaws.com", "Port": 5432},
                "AvailabilityZone": f"{region}a",
                "MultiAZ": False,
                "StorageType": "gp3",
                "AllocatedStorage": 100,
                "TagList": tags,
                "ReadReplicaDBInstanceIdentifiers": replicas or [],
                "_status": status,
            }

        fixtures = [
            instance("dev-postgres-01", "available", "dev", True),
            instance("staging-postgres-01", "stopped", "staging", True),
            instance("production-postgres-01", "available", "production", False),
            instance(
                "dev-replica-primary", "available", "dev", True, replicas=["dev-replica-01"]
            ),
            instance("dev-maintenance-db", "backing-up", "dev", True),
        ]
        return {item["DBInstanceIdentifier"]: item for item in fixtures}
