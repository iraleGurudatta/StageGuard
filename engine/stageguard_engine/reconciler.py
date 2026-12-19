"""Plan and apply resource state changes while respecting AWS safety guards."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from botocore.exceptions import ClientError

from stageguard_engine.discovery import MANAGED_TAG_KEY, MANAGED_TAG_VALUE

LOGGER = logging.getLogger(__name__)
TRANSITIONAL_RDS_STATES = {"backing-up", "modifying"}


def rds_unstoppable_reason(resource: Mapping[str, Any]) -> str | None:
    """Explain why an RDS instance must be left alone during reconciliation."""
    if resource.get("read_replicas"):
        return "RDS instance has read replicas and cannot be stopped safely"
    if resource.get("read_replica_source"):
        return "RDS read replica is managed by its source instance"
    status = str(resource.get("status", "")).lower()
    if status in TRANSITIONAL_RDS_STATES:
        return f"RDS instance is in {status} state and cannot be stopped safely"
    return None


class ResourceReconciler:
    """Reconcile discovered resources toward the requested running/sleeping state."""

    def __init__(
        self,
        ec2_client: Any,
        rds_client: Any,
        *,
        audit_logger: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.ec2_client = ec2_client
        self.rds_client = rds_client
        self.audit_logger = audit_logger

    def reconcile(
        self,
        resources: list[dict[str, Any]],
        *,
        should_be_running: bool,
        dry_run: bool = False,
        rds_restop: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        actions: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for resource in resources:
            resource_type = resource.get("resource_type")
            resource_id = str(resource.get("resource_id", "unknown"))
            try:
                if resource_type not in {"ec2", "rds"}:
                    continue
                verified = self._verified_resource(resource_type, resource_id, resource)
                if verified is None:
                    skipped.append(
                        {
                            "resource_type": resource_type,
                            "resource_id": resource_id,
                            "reason": "Resource identity or stageguard:managed=true tag could not be verified",
                        }
                    )
                    continue
                if resource_type == "rds":
                    reason = rds_unstoppable_reason(verified)
                    if reason:
                        skipped.append(
                            {
                                "resource_type": resource_type,
                                "resource_id": resource_id,
                                "reason": reason,
                            }
                        )
                        continue
                action = self._action_for(verified, should_be_running, rds_restop=rds_restop)
                if action is None:
                    continue
                if dry_run:
                    action["dry_run"] = True
                else:
                    self._apply(verified, action)
                actions.append(action)
                self._audit(action)
            except ClientError as error:
                error_detail = error.response.get("Error", {})
                LOGGER.exception(
                    "Could not reconcile %s resource %s",
                    resource_type,
                    resource_id,
                )
                errors.append(
                    {
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": error_detail.get("Code", "ClientError"),
                        "message": error_detail.get("Message", str(error)),
                    }
                )
            except (KeyError, TypeError, ValueError) as error:
                LOGGER.exception("Invalid resource record for %s", resource_id)
                errors.append(
                    {
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "InvalidResource",
                        "message": str(error),
                    }
                )

        return {"actions": actions, "skipped": skipped, "errors": errors}

    def _verified_resource(
        self, resource_type: str, resource_id: str, expected: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Read live AWS tags and state before planning or applying any action.

        Caller supplied tags and database records are not proof of ownership. The
        IAM policy must enforce the same condition if a tag changes after this read.
        """
        client = self.ec2_client if resource_type == "ec2" else self.rds_client
        region = getattr(getattr(client, "meta", None), "region_name", None)
        if expected.get("region") and expected["region"] != region:
            return None
        account_id = expected.get("aws_account_id")
        if resource_type == "ec2":
            response = self.ec2_client.describe_instances(InstanceIds=[resource_id])
            for reservation in response.get("Reservations", []):
                if account_id and reservation.get("OwnerId") != account_id:
                    continue
                for instance in reservation.get("Instances", []):
                    if instance.get("InstanceId") != resource_id:
                        continue
                    tags = {tag.get("Key"): tag.get("Value") for tag in instance.get("Tags", [])}
                    if tags.get(MANAGED_TAG_KEY) == MANAGED_TAG_VALUE:
                        return {
                            "resource_type": resource_type,
                            "resource_id": resource_id,
                            "status": instance.get("State", {}).get("Name", "unknown"),
                        }
            return None

        response = self.rds_client.describe_db_instances(DBInstanceIdentifier=resource_id)
        for instance in response.get("DBInstances", []):
            if instance.get("DBInstanceIdentifier") != resource_id:
                continue
            arn = instance.get("DBInstanceArn")
            if not arn:
                return None
            parts = arn.split(":", 5)
            if len(parts) != 6 or parts[2] != "rds":
                return None
            if (account_id and parts[4] != account_id) or (region and parts[3] != region):
                return None
            if expected.get("arn") and expected["arn"] != arn:
                return None
            tag_response = self.rds_client.list_tags_for_resource(ResourceName=arn)
            tags = {tag.get("Key"): tag.get("Value") for tag in tag_response.get("TagList", [])}
            if tags.get(MANAGED_TAG_KEY) != MANAGED_TAG_VALUE:
                return None
            return {
                "resource_type": resource_type,
                "resource_id": resource_id,
                "status": instance.get("DBInstanceStatus", "unknown"),
                "read_replicas": instance.get("ReadReplicaDBInstanceIdentifiers", []),
                "read_replica_source": instance.get("ReadReplicaSourceDBInstanceIdentifier"),
            }
        return None

    @staticmethod
    def _action_for(
        resource: Mapping[str, Any],
        should_be_running: bool,
        *,
        rds_restop: bool = False,
    ) -> dict[str, Any] | None:
        resource_type = str(resource["resource_type"])
        resource_id = str(resource["resource_id"])
        status = str(resource.get("status", resource.get("state", "unknown"))).lower()
        if resource_type == "ec2":
            if should_be_running and status == "stopped":
                name = "ec2_start"
            elif not should_be_running and status == "running":
                name = "ec2_stop"
            else:
                return None
        elif resource_type == "rds":
            if should_be_running and status == "stopped":
                name = "rds_start"
            elif not should_be_running and status == "available":
                name = "rds_stop"
            else:
                return None
            if name == "rds_stop" and (rds_restop or resource.get("recently_stopped")):
                name = "rds_restop"
        else:
            return None
        return {
            "resource_type": resource_type,
            "resource_id": resource_id,
            "action": name,
            "previous_status": status,
        }

    def _apply(self, resource: Mapping[str, Any], action: Mapping[str, Any]) -> None:
        resource_id = str(resource["resource_id"])
        action_name = str(action["action"])
        if action_name.startswith("ec2_"):
            operation = self.ec2_client.start_instances if action_name == "ec2_start" else (
                self.ec2_client.stop_instances
            )
            operation(InstanceIds=[resource_id])
        elif action_name in {"rds_start"}:
            self.rds_client.start_db_instance(DBInstanceIdentifier=resource_id)
        elif action_name in {"rds_stop", "rds_restop"}:
            self.rds_client.stop_db_instance(DBInstanceIdentifier=resource_id)

    def _audit(self, action: dict[str, Any]) -> None:
        event = {**action, "event": action["action"]}
        LOGGER.info(
            "StageGuard action %s for %s resource %s",
            event["event"],
            event.get("resource_type"),
            event.get("resource_id"),
        )
        if not self.audit_logger:
            return
        try:
            self.audit_logger(event)
        except Exception:
            LOGGER.exception("Audit callback failed for %s", action.get("resource_id"))
